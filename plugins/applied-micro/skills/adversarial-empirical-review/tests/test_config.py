"""Tests for config.py — loading, validation, the partition linter, and the
content-hash-scoped settled-decision helpers."""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import pytest  # noqa: E402

import config  # noqa: E402
from contracts import PanelKind  # noqa: E402


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

def _sample_config_dict(project_root: str) -> dict:
    """A config mirroring the spec §7 example, rooted at a real temp dir."""
    return {
        "project_root": project_root,
        "artifact": {
            "manuscript": "paper/main.tex",
            "tables_dir": "paper/tables",
            "numbers_artifact": "paper/numbers.json",
            "partitions": {
                "code": ["code/**/*.py", "code/**/*.do"],
                "snapshot": ["cache/cleaned.parquet", "cache/estimates/*.pkl"],
                "output": ["paper/tables/**/*.tex", "paper/numbers.json"],
                "prose": ["paper/main.tex", "paper/sections/**/*.tex"],
            },
            "protected_paths": ["cache/**"],
        },
        "rebuild": {
            "command": "python code/make_tables.py",
            "target": None,
            "working_dir": ".",
        },
        "determinism": {
            "omp_num_threads": 1,
            "seed_env": {"PYTHONHASHSEED": "0"},
            "locale": "C",
        },
        "tolerance": {"display_precision": True, "relative": 1e-6},
        "battery": {
            "builtin": {"manuscript_numbers_consistency": {"enabled": True}},
            "checks_dir": "checks/",
        },
        "loop": {
            "N": 6,
            "max_drafter_retries": 3,
            "diff_budget_lines": 200,
            "judge_panel": {
                "routine": "all_codex",
                "escalate_to": "cross_family",
                "size": 3,
                "supermajority": 2,
            },
        },
        "classifier": {"enabled": True},
        "escalation_classes": ["identification", "specification", "causal_overclaim"],
        "budget": {"wall_clock_min": 120, "preflight": True},
        "snapshot_from_raw": False,
    }


def _write_config(tmp_path: pathlib.Path, data: dict) -> pathlib.Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


# --------------------------------------------------------------------------- #
# load()
# --------------------------------------------------------------------------- #

def test_load_populates_config_and_panel_enums(tmp_path):
    data = _sample_config_dict(str(tmp_path))
    cfg_path = _write_config(tmp_path, data)

    cfg = config.load(cfg_path)

    # Required flattened fields.
    assert cfg.project_root == str(tmp_path)
    assert cfg.manuscript == "paper/main.tex"
    assert cfg.tables_dir == "paper/tables"
    assert cfg.numbers_artifact == "paper/numbers.json"

    # Partitions mapped into the dataclass.
    assert cfg.partitions.code == ["code/**/*.py", "code/**/*.do"]
    assert cfg.partitions.snapshot == ["cache/cleaned.parquet", "cache/estimates/*.pkl"]
    assert cfg.partitions.output == ["paper/tables/**/*.tex", "paper/numbers.json"]
    assert cfg.partitions.prose == ["paper/main.tex", "paper/sections/**/*.tex"]
    assert cfg.protected_paths == ["cache/**"]

    # Loop scalars.
    assert cfg.N == 6
    assert cfg.max_drafter_retries == 3
    assert cfg.diff_budget_lines == 200

    # Judge panel — PanelKind enums coerced from strings.
    assert isinstance(cfg.judge_panel.routine, PanelKind)
    assert cfg.judge_panel.routine is PanelKind.ALL_CODEX
    assert cfg.judge_panel.escalate_to is PanelKind.CROSS_FAMILY
    assert cfg.judge_panel.size == 3
    assert cfg.judge_panel.supermajority == 2

    # Tolerance / budget / rebuild / determinism.
    assert cfg.tolerance.display_precision is True
    assert cfg.tolerance.relative == 1e-6
    assert cfg.budget.wall_clock_min == 120
    assert cfg.budget.preflight is True
    assert cfg.rebuild_command == "python code/make_tables.py"
    assert cfg.rebuild_working_dir == "."
    assert cfg.determinism["omp_num_threads"] == 1

    # Flags and escalation classes.
    assert cfg.classifier_enabled is True
    assert cfg.escalation_classes == [
        "identification",
        "specification",
        "causal_overclaim",
    ]
    assert cfg.snapshot_from_raw is False

    # The raw dict is preserved verbatim.
    assert cfg.raw == data
    assert cfg.raw["loop"]["judge_panel"]["routine"] == "all_codex"


def test_load_applies_defaults_when_optional_sections_absent(tmp_path):
    minimal = {
        "project_root": str(tmp_path),
        "artifact": {"manuscript": "m.tex", "tables_dir": "t"},
    }
    cfg_path = _write_config(tmp_path, minimal)

    cfg = config.load(cfg_path)

    # Defaults from the dataclasses / spec.
    assert cfg.N == 6
    assert cfg.max_drafter_retries == 3
    assert cfg.diff_budget_lines == 200
    assert cfg.judge_panel.routine is PanelKind.ALL_CODEX
    assert cfg.judge_panel.escalate_to is PanelKind.CROSS_FAMILY
    assert cfg.judge_panel.size == 3
    assert cfg.judge_panel.supermajority == 2
    assert cfg.tolerance.relative == 1e-6
    assert cfg.budget.wall_clock_min is None
    assert cfg.classifier_enabled is True
    assert cfg.numbers_artifact is None
    # Escalation classes default to the consequential set.
    assert set(cfg.escalation_classes) == {
        "identification",
        "specification",
        "causal_overclaim",
    }


def test_load_accepts_top_level_manuscript_and_tables_dir(tmp_path):
    # Tolerate a flattened placement (manuscript/tables_dir at top level).
    data = {
        "project_root": str(tmp_path),
        "manuscript": "p/main.tex",
        "tables_dir": "p/tables",
    }
    cfg_path = _write_config(tmp_path, data)
    cfg = config.load(cfg_path)
    assert cfg.manuscript == "p/main.tex"
    assert cfg.tables_dir == "p/tables"


@pytest.mark.parametrize("missing_key", ["project_root", "manuscript", "tables_dir"])
def test_load_raises_on_missing_required_key(tmp_path, missing_key):
    data = _sample_config_dict(str(tmp_path))
    # Remove the targeted required key from wherever it lives.
    if missing_key == "project_root":
        del data["project_root"]
    else:
        del data["artifact"][missing_key]
    cfg_path = _write_config(tmp_path, data)

    with pytest.raises(config.ConfigError) as exc:
        config.load(cfg_path)
    assert missing_key in str(exc.value)


def test_load_raises_on_missing_file(tmp_path):
    with pytest.raises(config.ConfigError):
        config.load(tmp_path / "does_not_exist.json")


def test_load_raises_on_malformed_json(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load(p)


def test_load_raises_on_bad_panel_kind(tmp_path):
    data = _sample_config_dict(str(tmp_path))
    data["loop"]["judge_panel"]["routine"] = "not_a_panel"
    cfg_path = _write_config(tmp_path, data)
    with pytest.raises(config.ConfigError):
        config.load(cfg_path)


def test_load_rejects_boolean_int_field(tmp_path):
    data = _sample_config_dict(str(tmp_path))
    data["loop"]["N"] = True  # bool must not be coerced silently to 1
    cfg_path = _write_config(tmp_path, data)
    with pytest.raises(config.ConfigError):
        config.load(cfg_path)


# --------------------------------------------------------------------------- #
# lint_partitions()
# --------------------------------------------------------------------------- #

def _build_project(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "proj"
    (root / "code").mkdir(parents=True)
    (root / "paper" / "sections").mkdir(parents=True)
    (root / "paper" / "tables").mkdir(parents=True)
    (root / "cache").mkdir(parents=True)

    (root / "code" / "make_tables.py").write_text("print('x')\n", encoding="utf-8")
    (root / "paper" / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}Hello\\end{document}\n",
        encoding="utf-8",
    )
    (root / "paper" / "tables" / "t1.tex").write_text("table\n", encoding="utf-8")
    (root / "cache" / "cleaned.parquet").write_text("data\n", encoding="utf-8")
    return root


def test_lint_flags_unclassified_file(tmp_path):
    root = _build_project(tmp_path)
    # A stray file under root that matches no partition glob.
    (root / "notes.txt").write_text("loose notes\n", encoding="utf-8")

    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))

    warnings = config.lint_partitions(cfg)
    text = "\n".join(warnings)
    assert "notes.txt" in text
    assert "unclassified" in text.lower()
    # Classified files must NOT be flagged as unclassified.
    assert "make_tables.py" not in text
    assert "main.tex" not in text.split("numeric macro")[0] or "unclassified" not in text


def test_lint_ignores_aer_run_scratch_dirs(tmp_path):
    # A prior (or current) run root living under the project is harness
    # scratch, not project content: its files must never lint as
    # unclassified, or a re-init would fail-closed on the audit's own state.
    root = _build_project(tmp_path)
    scratch = root / ".aer_run_deadbeef" / "incumbent" / "src"
    scratch.mkdir(parents=True)
    (scratch / "stale_copy.py").write_text("print('x')\n", encoding="utf-8")
    (root / ".aer_run_deadbeef" / "artifacts").mkdir()
    (root / ".aer_run_deadbeef" / "artifacts" / "ledger.json").write_text(
        "{}\n", encoding="utf-8")

    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))

    warnings = config.lint_partitions(cfg)
    text = "\n".join(warnings)
    assert ".aer_run_deadbeef" not in text


def test_lint_flags_numeric_macro_in_prose_file(tmp_path):
    root = _build_project(tmp_path)
    # Put a generated numeric macro in a prose-partition section file.
    (root / "paper" / "sections" / "results.tex").write_text(
        "\\newcommand{\\betahat}{0.042}\n"
        "Our estimate is \\betahat in the headline specification.\n",
        encoding="utf-8",
    )
    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))

    warnings = config.lint_partitions(cfg)
    text = "\n".join(warnings)
    assert "results.tex" in text
    assert "numeric macro" in text
    assert "\\betahat" in text


def test_lint_def_numeric_macro_detected_and_comments_ignored(tmp_path):
    root = _build_project(tmp_path)
    # \def form with a comma-grouped integer; plus a commented macro that must
    # NOT trip the linter, and a non-numeric macro that also must not.
    (root / "paper" / "sections" / "data.tex").write_text(
        "% \\newcommand{\\ignored}{0.999}  -- commented out, ignore me\n"
        "\\def\\nobs{12,345}\n"
        "\\newcommand{\\modelname}{Tobit}\n",
        encoding="utf-8",
    )
    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))

    warnings = config.lint_partitions(cfg)
    text = "\n".join(warnings)
    assert "\\nobs" in text          # the real \def numeric macro is flagged
    assert "\\ignored" not in text   # commented macro is ignored
    assert "\\modelname" not in text  # non-numeric body is not a generated value


def test_lint_no_warnings_on_clean_project(tmp_path):
    root = _build_project(tmp_path)
    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))
    warnings = config.lint_partitions(cfg)
    # The clean project has every file classified and no numeric prose macro.
    assert warnings == []


# --------------------------------------------------------------------------- #
# decisions.json  (content-hash-scoped)
# --------------------------------------------------------------------------- #

def test_decision_is_live_true_on_matching_hashes():
    decision = {
        "claim_hash": "abc",
        "target_content_hash": "def",
        "outcome": "dismissed",
    }
    assert config.decision_is_live(decision, "abc", "def") is True


def test_decision_is_live_false_on_claim_mismatch():
    decision = {"claim_hash": "abc", "target_content_hash": "def"}
    assert config.decision_is_live(decision, "ZZZ", "def") is False


def test_decision_is_live_false_on_target_mismatch():
    decision = {"claim_hash": "abc", "target_content_hash": "def"}
    assert config.decision_is_live(decision, "abc", "ZZZ") is False


def test_decision_is_live_false_when_hashes_missing():
    assert config.decision_is_live({}, "abc", "def") is False
    assert config.decision_is_live({"claim_hash": "abc"}, "abc", "def") is False


def test_load_decisions_roundtrip_and_find(tmp_path):
    root = _build_project(tmp_path)
    decisions = {
        "decisions": [
            {"claim_hash": "h1", "target_content_hash": "t1", "outcome": "dismissed"},
            {"claim_hash": "h2", "target_content_hash": "t2", "outcome": "upheld"},
        ]
    }
    (root / "decisions.json").write_text(json.dumps(decisions), encoding="utf-8")

    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))

    loaded = config.load_decisions(cfg)
    assert len(loaded["decisions"]) == 2

    live = config.find_live_decision(loaded, "h1", "t1")
    assert live is not None and live["outcome"] == "dismissed"

    # Stale target hash -> not found.
    assert config.find_live_decision(loaded, "h1", "STALE") is None


def test_load_decisions_absent_file_returns_empty(tmp_path):
    root = _build_project(tmp_path)
    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))
    loaded = config.load_decisions(cfg)
    assert loaded == {"decisions": []}


def test_load_decisions_malformed_degrades_gracefully(tmp_path):
    root = _build_project(tmp_path)
    (root / "decisions.json").write_text("{broken", encoding="utf-8")
    data = _sample_config_dict(str(root))
    cfg = config.load(_write_config(tmp_path, data))
    loaded = config.load_decisions(cfg)
    assert loaded["decisions"] == []
    assert "_error" in loaded
