"""Tests for from-raw re-execution (snapshot_from_raw): raw partition rules,
provenance, config validation, the required-checks auto-gate, and
rebuild_from_raw_and_compare (identity / numbers / determinism)."""

from __future__ import annotations

import json
import pathlib
import sys
import textwrap

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import pytest

import config as config_mod
import reexec
import workspace
from checks_builtin import reproduction
from contracts import CheckStatus, Config, Partitions, Tolerance


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

# The full raw -> tables pipeline: reads raw/input.csv, regenerates the cleaned
# snapshot, the numbers artifact, and the table fragment. mean(1,2,3) = 2.0.
_PIPELINE = textwrap.dedent(
    """\
    import json, pathlib
    rows = pathlib.Path("raw/input.csv").read_text(encoding="utf-8").strip().splitlines()[1:]
    vals = [float(x) for x in rows]
    pathlib.Path("cache").mkdir(exist_ok=True)
    pathlib.Path("cache/clean.csv").write_text(
        "value\\n" + "".join(f"{v}\\n" for v in vals), encoding="utf-8")
    mean = sum(vals) / len(vals)
    pathlib.Path("paper/tables").mkdir(parents=True, exist_ok=True)
    pathlib.Path("paper/numbers.json").write_text(json.dumps({"mean": mean}), encoding="utf-8")
    pathlib.Path("paper/tables/t1.tex").write_text(f"mean {mean}\\n", encoding="utf-8")
    """
)

# A pipeline that silently depends on the committed snapshot (which the from-raw
# run deletes) -> must crash, surfacing the hidden dependence as an infra error.
_PIPELINE_HIDDEN_DEP = textwrap.dedent(
    """\
    import json, pathlib
    rows = pathlib.Path("cache/clean.csv").read_text(encoding="utf-8").strip().splitlines()[1:]
    vals = [float(x) for x in rows]
    mean = sum(vals) / len(vals)
    pathlib.Path("paper/tables").mkdir(parents=True, exist_ok=True)
    pathlib.Path("paper/numbers.json").write_text(json.dumps({"mean": mean}), encoding="utf-8")
    pathlib.Path("paper/tables/t1.tex").write_text(f"mean {mean}\\n", encoding="utf-8")
    """
)

# A nondeterministic pipeline: the table embeds a fresh random token each run.
_PIPELINE_NONDET = textwrap.dedent(
    """\
    import json, os, pathlib
    rows = pathlib.Path("raw/input.csv").read_text(encoding="utf-8").strip().splitlines()[1:]
    vals = [float(x) for x in rows]
    pathlib.Path("cache").mkdir(exist_ok=True)
    pathlib.Path("cache/clean.csv").write_text(
        "value\\n" + "".join(f"{v}\\n" for v in vals), encoding="utf-8")
    mean = sum(vals) / len(vals)
    pathlib.Path("paper/tables").mkdir(parents=True, exist_ok=True)
    pathlib.Path("paper/numbers.json").write_text(json.dumps({"mean": mean}), encoding="utf-8")
    pathlib.Path("paper/tables/t1.tex").write_text(
        f"mean {mean} run {os.urandom(4).hex()}\\n", encoding="utf-8")
    """
)


def _pipeline_cmd() -> str:
    exe = sys.executable.replace("\\", "/")
    return f'"{exe}" code/pipeline.py'


def _make_raw_config(project_root: pathlib.Path, command: str | None = None) -> Config:
    return Config(
        project_root=str(project_root),
        manuscript="paper/main.tex",
        tables_dir="paper/tables",
        numbers_artifact="paper/numbers.json",
        partitions=Partitions(
            code=["code/**/*.py"],
            snapshot=["cache/*.csv"],
            output=["paper/tables/**/*.tex", "paper/numbers.json"],
            prose=["paper/main.tex"],
            raw=["raw/**"],
        ),
        determinism={"seed_env": {"PYTHONHASHSEED": "0"}},
        tolerance=Tolerance(display_precision=True, relative=1e-6),
        snapshot_from_raw=True,
        raw_rebuild_command=command if command is not None else _pipeline_cmd(),
        raw_rebuild_timeout=300,
    )


def _build_raw_project(root: pathlib.Path, pipeline: str = _PIPELINE) -> None:
    """Committed tree whose artifacts MATCH what the pipeline regenerates."""
    (root / "raw").mkdir(parents=True, exist_ok=True)
    (root / "code").mkdir(parents=True, exist_ok=True)
    (root / "cache").mkdir(parents=True, exist_ok=True)
    (root / "paper" / "tables").mkdir(parents=True, exist_ok=True)
    (root / "raw" / "input.csv").write_text("value\n1\n2\n3\n", encoding="utf-8")
    (root / "code" / "pipeline.py").write_text(pipeline, encoding="utf-8")
    (root / "cache" / "clean.csv").write_text(
        "value\n1.0\n2.0\n3.0\n", encoding="utf-8")
    (root / "paper" / "numbers.json").write_text(
        json.dumps({"mean": 2.0}), encoding="utf-8")
    (root / "paper" / "tables" / "t1.tex").write_text("mean 2.0\n", encoding="utf-8")
    (root / "paper" / "main.tex").write_text("Plain prose, no macros.\n", encoding="utf-8")


def _results_by_id(results) -> dict:
    return {r.check_id: r for r in results}


# --------------------------------------------------------------------------- #
# Partition rules
# --------------------------------------------------------------------------- #

def test_raw_partition_classifies_highest_priority(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    classifier = workspace._PartitionClassifier(cfg)
    assert classifier.partition_of("raw/input.csv") == "raw"
    assert classifier.partition_of("cache/clean.csv") == "snapshot"


def test_raw_change_forces_reexec(tmp_path):
    inc = tmp_path / "inc"
    cand = tmp_path / "cand"
    _build_raw_project(inc)
    workspace._copy_tree(inc, cand)
    cfg = _make_raw_config(inc)
    (cand / "raw" / "input.csv").write_text("value\n4\n5\n6\n", encoding="utf-8")
    changed = reexec.changed_partitions(inc, cand, cfg)
    assert changed == {"raw"}
    assert reexec.needs_reexec(changed, inc, cfg) is True


def test_raw_edit_is_a_diff_violation(tmp_path):
    inc = tmp_path / "inc"
    cand = tmp_path / "cand"
    _build_raw_project(inc)
    workspace._copy_tree(inc, cand)
    cfg = _make_raw_config(inc)
    (cand / "raw" / "input.csv").write_text("value\n9\n", encoding="utf-8")
    violations = workspace.assert_diff_allowed(inc, cand, ["code", "output", "prose"], cfg)
    assert any("raw inputs are read-only" in v for v in violations)


def test_raw_provenance_tracks_raw_content(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    h1 = reexec.raw_provenance(cfg)
    assert h1 == reexec.raw_provenance(cfg)          # deterministic
    assert h1 != reexec.snapshot_provenance(cfg)     # distinct domains
    (proj / "raw" / "input.csv").write_text("value\n7\n8\n", encoding="utf-8")
    assert reexec.raw_provenance(cfg) != h1
    # Snapshot provenance is unaffected by a raw-only change.
    assert reexec.snapshot_provenance(cfg) == reexec.snapshot_provenance(cfg)


# --------------------------------------------------------------------------- #
# Config loading / validation / required-checks gate
# --------------------------------------------------------------------------- #

def _write_cfg(tmp_path, body: dict) -> pathlib.Path:
    p = tmp_path / "aer.config.json"
    p.write_text(json.dumps(body), encoding="utf-8")
    return p


def _base_cfg_dict(tmp_path) -> dict:
    return {
        "project_root": str(tmp_path),
        "artifact": {
            "manuscript": "paper/main.tex",
            "tables_dir": "paper/tables",
            "numbers_artifact": "paper/numbers.json",
            "partitions": {
                "code": ["code/**/*.py"],
                "snapshot": ["cache/*.csv"],
                "output": ["paper/tables/**/*.tex", "paper/numbers.json"],
                "prose": ["paper/main.tex"],
                "raw": ["raw/**"],
            },
        },
        "rebuild": {"from_raw_command": "python code/pipeline.py"},
        "snapshot_from_raw": True,
    }


def test_load_raw_mode_requires_raw_partition(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["artifact"]["partitions"]["raw"] = []
    with pytest.raises(config_mod.ConfigError, match="partitions.raw"):
        config_mod.load(_write_cfg(tmp_path, body))


def test_load_raw_mode_requires_command(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["rebuild"] = {}
    with pytest.raises(config_mod.ConfigError, match="from_raw_command"):
        config_mod.load(_write_cfg(tmp_path, body))


def test_load_raw_mode_auto_requires_identity_check(tmp_path):
    cfg = config_mod.load(_write_cfg(tmp_path, _base_cfg_dict(tmp_path)))
    assert cfg.snapshot_from_raw is True
    assert cfg.raw_rebuild_command == "python code/pipeline.py"
    assert "builtin.raw_table_identity" in cfg.required_checks
    # The default crux is still present.
    assert "builtin.table_source_agreement" in cfg.required_checks


def test_load_raw_mode_appends_to_explicit_required_checks(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["required_checks"] = ["builtin.table_source_agreement"]
    cfg = config_mod.load(_write_cfg(tmp_path, body))
    assert "builtin.raw_table_identity" in cfg.required_checks


def test_load_raw_mode_respects_explicit_disable(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["battery"] = {"builtin": {"builtin.raw_table_identity": {"enabled": False}}}
    cfg = config_mod.load(_write_cfg(tmp_path, body))
    assert "builtin.raw_table_identity" not in cfg.required_checks


def test_load_off_mode_unchanged(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["snapshot_from_raw"] = False
    body["rebuild"] = {}
    body["artifact"]["partitions"]["raw"] = []
    cfg = config_mod.load(_write_cfg(tmp_path, body))
    assert cfg.snapshot_from_raw is False
    assert cfg.required_checks == ["builtin.table_source_agreement"]


# --------------------------------------------------------------------------- #
# Check declaration (battery composition)
# --------------------------------------------------------------------------- #

def test_raw_checks_declared_only_in_raw_mode(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)

    cfg_on = _make_raw_config(proj)
    ids_on = {s.id for s in reproduction.get_checks(cfg_on)}
    assert set(reproduction.RAW_CHECK_IDS) <= ids_on
    # No snapshot-forward rebuild configured -> snapshot trio not declared.
    assert not (set(reproduction.REPRODUCTION_CHECK_IDS) & ids_on)

    cfg_both = _make_raw_config(proj)
    cfg_both.rebuild_command = "python code/pipeline.py"
    ids_both = {s.id for s in reproduction.get_checks(cfg_both)}
    assert set(reproduction.RAW_CHECK_IDS) <= ids_both
    assert set(reproduction.REPRODUCTION_CHECK_IDS) <= ids_both

    cfg_off = _make_raw_config(proj)
    cfg_off.snapshot_from_raw = False
    ids_off = {s.id for s in reproduction.get_checks(cfg_off)}
    assert ids_off == set(reproduction.REPRODUCTION_CHECK_IDS)


# --------------------------------------------------------------------------- #
# rebuild_from_raw_and_compare
# --------------------------------------------------------------------------- #

def test_from_raw_happy_path_all_pass(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    assert res[reexec.CHECK_RAW_TABLE_IDENTITY].status is CheckStatus.PASS
    assert res[reexec.CHECK_RAW_NUMBERS].status is CheckStatus.PASS
    assert res[reexec.CHECK_RAW_DETERMINISM].status is CheckStatus.PASS


def test_from_raw_doctored_table_fails_identity(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    # Hand-edit the committed fragment: the pipeline regenerates 2.0.
    (proj / "paper" / "tables" / "t1.tex").write_text("mean 2.1\n", encoding="utf-8")
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    identity = res[reexec.CHECK_RAW_TABLE_IDENTITY]
    assert identity.status is CheckStatus.FAIL
    divs = identity.evidence.extra["divergences"]
    assert any(d["file"].endswith("t1.tex") and d["reason"] == "CONTENT_DIFFERS"
               for d in divs)
    # The numbers artifact still agrees (it was not doctored).
    assert res[reexec.CHECK_RAW_NUMBERS].status is CheckStatus.PASS


def test_from_raw_doctored_numbers_fails_agreement(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    (proj / "paper" / "numbers.json").write_text(
        json.dumps({"mean": 2.5}), encoding="utf-8")
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    assert res[reexec.CHECK_RAW_NUMBERS].status is CheckStatus.FAIL
    # The fragment itself still matches byte-for-byte.
    assert res[reexec.CHECK_RAW_TABLE_IDENTITY].status is CheckStatus.PASS


def test_from_raw_missing_regenerated_file_fails_identity(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    # A committed fragment the pipeline never produces.
    (proj / "paper" / "tables" / "t2.tex").write_text("orphan\n", encoding="utf-8")
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    identity = res[reexec.CHECK_RAW_TABLE_IDENTITY]
    assert identity.status is CheckStatus.FAIL
    assert any(d["reason"] == "MISSING_REGENERATED"
               for d in identity.evidence.extra["divergences"])


def test_from_raw_hidden_snapshot_dependence_is_infra(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj, pipeline=_PIPELINE_HIDDEN_DEP)
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    for cid in (reexec.CHECK_RAW_TABLE_IDENTITY, reexec.CHECK_RAW_NUMBERS,
                reexec.CHECK_RAW_DETERMINISM):
        assert res[cid].status is CheckStatus.INFRASTRUCTURE_ERROR
        assert "raw inputs alone" in res[cid].message


def test_from_raw_nondeterministic_pipeline_fails_determinism(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj, pipeline=_PIPELINE_NONDET)
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    assert res[reexec.CHECK_RAW_DETERMINISM].status is CheckStatus.FAIL
    # An identity difference observed under unstable runs is drift, not a red.
    assert res[reexec.CHECK_RAW_TABLE_IDENTITY].status is CheckStatus.CHECK_ERROR


def test_from_raw_no_raw_files_is_infra(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    (proj / "raw" / "input.csv").unlink()
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    for r in res.values():
        assert r.status is CheckStatus.INFRASTRUCTURE_ERROR


def test_from_raw_no_command_is_infra(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj, command="")
    cfg.raw_rebuild_command = None
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    for r in res.values():
        assert r.status is CheckStatus.INFRASTRUCTURE_ERROR


def test_from_raw_disabled_returns_nothing(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    cfg.snapshot_from_raw = False
    view = workspace.view(proj, cfg)
    assert reexec.rebuild_from_raw_and_compare(view, cfg) == []


def test_from_raw_crlf_committed_still_identical(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    # CRLF line endings and trailing whitespace are normalized away.
    (proj / "paper" / "tables" / "t1.tex").write_bytes(b"mean 2.0  \r\n")
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    assert res[reexec.CHECK_RAW_TABLE_IDENTITY].status is CheckStatus.PASS


def test_run_all_reexec_merges_tiers(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    view = workspace.view(proj, cfg)
    # Raw-only project: exactly the raw trio, no snapshot trio (and no infra
    # error for the unconfigured snapshot rebuild).
    res = reexec.run_all_reexec(view, cfg)
    assert set(res) == set(reproduction.RAW_CHECK_IDS)


# --------------------------------------------------------------------------- #
# Purge hardening (Codex audit findings 1-2)
# --------------------------------------------------------------------------- #

def test_purge_expands_directory_only_globs(tmp_path):
    """Audit finding 1 regression: a directory-only snapshot glob ("cache"
    instead of "cache/**") must still purge the files beneath it, so a
    hidden-dependency pipeline crashes instead of passing vacuously."""
    proj = tmp_path / "proj"
    _build_raw_project(proj, pipeline=_PIPELINE_HIDDEN_DEP)
    cfg = _make_raw_config(proj)
    cfg.partitions.snapshot = ["cache"]          # directory-only glob
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    for r in res.values():
        assert r.status is CheckStatus.INFRASTRUCTURE_ERROR
        assert "raw inputs alone" in r.message


def test_purge_includes_protected_paths(tmp_path):
    """A cached intermediate matched only by protected_paths is purged too."""
    pipeline = _PIPELINE_HIDDEN_DEP.replace("cache/clean.csv", "cache2/inter.csv")
    proj = tmp_path / "proj"
    _build_raw_project(proj, pipeline=pipeline)
    (proj / "cache2").mkdir()
    (proj / "cache2" / "inter.csv").write_text("value\n1\n2\n3\n", encoding="utf-8")
    cfg = _make_raw_config(proj)
    cfg.protected_paths = ["cache2/**"]
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    for r in res.values():
        assert r.status is CheckStatus.INFRASTRUCTURE_ERROR


def test_purge_never_deletes_outside_scratch(tmp_path):
    """Audit finding 2 regression: an absolute or escaping numbers_artifact
    path must never be deleted from outside the isolated copy."""
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    scratch = tmp_path / "scratch"
    workspace._copy_tree(proj, scratch)

    cfg_abs = _make_raw_config(proj)
    cfg_abs.numbers_artifact = str(outside)
    reexec._purge_committed_intermediates(scratch, cfg_abs)
    assert outside.exists()

    workspace._rmtree(scratch)
    workspace._copy_tree(proj, scratch)
    cfg_rel = _make_raw_config(proj)
    cfg_rel.numbers_artifact = "../outside.json"
    reexec._purge_committed_intermediates(scratch, cfg_rel)
    assert outside.exists()


def test_load_rejects_traversal_numbers_artifact(tmp_path):
    for bad in ("../outside.json", "/abs/numbers.json", "C:/abs/numbers.json"):
        body = _base_cfg_dict(tmp_path)
        body["artifact"]["numbers_artifact"] = bad
        with pytest.raises(config_mod.ConfigError, match="numbers_artifact"):
            config_mod.load(_write_cfg(tmp_path, body))


# --------------------------------------------------------------------------- #
# Windows argv support (Codex audit finding 3)
# --------------------------------------------------------------------------- #

def test_from_raw_argv_happy_path(tmp_path):
    """An explicit argv list (with a native backslash interpreter path on
    Windows) runs without POSIX shlex mangling."""
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    cfg.raw_rebuild_command = None
    cfg.raw_rebuild_argv = [sys.executable, "code/pipeline.py"]
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    assert res[reexec.CHECK_RAW_TABLE_IDENTITY].status is CheckStatus.PASS
    assert res[reexec.CHECK_RAW_NUMBERS].status is CheckStatus.PASS
    assert res[reexec.CHECK_RAW_DETERMINISM].status is CheckStatus.PASS


def test_load_parses_from_raw_argv(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["rebuild"] = {"from_raw_argv": ["python", "code/pipeline.py"]}
    cfg = config_mod.load(_write_cfg(tmp_path, body))
    assert cfg.raw_rebuild_argv == ["python", "code/pipeline.py"]
    assert cfg.raw_rebuild_command is None


def test_load_rejects_bad_argv(tmp_path):
    body = _base_cfg_dict(tmp_path)
    body["rebuild"] = {"from_raw_argv": "python code/pipeline.py"}
    with pytest.raises(config_mod.ConfigError, match="from_raw_argv"):
        config_mod.load(_write_cfg(tmp_path, body))


# --------------------------------------------------------------------------- #
# Cleanup robustness (Codex audit finding 4)
# --------------------------------------------------------------------------- #

def test_scratch_cleanup_failure_is_swallowed(tmp_path, monkeypatch):
    """A transient lock during scratch removal must not raise out of the
    re-execution contract; the run still returns its three results."""
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    cfg = _make_raw_config(proj)
    real_rmtree = workspace._rmtree

    def flaky_rmtree(p):
        existed = pathlib.Path(p).exists()
        real_rmtree(p)
        if existed and ".rawexec_" in str(p):
            raise OSError("simulated transient lock")

    monkeypatch.setattr(workspace, "_rmtree", flaky_rmtree)
    view = workspace.view(proj, cfg)
    res = _results_by_id(reexec.rebuild_from_raw_and_compare(view, cfg))
    assert res[reexec.CHECK_RAW_TABLE_IDENTITY].status is CheckStatus.PASS
    assert res[reexec.CHECK_RAW_DETERMINISM].status is CheckStatus.PASS


# --------------------------------------------------------------------------- #
# Strict lint gate in raw mode (Codex audit finding 1, coverage leg)
# --------------------------------------------------------------------------- #

def test_raw_lint_blockers_flags_unclassified_files(tmp_path):
    proj = tmp_path / "proj"
    _build_raw_project(proj)
    (proj / "notes.txt").write_text("stale intermediate?\n", encoding="utf-8")
    cfg = _make_raw_config(proj)
    warnings = config_mod.lint_partitions(cfg)
    blockers = config_mod.raw_lint_blockers(cfg, warnings)
    assert blockers and all("unclassified file" in b for b in blockers)

    cfg_off = _make_raw_config(proj)
    cfg_off.snapshot_from_raw = False
    assert config_mod.raw_lint_blockers(cfg_off, warnings) == []
