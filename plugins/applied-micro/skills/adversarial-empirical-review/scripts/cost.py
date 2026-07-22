"""Cost controls for adversarial-empirical-review (spec §7 "Cost controls";
CONTRACTS.md cost.py).

Three facilities, all deliberately lightweight:

* ``preflight(cfg)`` — a coarse pre-run estimate of how many re-executions and
  judge calls the loop may issue, how many rounds it may take, and a wall-clock
  band (minutes). The numbers are heuristic; their purpose is to set expectations
  and to let the orchestrator surface a warning before a long run, not to be a
  precise scheduler.
* ``RebuildCache`` — memoizes a re-execution's :class:`CheckResult` list under a
  ``(code_hash, snapshot_hash)`` dependency key so an identical input state is not
  rebuilt twice within or across resumed runs. In-memory by default, with optional
  JSON persistence under an artifacts directory.
* ``BudgetTracker`` — a monotonic wall-clock budget. ``exceeded()`` compares
  elapsed minutes against ``cfg.budget.wall_clock_min`` using ``time.monotonic``
  (never a wall-clock date, so it can never feed a fingerprint), allowing the
  driver to stop gracefully with a partial report.

Serialization of cached :class:`CheckResult` objects is handled here so the cache
is self-contained; it mirrors the contract dataclasses field-for-field.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Optional

from contracts import (
    CheckResult,
    CheckStatus,
    Config,
    Evidence,
    Location,
    Tier,
)


# --------------------------------------------------------------------------- #
# Preflight estimate
# --------------------------------------------------------------------------- #

# Coarse wall-clock costs (minutes) used only to widen/narrow the reported band.
_MIN_PER_REEXEC = 1.5          # a deterministic rebuild + compare
_MIN_PER_JUDGE_CALL = 1.0      # one isolated judge dispatch
_ROUND_FIXED_OVERHEAD = 1.0    # drafter + reviewer + bookkeeping per round
# Heuristic fraction of rounds that surface a residual needing the panel.
_RESIDUAL_ROUND_FRACTION = 0.5


def preflight(cfg: Config) -> dict:
    """Return a coarse pre-run cost estimate.

    Keys
    ----
    est_reexecs        Expected number of re-executions across the whole run. The
                       drafter may submit up to ``1 + max_drafter_retries``
                       candidates per round, and each non-prose-only candidate
                       triggers a re-execution; we assume the baseline plus that
                       worst-case per round.
    est_judge_calls    Expected number of individual judge dispatches: one panel
                       (``judge_panel.size`` judges) on roughly half the rounds.
    est_rounds         The round cap ``cfg.N`` (the loop may stop earlier).
    wall_clock_band_min  ``[low, high]`` minute band. ``high`` is capped by the
                       configured ``budget.wall_clock_min`` when one is set, since
                       the budget tracker would stop the run there regardless.
    """
    n = max(int(cfg.N), 0)
    retries = max(int(cfg.max_drafter_retries), 0)
    panel_size = max(int(cfg.judge_panel.size), 0)

    candidates_per_round = 1 + retries
    # Baseline re-execution once, then up to `candidates_per_round` per round.
    est_reexecs = 1 + n * candidates_per_round

    residual_rounds = _round_half_up(n * _RESIDUAL_ROUND_FRACTION)
    est_judge_calls = residual_rounds * panel_size

    est_rounds = n

    # --- wall-clock band ----------------------------------------------------
    # Low: one re-exec per round (prose-light), no judging.
    low = (
        _MIN_PER_REEXEC * (1 + n)
        + _ROUND_FIXED_OVERHEAD * n
    )
    # High: worst-case re-exec retries plus the estimated judge calls.
    high = (
        _MIN_PER_REEXEC * est_reexecs
        + _MIN_PER_JUDGE_CALL * est_judge_calls
        + _ROUND_FIXED_OVERHEAD * n
    )
    low_i = int(_round_half_up(low))
    high_i = int(_round_half_up(high))
    if high_i < low_i:
        high_i = low_i

    capped = False
    wall_cap = cfg.budget.wall_clock_min if cfg.budget else None
    if wall_cap is not None and high_i > int(wall_cap):
        high_i = int(wall_cap)
        if low_i > high_i:
            low_i = high_i
        capped = True

    return {
        "est_reexecs": int(est_reexecs),
        "est_judge_calls": int(est_judge_calls),
        "est_rounds": int(est_rounds),
        "wall_clock_band_min": [low_i, high_i],
        "assumptions": {
            "candidates_per_round": int(candidates_per_round),
            "panel_size": int(panel_size),
            "residual_round_fraction": _RESIDUAL_ROUND_FRACTION,
            "min_per_reexec": _MIN_PER_REEXEC,
            "min_per_judge_call": _MIN_PER_JUDGE_CALL,
            "budget_capped_high": capped,
        },
    }


def _round_half_up(x: float) -> float:
    return float(int(x + 0.5)) if x >= 0 else -float(int(-x + 0.5))


# --------------------------------------------------------------------------- #
# Rebuild cache
# --------------------------------------------------------------------------- #

class RebuildCache:
    """Memoize re-execution results by a ``(code_hash, snapshot_hash)`` key.

    The cache holds ``list[CheckResult]`` keyed by ``key(code_hash,
    snapshot_hash)`` (a sha256 over the ordered pair). It is in-memory by default.
    If a directory is passed to the constructor, the cache also persists to
    ``<dir>/rebuild_cache.json`` on every ``put`` and loads any existing file on
    construction, so an identical input state survives resume without a rebuild.

    The store is keyed by the hash string, and ``CheckResult`` objects are
    (de)serialized field-for-field against the contract dataclasses.
    """

    FILENAME = "rebuild_cache.json"

    def __init__(self, persist_dir: Optional[str | Path] = None) -> None:
        self._mem: dict[str, list[CheckResult]] = {}
        self._dir: Optional[Path] = Path(persist_dir) if persist_dir else None
        self._path: Optional[Path] = (
            self._dir / self.FILENAME if self._dir is not None else None
        )
        if self._path is not None and self._path.exists():
            self._load()

    # -- key ---------------------------------------------------------------- #
    @staticmethod
    def key(code_hash: str, snapshot_hash: str) -> str:
        """Stable cache key: sha256 of the ``(code_hash, snapshot_hash)`` pair."""
        h = hashlib.sha256()
        h.update(str(code_hash).encode("utf-8"))
        h.update(b"\x00")
        h.update(str(snapshot_hash).encode("utf-8"))
        return h.hexdigest()

    # -- access ------------------------------------------------------------- #
    def get(self, key: str) -> Optional[list[CheckResult]]:
        """Return the cached results for ``key`` (a copy), or ``None`` on a miss."""
        hit = self._mem.get(key)
        if hit is None:
            return None
        # Return a shallow copy of the list so callers can't mutate the cache.
        return list(hit)

    def put(self, key: str, results: list[CheckResult]) -> None:
        """Store ``results`` under ``key`` and persist if a directory was given."""
        self._mem[key] = list(results)
        if self._path is not None:
            self._save()

    def __contains__(self, key: str) -> bool:
        return key in self._mem

    def __len__(self) -> int:
        return len(self._mem)

    # -- persistence -------------------------------------------------------- #
    def _save(self) -> None:
        assert self._dir is not None and self._path is not None
        self._dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "entries": {
                k: [_check_result_to_jsonable(r) for r in results]
                for k, results in self._mem.items()
            },
        }
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(self._path)

    def _load(self) -> None:
        assert self._path is not None
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # A corrupt cache file is ignored; we simply start empty.
            return
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            return
        for k, raw_list in entries.items():
            if not isinstance(raw_list, list):
                continue
            try:
                self._mem[str(k)] = [
                    _check_result_from_jsonable(d) for d in raw_list
                ]
            except (KeyError, ValueError, TypeError):
                # Skip any entry that does not round-trip cleanly.
                continue


# --------------------------------------------------------------------------- #
# CheckResult (de)serialization for the cache
# --------------------------------------------------------------------------- #

def _check_result_to_jsonable(r: CheckResult) -> dict[str, Any]:
    return {
        "check_id": r.check_id,
        "tier": r.tier.value,
        "status": r.status.value,
        "evidence": _evidence_to_jsonable(r.evidence),
        "locations": [_location_to_jsonable(l) for l in r.locations],
        "confidence": r.confidence,
        "message": r.message,
    }


def _evidence_to_jsonable(ev: Optional[Evidence]) -> Optional[dict[str, Any]]:
    if ev is None:
        return None
    return {
        "quantity": ev.quantity,
        "expected": ev.expected,
        "found": ev.found,
        "extra": dict(ev.extra),
    }


def _location_to_jsonable(loc: Location) -> dict[str, Any]:
    return {
        "file": loc.file,
        "line": loc.line,
        "table": loc.table,
        "cell": loc.cell,
        "quantity": loc.quantity,
    }


def _check_result_from_jsonable(d: dict[str, Any]) -> CheckResult:
    ev_d = d.get("evidence")
    evidence = (
        Evidence(
            quantity=ev_d.get("quantity"),
            expected=ev_d.get("expected"),
            found=ev_d.get("found"),
            extra=dict(ev_d.get("extra") or {}),
        )
        if isinstance(ev_d, dict)
        else None
    )
    locations = [
        Location(
            file=ld.get("file", ""),
            line=ld.get("line"),
            table=ld.get("table"),
            cell=ld.get("cell"),
            quantity=ld.get("quantity"),
        )
        for ld in (d.get("locations") or [])
        if isinstance(ld, dict)
    ]
    return CheckResult(
        check_id=d["check_id"],
        tier=Tier(d["tier"]),
        status=CheckStatus(d["status"]),
        evidence=evidence,
        locations=locations,
        confidence=float(d.get("confidence", 1.0)),
        message=d.get("message", ""),
    )


# --------------------------------------------------------------------------- #
# Budget tracker
# --------------------------------------------------------------------------- #

class BudgetTracker:
    """A monotonic wall-clock budget for the run.

    ``start()`` records the monotonic origin; ``exceeded()`` reports whether the
    elapsed minutes meet or exceed ``cfg.budget.wall_clock_min``; ``report()``
    returns a JSON-serializable summary for the cost report. ``time.monotonic`` is
    used throughout — it is immune to clock changes and, being a relative
    duration rather than a wall-clock date, can never contaminate a state
    fingerprint.

    When ``cfg.budget.wall_clock_min`` is ``None`` the budget is unlimited and
    ``exceeded()`` is always ``False``.
    """

    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg
        self._limit_min: Optional[int] = (
            cfg.budget.wall_clock_min if cfg.budget else None
        )
        self._start: Optional[float] = None

    def start(self) -> None:
        """Mark the budget origin (idempotent: the first call wins)."""
        if self._start is None:
            self._start = time.monotonic()

    def elapsed_min(self) -> float:
        """Elapsed minutes since :meth:`start`; 0.0 before the clock is started."""
        if self._start is None:
            return 0.0
        return (time.monotonic() - self._start) / 60.0

    def exceeded(self) -> bool:
        """True once the elapsed minutes reach the configured wall-clock limit."""
        if self._limit_min is None:
            return False
        if self._start is None:
            return False
        return self.elapsed_min() >= float(self._limit_min)

    def remaining_min(self) -> Optional[float]:
        """Minutes left before the limit, or ``None`` when unlimited."""
        if self._limit_min is None:
            return None
        return max(0.0, float(self._limit_min) - self.elapsed_min())

    def report(self) -> dict:
        """A JSON-serializable summary of budget consumption."""
        elapsed = round(self.elapsed_min(), 3)
        remaining = self.remaining_min()
        return {
            "started": self._start is not None,
            "wall_clock_limit_min": self._limit_min,
            "elapsed_min": elapsed,
            "remaining_min": (round(remaining, 3) if remaining is not None else None),
            "exceeded": self.exceeded(),
        }
