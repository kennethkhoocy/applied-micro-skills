"""Lock-in tests for tablegen.py -- the deterministic fragment renderer.

Covers every line kind, placeholder substitution from the shared tables[...]
values, the fail-closed digit lint, render errors (missing rows, bad spans,
unknown kinds), render_all's artifact contract, the CLI write/--check modes,
and -- critically -- that rendered output stays parseable by the parse-and-
compare crux's own parser (defense in depth: both certification paths run on
the same generated fragment).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import tablegen
from checks_builtin import consistency


def _numbers() -> dict:
    """A representative artifact exercising every line kind, including the two
    parse-and-compare gaps (composite cell second token; numeric spanning
    descriptor row) that generation certifies by byte identity."""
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
                "_cyber_cells": ["7,763"],
                "_bertopic_fy": ["53,170"],
            },
        },
        "layouts": {
            "Table 1": {
                "fragment": "table_01",
                "ncols": 3,
                "lines": [
                    {"kind": "colnums"},
                    {"kind": "header", "cells": ["Cyber", "Tech", ""]},
                    {"kind": "cmidrule", "ranges": [[2, 3]]},
                    {"kind": "midrule"},
                    {"kind": "panel", "text": "Panel A: Main Results"},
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


def _render() -> str:
    nums = _numbers()
    return tablegen.render_fragment(
        nums["layouts"]["Table 1"], nums["tables"]["Table 1"], "Table 1")


def test_render_is_deterministic():
    assert _render() == _render()


def test_coef_row_renders_values_stars_paren_and_blank_column():
    text = _render()
    assert "0.460\\sym{**}" in text
    assert "0.480\\sym{***}" in text
    assert "(0.010)" in text and "(0.007)" in text
    # the third (empty-string) column stays blank on both lines
    coef_line = next(ln for ln in text.split("\n") if "0.460" in ln)
    assert coef_line.rstrip().endswith("\\\\")
    assert "0.460" in coef_line and coef_line.count("&") == 3


def test_placeholders_resolve_from_shared_tables_values():
    text = _render()
    assert "BERTopic Risk Exposures (53,170 firm-years):" in text
    assert "10.8\\% of authoritative cells (7,763 cells)" in text
    assert "\\multicolumn{1}{c}{1.18}" in text


def test_every_structural_kind_renders():
    text = _render()
    assert "\\multicolumn{1}{c}{(1)}" in text          # colnums
    assert "\\multicolumn{1}{c}{Cyber}" in text         # header
    assert "\\cmidrule(lr){2-3}" in text                # cmidrule
    assert "\\midrule" in text and "\\addlinespace" in text
    assert "\\textit{Panel A: Main Results}" in text    # panel
    assert "\\multicolumn{1}{c}{Yes}" in text           # indicator
    assert "\\multicolumn{1}{c}{0.120}" in text         # centered stat


def test_digit_lint_blocks_literal_numbers_in_raw_and_templates():
    nums = _numbers()
    layout = nums["layouts"]["Table 1"]
    layout["lines"].append({"kind": "raw", "text": "Observations & 4000 \\\\"})
    with pytest.raises(tablegen.TableGenError, match="literal digit"):
        tablegen.render_fragment(layout, nums["tables"]["Table 1"], "Table 1")
    layout["lines"][-1]["allow_digits"] = True
    assert "Observations & 4000" in tablegen.render_fragment(
        layout, nums["tables"]["Table 1"], "Table 1")
    # a template literal digit (outside a placeholder) is equally blocked
    layout["lines"][-1] = {"kind": "spanrow", "groups": [
        {"span": 4, "align": "l", "template": "based on 7,763 cells"}]}
    with pytest.raises(tablegen.TableGenError, match="literal digit"):
        tablegen.render_fragment(layout, nums["tables"]["Table 1"], "Table 1")


def test_undeclared_digit_placeholder_fails_closed():
    # Audit #5 High: "{n7763}" is placeholder-shaped but undeclared; it must not
    # render literally. The lint counts it as literal text; with the lint waived,
    # template filling still refuses a digit-bearing undeclared placeholder.
    nums = _numbers()
    rows = nums["tables"]["Table 1"]
    layout = nums["layouts"]["Table 1"]
    layout["lines"].append({"kind": "spanrow", "groups": [
        {"span": 4, "align": "l", "template": "based on {n7763} cells"}]})
    with pytest.raises(tablegen.TableGenError, match="literal digit"):
        tablegen.render_fragment(layout, rows, "Table 1")
    layout["lines"][-1]["allow_digits"] = True
    with pytest.raises(tablegen.TableGenError, match="undeclared placeholder"):
        tablegen.render_fragment(layout, rows, "Table 1")


def test_unicode_numeric_glyphs_trip_the_lint():
    # Audit #5 High: numeric glyphs outside \d (superscripts, fractions,
    # non-Latin digits) must not slip past the lint.
    nums = _numbers()
    rows = nums["tables"]["Table 1"]
    layout = nums["layouts"]["Table 1"]
    for glyph in ("x²", "½ share", "٧ cells"):   # ², ½, ٧
        layout["lines"].append({"kind": "raw", "text": glyph})
        with pytest.raises(tablegen.TableGenError, match="literal digit"):
            tablegen.render_fragment(layout, rows, "Table 1")
        layout["lines"].pop()


def test_header_digits_need_explicit_waiver():
    nums = _numbers()
    layout = nums["layouts"]["Table 1"]
    layout["lines"][1] = {"kind": "header", "cells": ["2016", "2019", "2022"]}
    with pytest.raises(tablegen.TableGenError, match="literal digit"):
        tablegen.render_fragment(layout, nums["tables"]["Table 1"], "Table 1")
    layout["lines"][1]["allow_digits"] = True
    assert "\\multicolumn{1}{c}{2016}" in tablegen.render_fragment(
        layout, nums["tables"]["Table 1"], "Table 1")


def test_missing_row_and_bad_index_fail_closed():
    nums = _numbers()
    layout = nums["layouts"]["Table 1"]
    rows = nums["tables"]["Table 1"]
    layout["lines"].append({"kind": "coef", "label": "PhantomRow"})
    with pytest.raises(tablegen.TableGenError, match="PhantomRow"):
        tablegen.render_fragment(layout, rows, "Table 1")
    layout["lines"][-1] = {"kind": "spanrow", "groups": [
        {"span": 4, "align": "l", "template": "{v}",
         "values": {"v": ["Asymmetry ratio", 7]}}]}
    with pytest.raises(tablegen.TableGenError, match="out of range"):
        tablegen.render_fragment(layout, rows, "Table 1")


def test_structural_defects_fail_closed():
    nums = _numbers()
    rows = nums["tables"]["Table 1"]
    base = {"fragment": "t", "ncols": 3}
    with pytest.raises(tablegen.TableGenError, match="unknown kind"):
        tablegen.render_fragment(
            {**base, "lines": [{"kind": "nope"}]}, rows, "T")
    with pytest.raises(tablegen.TableGenError, match="spans"):
        tablegen.render_fragment(
            {**base, "lines": [{"kind": "spanrow", "groups": [
                {"span": 9, "align": "l", "template": "x"}]}]}, rows, "T")
    with pytest.raises(tablegen.TableGenError, match="expected 3"):
        tablegen.render_fragment(
            {**base, "lines": [{"kind": "header", "cells": ["a"]}]}, rows, "T")
    with pytest.raises(tablegen.TableGenError, match="ncols"):
        tablegen.render_fragment({"lines": [{"kind": "midrule"}]}, rows, "T")


def test_render_all_contract():
    nums = _numbers()
    out = tablegen.render_all(nums)
    assert set(out) == {"table_01"}
    # no layouts / no fragment stem / no shared tables entry all raise
    with pytest.raises(tablegen.TableGenError, match="layouts"):
        tablegen.render_all({"tables": {}})
    broken = _numbers()
    del broken["layouts"]["Table 1"]["fragment"]
    with pytest.raises(tablegen.TableGenError, match="fragment"):
        tablegen.render_all(broken)
    orphan = _numbers()
    orphan["layouts"]["Table 9"] = orphan["layouts"].pop("Table 1")
    with pytest.raises(tablegen.TableGenError, match="tables"):
        tablegen.render_all(orphan)


def test_strip_final_backslash_option():
    nums = _numbers()
    layout = nums["layouts"]["Table 1"]
    layout["strip_final_backslash"] = True
    text = tablegen.render_fragment(layout, nums["tables"]["Table 1"], "Table 1")
    assert not text.rstrip().endswith("\\\\")


def test_rendered_fragment_parses_under_the_crux_parser():
    """Defense in depth: the parse-and-compare crux must still see the rendered
    table's numeric rows, with labels matching the tables[...] keys."""
    rows = consistency._fragment_rows(_render())
    by_label = {label: (coef, paren, stars) for _p, label, coef, paren, stars in rows}
    assert by_label["exposure j k t"][0][:2] == ["0.460", "0.480"]
    assert by_label["exposure j k t"][1][:2] == ["0.010", "0.007"]
    assert "observations" in by_label and "dv mean" in by_label
    assert by_label["asymmetry ratio"][0] == ["1.18"]
    # the composite cell's FIRST token is parser-visible under the label "cyber"
    # (the \quad strips); its second token (7,763) is regeneration-only territory
    assert by_label["cyber"][0] == ["10.8"]


def test_cli_write_then_check_then_mutation(tmp_path):
    numbers_path = tmp_path / "numbers.json"
    numbers_path.write_text(json.dumps(_numbers()), encoding="utf-8")
    tdir = tmp_path / "Tables"

    assert tablegen.main(["--numbers", str(numbers_path),
                          "--tables-dir", str(tdir)]) == 0
    frag = tdir / "table_01.tex"
    assert frag.is_file()

    assert tablegen.main(["--numbers", str(numbers_path),
                          "--tables-dir", str(tdir), "--check"]) == 0

    frag.write_text(frag.read_text(encoding="utf-8").replace("0.480", "9.999"),
                    encoding="utf-8")
    assert tablegen.main(["--numbers", str(numbers_path),
                          "--tables-dir", str(tdir), "--check"]) == 1

    broken = _numbers()
    del broken["layouts"]["Table 1"]["fragment"]
    numbers_path.write_text(json.dumps(broken), encoding="utf-8")
    assert tablegen.main(["--numbers", str(numbers_path),
                          "--tables-dir", str(tdir), "--check"]) == 2
