import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

"""Tests for the failure-set regression gate (regression.evaluate_gate).

Covers the four required cases:
  1. green -> red          (regressed_green; not promoted)
  2. green -> check_error  (regressed_error; not promoted)
  3. red worsened          (untargeted new failure on a red check; not promoted)
  4. clean + resolved      (no regression, >=1 resolved issue; promoted)
plus boundary cases (targeted failure permitted; clean but no resolved issue).
"""

from contracts import (
    BatteryResult,
    CheckResult,
    CheckStatus,
    Evidence,
    Location,
    Tier,
)
from regression import evaluate_gate


def _ok(cid, tier=Tier.STATIC):
    return CheckResult(check_id=cid, tier=tier, status=CheckStatus.PASS)


def _fail(cid, *, quantity="q", expected="0", found="1", file="t.tex", tier=Tier.STATIC):
    return CheckResult(
        check_id=cid, tier=tier, status=CheckStatus.FAIL,
        evidence=Evidence(quantity=quantity, expected=expected, found=found),
        locations=[Location(file=file, quantity=quantity)],
    )


def _err(cid, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR):
    return CheckResult(check_id=cid, tier=tier, status=status)


def _battery(*results):
    return BatteryResult(results={r.check_id: r for r in results})


def test_gate_promotes_clean_diff_that_resolves_an_issue():
    baseline = _battery(_ok("a"), _ok("b"), _fail("c"))
    # candidate keeps a,b green; c still red but unchanged failure-set
    candidate = _battery(_ok("a"), _ok("b"), _fail("c"))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is True
    assert out.regressed_green == []
    assert out.regressed_error == []
    assert out.worsened_red == []
    assert out.resolved_issue_ids == ["issue-1"]


def test_gate_blocks_green_to_red():
    baseline = _battery(_ok("a"), _ok("b"))
    candidate = _battery(_ok("a"), _fail("b"))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is False
    assert out.regressed_green == ["b"]
    assert "green->red" in out.reason


def test_gate_blocks_green_to_check_error():
    baseline = _battery(_ok("a"), _ok("b"))
    candidate = _battery(_ok("a"), _err("b", status=CheckStatus.CHECK_ERROR))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is False
    assert out.regressed_error == ["b"]
    assert out.regressed_green == []


def test_gate_blocks_green_to_infrastructure_error():
    baseline = _battery(_ok("a"))
    candidate = _battery(_err("a", status=CheckStatus.INFRASTRUCTURE_ERROR))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is False
    assert out.regressed_error == ["a"]


def test_gate_treats_missing_previously_green_check_as_regression():
    # A previously-green check that vanished from the candidate cannot be
    # confirmed; that blocks promotion (regressed_error).
    baseline = _battery(_ok("a"), _ok("b"))
    candidate = _battery(_ok("a"))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is False
    assert out.regressed_error == ["b"]


def test_gate_blocks_red_worsening_with_untargeted_failure():
    # 'c' is red in baseline (quantity q1). Candidate's 'c' is red on a DIFFERENT
    # quantity q2 that is not targeted -> worsened_red.
    baseline = _battery(_ok("a"), _fail("c", quantity="q1", found="1"))
    candidate = _battery(_ok("a"), _fail("c", quantity="q2", found="9"))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is False
    assert out.worsened_red == ["c"]
    assert "worsened" in out.reason


def test_gate_allows_red_change_when_new_failure_is_targeted():
    # Same as above but the new failure key IS the explicit target -> allowed.
    baseline = _battery(_ok("a"), _fail("c", quantity="q1", found="1"))
    new_fail = _fail("c", quantity="q2", found="9")
    targeted = {new_fail.failure_key()}
    candidate = _battery(_ok("a"), new_fail)
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=targeted,
                        resolved_issue_ids=["issue-1"])
    assert out.worsened_red == []
    assert out.promoted is True


def test_gate_requires_at_least_one_resolved_issue():
    # Clean candidate, but resolves nothing -> not promoted (scope-creep no-op).
    baseline = _battery(_ok("a"), _ok("b"))
    candidate = _battery(_ok("a"), _ok("b"))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=[])
    assert out.promoted is False
    assert "no open issue resolved" in out.reason
    # And with a resolved issue, the same clean candidate promotes.
    out2 = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                         resolved_issue_ids=["x"])
    assert out2.promoted is True


def test_gate_red_check_that_turns_green_is_not_a_worsening():
    # 'c' red in baseline, now green in candidate -> improvement, promotes.
    baseline = _battery(_ok("a"), _fail("c", quantity="q1"))
    candidate = _battery(_ok("a"), _ok("c"))
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.worsened_red == []
    assert out.regressed_green == []
    assert out.promoted is True


def test_gate_multiple_regressions_reported_together():
    baseline = _battery(_ok("a"), _ok("b"), _fail("c", quantity="q1"))
    candidate = _battery(
        _fail("a"),                                   # green -> red
        _err("b", status=CheckStatus.CHECK_ERROR),    # green -> error
        _fail("c", quantity="q2"),                    # red worsened
    )
    out = evaluate_gate(baseline, candidate, targeted_failure_keys=set(),
                        resolved_issue_ids=["issue-1"])
    assert out.promoted is False
    assert out.regressed_green == ["a"]
    assert out.regressed_error == ["b"]
    assert out.worsened_red == ["c"]
