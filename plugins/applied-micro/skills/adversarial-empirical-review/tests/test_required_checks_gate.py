"""Driver-level fail-closed certification gate (driver._required_checks_pass and the
_terminated convergence branch). A run must NOT converge while a required check (default
the table-number crux) is absent, errored, or failing; it stops with CRUX_UNVERIFIED.
This closes the F2 "no numbers.json -> check_error treated as clean -> converged" hole.
"""
import sys
import pathlib
import types
import json

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import driver
import config as config_mod
from contracts import (
    Config, DriverState, BatteryResult, CheckResult, CheckStatus, Tier, StopReason,
)

CRUX = "builtin.table_source_agreement"


class _EmptyLedger:
    def is_empty_except_escalations(self):
        return True


def _mk_run(crux_status, required=None):
    results = {
        "chk_other": CheckResult(check_id="chk_other", tier=Tier.STATIC,
                                 status=CheckStatus.PASS),
    }
    if crux_status is not None:
        results[CRUX] = CheckResult(check_id=CRUX, tier=Tier.STATIC, status=crux_status)
    cfg = Config(
        project_root=".", manuscript="m.tex", tables_dir="t",
        required_checks=(["builtin.table_source_agreement"] if required is None else required),
    )
    return types.SimpleNamespace(
        baseline=BatteryResult(results=results), cfg=cfg,
        state=DriverState(round=1), ledger=_EmptyLedger(),
    )


def test_gate_blocks_convergence_when_crux_absent():
    r = _mk_run(crux_status=None)
    assert driver._terminated(r) is True
    assert r.state.stop_reason is StopReason.CRUX_UNVERIFIED


def test_gate_blocks_convergence_when_crux_check_error():
    # The no-numbers.json case: crux is CHECK_ERROR (not red), battery otherwise clean.
    r = _mk_run(crux_status=CheckStatus.CHECK_ERROR)
    assert driver._terminated(r) is True
    assert r.state.stop_reason is StopReason.CRUX_UNVERIFIED


def test_gate_blocks_convergence_when_crux_fails():
    # A FAIL crux makes the battery un-clean, so it never reaches the converged branch.
    r = _mk_run(crux_status=CheckStatus.FAIL)
    # _terminated should not converge; at round 1 < N it simply continues.
    assert driver._terminated(r) is False
    assert r.state.stop_reason is None


def test_converges_when_crux_passes():
    r = _mk_run(crux_status=CheckStatus.PASS)
    assert driver._terminated(r) is True
    assert r.state.stop_reason is StopReason.CONVERGED


def test_gate_disabled_allows_convergence_without_crux():
    r = _mk_run(crux_status=None, required=[])
    assert driver._terminated(r) is True
    assert r.state.stop_reason is StopReason.CONVERGED


def test_required_checks_pass_helper():
    assert driver._required_checks_pass(_mk_run(CheckStatus.PASS)) is True
    assert driver._required_checks_pass(_mk_run(CheckStatus.CHECK_ERROR)) is False
    assert driver._required_checks_pass(_mk_run(None)) is False


def _write_cfg(tmp_path, extra):
    raw = {"project_root": str(tmp_path),
           "artifact": {"manuscript": "m.tex", "tables_dir": "t"}}
    raw.update(extra)
    p = tmp_path / "aer.config.json"
    p.write_text(json.dumps(raw), encoding="utf-8")
    return p


def test_config_required_checks_default(tmp_path):
    cfg = config_mod.load(_write_cfg(tmp_path, {}))
    assert cfg.required_checks == ["builtin.table_source_agreement"]


def test_config_required_checks_override_empty(tmp_path):
    cfg = config_mod.load(_write_cfg(tmp_path, {"required_checks": []}))
    assert cfg.required_checks == []
