"""Tests for reexec.py (partition change classification, fail-safe reexec
trigger, snapshot provenance, deterministic rebuild-and-compare)."""

from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import pytest

from contracts import CheckStatus, Config, Partitions, Tolerance, Tier
import reexec
import workspace


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

def _make_config(project_root: pathlib.Path, rebuild_command=None, numbers="paper/numbers.json"):
    return Config(
        project_root=str(project_root),
        manuscript="paper/main.tex",
        tables_dir="paper/tables",
        numbers_artifact=numbers,
        partitions=Partitions(
            code=["code/**/*.py"],
            snapshot=["cache/*.parquet"],
            output=["paper/tables/**/*.tex", "paper/numbers.json"],
            prose=["paper/main.tex", "paper/sections/**/*.tex"],
        ),
        protected_paths=["cache/**"],
        rebuild_command=rebuild_command,
        determinism={"omp_num_threads": 1, "seed_env": {"PYTHONHASHSEED": "0"}},
        tolerance=Tolerance(display_precision=True, relative=1e-6),
    )


def _build_project(root: pathlib.Path) -> None:
    (root / "code").mkdir(parents=True, exist_ok=True)
    (root / "cache").mkdir(parents=True, exist_ok=True)
    (root / "paper" / "tables").mkdir(parents=True, exist_ok=True)
    (root / "paper" / "sections").mkdir(parents=True, exist_ok=True)
    (root / "code" / "make_tables.py").write_text("print('x')\n", encoding="utf-8")
    (root / "cache" / "cleaned.parquet").write_bytes(b"SNAP")
    (root / "paper" / "tables" / "t1.tex").write_text("v 1.234\n", encoding="utf-8")
    (root / "paper" / "numbers.json").write_text(
        json.dumps({"coef": 1.234, "r2": 0.5}), encoding="utf-8"
    )
    (root / "paper" / "main.tex").write_text("Plain prose, no macros.\n", encoding="utf-8")


def _copy(src: pathlib.Path, dst: pathlib.Path) -> None:
    workspace._copy_tree(src, dst)


# --------------------------------------------------------------------------- #
# changed_partitions
# --------------------------------------------------------------------------- #

def test_changed_partitions_classifies_each_change(tmp_path):
    inc = tmp_path / "inc"
    cand = tmp_path / "cand"
    _build_project(inc)
    _copy(inc, cand)
    cfg = _make_config(inc)

    # No change yet.
    assert reexec.changed_partitions(inc, cand, cfg) == set()

    # Prose change.
    (cand / "paper" / "main.tex").write_text("Plain prose edited.\n", encoding="utf-8")
    assert reexec.changed_partitions(inc, cand, cfg) == {"prose"}

    # Plus a code change.
    (cand / "code" / "make_tables.py").write_text("print('y')\n", encoding="utf-8")
    assert reexec.changed_partitions(inc, cand, cfg) == {"prose", "code"}


def test_changed_partitions_unknown_file_is_code(tmp_path):
    inc = tmp_path / "inc"
    cand = tmp_path / "cand"
    _build_project(inc)
    _copy(inc, cand)
    cfg = _make_config(inc)

    # A file matching no partition glob -> classified as code (conservative).
    (cand / "README.md").write_text("hello\n", encoding="utf-8")
    assert reexec.changed_partitions(inc, cand, cfg) == {"code"}


# --------------------------------------------------------------------------- #
# needs_reexec  (fail-safe)
# --------------------------------------------------------------------------- #

def test_needs_reexec_prose_only_no_macro_is_false(tmp_path):
    inc = tmp_path / "inc"
    _build_project(inc)
    cfg = _make_config(inc)
    # main.tex has no numeric macros -> prose-only change does NOT need reexec.
    assert reexec.needs_reexec({"prose"}, inc, cfg) is False


def test_needs_reexec_prose_with_numeric_macro_is_true(tmp_path):
    inc = tmp_path / "inc"
    _build_project(inc)
    # Inject a generated numeric macro into a prose file.
    (inc / "paper" / "main.tex").write_text(
        "Text \\newcommand{\\coefX}{1.234} more text.\n", encoding="utf-8"
    )
    cfg = _make_config(inc)
    assert reexec.needs_reexec({"prose"}, inc, cfg) is True


def test_needs_reexec_code_change_is_true(tmp_path):
    inc = tmp_path / "inc"
    _build_project(inc)
    cfg = _make_config(inc)
    assert reexec.needs_reexec({"code"}, inc, cfg) is True
    assert reexec.needs_reexec({"prose", "code"}, inc, cfg) is True
    assert reexec.needs_reexec({"output"}, inc, cfg) is True
    assert reexec.needs_reexec({"snapshot"}, inc, cfg) is True


def test_needs_reexec_empty_change_is_false(tmp_path):
    inc = tmp_path / "inc"
    _build_project(inc)
    cfg = _make_config(inc)
    assert reexec.needs_reexec(set(), inc, cfg) is False


def test_prose_has_numeric_macro_variants():
    assert reexec.prose_has_numeric_macro("\\newcommand{\\a}{0.51}") is True
    assert reexec.prose_has_numeric_macro("\\def\\b{42}") is True
    assert reexec.prose_has_numeric_macro("\\newcommand{\\c}{\\num{1.5}}") is True
    assert reexec.prose_has_numeric_macro("\\newcommand{\\d}{$-3.2$}") is True
    assert reexec.prose_has_numeric_macro("\\newcommand{\\pct}{12.3\\%}") is True
    # A macro whose body is text is NOT a generated numeric macro.
    assert reexec.prose_has_numeric_macro("\\newcommand{\\title}{Our Paper}") is False
    # A commented-out definition does not count.
    assert reexec.prose_has_numeric_macro("% \\newcommand{\\a}{0.51}") is False
    # No macros at all.
    assert reexec.prose_has_numeric_macro("Just prose with 1.234 in it.") is False


# --------------------------------------------------------------------------- #
# snapshot_provenance
# --------------------------------------------------------------------------- #

def test_snapshot_provenance_changes_with_content(tmp_path):
    proj = tmp_path / "proj"
    _build_project(proj)
    cfg = _make_config(proj)

    h1 = reexec.snapshot_provenance(cfg)
    h2 = reexec.snapshot_provenance(cfg)
    assert h1 == h2  # deterministic, no wall-clock

    # Mutating the snapshot changes the provenance hash.
    (proj / "cache" / "cleaned.parquet").write_bytes(b"DIFFERENT")
    h3 = reexec.snapshot_provenance(cfg)
    assert h3 != h1

    # Editing a non-snapshot file does NOT change snapshot provenance.
    (proj / "paper" / "main.tex").write_text("changed prose\n", encoding="utf-8")
    h4 = reexec.snapshot_provenance(cfg)
    assert h4 == h3


# --------------------------------------------------------------------------- #
# rebuild_and_compare
# --------------------------------------------------------------------------- #

# A rebuild script that regenerates numbers.json by reading the snapshot.
# It writes coef/r2 that MATCH the committed numbers.json -> reproduction PASS.
_REBUILD_MATCHING = (
    "import json, pathlib;"
    "p = pathlib.Path('paper/numbers.json');"
    "p.write_text(json.dumps({'coef': 1.234, 'r2': 0.5}));"
    "t = pathlib.Path('paper/tables/t1.tex');"
    "t.write_text('v 1.234\\n')"
)

# A rebuild that regenerates a DIFFERENT, stable coefficient -> reproduction FAIL.
_REBUILD_MISMATCH = (
    "import json, pathlib;"
    "p = pathlib.Path('paper/numbers.json');"
    "p.write_text(json.dumps({'coef': 9.999, 'r2': 0.5}));"
    "t = pathlib.Path('paper/tables/t1.tex');"
    "t.write_text('v 9.999\\n')"
)


def _python_c(code: str) -> str:
    # Use the running interpreter so the test is hermetic on Windows/3.14.
    exe = sys.executable.replace("\\", "/")
    # shlex (posix) parses the command; quote the code body.
    return f'"{exe}" -c "{code}"'


def test_rebuild_and_compare_pass_when_matching(tmp_path):
    proj = tmp_path / "proj"
    _build_project(proj)
    cfg = _make_config(proj, rebuild_command=_python_c(_REBUILD_MATCHING))
    v = workspace.view(proj, cfg)

    results = reexec.rebuild_and_compare(v, cfg)
    by_id = {r.check_id: r for r in results}

    assert set(by_id) == {
        "builtin.reproducibility_tolerance",
        "builtin.no_divergence",
        "builtin.determinism",
    }
    assert by_id["builtin.reproducibility_tolerance"].status is CheckStatus.PASS, \
        by_id["builtin.reproducibility_tolerance"].message
    assert by_id["builtin.no_divergence"].status is CheckStatus.PASS, \
        by_id["builtin.no_divergence"].message
    assert by_id["builtin.determinism"].status is CheckStatus.PASS
    assert all(r.tier is Tier.REEXEC for r in results)


def test_rebuild_and_compare_fail_when_committed_differs(tmp_path):
    proj = tmp_path / "proj"
    _build_project(proj)
    # Committed numbers.json says coef 1.234; rebuild regenerates 9.999 stably.
    cfg = _make_config(proj, rebuild_command=_python_c(_REBUILD_MISMATCH))
    v = workspace.view(proj, cfg)

    results = reexec.rebuild_and_compare(v, cfg)
    by_id = {r.check_id: r for r in results}

    # Stable beyond-tolerance difference -> FAIL on reproducibility.
    assert by_id["builtin.reproducibility_tolerance"].status is CheckStatus.FAIL, \
        by_id["builtin.reproducibility_tolerance"].message
    # Determinism still holds (two rebuilds agree with each other).
    assert by_id["builtin.determinism"].status is CheckStatus.PASS
    # The committed table/numbers diverge from regenerated -> no_divergence FAIL.
    assert by_id["builtin.no_divergence"].status is CheckStatus.FAIL


def test_rebuild_and_compare_infra_when_no_command(tmp_path):
    proj = tmp_path / "proj"
    _build_project(proj)
    cfg = _make_config(proj, rebuild_command=None)  # nothing to run
    v = workspace.view(proj, cfg)

    results = reexec.rebuild_and_compare(v, cfg)
    assert {r.check_id for r in results} == {
        "builtin.reproducibility_tolerance",
        "builtin.no_divergence",
        "builtin.determinism",
    }
    assert all(r.status is CheckStatus.INFRASTRUCTURE_ERROR for r in results)


def test_rebuild_and_compare_infra_on_nonzero_exit(tmp_path):
    proj = tmp_path / "proj"
    _build_project(proj)
    cfg = _make_config(proj, rebuild_command=_python_c("import sys; sys.exit(3)"))
    v = workspace.view(proj, cfg)
    results = reexec.rebuild_and_compare(v, cfg)
    assert all(r.status is CheckStatus.INFRASTRUCTURE_ERROR for r in results)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
