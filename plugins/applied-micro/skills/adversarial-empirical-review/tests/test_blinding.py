"""Tests for blinding.py (and the classify.py merge rule).

Covers, per the ownership brief:
* build_adjudication is deterministic for a fixed seed;
* the sealed mapping is written under run.sealed and NOT under judge_scratch;
* the inline payload contains both versions and carries NO provenance/filename;
* deblind upholds only with >= supermajority challenger votes, and keeps the
  incumbent on a split / no_clear_difference majority;
* merge_classification escalates to consequential on disagreement.
"""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import pytest  # noqa: E402

import blinding  # noqa: E402
import classify  # noqa: E402
from contracts import (  # noqa: E402
    Choice,
    Critique,
    Location,
    Outcome,
    PanelKind,
    RunPaths,
    Vote,
)


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #

def make_run(tmp_path: pathlib.Path) -> RunPaths:
    """A RunPaths backed entirely by tmp dirs."""
    run_root = tmp_path / "run"
    rp = RunPaths(
        run_root=run_root,
        incumbent=run_root / "incumbent",
        candidate=run_root / "candidate",
        sealed=run_root / "sealed",
        artifacts=run_root / "artifacts",
        judge_scratch=run_root / "judge_scratch",
    )
    for p in (rp.run_root, rp.incumbent, rp.candidate, rp.sealed,
              rp.artifacts, rp.judge_scratch):
        p.mkdir(parents=True, exist_ok=True)
    return rp


def make_critique(cid: str = "r1.c1", category: str = "presentation") -> Critique:
    return Critique(
        id=cid,
        round=1,
        category=category,
        claim="The coefficient on X is reported as 0.42 but should be 0.24.",
        target_locations=[Location(file="paper/main.tex", line=10, quantity="coef_x")],
    )


# Provenance-laden version texts: LaTeX comments, a VCS hash, a timestamp, and a
# filename/path hint all appear so the strip can be asserted.
INCUMBENT_TEXT = (
    "% source: paper/tables/table1.tex\n"
    "% commit: a1b2c3d4e5f67890a1b2c3d4e5f67890a1b2c3d4\n"
    "% Generated on 2026-06-08T11:22:33Z\n"
    "The estimated effect is \\num{0.42} (incumbent body text).\n"
    "See code/make_tables.py for details.\n"
)
CHALLENGER_TEXT = (
    "% source: paper/tables/table1.tex\n"
    "% revision: 0fedcba9\n"
    "% Last modified: 2026-06-07 09:10:11\n"
    "The estimated effect is \\num{0.24} (challenger body text).\n"
    "See code/make_tables.py for details.\n"
)


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #

def test_build_adjudication_deterministic_for_fixed_seed(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()

    adj1 = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=1234
    )
    map1 = json.loads(pathlib.Path(adj1.sealed_mapping_path).read_text("utf-8"))
    payload1 = adj1.inline_payload

    # Same seed -> identical blinding (mapping + payload), reconstructible on resume.
    adj2 = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=1234
    )
    map2 = json.loads(pathlib.Path(adj2.sealed_mapping_path).read_text("utf-8"))

    assert map1["incumbent_is_v1"] == map2["incumbent_is_v1"]
    assert map1["version_1"] == map2["version_1"]
    assert map1["version_2"] == map2["version_2"]
    assert adj2.inline_payload == payload1


def test_build_adjudication_seed_changes_assignment_space(tmp_path):
    """Across many seeds both orderings occur (the RNG actually drives the flip)."""
    run = make_run(tmp_path)
    crit = make_critique()
    orderings = set()
    for s in range(40):
        adj = blinding.build_adjudication(
            run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=s
        )
        m = json.loads(pathlib.Path(adj.sealed_mapping_path).read_text("utf-8"))
        orderings.add(bool(m["incumbent_is_v1"]))
    assert orderings == {True, False}


# --------------------------------------------------------------------------- #
# Sealed-mapping location
# --------------------------------------------------------------------------- #

def test_sealed_mapping_under_sealed_not_judge_scratch(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=7
    )

    sealed_path = pathlib.Path(adj.sealed_mapping_path).resolve()
    sealed_root = run.sealed.resolve()
    scratch_root = run.judge_scratch.resolve()

    assert sealed_path.exists()
    # Under run.sealed ...
    assert sealed_root in sealed_path.parents
    # ... and NOT under judge_scratch (where a judge's cwd is rooted).
    assert scratch_root not in sealed_path.parents
    assert not str(sealed_path).startswith(str(scratch_root))

    # The payload dir IS under judge_scratch, and contains no mapping file.
    adj_dir = pathlib.Path(adj.dir).resolve()
    assert scratch_root in adj_dir.parents
    scratch_files = [p.name for p in scratch_root.rglob("*") if p.is_file()]
    assert not any("mapping" in name for name in scratch_files)
    assert (adj_dir / "payload.txt").exists()


# --------------------------------------------------------------------------- #
# Payload content / provenance stripping
# --------------------------------------------------------------------------- #

def test_payload_contains_both_versions_and_no_provenance(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=3
    )
    payload = adj.inline_payload
    on_disk = (pathlib.Path(adj.dir) / "payload.txt").read_text("utf-8")
    assert payload == on_disk

    # Both versions' substantive body text survive.
    assert "Version 1:" in payload
    assert "Version 2:" in payload
    assert "incumbent body text" in payload
    assert "challenger body text" in payload
    # The disputed claim is present.
    assert "0.42" in payload and "0.24" in payload

    # No provenance leaks: no commit/revision hash, no timestamp, no filename/path.
    lowered = payload.lower()
    assert "a1b2c3d4e5f67890a1b2c3d4e5f67890a1b2c3d4" not in payload
    assert "0fedcba9" not in payload
    assert "2026-06-08" not in payload
    assert "2026-06-07" not in payload
    assert "make_tables.py" not in payload
    assert "table1.tex" not in payload
    assert "commit" not in lowered
    assert "revision" not in lowered
    assert "source:" not in lowered
    # The LaTeX comment marker on the annotation lines is gone (no stray '%' line).
    assert "% source" not in payload
    # No incumbent/challenger label leaks into the blinded payload.
    assert "incumbent" not in lowered.replace("incumbent body text", "")
    assert "challenger" not in lowered.replace("challenger body text", "")


def test_strip_provenance_keeps_escaped_percent():
    """An escaped \\% (literal percent) must survive; only true comments go."""
    txt = "Effect is 5\\% larger.  % this is a real comment\nNext line."
    out = blinding._strip_provenance(txt)
    assert "5\\%" in out
    assert "real comment" not in out
    assert "Next line." in out


# --------------------------------------------------------------------------- #
# Deblinding
# --------------------------------------------------------------------------- #

def _votes_for(choice: Choice, n: int) -> list[Vote]:
    return [Vote(judge=i, family="codex", choice=choice) for i in range(n)]


def _challenger_choice(adj) -> Choice:
    m = json.loads(pathlib.Path(adj.sealed_mapping_path).read_text("utf-8"))
    incumbent_is_v1 = bool(m["incumbent_is_v1"])
    return Choice.VERSION_2 if incumbent_is_v1 else Choice.VERSION_1


def _incumbent_choice(adj) -> Choice:
    m = json.loads(pathlib.Path(adj.sealed_mapping_path).read_text("utf-8"))
    return Choice.VERSION_1 if bool(m["incumbent_is_v1"]) else Choice.VERSION_2


def test_deblind_upholds_on_supermajority_challenger(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=11
    )
    chal = _challenger_choice(adj)
    # 2 of 3 vote challenger; supermajority = 2 -> change supported, upheld.
    votes = _votes_for(chal, 2) + _votes_for(_incumbent_choice(adj), 1)
    outcome, change_supported, incumbent_was = blinding.deblind(adj, votes, supermajority=2)
    assert change_supported is True
    assert outcome is Outcome.UPHELD
    assert incumbent_was is _incumbent_choice(adj)


def test_deblind_keeps_incumbent_below_supermajority(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=12
    )
    chal = _challenger_choice(adj)
    inc = _incumbent_choice(adj)
    # 1 challenger, 2 incumbent; supermajority = 2 -> not supported, dismissed.
    votes = _votes_for(chal, 1) + _votes_for(inc, 2)
    outcome, change_supported, incumbent_was = blinding.deblind(adj, votes, supermajority=2)
    assert change_supported is False
    assert outcome is Outcome.DISMISSED
    assert incumbent_was is inc


def test_deblind_no_clear_difference_majority_keeps_incumbent(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=13
    )
    chal = _challenger_choice(adj)
    # 1 challenger + 2 no_clear_difference; supermajority = 2 -> incumbent kept.
    votes = _votes_for(chal, 1) + _votes_for(Choice.NO_CLEAR_DIFFERENCE, 2)
    outcome, change_supported, _ = blinding.deblind(adj, votes, supermajority=2)
    assert change_supported is False
    assert outcome is Outcome.DISMISSED


def test_deblind_split_keeps_incumbent(tmp_path):
    """A 1/1/1 split (one each side + no-difference) does not reach supermajority."""
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=14
    )
    chal = _challenger_choice(adj)
    inc = _incumbent_choice(adj)
    votes = [
        Vote(judge=0, family="codex", choice=chal),
        Vote(judge=1, family="codex", choice=inc),
        Vote(judge=2, family="codex", choice=Choice.NO_CLEAR_DIFFERENCE),
    ]
    outcome, change_supported, _ = blinding.deblind(adj, votes, supermajority=2)
    assert change_supported is False
    assert outcome is Outcome.DISMISSED


def test_deblind_unanimous_challenger_upholds(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=15
    )
    votes = _votes_for(_challenger_choice(adj), 3)
    outcome, change_supported, _ = blinding.deblind(adj, votes, supermajority=2)
    assert change_supported is True
    assert outcome is Outcome.UPHELD


# --------------------------------------------------------------------------- #
# cleanup
# --------------------------------------------------------------------------- #

def test_cleanup_removes_payload_keeps_sealed(tmp_path):
    run = make_run(tmp_path)
    crit = make_critique()
    adj = blinding.build_adjudication(
        run, crit, INCUMBENT_TEXT, CHALLENGER_TEXT, PanelKind.ALL_CODEX, seed=21
    )
    assert pathlib.Path(adj.dir).exists()
    assert pathlib.Path(adj.sealed_mapping_path).exists()

    blinding.cleanup(adj)

    assert not pathlib.Path(adj.dir).exists()          # payload dir gone
    assert pathlib.Path(adj.sealed_mapping_path).exists()  # mapping retained for audit


# --------------------------------------------------------------------------- #
# merge_classification (classify.py)
# --------------------------------------------------------------------------- #

def test_merge_classification_escalates_on_disagreement(tmp_path):
    # Reviewer says presentation, classifier says identification -> consequential,
    # effective resolves to the consequential (identification) category.
    crit = make_critique(category="presentation")
    cls = classify.merge_classification(crit, "identification")
    assert cls.consequential is True
    assert cls.effective_category == "identification"
    assert cls.reviewer_category == "presentation"
    assert cls.classifier_category == "identification"


def test_merge_classification_disagreement_nonconsequential_still_escalates():
    # Two different NON-consequential tags still disagree -> consequential flag set,
    # effective defaults to the reviewer's tag.
    crit = make_critique(category="presentation")
    cls = classify.merge_classification(crit, "interpretation")
    assert cls.consequential is True
    assert cls.effective_category == "presentation"


def test_merge_classification_agree_nonconsequential_not_escalated():
    crit = make_critique(category="presentation")
    cls = classify.merge_classification(crit, "presentation")
    assert cls.consequential is False
    assert cls.effective_category == "presentation"


def test_merge_classification_reviewer_consequential_agree():
    crit = make_critique(category="identification")
    cls = classify.merge_classification(crit, "identification")
    assert cls.consequential is True
    assert cls.effective_category == "identification"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
