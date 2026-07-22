import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import json
import shutil
import subprocess

import pytest


FIXTURE_DIR = pathlib.Path(__file__).resolve().parent / "fixture"
PROJECT_FIXTURE = FIXTURE_DIR / "project"
CONSISTENCY_CHECK_ID = "builtin.manuscript_numbers_consistency"
BROKEN_CHECK_ID = "project.broken_check"
REPRODUCTION_CHECK_IDS = {
    "builtin.reproducibility_tolerance",
    "builtin.no_divergence",
    "builtin.determinism",
}


def _copy_fixture(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    project_root = tmp_path / "project"
    shutil.copytree(PROJECT_FIXTURE, project_root)

    raw = json.loads((FIXTURE_DIR / "aer.config.json").read_text(encoding="utf-8"))
    raw["project_root"] = str(project_root)
    config_path = tmp_path / "aer.config.json"
    config_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    return config_path, project_root


def _status_value(status) -> str:
    return getattr(status, "value", status)


def _require_attrs(module, *names: str) -> None:
    missing = [name for name in names if not hasattr(module, name)]
    if missing:
        pytest.skip(
            f"{module.__name__} is missing integration interface(s): "
            + ", ".join(missing)
        )


def _reexec_map(raw_results) -> dict:
    if isinstance(raw_results, dict):
        return raw_results
    return {result.check_id: result for result in raw_results}


def _flagged_quantities(result) -> set[str]:
    quantities: set[str] = set()
    evidence = getattr(result, "evidence", None)
    if evidence is not None and getattr(evidence, "quantity", None):
        quantities.add(evidence.quantity)
    for location in getattr(result, "locations", []) or []:
        quantity = getattr(location, "quantity", None)
        if quantity:
            quantities.add(quantity)

    def walk(obj) -> None:
        if isinstance(obj, dict):
            for key in ("quantity", "name", "key"):
                value = obj.get(key)
                if isinstance(value, str):
                    quantities.add(value)
            for value in obj.values():
                walk(value)
        elif isinstance(obj, (list, tuple, set)):
            for item in obj:
                walk(item)

    if evidence is not None:
        walk(getattr(evidence, "extra", {}) or {})
    return quantities


def test_fixture_rebuild_script_is_self_contained(tmp_path):
    _config_path, project_root = _copy_fixture(tmp_path)

    subprocess.run(
        [sys.executable, "code/make_tables.py"],
        cwd=project_root,
        check=True,
        text=True,
        capture_output=True,
    )

    numbers = json.loads(
        (project_root / "paper" / "numbers.json").read_text(encoding="utf-8")
    )
    table = (project_root / "paper" / "tables" / "t1.tex").read_text(
        encoding="utf-8"
    )
    assert numbers["main_effect"] == 1.0
    assert numbers["correct_control_mean"] == 1.25
    assert "Main effect & 1.00" in table


def test_acceptance_fixture_exercises_deterministic_core(tmp_path):
    # These assertions require the full core under parallel implementation:
    # config, workspace, battery discovery/execution, and reexec comparison.
    config = pytest.importorskip("config")
    battery = pytest.importorskip("battery")
    reexec = pytest.importorskip("reexec")
    workspace = pytest.importorskip("workspace")
    contracts = pytest.importorskip("contracts")

    _require_attrs(config, "load", "lint_partitions")
    _require_attrs(battery, "discover_checks", "freeze", "run_battery")
    _require_attrs(reexec, "changed_partitions", "needs_reexec", "rebuild_and_compare")
    _require_attrs(workspace, "view")

    config_path, project_root = _copy_fixture(tmp_path)
    cfg = config.load(config_path)

    lint_warnings = config.lint_partitions(cfg)
    assert any("numeric macro" in warning for warning in lint_warnings)

    candidate = tmp_path / "candidate"
    shutil.copytree(project_root, candidate)
    candidate_main = candidate / "paper" / "main.tex"
    candidate_main.write_text(
        candidate_main.read_text(encoding="utf-8").replace(
            r"\newcommand{\maineff}{0.42}",
            r"\newcommand{\maineff}{0.43}",
        ),
        encoding="utf-8",
    )
    changed = reexec.changed_partitions(project_root, candidate, cfg)
    assert "prose" in changed
    assert changed <= {"prose"}
    assert reexec.needs_reexec(changed, project_root, cfg) is True

    checks = battery.freeze(battery.discover_checks(cfg))
    discovered_ids = {check.id for check in checks}
    required_ids = {CONSISTENCY_CHECK_ID, BROKEN_CHECK_ID, *REPRODUCTION_CHECK_IDS}
    missing_ids = required_ids - discovered_ids
    if missing_ids:
        pytest.skip(
            "full acceptance battery is not available yet; missing check id(s): "
            + ", ".join(sorted(missing_ids))
        )

    view = workspace.view(project_root, cfg)
    reexec_results = _reexec_map(reexec.rebuild_and_compare(view, cfg))
    result = battery.run_battery(
        view,
        checks,
        cfg,
        reexec_results=reexec_results,
    )
    results = result.results

    assert _status_value(results[CONSISTENCY_CHECK_ID].status) == "fail"
    assert any(
        _status_value(results[check_id].status) == "fail"
        for check_id in (
            "builtin.reproducibility_tolerance",
            "builtin.no_divergence",
        )
    )
    assert _status_value(results[BROKEN_CHECK_ID].status) == "check_error"
    assert _status_value(results[BROKEN_CHECK_ID].status) != "fail"

    flagged = _flagged_quantities(results[CONSISTENCY_CHECK_ID])
    assert "correct_control_mean" not in flagged
    assert "n_obs" not in flagged

    numbers = json.loads(
        (project_root / "paper" / "numbers.json").read_text(encoding="utf-8")
    )
    manuscript = (project_root / "paper" / "main.tex").read_text(encoding="utf-8")
    assert numbers["correct_control_mean"] == 1.25
    assert "correct_control_mean = 1.25" in manuscript
