import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

"""Tests for battery discovery, freezing, and execution (battery.py).

Focus areas required by the brief:
  * error conversion in run_battery: a check that raises a logic error -> CHECK_ERROR;
    a check that raises OSError -> INFRASTRUCTURE_ERROR; run_battery never raises.
  * REEXEC routing: results taken from reexec_results; absent -> CHECK_ERROR with the
    exact "reexec results not supplied" message; the REEXEC body is never executed
    by run_battery.
  * discover_checks: built-ins present, digests stamped; project checks auto-discovered
    from cfg.checks_dir; a broken project module degrades to a sentinel rather than
    aborting discovery.
  * freeze: id-sorted, non-mutating, stable snapshot.
"""

import json
from pathlib import Path

import pytest

from contracts import (
    BatteryResult,
    CheckResult,
    CheckSpec,
    CheckStatus,
    Config,
    Partitions,
    Tier,
)
import battery


# --------------------------------------------------------------------------- #
# Minimal stand-ins
# --------------------------------------------------------------------------- #

class FakeView:
    def __init__(self, root: Path, config: Config):
        self.root = Path(root)
        self.config = config

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def files(self, partition: str):
        return []

    def numbers(self) -> dict:
        return {}


def make_config(root: Path, *, checks_dir="checks/") -> Config:
    return Config(
        project_root=str(root),
        manuscript="main.tex",
        tables_dir="tables",
        numbers_artifact="numbers.json",
        partitions=Partitions(prose=["main.tex"], output=["tables/**/*.tex"]),
        checks_dir=checks_dir,
    )


def _static(cid, body):
    return CheckSpec(id=cid, tier=Tier.STATIC, kind="python", run=body)


# --------------------------------------------------------------------------- #
# run_battery: error conversion
# --------------------------------------------------------------------------- #

def test_run_battery_converts_logic_error_to_check_error(tmp_path):
    def boom(view, cfg):
        raise ValueError("intentional logic bug")

    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [_static("c.boom", boom)], view.config)
    r = out.results["c.boom"]
    assert r.status is CheckStatus.CHECK_ERROR
    assert "ValueError" in r.message
    assert r.is_red is False  # CHECK_ERROR is never a substantive red


def test_run_battery_converts_oserror_to_infrastructure_error(tmp_path):
    def io_fail(view, cfg):
        raise FileNotFoundError("missing tool")

    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [_static("c.io", io_fail)], view.config)
    r = out.results["c.io"]
    assert r.status is CheckStatus.INFRASTRUCTURE_ERROR
    assert r.is_red is False


def test_run_battery_never_raises_even_for_keyboardinterrupt_subclass(tmp_path):
    # A check that raises a plain Exception subclass must be caught; we do not
    # catch BaseException (KeyboardInterrupt/SystemExit propagate by design), so
    # use a normal RuntimeError here.
    def explode(view, cfg):
        raise RuntimeError("kaboom")

    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [_static("c.x", explode)], view.config)
    assert out.results["c.x"].status is CheckStatus.CHECK_ERROR


def test_run_battery_handles_none_run(tmp_path):
    spec = CheckSpec(id="c.none", tier=Tier.STATIC, kind="python", run=None)
    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [spec], view.config)
    assert out.results["c.none"].status is CheckStatus.CHECK_ERROR


def test_run_battery_handles_wrong_return_type(tmp_path):
    def bad(view, cfg):
        return "not a CheckResult"

    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [_static("c.bad", bad)], view.config)
    assert out.results["c.bad"].status is CheckStatus.CHECK_ERROR


def test_run_battery_normalizes_mismatched_check_id(tmp_path):
    def mislabel(view, cfg):
        return CheckResult(check_id="WRONG", tier=Tier.STATIC,
                           status=CheckStatus.PASS)

    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [_static("c.right", mislabel)], view.config)
    assert "c.right" in out.results
    assert out.results["c.right"].check_id == "c.right"


def test_run_battery_passes_through_normal_results(tmp_path):
    def ok(view, cfg):
        return CheckResult(check_id="c.ok", tier=Tier.STATIC,
                           status=CheckStatus.PASS)

    def red(view, cfg):
        return CheckResult(check_id="c.red", tier=Tier.STATIC,
                           status=CheckStatus.FAIL)

    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(
        view, [_static("c.ok", ok), _static("c.red", red)], view.config)
    assert out.green_ids == {"c.ok"}
    assert out.red_ids == {"c.red"}


# --------------------------------------------------------------------------- #
# run_battery: REEXEC routing
# --------------------------------------------------------------------------- #

def _reexec_spec(cid):
    def guard(view, cfg):
        # If run_battery ever calls this we want the test to notice; return a
        # sentinel PASS that should NEVER appear (run_battery must not call it).
        return CheckResult(check_id=cid, tier=Tier.REEXEC,
                           status=CheckStatus.PASS, message="SHOULD-NOT-RUN")
    return CheckSpec(id=cid, tier=Tier.REEXEC, kind="python", run=guard)


def test_run_battery_reexec_absent_yields_check_error(tmp_path):
    view = FakeView(tmp_path, make_config(tmp_path))
    spec = _reexec_spec("builtin.determinism")
    out = battery.run_battery(view, [spec], view.config, reexec_results=None)
    r = out.results["builtin.determinism"]
    assert r.status is CheckStatus.CHECK_ERROR
    assert r.message == "reexec results not supplied"
    # crucially, the guard body did NOT run
    assert r.message != "SHOULD-NOT-RUN"


def test_run_battery_reexec_uses_supplied_result(tmp_path):
    view = FakeView(tmp_path, make_config(tmp_path))
    spec = _reexec_spec("builtin.no_divergence")
    supplied = CheckResult(check_id="builtin.no_divergence", tier=Tier.REEXEC,
                           status=CheckStatus.FAIL, message="divergence found")
    out = battery.run_battery(
        view, [spec], view.config,
        reexec_results={"builtin.no_divergence": supplied})
    r = out.results["builtin.no_divergence"]
    assert r.status is CheckStatus.FAIL
    assert r.message == "divergence found"


def test_run_battery_reexec_wrong_type_falls_back_to_check_error(tmp_path):
    view = FakeView(tmp_path, make_config(tmp_path))
    spec = _reexec_spec("builtin.reproducibility_tolerance")
    out = battery.run_battery(
        view, [spec], view.config,
        reexec_results={"builtin.reproducibility_tolerance": "garbage"})
    r = out.results["builtin.reproducibility_tolerance"]
    assert r.status is CheckStatus.CHECK_ERROR
    assert r.message == "reexec results not supplied"


def test_run_battery_mixed_static_and_reexec(tmp_path):
    def ok(view, cfg):
        return CheckResult(check_id="c.static", tier=Tier.STATIC,
                           status=CheckStatus.PASS)

    static = _static("c.static", ok)
    rx = _reexec_spec("builtin.determinism")
    supplied = CheckResult(check_id="builtin.determinism", tier=Tier.REEXEC,
                           status=CheckStatus.PASS)
    view = FakeView(tmp_path, make_config(tmp_path))
    out = battery.run_battery(view, [static, rx], view.config,
                              reexec_results={"builtin.determinism": supplied})
    assert out.results["c.static"].status is CheckStatus.PASS
    assert out.results["builtin.determinism"].status is CheckStatus.PASS


# --------------------------------------------------------------------------- #
# discover_checks
# --------------------------------------------------------------------------- #

def test_discover_checks_includes_builtins_with_digests(tmp_path):
    cfg = make_config(tmp_path, checks_dir="nonexistent_checks/")
    specs = battery.discover_checks(cfg)
    ids = {s.id for s in specs}
    assert "builtin.bounds_r2_unit_interval" in ids
    assert "builtin.determinism" in ids
    # every spec carries a non-empty definition digest
    for s in specs:
        assert s.definition_digest, f"{s.id} missing digest"
        assert len(s.definition_digest) == 64  # sha256 hex


def test_discover_checks_finds_project_checks(tmp_path):
    cfg = make_config(tmp_path)
    cdir = tmp_path / "checks"
    cdir.mkdir(parents=True)
    (cdir / "myproj.py").write_text(
        "from contracts import CheckSpec, CheckResult, CheckStatus, Tier\n"
        "def _run(view, cfg):\n"
        "    return CheckResult(check_id='project.mine', tier=Tier.STATIC,\n"
        "                       status=CheckStatus.PASS)\n"
        "def get_checks(cfg):\n"
        "    return [CheckSpec(id='project.mine', tier=Tier.STATIC, kind='python',\n"
        "                      source='project', run=_run)]\n",
        encoding="utf-8",
    )
    specs = battery.discover_checks(cfg)
    ids = {s.id for s in specs}
    assert "project.mine" in ids
    proj = next(s for s in specs if s.id == "project.mine")
    assert proj.source == "project"
    assert proj.definition_digest


def test_discover_checks_broken_project_module_degrades(tmp_path):
    cfg = make_config(tmp_path)
    cdir = tmp_path / "checks"
    cdir.mkdir(parents=True)
    (cdir / "broken.py").write_text(
        "this is not valid python ::::\n", encoding="utf-8")
    # discovery must not raise; built-ins still present; a sentinel appears.
    specs = battery.discover_checks(cfg)
    ids = {s.id for s in specs}
    assert "builtin.bounds_r2_unit_interval" in ids  # built-ins survived
    assert any(i.startswith("project.broken.") for i in ids)
    sentinel = next(s for s in specs if s.id.startswith("project.broken."))
    # the sentinel reports INFRASTRUCTURE_ERROR when run
    view = FakeView(tmp_path, cfg)
    r = sentinel.run(view, cfg)
    assert r.status is CheckStatus.INFRASTRUCTURE_ERROR


def test_discover_checks_project_module_without_get_checks_is_skipped(tmp_path):
    cfg = make_config(tmp_path)
    cdir = tmp_path / "checks"
    cdir.mkdir(parents=True)
    (cdir / "helper.py").write_text("X = 1\n", encoding="utf-8")
    specs = battery.discover_checks(cfg)
    # no crash; nothing from helper.py added
    assert all(not s.id.startswith("project.broken") for s in specs)


def test_discover_checks_respects_builtin_enabled_flag(tmp_path):
    cfg = make_config(tmp_path)
    cfg.builtin = {"builtin.bounds_r2_unit_interval": {"enabled": False}}
    specs = battery.discover_checks(cfg)
    ids = {s.id for s in specs}
    assert "builtin.bounds_r2_unit_interval" not in ids


# --------------------------------------------------------------------------- #
# freeze
# --------------------------------------------------------------------------- #

def test_freeze_is_id_sorted_and_nonmutating(tmp_path):
    specs = [
        _static("c.zebra", lambda v, c: None),
        _static("c.alpha", lambda v, c: None),
        _static("c.mike", lambda v, c: None),
    ]
    original_order = [s.id for s in specs]
    frozen = battery.freeze(specs)
    assert [s.id for s in frozen] == ["c.alpha", "c.mike", "c.zebra"]
    # input list order unchanged
    assert [s.id for s in specs] == original_order
    # a fresh list object
    assert frozen is not specs


def test_freeze_stamps_missing_digests(tmp_path):
    spec = _static("c.nodigest", lambda v, c: None)
    assert spec.definition_digest == ""
    frozen = battery.freeze([spec])
    assert frozen[0].definition_digest
    assert len(frozen[0].definition_digest) == 64


def test_freeze_is_deterministic(tmp_path):
    cfg = make_config(tmp_path, checks_dir="none/")
    a = battery.freeze(battery.discover_checks(cfg))
    b = battery.freeze(battery.discover_checks(cfg))
    assert [s.id for s in a] == [s.id for s in b]
    assert [s.definition_digest for s in a] == [s.definition_digest for s in b]


def test_compute_definition_digest_changes_with_params(tmp_path):
    s1 = CheckSpec(id="c.x", tier=Tier.STATIC, kind="python",
                   params={"tol": 0.1}, run=lambda v, c: None)
    s2 = CheckSpec(id="c.x", tier=Tier.STATIC, kind="python",
                   params={"tol": 0.2}, run=lambda v, c: None)
    d1 = battery.compute_definition_digest(s1)
    d2 = battery.compute_definition_digest(s2)
    assert d1 != d2
