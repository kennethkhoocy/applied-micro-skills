"""r2-13: an option belongs to the subcommands that actually consume it.

`pincite_pass.py` drives every stage off ONE flat argparse parser, so before
this every subcommand accepted every option. `apply --retire --occurrence
<id>` therefore parsed clean, ignored both flags and ran the full
manuscript-wide apply path — a validation bypass whose failure mode is an
unintended mutation, not an error message.

Every case here is hermetic: the rejection tests point at a config inside
tmp_path (or at no config at all) and the acceptance tests deliberately name a
config that does not exist, so a correct invocation is proved to reach
`load_cfg` without any stage running. Nothing touches the run workspace  or the network.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
DRIVER = SKILL / "scripts" / "pincite_pass.py"

# Every option, with a value where it takes one. Flags whose absence is their
# default carry None.
OPTION_VALUES = {
    "--headed": None,
    "--occurrence": "kaplow1992rules#fn1",
    "--citation": "Louis Kaplow, x",
    "--retire": None,
    "--key": "kaplow1992rules",
    "--pdf": "x.pdf",
}

# Which subcommand each option belongs to: exactly the ones whose dispatch in
# main() forwards it to a stage.
OWNED_BY = {
    "--headed": {"acquire", "extract", "apply"},
    "--occurrence": {"repin"},
    "--citation": {"repin"},
    "--retire": {"repin"},
    "--key": {"adopt", "repin"},
    "--pdf": {"adopt"},
}

COMMANDS = ["collect", "acquire", "adopt", "extract", "apply", "repin"]

FOREIGN = [(cmd, opt) for opt in OPTION_VALUES for cmd in COMMANDS
           if cmd not in OWNED_BY[opt]]


def _argv(option: str) -> list[str]:
    value = OPTION_VALUES[option]
    return [option] if value is None else [option, value]


def _run(cfg_path, *argv) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DRIVER), *argv, "--config", str(cfg_path)],
        capture_output=True, text=True)


def _real_config(tmp_path) -> Path:
    """A config whose every path lives in tmp_path, so a stage that DOES run
    (the pre-fix behaviour this file pins down) can only write there."""
    out_tex = tmp_path / "ms_cited.tex"
    out_tex.write_text("\\documentclass{article}\n\\begin{document}\n"
                       "Rules are costly to promulgate.\n\\end{document}\n",
                       encoding="utf-8")
    cfg_path = tmp_path / "run_config.json"
    cfg_path.write_text(json.dumps({
        "pipeline": "footnotes", "input_format": "tex",
        "output_tex": str(out_tex), "input_tex": str(out_tex),
        "citation_style": "bluebook", "pincites": True, "pdf_folder": None,
        "project_folder": None, "auto_approve": True,
    }), encoding="utf-8")
    return cfg_path


def _missing_config(tmp_path) -> Path:
    """A config that does not exist. Option validation runs BEFORE load_cfg,
    so an invocation that gets as far as the missing file is one the parser
    accepted — and no stage can have run."""
    return tmp_path / "no_such_run_config.json"


def test_apply_rejects_repin_only_flags(tmp_path):
    """The auditor's reproduction: `apply --retire --occurrence <id>` returned
    zero and ran the whole apply path with both flags silently dropped."""
    cfg = _real_config(tmp_path)
    r = _run(cfg, "apply", "--retire", "--occurrence", "kaplow1992rules#fn1")
    assert r.returncode != 0, r.stdout + r.stderr
    assert "does not take" in r.stderr, r.stderr
    assert "--retire" in r.stderr and "--occurrence" in r.stderr, r.stderr
    # and the stage never started: cmd_apply's first act is to create
    # placement/pincite, so its absence is proof nothing ran
    assert not (tmp_path / "placement").exists()


@pytest.mark.parametrize("command,option", FOREIGN,
                         ids=[f"{c}{o}" for c, o in FOREIGN])
def test_an_option_is_rejected_by_every_other_subcommand(tmp_path, command,
                                                         option):
    cfg = _real_config(tmp_path)
    r = _run(cfg, command, *_argv(option))
    assert r.returncode != 0, r.stdout + r.stderr
    assert "does not take" in r.stderr, r.stderr
    assert option in r.stderr, r.stderr
    assert not (tmp_path / "placement").exists()


@pytest.mark.parametrize("command,options", [
    ("collect", []),
    ("acquire", ["--headed"]),
    ("extract", ["--headed"]),
    ("apply", ["--headed"]),
    ("adopt", ["--key", "--pdf"]),
    ("repin", ["--occurrence"]),
    ("repin", ["--occurrence", "--retire"]),
    ("repin", ["--occurrence", "--citation", "--key"]),
])
def test_a_subcommands_own_options_are_still_accepted(tmp_path, command,
                                                      options):
    """A correct invocation must be untouched by the validation. Proved
    without running a stage: the config names a file that does not exist, so
    reaching load_cfg's failure is exactly "the parser accepted this"."""
    argv = [command]
    for option in options:
        argv += _argv(option)
    r = _run(_missing_config(tmp_path), *argv)
    assert "does not take" not in r.stderr, r.stderr
    # it got past validation and died on the missing config, nowhere else
    assert "no_such_run_config.json" in r.stderr, r.stderr


def test_repin_still_requires_its_occurrence(tmp_path):
    """The pre-existing per-command requirement is unchanged, and it is not
    the foreign-option message that reports it."""
    r = _run(_real_config(tmp_path), "repin", "--retire")
    assert r.returncode != 0
    assert "repin requires --occurrence" in r.stderr, r.stderr


def test_adopt_still_requires_key_and_pdf(tmp_path):
    r = _run(_real_config(tmp_path), "adopt", "--key", "kaplow1992rules")
    assert r.returncode != 0
    assert "adopt requires --key and --pdf" in r.stderr, r.stderr


def test_an_abbreviated_foreign_option_is_rejected_too(tmp_path):
    """argparse accepts unambiguous prefixes, so the check reads the parsed
    value against its default rather than scanning argv."""
    r = _run(_real_config(tmp_path), "apply", "--retir")
    assert r.returncode != 0, r.stdout + r.stderr
    assert "does not take" in r.stderr and "--retire" in r.stderr, r.stderr
    assert not (tmp_path / "placement").exists()


def test_an_equals_form_foreign_option_is_rejected_too(tmp_path):
    r = _run(_real_config(tmp_path), "apply", "--occurrence=kaplow1992rules#fn1")
    assert r.returncode != 0, r.stdout + r.stderr
    assert "does not take" in r.stderr and "--occurrence" in r.stderr, r.stderr
    assert not (tmp_path / "placement").exists()


def test_an_empty_string_foreign_option_is_rejected_too(tmp_path):
    """An option given an empty value is still an option that was given."""
    r = _run(_real_config(tmp_path), "apply", "--citation", "")
    assert r.returncode != 0, r.stdout + r.stderr
    assert "does not take" in r.stderr and "--citation" in r.stderr, r.stderr
    assert not (tmp_path / "placement").exists()
