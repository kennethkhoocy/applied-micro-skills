"""Tests for audit.py — the AuditTrail accumulator, the to_jsonable helper, and
the four human reports written by write_reports."""

import dataclasses
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import pytest  # noqa: E402

import audit  # noqa: E402
from contracts import (  # noqa: E402
    Backing,
    BackingKind,
    BatteryResult,
    CheckResult,
    CheckStatus,
    Choice,
    Classification,
    Critique,
    DriverState,
    Evidence,
    GateOutcome,
    IssueSource,
    IssueStatus,
    Location,
    Outcome,
    OpenIssue,
    PanelKind,
    Phase,
    RunPaths,
    StopReason,
    Tier,
    Verdict,
    Vote,
)


# --------------------------------------------------------------------------- #
# Helpers / fixtures
# --------------------------------------------------------------------------- #

def _run_paths(tmp_path: pathlib.Path) -> RunPaths:
    run_root = tmp_path / "run"
    artifacts = run_root / "artifacts"
    for d in (run_root, run_root / "incumbent", run_root / "candidate",
              run_root / "sealed", artifacts, run_root / "judge_scratch"):
        d.mkdir(parents=True, exist_ok=True)
    return RunPaths(
        run_root=run_root,
        incumbent=run_root / "incumbent",
        candidate=run_root / "candidate",
        sealed=run_root / "sealed",
        artifacts=artifacts,
        judge_scratch=run_root / "judge_scratch",
    )


class _FakeLedger:
    """A minimal stand-in for OpenIssueLedger exposing the accessors audit uses."""

    def __init__(self, issues):
        self._issues = list(issues)

    def open_issues(self):
        return [i for i in self._issues if i.status is not IssueStatus.RESOLVED]

    def escalations(self):
        # In the real ledger escalations are issues queued for the human; here we
        # surface the upheld_residual-sourced ones marked open as the escalations.
        return [i for i in self._issues if i.source is IssueSource.UPHELD_RESIDUAL]


def _critique() -> Critique:
    return Critique(
        id="r1.c1",
        round=1,
        category="causal_overclaim",
        claim="The sentence claims causation from a correlational table.",
        target_locations=[Location(file="paper/main.tex", line=120, quantity="coef_x")],
        backing=Backing(kind=BackingKind.NONE),
        proposed_change="Hedge the causal language.",
    )


def _verdict() -> Verdict:
    return Verdict(
        critique_id="r1.c1",
        round=1,
        panel_kind=PanelKind.ALL_CODEX,
        votes=[
            Vote(judge=0, family="codex", choice=Choice.VERSION_1, rationale="clearer"),
            Vote(judge=1, family="codex", choice=Choice.NO_CLEAR_DIFFERENCE),
            Vote(judge=2, family="codex", choice=Choice.VERSION_1),
        ],
        incumbent_was=Choice.VERSION_2,  # post-hoc; the only blinding datum allowed
        outcome=Outcome.UPHELD,
        change_supported=True,
    )


def _classification() -> Classification:
    return Classification(
        critique_id="r1.c1",
        reviewer_category="prose",
        classifier_category="causal_overclaim",
        effective_category="causal_overclaim",
        consequential=True,
    )


def _gate(promoted: bool) -> GateOutcome:
    return GateOutcome(
        promoted=promoted,
        regressed_green=[] if promoted else ["chk_bounds_r2"],
        resolved_issue_ids=["iss-1"] if promoted else [],
        reason="promoted: resolved 1 issue" if promoted else "discarded: green->red",
    )


def _battery() -> BatteryResult:
    return BatteryResult(
        results={
            "chk_consistency": CheckResult(
                check_id="chk_consistency", tier=Tier.STATIC, status=CheckStatus.PASS
            ),
            "chk_repro": CheckResult(
                check_id="chk_repro", tier=Tier.REEXEC, status=CheckStatus.FAIL,
                evidence=Evidence(quantity="coef_x", expected="0.042", found="0.051"),
                locations=[Location(file="paper/tables/t1.tex", table="t1", cell="r3c2")],
            ),
            "chk_parse": CheckResult(
                check_id="chk_parse", tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.4, message="low-confidence LaTeX parse",
            ),
        }
    )


# --------------------------------------------------------------------------- #
# to_jsonable
# --------------------------------------------------------------------------- #

def test_to_jsonable_handles_dataclass_enum_path(tmp_path):
    obj = {
        "critique": _critique(),
        "tier": Tier.REEXEC,
        "path": tmp_path / "x" / "y.json",
        "nested": [Location(file="a.tex", line=3), {"status": CheckStatus.FAIL}],
        "a_set": {Outcome.UPHELD, Outcome.DISMISSED},
    }
    js = audit.to_jsonable(obj)
    # Must be JSON-serializable end to end.
    s = json.dumps(js)
    assert isinstance(s, str)
    # Enum -> value; Path -> str; dataclass -> dict.
    assert js["tier"] == "reexec"
    assert js["path"] == str(tmp_path / "x" / "y.json")
    assert js["critique"]["category"] == "causal_overclaim"
    assert js["critique"]["backing"]["kind"] == "none"
    assert js["nested"][0]["file"] == "a.tex"
    assert js["nested"][1]["status"] == "fail"
    assert sorted(js["a_set"]) == ["dismissed", "upheld"]


def test_to_jsonable_redacts_secret_and_mapping_keys():
    obj = {
        "sealed_mapping_path": "C:/run/sealed/map.json",
        "api_key": "sk-secret",
        "ANTHROPIC_API_KEY": "should-not-appear",
        "safe": "kept",
    }
    js = audit.to_jsonable(obj)
    assert js == {"safe": "kept"}


# --------------------------------------------------------------------------- #
# AuditTrail
# --------------------------------------------------------------------------- #

def test_audittrail_records_and_writes_json(tmp_path):
    run = _run_paths(tmp_path)
    trail = audit.AuditTrail()

    trail.record_round(1, diff="--- a\n+++ b\n", battery=_battery(), promoted=True)
    trail.record_critique(_critique())
    trail.record_verdict(_verdict())
    trail.record_classification(_classification())
    trail.record_gate(_gate(promoted=True))

    path = trail.write(run)
    assert path.exists()

    data = json.loads(path.read_text(encoding="utf-8"))
    # Round bucket present and populated.
    assert len(data["rounds"]) == 1
    rnd = data["rounds"][0]
    assert rnd["round"] == 1
    assert rnd["promoted"] is True
    assert len(rnd["critiques"]) == 1
    assert len(rnd["verdicts"]) == 1
    assert len(rnd["classifications"]) == 1
    assert len(rnd["gates"]) == 1

    # Run-level lists too.
    assert data["critiques"][0]["id"] == "r1.c1"
    # The post-hoc incumbent mapping is allowed and recorded.
    assert data["verdicts"][0]["incumbent_was"] == "version_2"
    assert data["verdicts"][0]["outcome"] == "upheld"
    assert data["classifications"][0]["effective_category"] == "causal_overclaim"
    assert data["gates"][0]["promoted"] is True

    # Whole structure must be JSON-serializable (it already round-tripped).
    json.dumps(data)


def test_audittrail_never_writes_a_live_mapping(tmp_path):
    run = _run_paths(tmp_path)
    trail = audit.AuditTrail()
    # Sneak a sealed-mapping-shaped field through record_round meta.
    trail.record_round(
        1,
        battery=_battery(),
        sealed_mapping_path="C:/run/sealed/map.json",
        mapping={"version_1": "incumbent"},
    )
    path = trail.write(run)
    text = path.read_text(encoding="utf-8")
    assert "sealed_mapping_path" not in text
    assert "version_1" not in text  # the live mapping body must not leak


# --------------------------------------------------------------------------- #
# write_reports
# --------------------------------------------------------------------------- #

def _state() -> DriverState:
    return DriverState(
        phase=Phase.DONE,
        round=3,
        battery_dirty=False,
        baseline_green=["chk_consistency", "chk_bounds_r2"],
        fingerprints=["S0", "S1", "S2", "S3"],
        stop_reason=StopReason.CONVERGED,
        open_issue_ids=["iss-stuck"],
        escalation_ids=["E1"],
    )


@dataclasses.dataclass
class _CategorizedIssue(OpenIssue):
    """An OpenIssue that also surfaces the originating critique's category.

    The driver attaches the effective (classifier-confirmed) category to an
    escalated issue so the human report can show it in the spec §9 line; the
    audit renderer reads ``issue.category`` when present and otherwise falls back
    to the issue source.
    """

    category: str = ""


def _escalated_issue() -> OpenIssue:
    return _CategorizedIssue(
        id="iss-esc-1",
        round_opened=2,
        source=IssueSource.UPHELD_RESIDUAL,
        ref="r2.c3",
        status=IssueStatus.OPEN,
        locations=[Location(file="paper/main.tex", line=88)],
        description="Over-claimed causal sentence the panel upheld but could not mechanize.",
        category="causal_overclaim",
    )


def _stuck_issue() -> OpenIssue:
    return OpenIssue(
        id="iss-stuck",
        round_opened=1,
        source=IssueSource.BASELINE_RED,
        ref="chk_repro",
        status=IssueStatus.STUCK,
        locations=[Location(file="paper/tables/t1.tex", line=10)],
        description="Reproduction mismatch the drafter could not resolve.",
    )


def test_write_reports_produces_four_files_with_headers(tmp_path):
    run = _run_paths(tmp_path)

    # Seed an audit.json so the battery/ratchet sections have material.
    trail = audit.AuditTrail()
    trail.record_round(1, battery=_battery(), promoted=False)
    trail.record_gate(_gate(promoted=False))
    trail.record_round(2, battery=_battery(), promoted=True)
    trail.record_critique(_critique())
    trail.record_verdict(_verdict())
    trail.write(run)

    ledger = _FakeLedger([_escalated_issue(), _stuck_issue()])
    state = _state()

    # A cost object exposing report().
    class _Cost:
        def report(self):
            return {
                "started": True,
                "wall_clock_limit_min": 120,
                "elapsed_min": 7.5,
                "remaining_min": 112.5,
                "exceeded": False,
            }

    audit.write_reports(run, ledger, state, _Cost())

    artifacts = run.artifacts
    esc = artifacts / "escalations.md"
    bat = artifacts / "battery_report.md"
    cost_r = artifacts / "cost_report.md"
    summary = artifacts / "run_summary.json"

    for f in (esc, bat, cost_r, summary):
        assert f.exists(), f"missing {f.name}"

    esc_text = esc.read_text(encoding="utf-8")
    assert esc_text.startswith("# Escalations")
    # Spec §9 escalation line format: "E1 . <category> . file:line — ..."
    assert "E1 . causal_overclaim . paper/main.tex:88 —" in esc_text
    assert "Decision: [ ]" in esc_text
    assert "decisions.json" in esc_text

    bat_text = bat.read_text(encoding="utf-8")
    assert bat_text.startswith("# Battery report")
    assert "Terminal check status" in bat_text
    assert "Stuck issues" in bat_text
    assert "iss-stuck" in bat_text
    assert "Round-by-round ratchet" in bat_text
    # Terminal status counts come from the last recorded battery (1 pass, 1 fail, 1 err).
    assert "pass: 1" in bat_text
    assert "fail: 1" in bat_text

    cost_text = cost_r.read_text(encoding="utf-8")
    assert cost_text.startswith("# Cost report")
    assert "elapsed_min" in cost_text
    assert "wall_clock_limit_min" in cost_text

    summary_data = json.loads(summary.read_text(encoding="utf-8"))
    assert summary_data["termination_reason"] == "converged"
    assert summary_data["rounds_run"] == 3
    assert summary_data["fingerprints"] == ["S0", "S1", "S2", "S3"]
    assert summary_data["battery_dirty"] is False


def test_write_reports_handles_no_escalations_and_dict_cost(tmp_path):
    run = _run_paths(tmp_path)
    # No audit.json on disk -> battery report degrades gracefully.
    ledger = _FakeLedger([])  # no escalations, no stuck
    state = DriverState(stop_reason=StopReason.ROUND_CAP, round=6)

    audit.write_reports(run, ledger, state, {"elapsed_min": 1.0})

    esc_text = (run.artifacts / "escalations.md").read_text(encoding="utf-8")
    assert "No issues were escalated" in esc_text

    bat_text = (run.artifacts / "battery_report.md").read_text(encoding="utf-8")
    assert bat_text.startswith("# Battery report")
    assert "None." in bat_text  # stuck issues section

    summary = json.loads((run.artifacts / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["termination_reason"] == "round_cap"


def test_write_reports_handles_none_cost(tmp_path):
    run = _run_paths(tmp_path)
    ledger = _FakeLedger([])
    state = DriverState(stop_reason=StopReason.BUDGET)
    audit.write_reports(run, ledger, state, None)
    cost_text = (run.artifacts / "cost_report.md").read_text(encoding="utf-8")
    assert "No cost data" in cost_text
