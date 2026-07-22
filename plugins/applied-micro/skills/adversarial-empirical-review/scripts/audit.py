"""Audit trail and human-facing run reports for adversarial-empirical-review
(spec §6 secrets-and-blinding invariant, §9 deliverables; CONTRACTS.md audit.py).

Two surfaces:

* :class:`AuditTrail` accumulates a per-round, JSON-serializable record of the
  run — diffs and battery results, critiques with their disposition and
  probation/dispute history, verdicts (including the *post-hoc* incumbent mapping
  that ``Verdict.incumbent_was`` records and which is the only blinding datum ever
  allowed into the audit), classifications, and gate outcomes — and writes it to
  ``run.artifacts/audit.json``.
* :func:`write_reports` writes the four human deliverables:
  ``escalations.md`` (one entry per escalated open issue, in the spec §9 format),
  ``battery_report.md`` (terminal check status, stuck issues, the round-by-round
  ratchet), ``cost_report.md`` (from the cost reporter), and ``run_summary.json``
  (termination reason, rounds, fingerprints).

The secrets-and-blinding invariant is enforced here: nothing in this module reads
a credential or the *live* (pre-deblind) version→incumbent mapping. The only
blinding information emitted is the already-resolved ``Verdict.incumbent_was``,
which is post-hoc by construction. A small :func:`to_jsonable` helper converts
dataclasses, enums, and ``Path`` objects into plain JSON values, with a guard that
drops any field whose name looks like a secret or a sealed-mapping path.
"""

from __future__ import annotations

import dataclasses
import enum
import json
from pathlib import Path
from typing import Any, Optional

from contracts import (
    Classification,
    Critique,
    GateOutcome,
    RunPaths,
    Verdict,
)


# Field/key names that must never be serialized into the audit or any report.
# These guard against a future dataclass field accidentally carrying a secret or
# the live blinding mapping into the on-disk record.
_REDACT_KEYS = frozenset(
    {
        "sealed_mapping_path",
        "sealed_mapping",
        "mapping",
        "blind_mapping",
        "api_key",
        "anthropic_api_key",
        "openai_api_key",
        "token",
        "secret",
        "password",
        "credential",
        "credentials",
        "env",
    }
)


# --------------------------------------------------------------------------- #
# Generic JSON conversion
# --------------------------------------------------------------------------- #

def to_jsonable(obj: Any) -> Any:
    """Recursively convert ``obj`` to JSON-serializable primitives.

    Handles dataclass instances (to dicts, recursively), enums (to their value),
    :class:`pathlib.Path` (to ``str``), and the usual containers. Any mapping key
    that matches :data:`_REDACT_KEYS` (case-insensitive) is dropped, so a secret
    or a sealed blinding-mapping path can never reach the audit even if some
    upstream structure carries one. Unknown objects fall back to ``str(obj)``.
    """
    # Enums first (a str-enum is also a str/dataclass-free value).
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (str, bool, int, float)) or obj is None:
        return obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        out: dict[str, Any] = {}
        for f in dataclasses.fields(obj):
            if _is_redacted_key(f.name):
                continue
            out[f.name] = to_jsonable(getattr(obj, f.name))
        return out
    if isinstance(obj, dict):
        return {
            str(k): to_jsonable(v)
            for k, v in obj.items()
            if not _is_redacted_key(str(k))
        }
    if isinstance(obj, (list, tuple, set, frozenset)):
        # Sets are sorted by their JSON-ified form for deterministic output.
        if isinstance(obj, (set, frozenset)):
            items = [to_jsonable(v) for v in obj]
            try:
                return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, default=str))
            except TypeError:  # pragma: no cover - heterogeneous unsortable set
                return items
        return [to_jsonable(v) for v in obj]
    # Fallback: stringify anything exotic (callables, custom objects).
    return str(obj)


def _is_redacted_key(name: str) -> bool:
    return name.strip().lower() in _REDACT_KEYS


# --------------------------------------------------------------------------- #
# Audit trail
# --------------------------------------------------------------------------- #

class AuditTrail:
    """Accumulates the run's audit record and writes ``audit.json``.

    Round records are keyed by round number; critiques, verdicts,
    classifications, and gate outcomes are appended both to the run-level lists
    and to the current round's bucket (the round set by the most recent
    :meth:`record_round` call, or 0 before any round opens).
    """

    def __init__(self) -> None:
        self._rounds: dict[int, dict[str, Any]] = {}
        self._round_order: list[int] = []
        self._critiques: list[dict[str, Any]] = []
        self._verdicts: list[dict[str, Any]] = []
        self._classifications: list[dict[str, Any]] = []
        self._gates: list[dict[str, Any]] = []
        self._current_round: int = 0

    # -- recording ---------------------------------------------------------- #
    def record_round(self, round_no: int, **data: Any) -> None:
        """Open or update the record for ``round_no`` with arbitrary ``data``.

        Typical ``data``: ``diff`` (text or summary), ``battery`` (a
        :class:`BatteryResult` or its results dict), ``gate`` (a
        :class:`GateOutcome`), ``promoted`` (bool). All values pass through
        :func:`to_jsonable`.
        """
        rec = self._rounds.setdefault(int(round_no), {"round": int(round_no)})
        if int(round_no) not in self._round_order:
            self._round_order.append(int(round_no))
        for k, v in data.items():
            # A top-level kwarg whose name is secret-/mapping-like is dropped, so
            # a caller cannot route a credential or the live blinding mapping into
            # the audit by passing it as round metadata.
            if _is_redacted_key(str(k)):
                continue
            rec[k] = to_jsonable(v)
        rec.setdefault("critiques", [])
        rec.setdefault("verdicts", [])
        rec.setdefault("classifications", [])
        rec.setdefault("gates", [])
        self._current_round = int(round_no)

    def record_critique(self, c: Critique) -> None:
        rec = to_jsonable(c)
        self._critiques.append(rec)
        self._round_bucket(getattr(c, "round", self._current_round))["critiques"].append(rec)

    def record_verdict(self, v: Verdict) -> None:
        # `Verdict.incumbent_was` is the post-hoc mapping datum and is permitted;
        # to_jsonable handles it as a plain Choice value. No live mapping exists
        # on a Verdict, so nothing further is redacted here.
        rec = to_jsonable(v)
        self._verdicts.append(rec)
        self._round_bucket(getattr(v, "round", self._current_round))["verdicts"].append(rec)

    def record_classification(self, c: Classification) -> None:
        rec = to_jsonable(c)
        self._classifications.append(rec)
        self._round_bucket(self._current_round)["classifications"].append(rec)

    def record_gate(self, g: GateOutcome) -> None:
        rec = to_jsonable(g)
        self._gates.append(rec)
        self._round_bucket(self._current_round)["gates"].append(rec)

    def _round_bucket(self, round_no: int) -> dict[str, Any]:
        rec = self._rounds.get(int(round_no))
        if rec is None:
            # Implicitly open a round bucket if a sub-record arrives first.
            self.record_round(int(round_no))
            rec = self._rounds[int(round_no)]
        for key in ("critiques", "verdicts", "classifications", "gates"):
            rec.setdefault(key, [])
        return rec

    # -- snapshot / write --------------------------------------------------- #
    def to_dict(self) -> dict[str, Any]:
        """The full JSON-serializable audit structure."""
        return {
            "version": 1,
            "rounds": [self._rounds[r] for r in sorted(self._round_order)],
            "critiques": self._critiques,
            "verdicts": self._verdicts,
            "classifications": self._classifications,
            "gates": self._gates,
        }

    def write(self, run: RunPaths) -> Path:
        """Write the accumulated audit to ``run.artifacts/audit.json``.

        Returns the path written. Uses an atomic replace so a crash mid-write
        cannot leave a half-written audit.
        """
        artifacts = Path(run.artifacts)
        artifacts.mkdir(parents=True, exist_ok=True)
        path = artifacts / "audit.json"
        _atomic_write_json(path, self.to_dict())
        return path


# --------------------------------------------------------------------------- #
# Human reports
# --------------------------------------------------------------------------- #

def write_reports(run: RunPaths, ledger: Any, state: Any, cost: Any) -> None:
    """Write the four human deliverables into ``run.artifacts``.

    Parameters
    ----------
    run:
        Run paths; reports go under ``run.artifacts``.
    ledger:
        The open-issue ledger (``OpenIssueLedger``). Used for the escalation list
        (``ledger.escalations()``) and the stuck-issue section
        (``ledger.open_issues()`` filtered by status). Accessed defensively so a
        partial ledger does not abort report writing.
    state:
        The :class:`DriverState`. Supplies the termination reason
        (``state.stop_reason``), the round count, the fingerprints, and the
        ``battery_dirty`` flag.
    cost:
        An object exposing ``report() -> dict`` (a :class:`BudgetTracker`), or a
        plain dict, or ``None``.
    """
    artifacts = Path(run.artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)

    audit = _load_audit(artifacts)

    _write_text(artifacts / "escalations.md", _render_escalations(ledger))
    _write_text(
        artifacts / "battery_report.md",
        _render_battery_report(ledger, state, audit),
    )
    _write_text(artifacts / "cost_report.md", _render_cost_report(cost))
    _atomic_write_json(
        artifacts / "run_summary.json", _render_run_summary(state, audit)
    )


# -- escalations.md --------------------------------------------------------- #

def _render_escalations(ledger: Any) -> str:
    escalations = _safe_call(ledger, "escalations", default=[])
    lines: list[str] = ["# Escalations", ""]
    if not escalations:
        lines.append("_No issues were escalated to the human queue._")
        lines.append("")
        return "\n".join(lines)

    lines.append(
        "Each escalated issue is a consequential residual a blind panel would "
        "not dismiss and could not mechanically close. Record your call on the "
        "checkbox; settled decisions are persisted to `decisions.json` and "
        "consumed on re-run (content-hash-scoped, so they invalidate if the "
        "claim or its target changes)."
    )
    lines.append("")

    for i, issue in enumerate(escalations, start=1):
        category = _issue_category(issue)
        loc = _first_location_str(issue)
        desc = _issue_text(issue)
        ref = _attr(issue, "ref", "")
        issue_id = _attr(issue, "id", f"issue-{i}")
        header = f"E{i} . {category} . {loc} — {desc}"
        lines.append(header)
        meta_bits = [f"issue_id={issue_id}"]
        if ref:
            meta_bits.append(f"ref={ref}")
        src = _enum_value(_attr(issue, "source", None))
        if src:
            meta_bits.append(f"source={src}")
        lines.append("    " + " | ".join(meta_bits))
        lines.append("    Decision: [ ] uphold   [ ] dismiss   -> decisions.json")
        lines.append("")

    return "\n".join(lines)


# -- battery_report.md ------------------------------------------------------ #

def _render_battery_report(ledger: Any, state: Any, audit: dict) -> str:
    lines: list[str] = ["# Battery report", ""]

    stop_reason = _attr(state, "stop_reason", None)
    sr = getattr(stop_reason, "value", stop_reason)
    if sr:
        lines.append(f"- termination: {sr}")
        if str(sr) == "crux_unverified":
            lines.append("  - NOTE: a required certification check (the table-number "
                         "crux) was absent or did not pass — the table numbers were NOT "
                         "certified. Supply a complete numbers.json and re-run.")
    battery_dirty = bool(_attr(state, "battery_dirty", False))
    baseline_green = _attr(state, "baseline_green", []) or []
    lines.append(f"- battery_dirty: {str(battery_dirty).lower()}")
    lines.append(f"- baseline green checks: {len(baseline_green)}")

    # Terminal check status: take the last round's battery results from the audit.
    terminal = _terminal_battery(audit)
    if terminal:
        passed = [cid for cid, st in terminal.items() if st == "pass"]
        failed = [cid for cid, st in terminal.items() if st == "fail"]
        errored = [
            cid
            for cid, st in terminal.items()
            if st in ("check_error", "infrastructure_error")
        ]
        lines.append("")
        lines.append("## Terminal check status")
        lines.append(f"- pass: {len(passed)}")
        lines.append(f"- fail: {len(failed)}")
        lines.append(f"- check_error / infrastructure_error: {len(errored)}")
        if failed:
            lines.append("")
            lines.append("Failing checks:")
            for cid in sorted(failed):
                lines.append(f"  - {cid}")
        if errored:
            lines.append("")
            lines.append("Errored checks (advisory, never a substantive red):")
            for cid in sorted(errored):
                lines.append(f"  - {cid}")
    else:
        lines.append("")
        lines.append("## Terminal check status")
        lines.append("_No battery results were recorded in the audit._")

    # Stuck issues.
    stuck = _stuck_issues(ledger)
    lines.append("")
    lines.append("## Stuck issues")
    if stuck:
        for issue in stuck:
            issue_id = _attr(issue, "id", "?")
            desc = _issue_text(issue)
            loc = _first_location_str(issue)
            lines.append(f"- {issue_id} . {loc} — {desc}")
    else:
        lines.append("_None._")

    # Round-by-round ratchet from the audit data.
    lines.append("")
    lines.append("## Round-by-round ratchet")
    rounds = audit.get("rounds") or []
    if rounds:
        for rec in rounds:
            rno = rec.get("round", "?")
            summary = _round_ratchet_line(rec)
            lines.append(f"- round {rno}: {summary}")
    else:
        lines.append("_No rounds recorded._")

    lines.append("")
    return "\n".join(lines)


def _round_ratchet_line(rec: dict) -> str:
    bits: list[str] = []
    battery = rec.get("battery")
    counts = _status_counts(battery)
    if counts is not None:
        bits.append(
            f"pass={counts['pass']} fail={counts['fail']} "
            f"err={counts['check_error'] + counts['infrastructure_error']}"
        )
    gates = rec.get("gates") or []
    if gates:
        promoted = any(bool(g.get("promoted")) for g in gates)
        bits.append("promoted" if promoted else "discarded")
        # Surface the most informative gate reason if a discard happened.
        if not promoted:
            for g in gates:
                if not g.get("promoted") and g.get("reason"):
                    bits.append(str(g["reason"]))
                    break
    crit = rec.get("critiques") or []
    if crit:
        bits.append(f"{len(crit)} critique(s)")
    verd = rec.get("verdicts") or []
    if verd:
        upheld = sum(1 for v in verd if v.get("outcome") == "upheld")
        esc = sum(1 for v in verd if v.get("outcome") == "escalated")
        bits.append(f"{len(verd)} verdict(s) (upheld={upheld}, escalated={esc})")
    return "; ".join(bits) if bits else "(no recorded activity)"


# -- cost_report.md --------------------------------------------------------- #

def _render_cost_report(cost: Any) -> str:
    report = _coerce_cost_report(cost)
    lines: list[str] = ["# Cost report", ""]
    if not report:
        lines.append("_No cost data was recorded._")
        lines.append("")
        return "\n".join(lines)
    for key in (
        "started",
        "wall_clock_limit_min",
        "elapsed_min",
        "remaining_min",
        "exceeded",
    ):
        if key in report:
            lines.append(f"- {key}: {report[key]}")
    # Emit any additional keys not in the canonical set.
    for key, val in report.items():
        if key in {
            "started",
            "wall_clock_limit_min",
            "elapsed_min",
            "remaining_min",
            "exceeded",
        }:
            continue
        lines.append(f"- {key}: {to_jsonable(val)}")
    lines.append("")
    return "\n".join(lines)


def _coerce_cost_report(cost: Any) -> dict:
    if cost is None:
        return {}
    if isinstance(cost, dict):
        return dict(cost)
    report_fn = getattr(cost, "report", None)
    if callable(report_fn):
        try:
            out = report_fn()
        except Exception:  # pragma: no cover - defensive
            return {}
        return dict(out) if isinstance(out, dict) else {"report": to_jsonable(out)}
    return {}


# -- run_summary.json ------------------------------------------------------- #

def _render_run_summary(state: Any, audit: dict) -> dict[str, Any]:
    stop_reason = _enum_value(_attr(state, "stop_reason", None))
    fingerprints = list(_attr(state, "fingerprints", []) or [])
    rounds_recorded = len(audit.get("rounds") or [])
    state_round = _attr(state, "round", None)
    return {
        "version": 1,
        "termination_reason": stop_reason,
        "rounds_run": state_round if state_round is not None else rounds_recorded,
        "rounds_recorded": rounds_recorded,
        "battery_dirty": bool(_attr(state, "battery_dirty", False)),
        "fingerprints": fingerprints,
        "n_open_issues": len(_attr(state, "open_issue_ids", []) or []),
        "n_escalations": len(_attr(state, "escalation_ids", []) or []),
        "final_phase": _enum_value(_attr(state, "phase", None)),
    }


# --------------------------------------------------------------------------- #
# Small helpers shared by the report renderers
# --------------------------------------------------------------------------- #

def _load_audit(artifacts: Path) -> dict:
    path = artifacts / "audit.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _terminal_battery(audit: dict) -> Optional[dict[str, str]]:
    """The check_id -> status map from the last round that recorded a battery."""
    rounds = audit.get("rounds") or []
    for rec in reversed(rounds):
        battery = rec.get("battery")
        statuses = _battery_status_map(battery)
        if statuses:
            return statuses
    return None


def _battery_status_map(battery: Any) -> dict[str, str]:
    """Normalize a recorded battery into ``{check_id: status_value}``.

    A ``BatteryResult`` serialized by ``to_jsonable`` becomes
    ``{"results": {cid: {..., "status": "pass"}}}``; a bare results dict is also
    accepted.
    """
    if not isinstance(battery, dict):
        return {}
    results = battery.get("results") if "results" in battery else battery
    if not isinstance(results, dict):
        return {}
    out: dict[str, str] = {}
    for cid, r in results.items():
        if isinstance(r, dict) and "status" in r:
            out[str(cid)] = str(r["status"])
        elif isinstance(r, str):
            out[str(cid)] = r
    return out


def _status_counts(battery: Any) -> Optional[dict[str, int]]:
    statuses = _battery_status_map(battery)
    if not statuses:
        return None
    counts = {
        "pass": 0,
        "fail": 0,
        "check_error": 0,
        "infrastructure_error": 0,
    }
    for st in statuses.values():
        if st in counts:
            counts[st] += 1
    return counts


def _stuck_issues(ledger: Any) -> list[Any]:
    issues = _safe_call(ledger, "open_issues", default=None)
    if issues is None:
        # Fall back to a generic accessor if present.
        issues = _safe_call(ledger, "all_issues", default=[]) or []
    out = []
    for issue in issues:
        if _enum_value(_attr(issue, "status", None)) == "stuck":
            out.append(issue)
    return out


def _issue_category(issue: Any) -> str:
    # Prefer an explicit category attribute; fall back to the issue source.
    cat = _attr(issue, "category", None)
    if cat:
        return _enum_value(cat) or str(cat)
    src = _enum_value(_attr(issue, "source", None))
    return src or "uncategorized"


def _issue_text(issue: Any) -> str:
    for name in ("description", "claim", "message"):
        val = _attr(issue, name, None)
        if val:
            return str(val)
    ref = _attr(issue, "ref", None)
    return f"(see {ref})" if ref else "(no description)"


def _first_location_str(issue: Any) -> str:
    locs = _attr(issue, "locations", []) or []
    if locs:
        loc = locs[0]
        f = _attr(loc, "file", None) or "?"
        line = _attr(loc, "line", None)
        return f"{f}:{line}" if line is not None else str(f)
    # A bare evidence/quantity fallback.
    return "?"


def _attr(obj: Any, name: str, default: Any) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _enum_value(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, enum.Enum):
        return val.value
    return str(val)


def _safe_call(obj: Any, method: str, default: Any) -> Any:
    fn = getattr(obj, method, None)
    if not callable(fn):
        return default
    try:
        return fn()
    except Exception:  # pragma: no cover - defensive against a partial ledger
        return default


# --------------------------------------------------------------------------- #
# IO
# --------------------------------------------------------------------------- #

def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(path)
