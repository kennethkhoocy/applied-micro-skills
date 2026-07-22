"""Lock-in tests for builtin.fragment_regeneration -- generated-fragment
certification by byte identity.

The headline property: mutations that the parse-and-compare crux structurally
CANNOT see (the second numeric token inside a composite cell; a number in a
spanning descriptor row) are caught by regeneration, while the crux keeps
passing -- the two paths are complementary, and together they close the
parse-and-compare ceiling documented by the Codex audits.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

from contracts import Config, Partitions, Tolerance
import tablegen
import workspace
from checks_builtin import all_builtin_checks, consistency, generation

CHECK_ID = "builtin.fragment_regeneration"

# Manuscript spine: table_01 is paper Table 1, table_02 is paper Table 2.
MANUSCRIPT = (
    r"\begin{table}\caption{Main}\centering\estauto{Tables/table_01.tex}{3}{c}\end{table}" "\n"
    r"\begin{table}\caption{Second}\centering\estauto{Tables/table_02.tex}{1}{c}\end{table}" "\n"
)
# Table 2 stays hand-written (mixed mode): no layout, crux-covered only.
FRAG_02 = (
    r"Exposure &       0.480\sym{***}\\" "\n"
    r"         &     (0.007)         \\" "\n"
)


def _numbers() -> dict:
    return {
        "tables": {
            "Table 1": {
                "Exposure$_{j,k,t}$": {"coef": ["0.460", "0.480", ""],
                                        "paren": ["0.010", "0.007", ""],
                                        "stars": ["**", "***", ""]},
                "Observations": ["4,000", "4,000", "4,000"],
                "DV mean": ["0.120", "0.120", "0.120"],
                "Asymmetry ratio": ["1.18"],
                "\\quad Cyber": ["10.8"],
                "_cyber_cells": ["7,763"],     # aux: 2nd token of the composite cell
                "_bertopic_fy": ["53,170"],    # aux: spanning descriptor number
            },
            "Table 2": {
                "Exposure": {"coef": ["0.480"], "paren": ["0.007"], "stars": ["***"]},
            },
        },
        "layouts": {
            "Table 1": {
                "fragment": "table_01",
                "ncols": 3,
                "lines": [
                    {"kind": "colnums"},
                    {"kind": "midrule"},
                    {"kind": "coef", "label": "Exposure$_{j,k,t}$"},
                    {"kind": "indicator", "label": "Firm FE",
                     "cells": ["Yes", "---", "No"]},
                    {"kind": "addlinespace"},
                    {"kind": "stat", "label": "Observations"},
                    {"kind": "stat", "label": "DV mean", "center": True},
                    {"kind": "midrule"},
                    {"kind": "spanrow", "groups": [
                        {"span": 4, "align": "l", "italic": True,
                         "template": "BERTopic Risk Exposures ({n} firm-years):",
                         "values": {"n": ["_bertopic_fy", 0]}}]},
                    {"kind": "spanrow", "groups": [
                        {"span": 1, "align": "l", "bare": True,
                         "template": "\\quad Cyber"},
                        {"span": 3, "align": "c",
                         "template": "{pct}\\% of authoritative cells ({n} cells)",
                         "values": {"pct": ["\\quad Cyber", 0],
                                    "n": ["_cyber_cells", 0]}}]},
                    {"kind": "spanrow", "groups": [
                        {"span": 3, "align": "l", "template": "Asymmetry ratio"},
                        {"span": 1, "align": "c", "template": "{v}",
                         "values": {"v": ["Asymmetry ratio", 0]}}]},
                ],
            },
        },
    }


def _setup(tmp_path, numbers=None, builtin=None):
    numbers = numbers if numbers is not None else _numbers()
    proj = tmp_path / "project"
    (proj / "Tables").mkdir(parents=True)
    (proj / "results_v2.tex").write_text(MANUSCRIPT, encoding="utf-8")
    (proj / "Tables" / "table_02.tex").write_text(FRAG_02, encoding="utf-8")
    for stem, text in tablegen.render_all(numbers).items():
        (proj / "Tables" / f"{stem}.tex").write_text(text, encoding="utf-8",
                                                     newline="\n")
    (proj / "numbers.json").write_text(json.dumps(numbers), encoding="utf-8")
    cfg = Config(project_root=str(proj), manuscript="results_v2.tex",
                 tables_dir="Tables", numbers_artifact="numbers.json",
                 partitions=Partitions(prose=["results_v2.tex"],
                                       output=["Tables/*.tex"]),
                 tolerance=Tolerance(display_precision=True, relative=1e-6),
                 builtin=builtin or {})
    return proj, cfg


def _run_regen(proj, cfg):
    check = generation._fragment_regeneration(CHECK_ID)
    return check(workspace.view(proj, cfg), cfg)


def _run_crux(proj, cfg):
    check = consistency._table_source_agreement("builtin.table_source_agreement")
    return check(workspace.view(proj, cfg), cfg)


def _mutate(proj, old, new):
    frag = proj / "Tables" / "table_01.tex"
    text = frag.read_text(encoding="utf-8")
    assert old in text, f"fixture does not display {old!r}"
    frag.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def test_generated_table_passes_mixed_mode(tmp_path):
    proj, cfg = _setup(tmp_path)
    r = _run_regen(proj, cfg)
    assert r.status.value == "pass", r.message
    # mixed mode is transparent: the uncovered manuscript table is named
    assert "Table 2" in r.message


def test_mutated_estimate_fails(tmp_path):
    proj, cfg = _setup(tmp_path)
    _mutate(proj, "0.480", "9.999")
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("REGEN_MISMATCH" in (loc.cell or "") for loc in r.locations)
    assert r.evidence and "0.480" in r.evidence.expected


def test_composite_second_token_mutation_caught_only_by_regeneration(tmp_path):
    # "10.8\% of authoritative cells (7,763 cells)": the parser sees only the
    # first token (10.8), so mutating 7,763 is invisible to the crux -- the gap
    # the final Codex audit ranked High. Regeneration catches it byte-wise.
    proj, cfg = _setup(tmp_path)
    _mutate(proj, "7,763", "9,999")
    assert _run_crux(proj, cfg).status.value == "pass"
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("REGEN_MISMATCH" in (loc.cell or "") for loc in r.locations)


def test_spanning_descriptor_mutation_caught_only_by_regeneration(tmp_path):
    # "BERTopic Risk Exposures (53,170 firm-years):" is a spanning row the
    # parser never emits -- the other High gap. Regeneration catches it.
    proj, cfg = _setup(tmp_path)
    _mutate(proj, "53,170", "99,999")
    assert _run_crux(proj, cfg).status.value == "pass"
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message


def test_both_paths_pass_on_clean_tree_and_crux_ignores_aux_rows(tmp_path):
    # Defense in depth on the same artifact: regeneration certifies bytes,
    # the crux certifies parsed cells, and the "_"-prefixed aux value rows
    # (placeholder sources) are exempt from the crux's missing-row rule.
    proj, cfg = _setup(tmp_path)
    assert _run_regen(proj, cfg).status.value == "pass"
    crux = _run_crux(proj, cfg)
    assert crux.status.value == "pass", crux.message


def test_absent_fragment_fails(tmp_path):
    proj, cfg = _setup(tmp_path)
    (proj / "Tables" / "table_01.tex").unlink()
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("FRAGMENT_FILE_ABSENT" in (loc.cell or "") for loc in r.locations)


def test_no_layouts_is_advisory_check_error(tmp_path):
    numbers = _numbers()
    del numbers["layouts"]
    proj = tmp_path / "project"
    (proj / "Tables").mkdir(parents=True)
    (proj / "results_v2.tex").write_text(MANUSCRIPT, encoding="utf-8")
    (proj / "Tables" / "table_02.tex").write_text(FRAG_02, encoding="utf-8")
    (proj / "numbers.json").write_text(json.dumps(numbers), encoding="utf-8")
    cfg = Config(project_root=str(proj), manuscript="results_v2.tex",
                 tables_dir="Tables", numbers_artifact="numbers.json",
                 partitions=Partitions(prose=["results_v2.tex"],
                                       output=["Tables/*.tex"]))
    r = _run_regen(proj, cfg)
    assert r.status.value == "check_error", r.message
    assert "layouts" in r.message


def test_require_all_flags_ungenerated_manuscript_tables(tmp_path):
    proj, cfg = _setup(tmp_path, builtin={CHECK_ID: {"require_all": True}})
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("NO_LAYOUT" in (loc.cell or "") and loc.table == "Table 2"
               for loc in r.locations)


def test_appendix_style_key_earns_no_manuscript_coverage(tmp_path):
    # Audit #5 Medium: "Appendix Table A1" must NOT satisfy require_all for
    # manuscript Table 1. Non-canonical keys are unnumbered: still byte-certified
    # against their declared NON-manuscript fragment, but no coverage credit.
    numbers = _numbers()
    appendix = {k: v for k, v in numbers["layouts"]["Table 1"].items()}
    appendix["fragment"] = "table_a1"          # NOT a manuscript fragment
    numbers["layouts"] = {"Appendix Table A1": appendix}
    numbers["tables"]["Appendix Table A1"] = numbers["tables"].pop("Table 1")
    proj, cfg = _setup(tmp_path, numbers=numbers,
                       builtin={CHECK_ID: {"require_all": True}})
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    no_layout = {loc.table for loc in r.locations if "NO_LAYOUT" in (loc.cell or "")}
    assert {"Table 1", "Table 2"} <= no_layout
    # without require_all the appendix table is still byte-certified
    proj2, cfg2 = _setup(tmp_path / "b", numbers=numbers)
    assert _run_regen(proj2, cfg2).status.value == "pass"


def test_unnumbered_layout_may_not_bind_manuscript_fragment(tmp_path):
    # Fable-subagent audit Medium: an unnumbered key binding a fragment the
    # manuscript NUMBERS would skip the order cross-check and could certify a
    # main table against the wrong value set. Fail-closed instead.
    numbers = _numbers()
    numbers["layouts"]["Appendix Table A1"] = numbers["layouts"].pop("Table 1")
    numbers["tables"]["Appendix Table A1"] = numbers["tables"].pop("Table 1")
    proj, cfg = _setup(tmp_path, numbers=numbers)
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("UNNUMBERED_MANUSCRIPT_FRAGMENT" in (loc.cell or "")
               for loc in r.locations)


def test_paper_no_is_canonical_and_rejects_zero_padding():
    # Zero-padded forms are fragment FILE stems, never paper keys (the crux's
    # keying doctrine); appendix-style keys are unnumbered.
    assert generation._paper_no("Table 7") == 7
    assert generation._paper_no("table_12") == 12
    assert generation._paper_no("table7") == 7
    assert generation._paper_no("7") == 7
    assert generation._paper_no("Table 10") == 10
    assert generation._paper_no("table_07") is None
    assert generation._paper_no("07") is None
    assert generation._paper_no("Table A1") is None
    assert generation._paper_no("Appendix Table A1") is None


def test_strict_shared_key_contract_no_fuzzy_fallback(tmp_path):
    # Audit #5 Medium: the battery check must mirror tablegen.render_all — the
    # layout key must exist VERBATIM under 'tables'; a stem-keyed entry that a
    # fuzzy lookup would have found is a NO_TABLE_VALUES failure.
    numbers = _numbers()
    numbers["tables"]["table_01"] = numbers["tables"]["Table 1"]
    complete = _numbers()
    proj = tmp_path / "project"
    (proj / "Tables").mkdir(parents=True)
    (proj / "results_v2.tex").write_text(MANUSCRIPT, encoding="utf-8")
    (proj / "Tables" / "table_02.tex").write_text(FRAG_02, encoding="utf-8")
    for stem, text in tablegen.render_all(complete).items():
        (proj / "Tables" / f"{stem}.tex").write_text(text, encoding="utf-8",
                                                     newline="\n")
    del numbers["tables"]["Table 1"]
    (proj / "numbers.json").write_text(json.dumps(numbers), encoding="utf-8")
    cfg = Config(project_root=str(proj), manuscript="results_v2.tex",
                 tables_dir="Tables", numbers_artifact="numbers.json",
                 partitions=Partitions(prose=["results_v2.tex"],
                                       output=["Tables/*.tex"]))
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("NO_TABLE_VALUES" in (loc.cell or "") for loc in r.locations)


def test_render_error_fails_closed(tmp_path):
    proj, cfg = _setup(tmp_path)
    numbers = _numbers()
    del numbers["tables"]["Table 1"]["Exposure$_{j,k,t}$"]
    (proj / "numbers.json").write_text(json.dumps(numbers), encoding="utf-8")
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("RENDER_ERROR" in (loc.cell or "") for loc in r.locations)


def test_manuscript_order_mismatch_fails(tmp_path):
    # A layout that claims paper Table 1 but names the fragment sitting at
    # manuscript position 2 would certify the wrong file.
    numbers = _numbers()
    numbers["layouts"]["Table 1"]["fragment"] = "table_02"
    proj, cfg = _setup(tmp_path, numbers=numbers)
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("MANUSCRIPT_ORDER_MISMATCH" in (loc.cell or "")
               for loc in r.locations)


def test_crlf_fragment_still_passes(tmp_path):
    proj, cfg = _setup(tmp_path)
    frag = proj / "Tables" / "table_01.tex"
    text = frag.read_text(encoding="utf-8")
    frag.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    r = _run_regen(proj, cfg)
    assert r.status.value == "pass", r.message


def test_missing_tables_entry_fails(tmp_path):
    numbers = _numbers()
    numbers["tables"].pop("Table 1")
    # render the fragment from a complete copy first so only the artifact is broken
    complete = _numbers()
    proj = tmp_path / "project"
    (proj / "Tables").mkdir(parents=True)
    (proj / "results_v2.tex").write_text(MANUSCRIPT, encoding="utf-8")
    (proj / "Tables" / "table_02.tex").write_text(FRAG_02, encoding="utf-8")
    for stem, text in tablegen.render_all(complete).items():
        (proj / "Tables" / f"{stem}.tex").write_text(text, encoding="utf-8",
                                                     newline="\n")
    (proj / "numbers.json").write_text(json.dumps(numbers), encoding="utf-8")
    cfg = Config(project_root=str(proj), manuscript="results_v2.tex",
                 tables_dir="Tables", numbers_artifact="numbers.json",
                 partitions=Partitions(prose=["results_v2.tex"],
                                       output=["Tables/*.tex"]))
    r = _run_regen(proj, cfg)
    assert r.status.value == "fail", r.message
    assert any("NO_TABLE_VALUES" in (loc.cell or "") for loc in r.locations)


def test_discovered_and_disableable(tmp_path):
    proj, cfg = _setup(tmp_path)
    ids = {s.id for s in all_builtin_checks(cfg)}
    assert CHECK_ID in ids
    cfg.builtin = {CHECK_ID: {"enabled": False}}
    ids = {s.id for s in all_builtin_checks(cfg)}
    assert CHECK_ID not in ids
