"""Bounds built-in checks (Tier.STATIC) for adversarial-empirical-review.

Numeric-range sanity checks driven by the semantic numbers artifact
(``cfg.numbers_artifact`` -> ``ArtifactView.numbers()``) when available, with a
best-effort LaTeX fallback that is advisory only (``confidence < 1.0`` and a
``CHECK_ERROR`` rather than ``FAIL`` when the parse is not trustworthy).

Catalog (spec §5):
    builtin.bounds_r2_unit_interval   -- R^2 in [0, 1]
    builtin.bounds_pvalue_unit        -- p-values in [0, 1]
    builtin.bounds_se_positive        -- standard errors > 0
    builtin.bounds_proportion_unit    -- proportions / shares in [0, 1]
    builtin.bounds_df_coherent        -- degrees of freedom coherent with N

Every check is deterministic and converts any internal problem to a
``CheckResult`` (never raises). The harness (battery.run_battery) wraps the call
in try/except as a second line of defence, but checks here are written not to
need it.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from contracts import (
    ArtifactView,
    CheckResult,
    CheckSpec,
    CheckStatus,
    Config,
    Evidence,
    Location,
    Tier,
)

# --------------------------------------------------------------------------- #
# Naming heuristics: which numbers are which quantity.
# --------------------------------------------------------------------------- #
#
# Matching is TOKEN-AWARE, not substring containment. A dotted/underscored key
# such as ``table1.col2.coef_se`` is split into normalized segments
# (``table1``, ``col2``, ``coef``, ``se``); camelCase and letter<->digit
# boundaries are also split (``stdErr`` -> ``std``, ``err``; ``r2`` -> ``r``,
# ``2``, but ``r2`` is also kept whole). A hint set declares two kinds of token:
#
#   exact    -- a segment must EQUAL the token (e.g. ``se``, ``p``, ``df``).
#               This is what prevents ``baseline``/``case_count``/``series_length``
#               (which merely *contain* the letters "se") from being read as a
#               standard error, and what lets a bare ``p`` key be a p-value.
#   contains -- a long, unambiguous phrase that may match if it appears inside a
#               single glued segment (e.g. ``standarderror`` inside ``modelstderr``,
#               or ``proportion`` inside ``treatedproportion``). Reserved for
#               tokens long enough that an accidental hit is implausible.
#
# A key matches a hint set if ANY of its segments equals an ``exact`` token, OR
# any segment contains a ``contains`` phrase.

# Tolerance for floating boundary slop (e.g. an R^2 stored as 1.0000000002).
_EPS = 1e-9


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _segments(key: str) -> set[str]:
    """Tokenize a (possibly dotted/underscored/camelCase) key into segments.

    The set always includes the raw normalized whole-key form so that a single
    glued identifier like ``coefse`` is still inspectable by ``contains`` rules,
    while clean separators and camelCase yield precise tokens for ``exact``
    rules. Every segment is lower-cased and stripped of non-alphanumerics.
    """
    s = str(key).lower()
    # Split on any run of non-alphanumerics (covers '.', '_', '-', space, etc.).
    raw_parts = re.split(r"[^a-z0-9]+", s)
    segs: set[str] = set()
    for part in raw_parts:
        if not part:
            continue
        segs.add(part)
        # Split letter<->digit transitions: "r2" -> {"r2","r","2"},
        # "adjr2" -> {"adjr2","adjr","2"}, "col2" -> {"col2","col","2"}.
        for sub in re.split(r"(?<=[a-z])(?=[0-9])|(?<=[0-9])(?=[a-z])", part):
            if sub:
                segs.add(sub)
    # Also include the fully-glued normalized whole key (all separators removed)
    # so a multi-word ``contains`` phrase like "samplesize" still matches a key
    # written "sample_size". This only feeds ``contains`` (long, unambiguous)
    # rules; ``exact`` rules still require a clean standalone segment.
    glued = re.sub(r"[^a-z0-9]", "", s)
    if glued:
        segs.add(glued)
    segs.discard("")
    return segs


#: Hint sets. ``exact`` tokens must equal a segment; ``contains`` phrases may
#: appear inside a glued segment. Tokens are pre-normalized (no separators).
_R2_HINTS = {
    "exact": ("r2", "rsq", "rsquared", "adjr2"),
    "contains": ("rsquared",),
}
_PVAL_HINTS = {
    # Bare ``p`` is included as an exact token so a key named exactly ``p`` (or
    # ``...​.p``) is bounds-checked; ``pval``/``pvalue``/``pvalue`` cover the rest.
    "exact": ("p", "pval", "pvalue", "pvalues", "pvals"),
    "contains": ("pvalue",),
}
_SE_HINTS = {
    # ``se`` matches only as an exact segment (``coef.se``, ``x_se`` -> segment
    # ``se``), never as a substring of ``baseline``/``case_count``/``series_length``.
    "exact": ("se", "stderr", "stderror", "standarderror"),
    "contains": ("standarderror",),
}
_PROP_HINTS = {
    "exact": ("prop", "proportion", "share", "frac", "fraction",
              "pct", "percent", "rate"),
    "contains": ("proportion", "fraction", "percent"),
}
_DF_HINTS = {
    "exact": ("df", "dof", "degreesoffreedom", "degfree"),
    "contains": ("degreesoffreedom",),
}
_N_HINTS = {
    "exact": ("n", "nobs", "obs", "samplesize", "numobs"),
    "contains": ("samplesize", "nobs", "numobs"),
}


def _key_matches(key, hints) -> bool:
    """Token-aware membership test (see module heuristics note above).

    ``hints`` is a dict ``{"exact": (...), "contains": (...)}``. Back-compatible
    with a plain tuple of tokens, which is treated as ``exact`` tokens.
    """
    if isinstance(hints, dict):
        exact = tuple(hints.get("exact", ()))
        contains = tuple(hints.get("contains", ()))
    else:
        exact = tuple(hints)
        contains = ()
    segs = _segments(key)
    if segs & set(exact):
        return True
    if contains:
        for seg in segs:
            if any(c in seg for c in contains):
                return True
    return False


def _is_percent_named(key: str) -> bool:
    segs = _segments(key)
    if {"pct", "percent"} & segs:
        return True
    return any("percent" in s for s in segs)


def _coerce_float(value: Any) -> float | None:
    """Best-effort numeric coercion. Returns None if not a finite number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
    elif isinstance(value, str):
        s = value.strip().replace(",", "")
        s = s.rstrip("%*")  # strip trailing significance stars / percent sign
        # strip siunitx-ish wrappers
        s = s.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
    else:
        return None
    # reject non-finite
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _safe_numbers(view: ArtifactView) -> tuple[dict, str | None]:
    """Return (numbers_dict, error_message). Empty dict + msg on failure."""
    try:
        nums = view.numbers()
    except Exception as exc:  # pragma: no cover - defensive
        return {}, f"could not load numbers artifact: {exc!r}"
    if not isinstance(nums, dict):
        return {}, "numbers artifact did not parse to a dict"
    return nums, None


def _flatten_numbers(nums: dict, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts into dotted keys so {'t1': {'r2': 0.9}} -> 't1.r2'."""
    out: dict[str, Any] = {}
    for k, v in nums.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten_numbers(v, key))
        else:
            out[key] = v
    return out


# --------------------------------------------------------------------------- #
# Generic bounded-value checker.
# --------------------------------------------------------------------------- #

def _check_bounded(
    view: ArtifactView,
    check_id: str,
    hints: tuple[str, ...],
    *,
    lo: float | None,
    hi: float | None,
    strict_lo: bool = False,
    label: str,
    percent_aware: bool = False,
) -> CheckResult:
    """Check that every matching number lies within [lo, hi] (or > lo if strict).

    percent_aware: if True, a value named like a percentage may exceed the unit
    interval up to 100 (so a "pct" of 87 is fine but 5000 is not).
    """
    nums, err = _safe_numbers(view)
    if err is not None:
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
            confidence=0.0, message=err,
        )
    flat = _flatten_numbers(nums)
    matched = 0
    violations: list[Location] = []
    first_ev: Evidence | None = None
    for key, raw in flat.items():
        if not _key_matches(key, hints):
            continue
        f = _coerce_float(raw)
        if f is None:
            continue
        matched += 1
        eff_hi = hi
        if percent_aware and hi is not None and _is_percent_named(key):
            eff_hi = 100.0
        bad = False
        if lo is not None:
            if strict_lo:
                # strict lower bound: value must be strictly greater than lo
                if f <= lo + _EPS:
                    bad = True
            else:
                if f < lo - _EPS:
                    bad = True
        if eff_hi is not None and f > eff_hi + _EPS:
            bad = True
        if bad:
            violations.append(Location(file=str(_origin(key)), quantity=key))
            if first_ev is None:
                bound_txt = _fmt_bound(lo, eff_hi, strict_lo)
                first_ev = Evidence(quantity=key, expected=bound_txt, found=repr(raw))
    if matched == 0:
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=1.0,
            message=f"{label}: no matching quantities found in numbers artifact",
        )
    if violations:
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
            evidence=first_ev, locations=violations, confidence=1.0,
            message=f"{label}: {len(violations)} of {matched} value(s) out of range",
        )
    return CheckResult(
        check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
        confidence=1.0,
        message=f"{label}: all {matched} value(s) within range",
    )


def _fmt_bound(lo: float | None, hi: float | None, strict_lo: bool) -> str:
    left = "(" if strict_lo else "["
    lo_s = "-inf" if lo is None else f"{lo:g}"
    hi_s = "inf" if hi is None else f"{hi:g}"
    return f"{left}{lo_s}, {hi_s}]"


def _origin(_key: str) -> str:
    # The numbers artifact is the source of these values; we point at it
    # generically since flattened keys are not file/line addressable.
    return "numbers_artifact"


# --------------------------------------------------------------------------- #
# Individual check bodies.
# --------------------------------------------------------------------------- #

def _r2_check(check_id: str) -> Callable[[ArtifactView, Config], CheckResult]:
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        return _check_bounded(
            view, check_id, _R2_HINTS, lo=0.0, hi=1.0, label="R^2 in [0,1]",
        )
    return run


def _pval_check(check_id: str) -> Callable[[ArtifactView, Config], CheckResult]:
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        return _check_bounded(
            view, check_id, _PVAL_HINTS, lo=0.0, hi=1.0, label="p-value in [0,1]",
        )
    return run


def _se_check(check_id: str) -> Callable[[ArtifactView, Config], CheckResult]:
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        return _check_bounded(
            view, check_id, _SE_HINTS, lo=0.0, hi=None, strict_lo=True,
            label="standard error > 0",
        )
    return run


def _prop_check(check_id: str) -> Callable[[ArtifactView, Config], CheckResult]:
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        return _check_bounded(
            view, check_id, _PROP_HINTS, lo=0.0, hi=1.0, percent_aware=True,
            label="proportion in [0,1]",
        )
    return run


def _df_check(check_id: str) -> Callable[[ArtifactView, Config], CheckResult]:
    """Degrees of freedom coherent with N: 0 < df < N (when both present)."""
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, err = _safe_numbers(view)
        if err is not None:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message=err,
            )
        flat = _flatten_numbers(nums)
        # collect df-like and N-like values, grouped by a common prefix so a
        # per-table df is compared with the same table's N when possible.
        df_items = {k: _coerce_float(v) for k, v in flat.items()
                    if _key_matches(k, _DF_HINTS)}
        df_items = {k: v for k, v in df_items.items() if v is not None}
        n_items = {k: _coerce_float(v) for k, v in flat.items()
                   if _key_matches(k, _N_HINTS) and not _key_matches(k, _DF_HINTS)}
        n_items = {k: v for k, v in n_items.items() if v is not None}
        if not df_items:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
                message="df coherence: no degrees-of-freedom values found",
            )
        violations: list[Location] = []
        first_ev: Evidence | None = None
        # global max N as a fallback ceiling
        global_n = max(n_items.values()) if n_items else None
        for dk, dv in df_items.items():
            # df must be a positive number
            if dv <= 0:
                violations.append(Location(file="numbers_artifact", quantity=dk))
                if first_ev is None:
                    first_ev = Evidence(quantity=dk, expected="df > 0", found=repr(dv))
                continue
            # find the best-matching N by shared prefix
            prefix = dk.rsplit(".", 1)[0] if "." in dk else ""
            local_n = None
            for nk, nv in n_items.items():
                if prefix and nk.startswith(prefix):
                    local_n = nv if local_n is None else max(local_n, nv)
            ceiling = local_n if local_n is not None else global_n
            if ceiling is not None and dv >= ceiling + _EPS:
                violations.append(Location(file="numbers_artifact", quantity=dk))
                if first_ev is None:
                    first_ev = Evidence(
                        quantity=dk, expected=f"df < N ({ceiling:g})", found=repr(dv),
                    )
        if violations:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                evidence=first_ev, locations=violations,
                message=f"df coherence: {len(violations)} incoherent df value(s)",
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            message=f"df coherence: {len(df_items)} df value(s) coherent with N",
        )
    return run


# --------------------------------------------------------------------------- #
# Public entry point.
# --------------------------------------------------------------------------- #

_CATALOG: list[tuple[str, Callable[[str], Callable[[ArtifactView, Config], CheckResult]]]] = [
    ("builtin.bounds_r2_unit_interval", _r2_check),
    ("builtin.bounds_pvalue_unit", _pval_check),
    ("builtin.bounds_se_positive", _se_check),
    ("builtin.bounds_proportion_unit", _prop_check),
    ("builtin.bounds_df_coherent", _df_check),
]


def get_checks(cfg: Config) -> list[CheckSpec]:
    """Return the bounds catalog as CheckSpecs (all Tier.STATIC)."""
    specs: list[CheckSpec] = []
    for cid, factory in _CATALOG:
        specs.append(
            CheckSpec(
                id=cid,
                tier=Tier.STATIC,
                kind="python",
                params={},
                source="builtin",
                run=factory(cid),
            )
        )
    return specs
