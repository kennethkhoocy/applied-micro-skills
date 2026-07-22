"""DRAFT with an empty open-issue ledger must skip straight to REVIEW.

A candidate that resolves no issue can never be promoted (the regression gate
requires >= 1 resolved), so on a green baseline dispatching a drafter would
only burn no-op draft->battery cycles -- and each battery re-runs the full
from-raw pipeline twice. ``_advance`` therefore skips DRAFT when there is
nothing to draft and lets the reviewer open issues instead.
"""
import sys
import pathlib
import types
import json

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import driver
from contracts import DriverState, Phase


class _EmptyLedger:
    def open_issues(self):
        return []


def test_draft_skips_to_review_when_no_open_issues(tmp_path, monkeypatch):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    r = types.SimpleNamespace(
        state=DriverState(round=1, phase=Phase.DRAFT),
        ledger=_EmptyLedger(),
        run=types.SimpleNamespace(artifacts=artifacts),
        save=lambda: None,
    )

    def stop_at_review(run):
        raise RuntimeError("stop-at-review")

    def drafter_must_not_run(*args, **kwargs):
        raise AssertionError("drafter path dispatched despite empty ledger")

    monkeypatch.setattr(driver, "_phase_review", stop_at_review)
    monkeypatch.setattr(driver.workspace, "make_candidate", drafter_must_not_run)

    try:
        driver._advance(r)
    except RuntimeError as exc:
        assert "stop-at-review" in str(exc)
    else:
        raise AssertionError("expected _advance to reach the review phase")

    assert r.state.phase is Phase.REVIEW
    lines = (artifacts / "audit_events.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines if line.strip()]
    assert any(e["data"].get("event") == "draft_skipped_no_open_issues"
               for e in events)
