"""Tests for workspace.py (run layout, env scrub, secret scan, diff discipline)."""

from __future__ import annotations

import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import pytest

from contracts import Config, Partitions, Tolerance
import workspace


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

def _make_config(project_root: pathlib.Path, **overrides) -> Config:
    cfg = Config(
        project_root=str(project_root),
        manuscript="paper/main.tex",
        tables_dir="paper/tables",
        numbers_artifact="paper/numbers.json",
        partitions=Partitions(
            code=["code/**/*.py"],
            snapshot=["cache/*.parquet", "cache/estimates/*.pkl"],
            output=["paper/tables/**/*.tex", "paper/numbers.json"],
            prose=["paper/main.tex", "paper/sections/**/*.tex"],
        ),
        protected_paths=["cache/**"],
        rebuild_command="python code/make_tables.py",
        determinism={"omp_num_threads": 1, "seed_env": {"PYTHONHASHSEED": "0"}, "locale": "C"},
        tolerance=Tolerance(display_precision=True, relative=1e-6),
        diff_budget_lines=50,
    )
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


def _build_project(root: pathlib.Path) -> None:
    """Create a small but representative project tree under ``root``."""
    (root / "code").mkdir(parents=True, exist_ok=True)
    (root / "cache" / "estimates").mkdir(parents=True, exist_ok=True)
    (root / "paper" / "tables").mkdir(parents=True, exist_ok=True)
    (root / "paper" / "sections").mkdir(parents=True, exist_ok=True)

    (root / "code" / "make_tables.py").write_text(
        "print('build')\n", encoding="utf-8"
    )
    (root / "cache" / "cleaned.parquet").write_bytes(b"PARQUET-SNAPSHOT-BYTES")
    (root / "cache" / "estimates" / "model.pkl").write_bytes(b"PICKLE")
    (root / "paper" / "tables" / "t1.tex").write_text(
        "coef & 1.234 \\\\\n", encoding="utf-8"
    )
    (root / "paper" / "numbers.json").write_text(
        json.dumps({"coef_x": 1.234, "r2": 0.5}), encoding="utf-8"
    )
    (root / "paper" / "main.tex").write_text(
        "The coefficient is 1.234 with R^2 0.5.\n", encoding="utf-8"
    )
    (root / "paper" / "sections" / "intro.tex").write_text(
        "Introduction text.\n", encoding="utf-8"
    )


# --------------------------------------------------------------------------- #
# prepare_run
# --------------------------------------------------------------------------- #

def test_prepare_run_creates_layout_and_copies_incumbent(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)

    run = workspace.prepare_run(cfg)
    try:
        # All four working dirs exist.
        assert run.incumbent.is_dir()
        assert run.sealed.is_dir()
        assert run.artifacts.is_dir()
        assert run.judge_scratch.is_dir()

        # Incumbent is a faithful copy of the project content.
        assert (run.incumbent / "paper" / "main.tex").is_file()
        assert (run.incumbent / "cache" / "cleaned.parquet").read_bytes() == b"PARQUET-SNAPSHOT-BYTES"
        nums = json.loads((run.incumbent / "paper" / "numbers.json").read_text(encoding="utf-8"))
        assert nums["coef_x"] == 1.234

        # tmp_path is NOT under Dropbox -> run root nests under the project.
        assert run.run_root.parent.resolve() == project.resolve() or \
            run.run_root.resolve().is_relative_to(project.resolve())
    finally:
        workspace._rmtree(run.run_root)


def test_prepare_run_token_is_deterministic(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)

    t1 = workspace.run_token(cfg)
    t2 = workspace.run_token(cfg)
    assert t1 == t2
    assert len(t1) == 16
    # No wall-clock: two prepare_run calls land on the SAME run root.
    run_a = workspace.prepare_run(cfg)
    run_b = workspace.prepare_run(cfg)
    try:
        assert run_a.run_root == run_b.run_root
    finally:
        workspace._rmtree(run_a.run_root)


def test_prepare_run_dropbox_path_goes_local(tmp_path, monkeypatch):
    # Simulate a project under a Dropbox path by routing the cloud-sync check and
    # the local temp base into tmp_path so the test stays hermetic.
    fake_project = tmp_path / "Dropbox" / "proj"
    _build_project(fake_project)
    cfg = _make_config(fake_project)

    local_base = tmp_path / "LocalTemp"
    monkeypatch.setattr(workspace, "LOCAL_TEMP_BASE", local_base)

    run = workspace.prepare_run(cfg)
    try:
        # Run root must be under the local temp base, NOT under Dropbox.
        assert run.run_root.resolve().is_relative_to(local_base.resolve())
        assert "Dropbox" not in [p.casefold() for p in run.run_root.resolve().parts]
        assert run.run_root.name.startswith("aer_")
        assert (run.incumbent / "paper" / "main.tex").is_file()
    finally:
        workspace._rmtree(run.run_root)


# --------------------------------------------------------------------------- #
# make_candidate / promote / discard
# --------------------------------------------------------------------------- #

def test_make_candidate_promote_discard(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)
    run = workspace.prepare_run(cfg)
    try:
        cand = workspace.make_candidate(run)
        assert cand == run.candidate
        assert (cand / "paper" / "main.tex").is_file()

        # Edit the candidate, then promote -> incumbent reflects the edit.
        (cand / "paper" / "main.tex").write_text("EDITED\n", encoding="utf-8")
        workspace.promote(run)
        assert (run.incumbent / "paper" / "main.tex").read_text(encoding="utf-8") == "EDITED\n"
        assert not run.candidate.exists()

        # A fresh candidate then discarded leaves incumbent unchanged.
        workspace.make_candidate(run)
        (run.candidate / "paper" / "main.tex").write_text("THROWAWAY\n", encoding="utf-8")
        workspace.discard_candidate(run)
        assert not run.candidate.exists()
        assert (run.incumbent / "paper" / "main.tex").read_text(encoding="utf-8") == "EDITED\n"
    finally:
        workspace._rmtree(run.run_root)


# --------------------------------------------------------------------------- #
# ArtifactView
# --------------------------------------------------------------------------- #

def test_artifact_view_read_files_numbers(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)
    v = workspace.view(project, cfg)

    assert "coefficient is 1.234" in v.read("paper/main.tex")
    assert v.read("does/not/exist.tex") == ""

    prose = {p.name for p in v.files("prose")}
    assert "main.tex" in prose and "intro.tex" in prose

    snap = {p.name for p in v.files("snapshot")}
    assert "cleaned.parquet" in snap and "model.pkl" in snap

    nums = v.numbers()
    assert nums["coef_x"] == 1.234 and nums["r2"] == 0.5


def test_artifact_view_numbers_absent_returns_empty(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    (project / "paper" / "numbers.json").unlink()
    cfg = _make_config(project)
    v = workspace.view(project, cfg)
    assert v.numbers() == {}


# --------------------------------------------------------------------------- #
# scrub_env
# --------------------------------------------------------------------------- #

def test_scrub_env_strips_secrets_and_sets_determinism():
    base = {
        "ANTHROPIC_API_KEY": "sk-ant-XXXXXXXXXXXXXXXXXXXX",
        "OPENAI_API_KEY": "sk-XXXXXXXXXXXXXXXXXXXX",
        "MY_SECRET_TOKEN": "deadbeef",
        "DB_PASSWORD": "hunter2",
        "AWS_CREDENTIAL_FILE": "x",
        "PATH": "/usr/bin",
        "HOME": "/home/u",
    }
    cfg = Config(project_root=".", manuscript="m", tables_dir="t",
                 determinism={"omp_num_threads": 1})

    env = workspace.scrub_env(base=base, cfg=cfg)

    # Secrets gone.
    assert "ANTHROPIC_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "MY_SECRET_TOKEN" not in env
    assert "DB_PASSWORD" not in env
    assert "AWS_CREDENTIAL_FILE" not in env

    # Benign vars preserved.
    assert env["PATH"] == "/usr/bin"
    assert env["HOME"] == "/home/u"

    # Determinism set.
    assert env["OMP_NUM_THREADS"] == "1"
    assert env["OPENBLAS_NUM_THREADS"] == "1"
    assert env["MKL_NUM_THREADS"] == "1"
    assert env["PYTHONHASHSEED"] == "0"
    assert env["LC_ALL"] == "C"

    # Original mapping not mutated.
    assert "ANTHROPIC_API_KEY" in base


def test_scrub_env_cfg_overrides_thread_count_and_locale():
    cfg = Config(
        project_root=".", manuscript="m", tables_dir="t",
        determinism={"omp_num_threads": 4, "locale": "en_US.UTF-8",
                     "seed_env": {"PYTHONHASHSEED": "7", "MY_SEED": "42"}},
    )
    env = workspace.scrub_env(base={"PATH": "x"}, cfg=cfg)
    assert env["OMP_NUM_THREADS"] == "4"
    assert env["MKL_NUM_THREADS"] == "4"
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert env["LANG"] == "en_US.UTF-8"
    assert env["PYTHONHASHSEED"] == "7"
    assert env["MY_SEED"] == "42"


def test_scrub_env_default_base_is_process_env():
    # Should not raise and should still apply determinism defaults.
    env = workspace.scrub_env()
    assert env["OMP_NUM_THREADS"] == "1"
    assert "PYTHONHASHSEED" in env


# --------------------------------------------------------------------------- #
# secret_scan / redact_workspace
# --------------------------------------------------------------------------- #

def test_secret_scan_flags_filenames_and_contents(tmp_path):
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    (root / ".env").write_text("SECRET=topsecretvalue\n", encoding="utf-8")
    (root / "aws_credentials").write_text("nothing\n", encoding="utf-8")
    (root / "config.py").write_text(
        'API_KEY = "AKIAIOSFODNN7EXAMPLE"\n', encoding="utf-8"
    )
    (root / "key_blob.txt").write_text(
        "TOKEN=ABCDEFGHIJKLMNOPQRSTUVWX1234567890ABCD\n", encoding="utf-8"
    )
    (root / "sub" / "private.pem").write_text(
        "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    (root / "clean.py").write_text("x = 1\n", encoding="utf-8")

    findings = workspace.secret_scan(root)
    rels = {f["rel"] for f in findings}

    assert ".env" in rels                     # filename
    assert "aws_credentials" in rels          # filename (*credential*)
    assert "config.py" in rels                # content (AKIA)
    assert "key_blob.txt" in rels             # content (assigned secret)
    assert "sub/private.pem" in rels          # filename (*.pem)
    assert "clean.py" not in rels

    by_rel = {f["rel"]: f for f in findings}
    assert by_rel[".env"]["exclude"] is True
    assert by_rel["config.py"]["exclude"] is False


def test_redact_workspace_excludes_and_redacts(tmp_path):
    root = tmp_path / "proj"
    (root).mkdir(parents=True)
    (root / ".env").write_text("SECRET=topsecretvalue\n", encoding="utf-8")
    (root / "config.py").write_text(
        'KEY = "AKIAIOSFODNN7EXAMPLE"\nother = 1\n', encoding="utf-8"
    )
    (root / "clean.py").write_text("x = 1\n", encoding="utf-8")

    findings = workspace.secret_scan(root)
    dst = tmp_path / "redacted"
    workspace.redact_workspace(root, dst, findings)

    # Excluded filename is absent.
    assert not (dst / ".env").exists()
    # Clean file copied verbatim.
    assert (dst / "clean.py").read_text(encoding="utf-8") == "x = 1\n"
    # Content secret masked, surrounding code preserved.
    redacted = (dst / "config.py").read_text(encoding="utf-8")
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "REDACTED" in redacted
    assert "other = 1" in redacted


# --------------------------------------------------------------------------- #
# assert_diff_allowed
# --------------------------------------------------------------------------- #

def test_assert_diff_allowed_clean_prose_edit(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)
    run = workspace.prepare_run(cfg)
    try:
        workspace.make_candidate(run)
        # Small in-budget prose edit, prose is allowed -> no violations.
        (run.candidate / "paper" / "main.tex").write_text(
            "The coefficient is 1.234 with R^2 0.5. (clarified)\n", encoding="utf-8"
        )
        violations = workspace.assert_diff_allowed(
            run.incumbent, run.candidate, allowed_partitions=["prose"], cfg=cfg
        )
        assert violations == []
    finally:
        workspace._rmtree(run.run_root)


def test_assert_diff_allowed_flags_snapshot_edit(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)
    run = workspace.prepare_run(cfg)
    try:
        workspace.make_candidate(run)
        # Editing the read-only snapshot must be flagged even if we (wrongly)
        # listed snapshot as allowed.
        (run.candidate / "cache" / "cleaned.parquet").write_bytes(b"TAMPERED")
        violations = workspace.assert_diff_allowed(
            run.incumbent, run.candidate, allowed_partitions=["prose", "snapshot"], cfg=cfg
        )
        assert any("snapshot is read-only" in v for v in violations)
        # cache/** is also protected.
        assert any("protected path" in v for v in violations)
    finally:
        workspace._rmtree(run.run_root)


def test_assert_diff_allowed_flags_out_of_partition(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)
    run = workspace.prepare_run(cfg)
    try:
        workspace.make_candidate(run)
        # Editing code while only prose is allowed -> out-of-scope.
        (run.candidate / "code" / "make_tables.py").write_text(
            "print('build')\nprint('extra')\n", encoding="utf-8"
        )
        violations = workspace.assert_diff_allowed(
            run.incumbent, run.candidate, allowed_partitions=["prose"], cfg=cfg
        )
        assert any("out-of-scope edit" in v and "code" in v for v in violations)
    finally:
        workspace._rmtree(run.run_root)


def test_assert_diff_allowed_flags_over_budget(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project, diff_budget_lines=5)
    run = workspace.prepare_run(cfg)
    try:
        workspace.make_candidate(run)
        # Add many lines to an allowed prose file to blow the tiny budget.
        big = "\n".join(f"line {i}" for i in range(50)) + "\n"
        (run.candidate / "paper" / "sections" / "intro.tex").write_text(big, encoding="utf-8")
        violations = workspace.assert_diff_allowed(
            run.incumbent, run.candidate, allowed_partitions=["prose"], cfg=cfg
        )
        assert any("diff budget exceeded" in v for v in violations)
    finally:
        workspace._rmtree(run.run_root)


# --------------------------------------------------------------------------- #
# copy_back
# --------------------------------------------------------------------------- #

def test_copy_back_writes_bak_and_artifacts(tmp_path):
    project = tmp_path / "proj"
    _build_project(project)
    cfg = _make_config(project)
    run = workspace.prepare_run(cfg)
    try:
        # Mutate incumbent and drop an artifact.
        (run.incumbent / "paper" / "main.tex").write_text("FINAL TEXT\n", encoding="utf-8")
        (run.artifacts / "audit.json").write_text("{}", encoding="utf-8")

        out = tmp_path / "out"
        # Pre-existing file in out_dir to force a .bak.
        (out / "paper").mkdir(parents=True)
        (out / "paper" / "main.tex").write_text("OLD\n", encoding="utf-8")

        workspace.copy_back(run, cfg, str(out))

        assert (out / "paper" / "main.tex").read_text(encoding="utf-8") == "FINAL TEXT\n"
        assert (out / "paper" / "main.tex.bak").read_text(encoding="utf-8") == "OLD\n"
        assert (out / "aer_artifacts" / "audit.json").is_file()
    finally:
        workspace._rmtree(run.run_root)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
