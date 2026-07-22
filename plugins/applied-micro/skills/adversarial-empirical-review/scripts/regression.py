"""Failure-set regression gate for adversarial-empirical-review.

The gate enforces the incumbent-preserving bias mechanically (spec §4, §6). A
candidate is promoted only when it strictly does not worsen the battery AND it
resolves at least one open issue (no scope-creep no-ops).

Three ways a candidate worsens the battery, all relative to the *baseline*
(the current incumbent's battery result):

  regressed_green  -- a check that was PASS in baseline is now substantively
                      red (CheckStatus.FAIL) in the candidate.
  regressed_error  -- a check that was PASS in baseline now CHECK_ERROR or
                      INFRASTRUCTURE_ERROR in the candidate (a previously-green
                      check that can no longer evaluate blocks promotion, even
                      though an error is never a substantive red on its own).
  worsened_red     -- a check that was already red in baseline whose candidate
                      failure_set gained a failure key that is NOT in
                      `targeted_failure_keys` (the failures the current diff was
                      authorized to touch). Trading one red instance for another,
                      or adding a new red instance, on a red check is a worsening
                      unless that new instance was the explicit target.

Promotion:
    promoted = (not regressed_green) and (not regressed_error)
               and (not worsened_red) and (len(resolved_issue_ids) >= 1)

This module is pure and deterministic; it never raises for ordinary inputs and
imports only shared contract types.
"""

from __future__ import annotations

from contracts import (
    BatteryResult,
    CheckStatus,
    GateOutcome,
)


# Statuses that mean "a previously-green check can no longer evaluate".
_ERROR_STATUSES = (CheckStatus.CHECK_ERROR, CheckStatus.INFRASTRUCTURE_ERROR)


def _status_of(battery: BatteryResult, check_id: str) -> CheckStatus | None:
    r = battery.results.get(check_id)
    return r.status if r is not None else None


def evaluate_gate(
    baseline: BatteryResult,
    candidate: BatteryResult,
    targeted_failure_keys: set[tuple],
    resolved_issue_ids: list[str],
) -> GateOutcome:
    """Apply the failure-set regression gate.

    Parameters
    ----------
    baseline:
        Battery result for the current incumbent.
    candidate:
        Battery result for the freshly-drafted candidate.
    targeted_failure_keys:
        The failure keys (``CheckResult.failure_key()`` tuples) that the current
        round's diff was authorized to change. A new red instance on an
        already-red check is permitted only if its key is in this set.
    resolved_issue_ids:
        Open-issue ids the candidate claims to resolve. Promotion requires at
        least one (no scope-creep no-ops).

    Returns
    -------
    GateOutcome
        With ``promoted`` and the three categories of regression populated.
    """
    targeted = set(targeted_failure_keys or set())

    baseline_green = baseline.green_ids
    baseline_red = baseline.red_ids

    regressed_green: list[str] = []
    regressed_error: list[str] = []
    worsened_red: list[str] = []

    # --- previously-green checks: must not go red or start erroring ---------
    for cid in sorted(baseline_green):
        status = _status_of(candidate, cid)
        if status is CheckStatus.FAIL:
            regressed_green.append(cid)
        elif status in _ERROR_STATUSES:
            regressed_error.append(cid)
        # A green check that vanished from the candidate result set is treated
        # as a non-evaluation (cannot confirm it still holds) -> regressed_error.
        elif status is None:
            regressed_error.append(cid)

    # --- previously-red checks: must not gain an untargeted failure instance -
    for cid in sorted(baseline_red):
        base_fs = baseline.failure_set(cid)
        cand_fs = candidate.failure_set(cid)
        # New failure keys present in the candidate but not in the baseline.
        gained = cand_fs - base_fs
        # Any gained key that was not the explicit target of this diff is a
        # worsening of an existing red.
        untargeted_gained = gained - targeted
        if untargeted_gained:
            worsened_red.append(cid)

    resolved = list(resolved_issue_ids or [])
    no_regression = not regressed_green and not regressed_error and not worsened_red
    promoted = no_regression and (len(resolved) >= 1)

    reason = _build_reason(
        promoted=promoted,
        regressed_green=regressed_green,
        regressed_error=regressed_error,
        worsened_red=worsened_red,
        resolved=resolved,
    )

    return GateOutcome(
        promoted=promoted,
        regressed_green=regressed_green,
        regressed_error=regressed_error,
        worsened_red=worsened_red,
        resolved_issue_ids=resolved,
        reason=reason,
    )


def _build_reason(
    *,
    promoted: bool,
    regressed_green: list[str],
    regressed_error: list[str],
    worsened_red: list[str],
    resolved: list[str],
) -> str:
    if promoted:
        return (
            f"promoted: no regression; resolved {len(resolved)} issue(s) "
            f"({', '.join(resolved)})"
        )
    parts: list[str] = []
    if regressed_green:
        parts.append(f"green->red: {', '.join(regressed_green)}")
    if regressed_error:
        parts.append(f"green->error/missing: {', '.join(regressed_error)}")
    if worsened_red:
        parts.append(f"red worsened (untargeted new failure): {', '.join(worsened_red)}")
    if not resolved:
        parts.append("no open issue resolved (scope-creep no-op)")
    if not parts:
        parts.append("discarded")
    return "discarded: " + "; ".join(parts)
