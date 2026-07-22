"""Consistency built-in checks (Tier.STATIC) for adversarial-empirical-review.

These compare the manuscript and tables against the *semantic* source of truth
(``cfg.numbers_artifact`` -> ``ArtifactView.numbers()``) wherever a check can,
and fall back to best-effort LaTeX parsing only when no semantic anchor exists.
A parse-based result carries ``confidence < 1.0``; when confidence is low the
check returns ``CHECK_ERROR`` (advisory) rather than a substantive ``FAIL``
(spec §5: "a low-confidence parse is advisory, never a hard red").

Catalog (spec §5):
    builtin.manuscript_numbers_consistency -- manuscript <-> numbers.json agreement
    builtin.cross_reference_integrity      -- \\ref/\\cref/\\autoref resolve; every
                                              float referenced; no dangling/duplicate labels
    builtin.placeholder_scan               -- ??, \\todo, TODO, TK, XXX, FIXME, empty cells
    builtin.significance_star_agreement    -- stars match p-values / numbers.json
    builtin.coef_se_t_consistency          -- t ~= coef / SE within tolerance
    builtin.sample_size_coherence          -- Ns consistent; subgroup Ns sum to total
    builtin.precision_format_consistency   -- consistent decimal precision within a column

Every check is deterministic and converts internal problems to a CheckResult.
"""

from __future__ import annotations

import math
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
# Confidence policy
# --------------------------------------------------------------------------- #

#: Below this, a parse-based check is advisory (CHECK_ERROR), never FAIL.
_MIN_FAIL_CONFIDENCE = 0.6
_EPS = 1e-9


# --------------------------------------------------------------------------- #
# Shared helpers (number coercion, file gathering, flattening)
# --------------------------------------------------------------------------- #

def _coerce_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
    elif isinstance(value, str):
        s = value.strip().replace(",", "").rstrip("%*").strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
    else:
        return None
    if f != f or math.isinf(f):
        return None
    return f


def _safe_numbers(view: ArtifactView) -> tuple[dict, str | None]:
    try:
        nums = view.numbers()
    except Exception as exc:  # pragma: no cover - defensive
        return {}, f"could not load numbers artifact: {exc!r}"
    if not isinstance(nums, dict):
        return {}, "numbers artifact did not parse to a dict"
    return nums, None


def _flatten(nums: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in nums.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten(v, key))
        else:
            out[key] = v
    return out


def _read_partition(view: ArtifactView, partition: str) -> list[tuple[str, str]]:
    """Return [(relpath, text), ...] for files in a partition. Best effort."""
    out: list[tuple[str, str]] = []
    try:
        paths = view.files(partition)
    except Exception:
        paths = []
    root = getattr(view, "root", None)
    for p in paths:
        try:
            text = _read_path(view, p, root)
        except Exception:
            continue
        rel = _rel_of(p, root)
        out.append((rel, text))
    return out


def _read_path(view: ArtifactView, p, root) -> str:
    # Prefer the view's read(rel) if we can compute a relative path; else read
    # the file directly.
    rel = _rel_of(p, root)
    try:
        return view.read(rel)
    except Exception:
        try:
            from pathlib import Path
            return Path(p).read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""


def _rel_of(p, root) -> str:
    from pathlib import Path
    pp = Path(p)
    if root is not None:
        try:
            return str(pp.relative_to(root))
        except Exception:
            pass
    return str(pp)


def _manuscript_files(view: ArtifactView) -> list[tuple[str, str]]:
    """Prose files (the manuscript). Falls back to the configured manuscript."""
    files = _read_partition(view, "prose")
    if files:
        return files
    cfg = getattr(view, "config", None)
    if cfg is not None and getattr(cfg, "manuscript", None):
        try:
            return [(cfg.manuscript, view.read(cfg.manuscript))]
        except Exception:
            return []
    return []


def _table_files(view: ArtifactView) -> list[tuple[str, str]]:
    files = _read_partition(view, "output")
    return files


def _all_tex(view: ArtifactView) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for rel, txt in _manuscript_files(view) + _table_files(view):
        seen.setdefault(rel, txt)
    return list(seen.items())


# --------------------------------------------------------------------------- #
# LaTeX-ish number extraction (best effort)
# --------------------------------------------------------------------------- #

# A signed decimal, optionally in scientific notation, optionally with trailing
# significance stars. Captures the numeric core and the star run separately.
_NUM_RE = re.compile(
    r"(?<![\w.])(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?|-?\.\d+)"
    r"(\**)"
)

# strip common LaTeX wrappers so a number inside \num{...} or $...$ is visible
_STRIP_PATTERNS = [
    (re.compile(r"\\num\{([^{}]*)\}"), r"\1"),
    (re.compile(r"\\text\{[^{}]*\}"), " "),
    (re.compile(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?(\{[^{}]*\})?"), " "),  # other macros
    (re.compile(r"[\$\{\}&\\]"), " "),
]


def _latex_plain(text: str) -> str:
    s = text
    # protect \num{X} content first
    s = re.sub(r"\\num\{([^{}]*)\}", r"\1", s)
    # remove comment lines
    s = re.sub(r"(?<!\\)%.*", "", s)
    return s


def _extract_numbers_from_text(text: str) -> list[tuple[float, str]]:
    """Return [(value, star_run)] for numbers found in (lightly de-LaTeX'd) text."""
    plain = _latex_plain(text)
    out: list[tuple[float, str]] = []
    for m in _NUM_RE.finditer(plain):
        core = m.group(1).replace(",", "")
        try:
            val = float(core)
        except ValueError:
            continue
        out.append((val, m.group(2) or ""))
    return out


def _round_trip_match(found: float, target: float, decimals: int) -> bool:
    """Does `found` equal `target` at the displayed precision of `found`?"""
    if decimals < 0:
        decimals = 0
    try:
        return round(found, decimals) == round(target, decimals)
    except Exception:
        return abs(found - target) <= 1e-9


def _decimals_of(token: str) -> int:
    if "." in token:
        frac = token.split(".", 1)[1]
        frac = re.split(r"[eE]", frac)[0]
        return len(frac)
    return 0


# --------------------------------------------------------------------------- #
# 1. manuscript <-> numbers.json agreement
# --------------------------------------------------------------------------- #

def _manuscript_numbers_consistency(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, err = _safe_numbers(view)
        if err is not None or not nums:
            # No semantic anchor: this check cannot evaluate. Advisory.
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0,
                message=(err or "no numbers artifact; manuscript<->numbers "
                                "consistency not evaluable"),
            )
        flat = _flatten(nums)
        # Build the set of displayed numeric values we expect to see.
        targets: dict[str, float] = {}
        for k, v in flat.items():
            f = _coerce_float(v)
            if f is not None:
                targets[k] = f
        if not targets:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="numbers artifact has no numeric values",
            )

        manuscript = _manuscript_files(view)
        if not manuscript:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="no manuscript/prose files to scan",
            )

        # Strategy: the manuscript should reference each number either via a
        # generated macro (preferred, exact, high confidence) OR as a literal in
        # prose. We detect two kinds of contradiction:
        #   (a) macro binding: a \newcommand-defined numeric macro whose body
        #       disagrees with the numbers.json key it maps to (confidence 1.0);
        #   (b) literal proximity: a numbers.json key-name (or close label) that
        #       appears in prose next to a DIFFERENT numeric literal, with no
        #       proximate literal matching the target (confidence ~0.7). This is
        #       the case the macro-only path used to miss entirely.
        # The literal path is deliberately conservative: it requires a
        # *specific* label (short/ambiguous keys like n, p, t, df, r2 are not
        # used as anchors) and a literal in tight proximity, and it stands down
        # whenever any proximate literal does match the target.
        macro_violations: list[Location] = []
        macro_ev: Evidence | None = None
        macro_checked = False

        macro_def = re.compile(
            r"\\(?:newcommand|def|renewcommand)\s*\{?\\([A-Za-z]+)\}?\s*"
            r"(?:\[[0-9]\])?\s*\{([^{}]*)\}"
        )
        for rel, text in manuscript + _table_files(view):
            plain_for_comments = re.sub(r"(?<!\\)%.*", "", text)
            for m in macro_def.finditer(plain_for_comments):
                name, body = m.group(1), m.group(2)
                bf = _coerce_float(body)
                if bf is None:
                    continue
                # match this macro name to a numbers key
                key = _match_key(name, targets)
                if key is None:
                    continue
                macro_checked = True
                tgt = targets[key]
                dec = _decimals_of(body.strip())
                if not _round_trip_match(bf, tgt, dec):
                    line = _line_of(text, m.start())
                    macro_violations.append(
                        Location(file=rel, line=line, quantity=key)
                    )
                    if macro_ev is None:
                        macro_ev = Evidence(
                            quantity=key, expected=_fmt(tgt), found=body.strip(),
                        )

        # (b) literal-mismatch detection over prose (manuscript) files only.
        lit_violations, lit_ev, lit_checked = _literal_mismatches(
            manuscript, targets
        )

        violations = macro_violations + lit_violations
        # macro evidence (confidence 1.0) takes precedence when present.
        first_ev = macro_ev if macro_ev is not None else lit_ev
        # Confidence reflects the weakest contributing path among the violations
        # actually found, so a literal-only failure is the advisory-but-failing
        # 0.7 while a macro failure stays 1.0.
        if macro_violations and lit_violations:
            confidence = 0.7
        elif macro_violations:
            confidence = 1.0
        elif lit_violations:
            confidence = 0.7
        else:
            confidence = 1.0

        if violations:
            status = (CheckStatus.FAIL if confidence >= _MIN_FAIL_CONFIDENCE
                      else CheckStatus.CHECK_ERROR)
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=status,
                evidence=first_ev, locations=violations, confidence=confidence,
                message=(f"{len(violations)} manuscript value(s) disagree with "
                         f"numbers.json"),
            )

        if not (macro_checked or lit_checked):
            # Nothing bindable: neither a macro mapped to a key, nor a specific
            # key-label appeared next to a literal. Structurally unable to assert
            # agreement; advisory, never a hard fail.
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.5,
                message=("no generated numeric macros bound to numbers.json keys "
                         "and no specific literal references found; "
                         "manuscript<->numbers consistency is advisory"),
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=1.0,
            message="manuscript values agree with numbers.json",
        )
    return run


# --------------------------------------------------------------------------- #
# Literal-mismatch detection helpers (finding 3)
# --------------------------------------------------------------------------- #

#: Normalized labels too short / generic to anchor a prose search safely. Using
#: these as anchors would invite false positives (e.g. flagging any "p" near any
#: number), so a key whose only label is one of these is NOT used for literal
#: matching. The macro path still covers them when an actual macro binds.
_AMBIGUOUS_ANCHORS: frozenset[str] = frozenset({
    "p", "n", "t", "b", "r", "df", "dof", "se", "r2", "rsq", "z", "f",
    "m", "k", "obs", "mean", "sd", "var", "min", "max", "sum", "ci", "or",
    "rate", "ratio", "share", "total", "value", "count", "number",
})

#: Minimum length of a normalized label to be treated as a specific anchor.
_MIN_ANCHOR_LEN = 4

#: Proximity window (characters) around a label match in which a contradicting
#: literal must appear to be associated with that label.
_PROX_WINDOW = 60


def _key_labels(key: str) -> list[str]:
    """Human-readable label variants for a numbers key, for prose searching.

    e.g. ``models.coef_x`` -> ["coef x", "coefx", "coef_x"] (last segment), and
    the dotted tail joined. Only the last dotted segment is used as the semantic
    name; table/column prefixes are not searched as prose.
    """
    last = key.rsplit(".", 1)[-1]
    raw = last.strip()
    spaced = re.sub(r"[_\-]+", " ", raw).strip()
    glued = re.sub(r"[^A-Za-z0-9]", "", raw)
    out: list[str] = []
    for cand in (spaced, glued, raw):
        c = cand.strip()
        if c and c not in out:
            out.append(c)
    return out


def _is_specific_anchor(label: str) -> bool:
    norm = re.sub(r"[^a-z0-9]", "", label.lower())
    if not norm or norm in _AMBIGUOUS_ANCHORS:
        return False
    if not any(ch.isalpha() for ch in norm):
        return False
    return len(norm) >= _MIN_ANCHOR_LEN


_MACRO_DEF_RE = re.compile(
    r"\\(?:newcommand|renewcommand|def|providecommand)\s*\{?\\[A-Za-z]+\}?\s*"
    r"(?:\[[0-9]\])?\s*\{[^{}]*\}"
)


def _strip_macro_defs(text: str) -> str:
    """Blank out \\newcommand/\\def definitions (kept length-neutral-ish)."""
    return _MACRO_DEF_RE.sub(" ", text)


def _literal_mismatches(
    manuscript: list[tuple[str, str]],
    targets: dict[str, float],
) -> tuple[list[Location], Evidence | None, bool]:
    """Detect prose literals that contradict a numbers key referenced by name.

    Returns ``(violations, first_evidence, checked_any)``. ``checked_any`` is
    True when at least one specific key-label was found next to a literal (so we
    could actually assert something), which lets the caller distinguish a clean
    PASS from a structurally-uninformative CHECK_ERROR.
    """
    # Build the searchable anchor set: specific labels -> their target value.
    anchors: list[tuple[str, str, float, re.Pattern]] = []  # (key, label, tgt, re)
    seen_labels: set[str] = set()
    for key, tgt in targets.items():
        for label in _key_labels(key):
            if not _is_specific_anchor(label):
                continue
            norm = re.sub(r"[^a-z0-9]", "", label.lower())
            tag = f"{key}|{norm}"
            if tag in seen_labels:
                continue
            seen_labels.add(tag)
            # word-boundary, case-insensitive, allow flexible internal
            # whitespace where the label has a space.
            pat = re.compile(
                r"(?<![A-Za-z0-9])"
                + r"\s*".join(re.escape(tok) for tok in label.split())
                + r"(?![A-Za-z0-9])",
                re.IGNORECASE,
            )
            anchors.append((key, label, tgt, pat))

    violations: list[Location] = []
    first_ev: Evidence | None = None
    checked_any = False
    if not anchors:
        return violations, first_ev, checked_any

    for rel, text in manuscript:
        plain = re.sub(r"(?<!\\)%.*", "", text)
        # Remove \newcommand/\def bodies so the literal scanner sees PROSE only;
        # macro definitions are the macro path's job (and their bodies would
        # otherwise be mistaken for prose literals next to the macro name).
        plain = _strip_macro_defs(plain)
        for key, label, tgt, pat in anchors:
            for m in pat.finditer(plain):
                lo = max(0, m.start() - _PROX_WINDOW)
                hi = min(len(plain), m.end() + _PROX_WINDOW)
                window = plain[lo:hi]
                lits = _proximate_literals(window, m.start() - lo, m.end() - lo)
                if not lits:
                    continue
                checked_any = True
                # If ANY proximate literal matches the target at its own
                # displayed precision, the reference is correct -> do not flag.
                if any(_round_trip_match(val, tgt, _decimals_of(tok))
                       for (val, tok, _pos) in lits):
                    continue
                # Otherwise the nearest proximate literal contradicts the target.
                val, tok, _pos = min(
                    lits, key=lambda lt: _dist_to_span(
                        lt[2], m.start() - lo, m.end() - lo)
                )
                line = _line_of(text, m.start())
                violations.append(Location(file=rel, line=line, quantity=key))
                if first_ev is None:
                    first_ev = Evidence(
                        quantity=key, expected=_fmt(tgt), found=tok,
                    )
    return violations, first_ev, checked_any


def _proximate_literals(window: str, span_lo: int, span_hi: int
                        ) -> list[tuple[float, str, int]]:
    """Numeric literals within a window, as (value, token, position)."""
    out: list[tuple[float, str, int]] = []
    for m in _NUM_RE.finditer(window):
        tok = m.group(1)
        core = tok.replace(",", "")
        try:
            val = float(core)
        except ValueError:
            continue
        out.append((val, tok, m.start()))
    return out


def _dist_to_span(pos: int, span_lo: int, span_hi: int) -> int:
    if pos < span_lo:
        return span_lo - pos
    if pos > span_hi:
        return pos - span_hi
    return 0


def _match_key(name: str, targets: dict[str, float]) -> str | None:
    """Find a numbers key whose normalized form matches a macro/identifier name."""
    nn = re.sub(r"[^a-z0-9]", "", name.lower())
    if not nn:
        return None
    # exact normalized match on the last dotted segment, then whole key
    best = None
    for k in targets:
        last = k.rsplit(".", 1)[-1]
        nk_last = re.sub(r"[^a-z0-9]", "", last.lower())
        nk_full = re.sub(r"[^a-z0-9]", "", k.lower())
        if nn == nk_last or nn == nk_full:
            return k
        if best is None and (nn in nk_full or nk_last in nn):
            best = k
    return best


# --------------------------------------------------------------------------- #
# 2. cross-reference integrity
# --------------------------------------------------------------------------- #

_LABEL_RE = re.compile(r"\\label\{([^{}]+)\}")
_REF_RE = re.compile(r"\\(?:ref|cref|Cref|autoref|eqref|vref|pageref)\{([^{}]+)\}")
# multi-target \cref{a,b,c}
_MULTIREF_RE = re.compile(r"\\(?:cref|Cref)\{([^{}]+)\}")
_FLOAT_ENV_RE = re.compile(r"\\begin\{(table|figure)\*?\}")


def _cross_reference_integrity(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        texts = _all_tex(view)
        if not texts:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="no .tex files to scan for cross-references",
            )
        labels: dict[str, list[tuple[str, int]]] = {}
        refs: list[tuple[str, str, int]] = []  # (label, file, line)
        for rel, text in texts:
            plain = re.sub(r"(?<!\\)%.*", "", text)
            for m in _LABEL_RE.finditer(plain):
                lab = m.group(1).strip()
                labels.setdefault(lab, []).append((rel, _line_of(text, m.start())))
            for m in _REF_RE.finditer(plain):
                body = m.group(1)
                for lab in body.split(","):
                    lab = lab.strip()
                    if lab:
                        refs.append((lab, rel, _line_of(text, m.start())))

        violations: list[Location] = []
        msgs: list[str] = []

        # (a) dangling refs: a ref to a label that does not exist
        for lab, rel, line in refs:
            if lab not in labels:
                violations.append(Location(file=rel, line=line, quantity=f"ref:{lab}"))
        if any(v.quantity and v.quantity.startswith("ref:") for v in violations):
            msgs.append(
                f"{sum(1 for v in violations if v.quantity and v.quantity.startswith('ref:'))} "
                f"dangling reference(s)"
            )

        # (b) duplicate labels
        dup = {lab: locs for lab, locs in labels.items() if len(locs) > 1}
        for lab, locs in dup.items():
            for rel, line in locs:
                violations.append(Location(file=rel, line=line, quantity=f"duplabel:{lab}"))
        if dup:
            msgs.append(f"{len(dup)} duplicate label(s)")

        # (c) every table/figure float should be referenced. We look at labels
        # that sit inside a table/figure environment by name convention
        # (tab:, fig:) OR that are textually within a float block.
        referenced = {lab for (lab, _r, _l) in refs}
        float_labels = _labels_in_floats(texts)
        unreferenced = sorted(float_labels - referenced)
        for lab in unreferenced:
            for rel, line in labels.get(lab, []):
                violations.append(Location(file=rel, line=line, quantity=f"unref:{lab}"))
        if unreferenced:
            msgs.append(f"{len(unreferenced)} table/figure label(s) never referenced")

        confidence = 0.85  # parse-based structural check
        if violations:
            status = (CheckStatus.FAIL if confidence >= _MIN_FAIL_CONFIDENCE
                      else CheckStatus.CHECK_ERROR)
            ev = Evidence(extra={"summary": "; ".join(msgs)})
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=status,
                evidence=ev, locations=violations, confidence=confidence,
                message="cross-reference integrity: " + "; ".join(msgs),
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=confidence,
            message=(f"cross-reference integrity: {len(labels)} label(s), "
                     f"{len(refs)} reference(s), all resolve"),
        )
    return run


def _labels_in_floats(texts: list[tuple[str, str]]) -> set[str]:
    """Labels that appear to belong to a table/figure float.

    Two signals: (1) the label sits textually inside a \\begin{table|figure} ...
    \\end block; (2) a naming convention prefix (tab:, fig:, table:, figure:).
    """
    found: set[str] = set()
    conv = re.compile(r"\\label\{((?:tab|fig|table|figure)[:_][^{}]+)\}", re.IGNORECASE)
    block = re.compile(
        r"\\begin\{(table|figure)\*?\}(.*?)\\end\{\1\*?\}", re.DOTALL
    )
    for _rel, text in texts:
        plain = re.sub(r"(?<!\\)%.*", "", text)
        for m in conv.finditer(plain):
            found.add(m.group(1).strip())
        for bm in block.finditer(plain):
            for lm in _LABEL_RE.finditer(bm.group(2)):
                found.add(lm.group(1).strip())
    return found


# --------------------------------------------------------------------------- #
# 3. placeholder scan
# --------------------------------------------------------------------------- #

_PLACEHOLDER_PATTERNS = [
    (re.compile(r"\?\?"), "??"),
    (re.compile(r"\\todo\b", re.IGNORECASE), "\\todo"),
    (re.compile(r"(?<![A-Za-z])TODO(?![A-Za-z])"), "TODO"),
    (re.compile(r"(?<![A-Za-z])FIXME(?![A-Za-z])"), "FIXME"),
    (re.compile(r"(?<![A-Za-z])XXX(?![A-Za-z])"), "XXX"),
    (re.compile(r"(?<![A-Za-z])TK(?![A-Za-z])"), "TK"),
    (re.compile(r"(?<![A-Za-z])TBD(?![A-Za-z])"), "TBD"),
]
# An empty result cell in a tabular row: two ampersands with only whitespace,
# or a trailing "& \\" with nothing between.
_EMPTY_CELL_RE = re.compile(r"&\s*&")
_TRAILING_EMPTY_CELL_RE = re.compile(r"&\s*\\\\")


def _placeholder_scan(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        texts = _all_tex(view)
        if not texts:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="no .tex files to scan for placeholders",
            )
        violations: list[Location] = []
        kinds: dict[str, int] = {}
        first_ev: Evidence | None = None
        for rel, text in texts:
            plain = re.sub(r"(?<!\\)%.*", "", text)
            for pat, label in _PLACEHOLDER_PATTERNS:
                for m in pat.finditer(plain):
                    line = _line_of(text, m.start())
                    violations.append(Location(file=rel, line=line, quantity=label))
                    kinds[label] = kinds.get(label, 0) + 1
                    if first_ev is None:
                        first_ev = Evidence(found=label, extra={"line": line})
            # empty cells: only meaningful inside tabular; check each tabular env
            for tm in re.finditer(r"\\begin\{tabular\}.*?\\end\{tabular\}",
                                  plain, re.DOTALL):
                seg = tm.group(0)
                base = tm.start()
                for em in _EMPTY_CELL_RE.finditer(seg):
                    line = _line_of(text, base + em.start())
                    violations.append(Location(file=rel, line=line, quantity="empty_cell"))
                    kinds["empty_cell"] = kinds.get("empty_cell", 0) + 1
        confidence = 0.9
        if violations:
            status = (CheckStatus.FAIL if confidence >= _MIN_FAIL_CONFIDENCE
                      else CheckStatus.CHECK_ERROR)
            summary = ", ".join(f"{k}x{v}" for k, v in sorted(kinds.items()))
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=status,
                evidence=first_ev, locations=violations, confidence=confidence,
                message=f"placeholders found: {summary}",
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=confidence, message="no placeholders found",
        )
    return run


# --------------------------------------------------------------------------- #
# 4. significance-star agreement
# --------------------------------------------------------------------------- #

# Default conventional thresholds: *** p<0.01, ** p<0.05, * p<0.1.
def _stars_for_p(p: float, thresholds: list[tuple[int, float]]) -> int:
    best = 0
    for n_stars, thr in thresholds:
        if p < thr:
            best = max(best, n_stars)
    return best


def _significance_star_agreement(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, _err = _safe_numbers(view)
        flat = _flatten(nums) if nums else {}
        thresholds = [(3, 0.01), (2, 0.05), (1, 0.10)]

        # Pair p-values with their star annotations via numbers.json when both a
        # p-value and a stars/significance field share a prefix.
        pairs: list[tuple[str, float, int]] = []  # (key, p, declared_stars)
        for k, v in flat.items():
            if not _is_pval_key(k):
                continue
            pv = _coerce_float(v)
            if pv is None or pv < 0 or pv > 1:
                continue
            prefix = k.rsplit(".", 1)[0] if "." in k else ""
            stars = _find_stars_sibling(flat, prefix)
            if stars is not None:
                pairs.append((k, pv, stars))

        if pairs:
            violations: list[Location] = []
            first_ev: Evidence | None = None
            for key, pv, declared in pairs:
                expected = _stars_for_p(pv, thresholds)
                if declared != expected:
                    violations.append(Location(file="numbers_artifact", quantity=key))
                    if first_ev is None:
                        first_ev = Evidence(
                            quantity=key, expected=f"{expected} star(s) (p={pv:g})",
                            found=f"{declared} star(s)",
                        )
            if violations:
                return CheckResult(
                    check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                    evidence=first_ev, locations=violations, confidence=1.0,
                    message=f"{len(violations)} star/p-value disagreement(s) in numbers.json",
                )
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
                confidence=1.0,
                message=f"significance stars agree with p-values ({len(pairs)} checked)",
            )

        # No semantic pairing available. We cannot reliably tie a starred
        # coefficient in LaTeX to its p-value without a model of the table, so
        # report advisory rather than guessing.
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
            confidence=0.4,
            message=("no p-value/stars pairs in numbers.json; star agreement not "
                     "evaluable from LaTeX alone (advisory)"),
        )
    return run


def _is_pval_key(k: str) -> bool:
    last = k.rsplit(".", 1)[-1].lower()
    nl = re.sub(r"[^a-z0-9]", "", last)
    return nl in ("p", "pval", "pvalue") or nl.startswith("pval") or nl.startswith("pvalue")


def _find_stars_sibling(flat: dict, prefix: str) -> int | None:
    for k, v in flat.items():
        kp = k.rsplit(".", 1)[0] if "." in k else ""
        if kp != prefix:
            continue
        last = k.rsplit(".", 1)[-1].lower()
        nl = re.sub(r"[^a-z0-9]", "", last)
        if "star" in nl or "sig" in nl or "signif" in nl:
            # value may be an int count or a string of asterisks
            if isinstance(v, str):
                strs = v.strip()
                if set(strs) <= {"*"} and strs:
                    return len(strs)
                cf = _coerce_float(strs)
                if cf is not None:
                    return int(cf)
            cf = _coerce_float(v)
            if cf is not None:
                return int(cf)
    return None


# --------------------------------------------------------------------------- #
# 5. coef / SE / t internal consistency  (t ~= coef / SE)
# --------------------------------------------------------------------------- #

def _coef_se_t_consistency(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, _err = _safe_numbers(view)
        flat = _flatten(nums) if nums else {}
        rel_tol = _rel_tol(cfg)

        triples = _gather_coef_se_t(flat)
        if not triples:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.3,
                message=("no coef/SE/t triples found in numbers.json; t=coef/SE "
                         "consistency not evaluable"),
            )
        violations: list[Location] = []
        first_ev: Evidence | None = None
        checked = 0
        for prefix, (coef, se, tval) in triples.items():
            if coef is None or se is None or tval is None:
                continue
            if abs(se) <= _EPS:
                continue
            checked += 1
            implied = coef / se
            denom = max(abs(tval), abs(implied), 1.0)
            if abs(implied - tval) / denom > max(rel_tol, 1e-2):
                violations.append(Location(file="numbers_artifact", quantity=prefix))
                if first_ev is None:
                    first_ev = Evidence(
                        quantity=f"{prefix}.t", expected=f"{implied:.4g} (coef/SE)",
                        found=f"{tval:.4g}",
                    )
        if checked == 0:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.3,
                message="no complete coef/SE/t triples to verify",
            )
        if violations:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                evidence=first_ev, locations=violations, confidence=1.0,
                message=f"{len(violations)} of {checked} t-stat(s) != coef/SE",
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=1.0,
            message=f"all {checked} t-stat(s) consistent with coef/SE",
        )
    return run


def _gather_coef_se_t(flat: dict) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Group numbers by prefix into (coef, se, t) triples."""
    groups: dict[str, dict[str, float]] = {}
    for k, v in flat.items():
        f = _coerce_float(v)
        if f is None:
            continue
        prefix = k.rsplit(".", 1)[0] if "." in k else ""
        last = k.rsplit(".", 1)[-1].lower()
        nl = re.sub(r"[^a-z0-9]", "", last)
        slot = None
        if nl in ("coef", "coefficient", "b", "beta", "estimate", "est"):
            slot = "coef"
        elif nl in ("se", "stderr", "stderror", "std", "standarderror"):
            slot = "se"
        elif nl in ("t", "tstat", "tvalue", "tval", "tstatistic"):
            slot = "t"
        if slot:
            groups.setdefault(prefix, {})[slot] = f
    out: dict[str, tuple[float | None, float | None, float | None]] = {}
    for prefix, d in groups.items():
        if {"coef", "se", "t"} & set(d):
            out[prefix] = (d.get("coef"), d.get("se"), d.get("t"))
    return out


# --------------------------------------------------------------------------- #
# 6. sample-size coherence
# --------------------------------------------------------------------------- #

def _sample_size_coherence(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, _err = _safe_numbers(view)
        flat = _flatten(nums) if nums else {}
        if not flat:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="no numbers artifact; N coherence not evaluable",
            )
        violations: list[Location] = []
        first_ev: Evidence | None = None
        msgs: list[str] = []

        # (a) any N must be a positive integer-ish value
        n_items = {k: _coerce_float(v) for k, v in flat.items() if _is_n_key(k)}
        n_items = {k: v for k, v in n_items.items() if v is not None}
        for k, v in n_items.items():
            if v <= 0 or abs(v - round(v)) > 1e-6:
                violations.append(Location(file="numbers_artifact", quantity=k))
                if first_ev is None:
                    first_ev = Evidence(quantity=k, expected="positive integer N",
                                        found=repr(v))
        if any(True for v in violations):
            msgs.append("non-positive / non-integer N")

        # (b) subgroup sums: a group with a 'total'/'all' N and named subgroups
        #     whose Ns should sum to it. Convention: {prefix}.n_total and
        #     {prefix}.n_<group> OR an explicit "subgroups" list.
        for prefix, total_key in _find_totals(n_items):
            total = n_items[total_key]
            subs = _subgroup_ns(n_items, prefix, total_key)
            if len(subs) >= 2:
                s = sum(subs.values())
                if abs(s - total) > 0.5:  # allow rounding of a single unit
                    violations.append(
                        Location(file="numbers_artifact", quantity=total_key))
                    if first_ev is None:
                        first_ev = Evidence(
                            quantity=total_key, expected=f"sum of subgroups = {total:g}",
                            found=f"{s:g}",
                        )
                    msgs.append(f"subgroup Ns under '{prefix}' sum to {s:g} != {total:g}")

        confidence = 1.0
        if violations:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                evidence=first_ev, locations=violations, confidence=confidence,
                message="sample-size coherence: " + ("; ".join(msgs) or "violations"),
            )
        if not n_items:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.3, message="no sample-size values found",
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=confidence,
            message=f"sample-size coherence: {len(n_items)} N value(s) coherent",
        )
    return run


def _is_n_key(k: str) -> bool:
    """Does this key name a sample-size count (total or subgroup)?

    Recognized: exact names (n, nobs, sample_size, ...); a leading "n_<group>"
    convention (n_total, n_male, n_female, n_treated, ...); a trailing "_n" /
    "_nobs". Explicitly excludes degrees-of-freedom and generic 'name' fields.
    """
    last_raw = k.rsplit(".", 1)[-1]
    last = last_raw.lower()
    nl = re.sub(r"[^a-z0-9]", "", last)
    # exclude df-like and 'name'
    if nl in ("df", "dof", "name", "names"):
        return False
    if nl in ("n", "nobs", "nobservations", "numobs", "samplesize", "obs",
              "count", "ntotal", "nall", "nfull"):
        return True
    # leading "n_<group>" convention (after stripping non-alnum, "n" prefix +
    # at least one more char), e.g. n_male, n_female, n_treated, n_control.
    if re.match(r"^n[_]?[a-z]", last):
        return True
    # trailing "_n" / "_nobs"
    if last.endswith("_n") or last.endswith("_nobs") or last.endswith("_obs"):
        return True
    return False


def _find_totals(n_items: dict[str, float]) -> list[tuple[str, str]]:
    out = []
    for k in n_items:
        last = k.rsplit(".", 1)[-1].lower()
        nl = re.sub(r"[^a-z0-9]", "", last)
        if "total" in nl or nl in ("n", "nall", "nfull"):
            prefix = k.rsplit(".", 1)[0] if "." in k else ""
            out.append((prefix, k))
    return out


def _subgroup_ns(n_items: dict[str, float], prefix: str, total_key: str) -> dict[str, float]:
    subs = {}
    for k, v in n_items.items():
        if k == total_key:
            continue
        kp = k.rsplit(".", 1)[0] if "." in k else ""
        if kp != prefix:
            continue
        last = k.rsplit(".", 1)[-1].lower()
        nl = re.sub(r"[^a-z0-9]", "", last)
        if "total" in nl or nl in ("n", "nall", "nfull"):
            continue
        subs[k] = v
    return subs


# --------------------------------------------------------------------------- #
# 7. precision / format consistency
# --------------------------------------------------------------------------- #
#
# A regression table conventionally mixes high-precision *estimate* rows (coef,
# SE) with whole-number *count / statistic* rows (N, Observations, df, number of
# clusters/groups, ...). Comparing the decimal precision of an estimate against
# the integer N in the same column is a FALSE POSITIVE that would condemn an
# entirely normal table (design §6: the costly error is corrupting a correct
# result). This check therefore classifies each row by its leading label and
# compares precision ONLY among genuine estimate rows, excluding the known
# count/integer rows below. When row roles cannot be determined with confidence
# (raw LaTeX with unlabelled / ambiguous rows feeding a column), the finding is
# downgraded to CHECK_ERROR rather than a hard FAIL.

_TABULAR_RE = re.compile(r"\\begin\{tabular\}(.*?)\\end\{tabular\}", re.DOTALL)
_ROW_SPLIT_RE = re.compile(r"\\\\")

#: Case-insensitive labels of rows that legitimately carry integer / whole-number
#: values and must be EXCLUDED from the decimal-precision comparison (the audit's
#: list). Matched on the de-LaTeX'd, punctuation-normalized leading cell of a row.
_COUNT_ROW_LABELS: frozenset[str] = frozenset({
    "n", "obs", "observations", "observation", "no of observations",
    "number of observations", "num obs", "nobs", "sample size", "n obs",
    "df", "d f", "degrees of freedom", "deg of freedom", "dof",
    "groups", "clusters", "countries", "firms", "years", "periods", "t",
    "number of groups", "number of clusters", "number of countries",
    "number of firms", "number of years", "number of periods", "no of groups",
    "no of clusters", "no of firms", "no of countries", "no of years",
})

#: Summary-statistic / goodness-of-fit rows. These are NOT coefficient estimates
#: and conventionally carry their own display precision (an R^2 to 2 decimals
#: alongside coefficients to 3 is normal), so comparing their precision against
#: the coefficient block is a false positive. Excluded from the comparison too.
#: Matched as exact normalized labels OR as substrings (so "adjusted r2",
#: "within r-squared", "log-likelihood" all hit). Kept liberal on purpose: a
#: missed quirk is cheap; a corrupted correct table is not (design §6).
_STAT_ROW_SUBSTRINGS: tuple[str, ...] = (
    "r squared", "rsquared", "r2", "r sq",
    "log likelihood", "loglik", "likelihood",
    "f stat", "f statistic", "wald", "chi2", "chi squared",
    "aic", "bic", "rmse", "rmsd", "mse", "sigma", "rho",
    "mean of", "dependent variable mean", "dep var mean", "mean dep",
    "control mean", "baseline mean", "std dev", "standard deviation",
    "fixed effect", "fixed effects", "controls", "control variables",
    "time trend", "year fe", "firm fe", "country fe",
)


def _normalize_label(cell: str) -> str:
    """Lower-case, de-LaTeX, collapse punctuation/space for label comparison."""
    s = _latex_plain(cell)
    # drop LaTeX control sequences and formatting tokens entirely
    s = re.sub(r"\\[a-zA-Z@]+\*?", " ", s)
    s = s.lower()
    # treat '.', '_', '-', '#' etc. as separators; keep alnum and spaces
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _is_count_label(label_norm: str) -> bool:
    """Is this a count/integer OR summary-statistic row (excluded either way)?"""
    if not label_norm:
        return False
    if label_norm in _COUNT_ROW_LABELS:
        return True
    if any(sub in label_norm for sub in _STAT_ROW_SUBSTRINGS):
        return True
    return False


def _has_alpha(s: str) -> bool:
    return any(c.isalpha() for c in s)


# A data cell that is just a parenthesized number, e.g. "(0.031)" -> an SE row.
_PAREN_NUM_RE = re.compile(r"^\(\s*-?[\d.,]+\s*\)$")


def _classify_row_role(cells: list[str]) -> str:
    """Classify a tabular row by its leading label.

    Returns one of:
        "count"     -- a known count/integer row (N, Obs, df, clusters, ...);
                       excluded from the precision comparison.
        "estimate"  -- a confidently-identified estimate row: a non-empty
                       textual label that is not a count label, OR an SE row
                       (blank label whose data cells are parenthesized numbers).
        "ambiguous" -- role cannot be determined (blank/numeric/symbolic label
                       with bare numeric data); such rows force a confidence
                       downgrade instead of a hard FAIL.
    """
    if not cells:
        return "ambiguous"
    label_norm = _normalize_label(cells[0])
    if _is_count_label(label_norm):
        return "count"
    if _has_alpha(label_norm):
        # a textual row label that is not a recognized count row -> estimate
        return "estimate"
    # blank or purely numeric/symbolic label: an SE row is the common case
    # (e.g. "& (0.03) & (0.04) \\"); accept it as an estimate continuation only
    # when its non-empty data cells are parenthesized numbers.
    data = [c for c in cells[1:] if _latex_plain(c).strip()]
    if data and all(_PAREN_NUM_RE.match(_latex_plain(c).strip()) for c in data):
        return "estimate"
    return "ambiguous"


def _precision_format_consistency(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        tables = _table_files(view)
        if not tables:
            tables = _all_tex(view)
        if not tables:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="no table files to check precision",
            )
        violations: list[Location] = []
        first_ev: Evidence | None = None
        checked_cols = 0
        downgrade = False          # an ambiguous row fed a would-be-flagged column
        downgrade_note = ""
        for rel, text in tables:
            plain = re.sub(r"(?<!\\)%.*", "", text)
            for tm in _TABULAR_RE.finditer(plain):
                body = tm.group(1)
                est_cols, amb_cols = _column_decimals_by_role(body)
                col_ids = set(est_cols) | set(amb_cols)
                for ci in sorted(col_ids):
                    est_decs = est_cols.get(ci, [])
                    amb_decs = amb_cols.get(ci, [])
                    est_distinct = set(est_decs)
                    amb_present = bool(amb_decs)
                    checked_cols += 1
                    est_spread = len(est_distinct) > 1 and max(est_distinct) > 0
                    # A genuine violation requires >= 2 ESTIMATE values in the
                    # same column with clearly different decimal precision, at
                    # least one of which has decimals (continuous estimate), AND
                    # no unclassifiable rows feeding the column.
                    if est_spread and not amb_present:
                        violations.append(
                            Location(file=rel, table=None, cell=f"col{ci}",
                                     quantity=f"decimals={sorted(est_distinct)}"))
                        if first_ev is None:
                            first_ev = Evidence(
                                quantity=f"col{ci}",
                                expected="uniform decimal precision among estimates",
                                found=f"estimate decimals vary: {sorted(est_distinct)}",
                            )
                        continue
                    # Downgrade (never FAIL) whenever a precision spread exists
                    # but unclassifiable rows are involved: either ambiguous rows
                    # contaminate an estimate column, or the only rows feeding the
                    # column are ambiguous and themselves disagree. Row roles
                    # cannot be told apart with confidence here (raw LaTeX) so the
                    # finding is advisory, not a corruption-risking hard fail.
                    all_decs = set(est_decs) | set(amb_decs)
                    spread_with_ambiguity = (
                        amb_present
                        and len(all_decs) > 1
                        and max(all_decs) > 0
                    )
                    if spread_with_ambiguity:
                        downgrade = True
                        downgrade_note = (
                            f"col{ci} has mixed precision but unclassifiable "
                            f"rows feed it; advisory, not a hard fail"
                        )
        confidence = 0.7  # heuristic, column alignment is approximate
        if violations:
            status = (CheckStatus.FAIL if confidence >= _MIN_FAIL_CONFIDENCE
                      else CheckStatus.CHECK_ERROR)
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=status,
                evidence=first_ev, locations=violations, confidence=confidence,
                message=(f"{len(violations)} column(s) with inconsistent decimal "
                         f"precision among estimate rows"),
            )
        if downgrade:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.5, message=(downgrade_note or
                "precision varies but row roles are ambiguous; advisory"),
            )
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=confidence,
            message=(f"precision/format consistent among estimate rows across "
                     f"{checked_cols} column(s)"),
        )
    return run


def _column_decimals_by_role(
    tabular_body: str,
) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    """Decimal counts per column, partitioned by row role.

    Returns ``(estimate_cols, ambiguous_cols)`` where each maps a column index
    to the list of decimal counts contributed by estimate rows / ambiguous rows
    respectively. Count/integer rows (N, Obs, df, ...) are dropped entirely so
    they never enter the precision comparison.
    """
    est_cols: dict[int, list[int]] = {}
    amb_cols: dict[int, list[int]] = {}
    rows = _ROW_SPLIT_RE.split(tabular_body)
    for row in rows:
        # ignore rules
        if "\\hline" in row or "\\toprule" in row or "\\midrule" in row \
                or "\\bottomrule" in row or "\\cmidrule" in row:
            row = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|cmidrule)\b"
                         r"(\([^)]*\))?(\{[^{}]*\})?", "", row)
        if not row.strip():
            continue
        cells = row.split("&")
        role = _classify_row_role(cells)
        if role == "count":
            continue
        target = est_cols if role == "estimate" else amb_cols
        # column 0 is the label column; data columns start at index 1.
        for ci, cell in enumerate(cells):
            if ci == 0:
                continue
            m = _NUM_RE.search(_latex_plain(cell))
            if not m:
                continue
            token = m.group(1)
            target.setdefault(ci, []).append(_decimals_of(token))
    return est_cols, amb_cols


# --------------------------------------------------------------------------- #
# 8. table cells vs computed source of truth  (THE table audit)
# --------------------------------------------------------------------------- #
#
# The costly error in empirical work is a TABLE CELL that does not match what the
# analysis code computes -- a hand-transcribed estout fragment that drifted from
# the regression, or a stale table. This check audits every named-row numeric cell
# in the output-partition table fragments against a ``numbers.json`` SOURCE OF
# TRUTH the analysis emits. It reads estout fragments directly (row label + cells),
# so it needs no assembled ``\begin{tabular}``.
#
# numbers.json shape -- keyed by the PAPER Table number (the manuscript-anchored
# identity, resolved from the order of \estauto/\input in the manuscript), NOT the
# fragment file name. "Table 1" wins over the fragment stem "table_04". Display
# precision comes from the displayed cell, so source values may be full precision.
#   {"tables": {"Table 1": {
#       "BelowAvg_{t-1}": {"coef": ["0.513","1.7977785","-0.278","0.359"],
#                          "paren":["0.000","0.000","0.017","0.109"],
#                          "stars":["***","***","**",""]},
#       "Observations":   ["743","743","743","743"],
#       "$R^2$ (within)": ["0.055","0.29024788","0.019","0.057"]}}}
# A row value may be a bare list (the coefficient cells) or {"coef":[...],
# "paren":[...], "stars":[...]} (paren/se/p is matched against the parenthesised row
# below the coefficient; stars against the displayed significance markers). Row keys
# may be panel-qualified ("Panel A|BelowAvg_{t-1}") to disambiguate repeated labels.
# Empty-string cells ("") are skipped so a source can audit only the columns it
# recomputed. Every named source row MUST appear in the table (a missing row FAILs);
# a beyond-display-precision mismatch is a FAIL at confidence 1.0 -- exactly the
# table-correctness defect the pipeline exists to catch. \multicolumn / \specialcell
# wrappers and multi-line \specialcell labels are unwrapped and parsed.

_SYM_RE = re.compile(r"\\sym\{([^{}]*)\}")


def _read_group(s: str, open_idx: int) -> tuple[str | None, int]:
    """Content of the ``{...}`` group whose ``{`` is at ``open_idx``, and the index
    just past its ``}``. Brace-aware: honours nested groups, skips escaped chars."""
    depth = 0
    i, n = open_idx, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return s[open_idx + 1:i], i + 1
        i += 1
    return None, n


def _unwrap_cell(cell: str) -> str:
    """Strip ``\\multicolumn{n}{align}{X} -> X`` and ``\\specialcell[..]{X} -> X``
    (repeatedly), so the numeric content of a wrapped cell is visible. Without this a
    cell like ``\\multicolumn{1}{c}{1.18}`` would be read as the column count ``1``."""
    s = cell.strip()
    for _ in range(4):
        m = re.match(r"\\multicolumn\b", s)
        if m:
            i, grp, ok = m.end(), None, True
            for _k in range(3):
                j = s.find("{", i)
                if j == -1:
                    ok = False
                    break
                grp, i = _read_group(s, j)
                if grp is None:
                    ok = False
                    break
            if ok and grp is not None:
                s = grp.strip()
                continue
        m = re.match(r"\\specialcell\b\s*(?:\[[^\]]*\])?", s)
        if m:
            j = s.find("{", m.end())
            if j != -1:
                grp, _i = _read_group(s, j)
                if grp is not None:
                    s = grp.strip()
                    continue
        break
    return s


def _cell_to_float(cell: str) -> float | None:
    s = _SYM_RE.sub("", _unwrap_cell(cell))
    s = _latex_plain(s).replace("$", "").replace("\\,", "").replace("~", " ")
    # Drop residual LaTeX that wraps/suffixes a displayed number — font-size/style
    # commands (\footnotesize, ...), \%/%, math symbols (\times, ...) — so a cell like
    # "\footnotesize 0.017", "56.4\%", or "3.95$\times$" still yields its value. Without
    # this the row is never emitted by _fragment_rows and a wrong number there is never
    # audited (a silent-false-pass an earlier audit confirmed on a live manuscript).
    s = re.sub(r"\\%", " ", s)
    s = re.sub(r"\\[A-Za-z@]+", " ", s).replace("%", " ")
    s = s.strip().strip("()").strip().lstrip("<>≤≥").strip()
    f = _coerce_float(s)
    if f is not None:
        return f
    m = _NUM_RE.search(s)
    return _coerce_float(m.group(1)) if m else None


def _cell_token(cell: str) -> str:
    """The displayed numeric token of a cell (keeps its precision for matching)."""
    s = _SYM_RE.sub("", _unwrap_cell(cell))
    s = _latex_plain(s).replace("$", "").strip().strip("()").strip().lstrip("<>").strip()
    m = _NUM_RE.search(s)
    return m.group(1) if m else s


def _cell_stars(cell: str) -> int:
    """Significance-star count displayed in a cell (from ``\\sym{***}`` or trailing *)."""
    s = _unwrap_cell(cell)
    total = sum(m.group(1).count("*") for m in re.finditer(r"\\sym\{([^{}]*)\}", s))
    tail = re.search(r"(\*+)\s*$", re.sub(r"\\sym\{[^{}]*\}", "", s).strip())
    return total + (len(tail.group(1)) if tail else 0)


def _split_tabular_rows(text: str) -> list[str]:
    """Split a tabular body into rows on ``\\\\`` at brace depth 0, so a ``\\\\``
    inside ``\\specialcell{...\\\\...}`` (a multi-line cell) does not end a row."""
    rows: list[str] = []
    buf: list[str] = []
    depth = 0
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "\\" and nxt == "\\":
            if depth <= 0:
                rows.append("".join(buf)); buf = []
            else:
                buf.append("\\\\")
            i += 2; continue
        if ch == "\\" and nxt in "{}":          # escaped brace: literal, no depth change
            buf.append(ch + nxt); i += 2; continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        buf.append(ch); i += 1
    if "".join(buf).strip():
        rows.append("".join(buf))
    return rows


def _split_cells(row: str) -> list[str]:
    """Split a row into cells on ``&`` at brace depth 0 (so an ``&`` inside a group
    does not end a cell)."""
    cells: list[str] = []
    buf: list[str] = []
    depth = 0
    i, n = 0, len(row)
    while i < n:
        ch = row[i]
        nxt = row[i + 1] if i + 1 < n else ""
        if ch == "\\" and nxt in "&{}%":        # escaped & or brace
            buf.append(ch + nxt); i += 2; continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == "&" and depth <= 0:
            cells.append("".join(buf)); buf = []; i += 1; continue
        buf.append(ch); i += 1
    cells.append("".join(buf))
    return cells


def _fragment_rows(text: str) -> list[tuple[str, str, list[str], list[str] | None, list[int]]]:
    """Parse an estout fragment into (panel, row_label, coef_cells, paren_cells, stars)."""
    plain = re.sub(r"(?<!\\)%.*", "", text)
    rule = re.compile(r"\\(?:midrule|toprule|bottomrule|hline|addlinespace|cmidrule)\b"
                      r"(\([^)]*\))?(\[[^\]]*\])?(\{[^{}]*\})?")
    rows: list[list[str]] = []
    for _r in _split_tabular_rows(plain):
        _r2 = rule.sub(" ", _r)
        if _r2.strip():
            rows.append(_split_cells(_r2))
    out: list[tuple[str, str, list[str], list[str] | None, list[int]]] = []
    panel = ""
    i = 0
    while i < len(rows):
        cells = rows[i]
        label = _normalize_label(_unwrap_cell(cells[0])) if cells else ""
        data = cells[1:]
        nonblank = [c for c in data if _latex_plain(_unwrap_cell(c)).strip()]
        # panel header: a spanning single-cell row (no data columns) whose text names a panel
        if (not nonblank) and label and "panel" in label:
            panel = label
            i += 1
            continue
        has_num = any(_cell_to_float(c) is not None for c in data)
        if label and _has_alpha(label) and has_num:
            paren = None
            if i + 1 < len(rows):
                nxt = rows[i + 1]
                nlabel = _normalize_label(_unwrap_cell(nxt[0])) if nxt else ""
                ndata = nxt[1:]
                ndata_nb = [c for c in ndata if _latex_plain(_unwrap_cell(c)).strip()]
                if (not _has_alpha(nlabel) and ndata_nb
                        and all(_is_paren_cell(c) for c in ndata_nb)):
                    paren = [_cell_token(c) for c in ndata]
                    i += 1
            out.append((panel, label, [_cell_token(c) for c in data], paren,
                        [_cell_stars(c) for c in data]))
        i += 1
    return out


def _is_paren_cell(cell: str) -> bool:
    """A parenthesised numeric continuation cell, e.g. (0.000), (<0.001), (1,209)."""
    s = _latex_plain(_unwrap_cell(cell)).replace("$", "").strip()
    return bool(re.match(r"^\(\s*[<>≤≥]?\s*-?[\d.,]+\s*\)$", s))


def _table_id(rel: str) -> str:
    base = rel.replace("\\", "/").rsplit("/", 1)[-1]
    return base[:-4] if base.lower().endswith(".tex") else base


# The manuscript is the spine: the ORDER of \estauto / \estwide / \input of table
# fragments in the manuscript defines the paper's Table numbering. The fragment FILE
# number is NOT the paper Table number (e.g. Tables/table_04.tex is paper "Table 1").
# group(1) = the inclusion macro; group(2) = the fragment stem. estout-family wrappers
# (estauto/estwide/estautoLT/estinput) are unambiguously TABLE inclusions; generic
# \input / \@@input may include non-table files (e.g. a preamble).
_ESTOUT_FAMILY = frozenset({"estauto", "estwide", "estautoLT", "estinput"})
_ESTINPUT_RE = re.compile(
    r"\\(estauto|estwide|estautoLT|estinput|@@input|input)\s*\*?\s*"
    r"\{?\s*(?:[\w./-]*?/)?([A-Za-z][\w-]*)\.tex\b"
)


def _manuscript_table_map(view: "ArtifactView") -> tuple[dict[int, str], dict[str, int]]:
    """Resolve paper Table numbering from the manuscript's ordered fragment inputs.

    Returns ``(paper_no -> fragment_stem, fragment_stem -> paper_no)``. estout-family
    wrappers (``\\estauto``/``\\estwide``/...) always count as a table — even if the
    fragment file is currently absent, since a missing fragment is a coverage FAILURE,
    not a silent drop that would renumber the paper tables — while a generic
    ``\\input{preamble}`` counts only when it resolves to a real fragment file. This is
    what anchors the table audit in the manuscript rather than the fragment file names.
    """
    frag_stems = {_table_id(rel) for rel, _ in _table_files(view)}
    text = ""
    for _rel, t in _manuscript_files(view):
        text += "\n" + re.sub(r"(?<!\\)%.*", "", t)
    by_no: dict[int, str] = {}
    by_stem: dict[str, int] = {}
    n = 0
    for m in _ESTINPUT_RE.finditer(text):
        macro, stem = m.group(1), m.group(2)
        # A generic \input only counts when it resolves to a real fragment (so
        # \input{preamble} is ignored); an estout-family wrapper always counts as a
        # table, so an absent fragment surfaces as a coverage failure downstream.
        if macro not in _ESTOUT_FAMILY and frag_stems and stem not in frag_stems:
            continue
        n += 1
        by_no[n] = stem
        by_stem.setdefault(stem, n)
    return by_no, by_stem


def _lookup_table_spec(spec_all: dict, stem: str, paper_no):
    """Find a fragment's numbers.json spec, PREFERRING the paper Table number (the
    manuscript-anchored identity) over the fragment file stem: a source keyed by
    "Table 1"/"table_1"/"1" wins over one keyed by the fragment name "table_04", and
    the bare stem is the last resort. Zero-padded forms like "table_01" are NOT used
    as a paper key (they collide with a real fragment file name)."""
    keys = []
    if paper_no is not None:
        keys += [f"Table {paper_no}", f"table {paper_no}", f"table_{paper_no}",
                 f"table{paper_no}", str(paper_no)]
    keys.append(stem)
    for k in keys:
        v = spec_all.get(k)
        if isinstance(v, dict):
            return v
    norm_targets = {re.sub(r"[^a-z0-9]", "", str(k).lower()) for k in keys}
    for k, v in spec_all.items():
        if isinstance(v, dict) and re.sub(r"[^a-z0-9]", "", str(k).lower()) in norm_targets:
            return v
    return None


def _row_spec_lists(spec) -> tuple[list, list | None, list | None]:
    if isinstance(spec, dict):
        coef = spec.get("coef") or spec.get("coefs") or []
        paren = spec.get("paren") or spec.get("se") or spec.get("p")
        stars = spec.get("stars")
        return (list(coef), list(paren) if isinstance(paren, list) else None,
                list(stars) if isinstance(stars, list) else None)
    if isinstance(spec, list):
        return (list(spec), None, None)
    return ([], None, None)


def _match_row_spec(table_spec: dict, panel: str, label: str):
    """Match a fragment row (panel, label) to a numbers.json row key. A key may name
    the row alone ("BelowAvg_{t-1}") or be panel-qualified ("Panel A|BelowAvg_{t-1}")
    to disambiguate a label that repeats across panels."""
    ln = _normalize_label(label)
    pln = _normalize_label(f"{panel} {label}") if panel else ln
    for k, v in table_spec.items():
        nk = _normalize_label(str(k).replace("|", " "))
        if nk == ln or nk == pln:
            return v
    return None


def _cell_matches(got_cell: str, exp: str, rel_tol: float) -> bool:
    """Does the DISPLAYED cell match the source value at the cell's own precision? The
    displayed token sets the precision, so a full-precision source value (1.797778508)
    matches a correctly-rounded cell (1.798); the relative tolerance is the fallback."""
    gf = _cell_to_float(got_cell)
    ef = _cell_to_float(str(exp))
    if gf is None or ef is None:
        return _normalize_label(got_cell) == _normalize_label(str(exp))
    dec = _decimals_of(_cell_token(got_cell))
    if dec is not None and round(gf, dec) == round(ef, dec):
        return True
    denom = max(abs(ef), abs(gf), 1e-12)
    return abs(gf - ef) / denom <= max(rel_tol, 1e-9)


def _table_source_agreement(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, err = _safe_numbers(view)
        if err is not None or not nums:
            # The crux could not be evaluated (numbers.json absent, empty, or
            # unreadable). This is NOT a pass: the driver's required-checks gate refuses
            # to let a run converge while a required certification check has not PASSed,
            # so an unevaluated crux can no longer be silently treated as clean.
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0,
                message=(err or "no numbers.json of computed values supplied; the "
                                "table-number audit cannot be evaluated — supply a "
                                "numbers.json keyed by paper Table number."))
        spec_all = nums.get("tables") if isinstance(nums.get("tables"), dict) else None
        if spec_all is None:
            spec_all = {k: v for k, v in nums.items() if isinstance(v, dict)}
        files = {_table_id(rel): (rel, text) for rel, text in _table_files(view)}
        if not files:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0, message="no table files to audit")
        # Authoritative audit unit = the manuscript's paper-table order (the spine).
        # Fall back to the fragment files only when the manuscript declares no tables.
        by_no, _by_stem = _manuscript_table_map(view)
        units = ([(no, by_no[no]) for no in sorted(by_no)] if by_no
                 else [(None, stem) for stem in sorted(files)])

        rel_tol = _rel_tol(cfg)
        violations: list[Location] = []
        first_ev: Evidence | None = None
        checked = 0
        audited_tables = 0
        unaudited: list[str] = []          # tables with no source spec at all
        absent_frag: list[str] = []        # manuscript tables whose fragment file is absent
        uncovered_rows: list[str] = []     # displayed estimate rows with no source spec
        coverage_violations: list[Location] = []

        def _ev(q, expected, found):
            nonlocal first_ev
            if first_ev is None:
                first_ev = Evidence(quantity=q, expected=str(expected), found=str(found))

        for paper_no, stem in units:
            tname = f"Table {paper_no}" if paper_no else stem
            if stem not in files:
                # FAIL-CLOSED: the manuscript includes this table but its fragment file
                # is absent from the output partition, so its displayed numbers cannot
                # be audited at all.
                absent_frag.append(tname)
                coverage_violations.append(Location(
                    file=stem, table=tname, cell="FRAGMENT_FILE_ABSENT", quantity=tname))
                continue
            rel, text = files[stem]
            tspec = _lookup_table_spec(spec_all, stem, paper_no)
            if not isinstance(tspec, dict):
                # FAIL-CLOSED coverage gap: a displayed manuscript table with no
                # computed-source spec is an audit failure, not a silent skip — its
                # numbers were never compared to the computed values.
                unaudited.append(tname)
                coverage_violations.append(Location(
                    file=rel, table=tname, cell="NO_SOURCE_SPEC", quantity=tname))
                continue
            audited_tables += 1
            parsed = _fragment_rows(text)
            present: set[str] = set()
            for panel, label, _c, _p, _s in parsed:
                present.add(_normalize_label(label))
                if panel:
                    present.add(_normalize_label(f"{panel} {label}"))
            for panel, label, coef_cells, paren_cells, stars in parsed:
                row_spec = _match_row_spec(tspec, panel, label)
                if row_spec is None:
                    # Row-level coverage (fail-closed): EVERY displayed numeric row that
                    # _fragment_rows emits must be backed by a source spec — including N,
                    # R^2, and the DV mean, where the most consequential defects hide (a
                    # wrong N or DV mean is exactly what this audit exists to catch). Non-
                    # data rows (headers, "Yes/No" fixed-effect indicators) carry no numeric
                    # cell and are never emitted by _fragment_rows, so are not required.
                    uncovered_rows.append(f"{tname}: {label}")
                    coverage_violations.append(Location(
                        file=rel, table=tname,
                        cell=f"ROW_NO_SOURCE_SPEC:{label}", quantity=label))
                    continue
                exp_coef, exp_paren, exp_stars = _row_spec_lists(row_spec)
                for kind, cells, expected in (("coef", coef_cells, exp_coef),
                                              ("paren", paren_cells, exp_paren)):
                    if not expected or cells is None:
                        continue
                    for ci, exp in enumerate(expected):
                        if exp in (None, ""):
                            continue
                        checked += 1
                        got = cells[ci] if ci < len(cells) else None
                        if got is None or not _cell_matches(got, str(exp), rel_tol):
                            violations.append(Location(
                                file=rel, table=tname,
                                cell=f"{label}|{kind}|c{ci + 1}", quantity=label))
                            _ev(f"{tname} ({stem}): {label} {kind} col{ci + 1}", exp, got)
                if exp_stars:
                    for ci, exp in enumerate(exp_stars):
                        if exp in (None, ""):
                            continue
                        checked += 1
                        want = (str(exp).count("*") if "*" in str(exp)
                                else int(_cell_to_float(str(exp)) or 0))
                        gotn = stars[ci] if ci < len(stars) else 0
                        if gotn != want:
                            violations.append(Location(
                                file=rel, table=tname,
                                cell=f"{label}|stars|c{ci + 1}", quantity=label))
                            _ev(f"{tname} ({stem}): {label} stars col{ci + 1}",
                                f"{want} star(s)", f"{gotn} star(s)")
            # missing-row: a source row that never appears in the displayed table.
            # Keys starting with "_" are AUXILIARY value rows (e.g. a tablegen
            # placeholder source such as the second numeric token of a composite
            # cell, certified by builtin.fragment_regeneration instead); they are
            # not displayed rows and are exempt from the missing-row rule.
            for k, v in tspec.items():
                if not isinstance(v, (list, dict)):
                    continue
                if str(k).startswith("_"):
                    continue
                if _normalize_label(str(k).replace("|", " ")) not in present:
                    violations.append(Location(
                        file=rel, table=tname, cell=f"MISSING_ROW:{k}", quantity=str(k)))
                    _ev(f"{tname} ({stem}): row '{k}' expected but not displayed",
                        "present in table", "absent")

        # FAIL-CLOSED: cell disagreements AND any coverage gap (a table with no spec, a
        # displayed estimate row with no spec, or a manuscript table whose fragment file
        # is absent) are all blocking. Nothing is silently passed.
        all_violations = violations + coverage_violations
        if all_violations:
            if first_ev is None and coverage_violations:
                cv = coverage_violations[0]
                first_ev = Evidence(
                    quantity=f"coverage: {cv.quantity}",
                    expected="a computed-source spec in numbers.json", found="absent")
            parts: list[str] = []
            if violations:
                parts.append(f"{len(violations)} table cell/row(s) disagree with the "
                             f"computed source")
            if unaudited:
                parts.append(f"{len(unaudited)} table(s) have NO computed-source spec: "
                             f"{', '.join(unaudited[:8])}")
            if uncovered_rows:
                parts.append(f"{len(uncovered_rows)} displayed numeric row(s) have no "
                             f"source spec: {', '.join(uncovered_rows[:8])}")
            if absent_frag:
                parts.append(f"{len(absent_frag)} manuscript table(s) whose fragment file "
                             f"is absent: {', '.join(absent_frag[:8])}")
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                evidence=first_ev, locations=all_violations, confidence=1.0,
                message=("table-number audit failed (fail-closed): " + "; ".join(parts)
                         + ". Every displayed numeric cell in every manuscript table must "
                           "be backed by a numbers.json spec keyed by paper Table number "
                           "to certify."))
        if audited_tables == 0:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                confidence=1.0,
                message=("numbers.json named no manuscript table; 0 of the manuscript's "
                         "tables were audited, so no table number is certified. Key the "
                         "computed source by paper Table number."))
        if checked == 0:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                confidence=1.0,
                message=("numbers.json rows matched no displayed table row; 0 cells were "
                         "verified, so no table number is certified."))
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS, confidence=1.0,
            message=(f"all {checked} audited cell(s) across {audited_tables} manuscript "
                     f"table(s) match the computed source; every numeric row the parser "
                     f"recognises is backed by a numbers.json spec (full row-level "
                     f"coverage of parsed rows)."))
    return run


# --------------------------------------------------------------------------- #
# small utilities
# --------------------------------------------------------------------------- #

def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-12:
        return str(int(round(x)))
    return f"{x:g}"


def _rel_tol(cfg: Config) -> float:
    try:
        return float(cfg.tolerance.relative)
    except Exception:
        return 1e-6


# --------------------------------------------------------------------------- #
# Public entry point.
# --------------------------------------------------------------------------- #

_CATALOG: list[tuple[str, Callable[[str], Callable[[ArtifactView, Config], CheckResult]]]] = [
    ("builtin.manuscript_numbers_consistency", _manuscript_numbers_consistency),
    ("builtin.cross_reference_integrity", _cross_reference_integrity),
    ("builtin.placeholder_scan", _placeholder_scan),
    ("builtin.significance_star_agreement", _significance_star_agreement),
    ("builtin.coef_se_t_consistency", _coef_se_t_consistency),
    ("builtin.sample_size_coherence", _sample_size_coherence),
    ("builtin.precision_format_consistency", _precision_format_consistency),
    ("builtin.table_source_agreement", _table_source_agreement),
]


def get_checks(cfg: Config) -> list[CheckSpec]:
    """Return the consistency catalog as CheckSpecs (all Tier.STATIC)."""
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
