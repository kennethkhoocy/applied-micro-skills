"""Direct lock-in tests for builtin.table_source_agreement -- the table audit.

Covers the manuscript-anchored map (file# != Table#), brace-aware \\specialcell row
splitting, \\multicolumn numeric unwrapping, display-precision comparison against a
full-precision source, paper-number keying, missing-row detection, and a faithful PASS.
"""
import sys, pathlib, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

from contracts import Config, Partitions, Tolerance
import workspace
from checks_builtin import consistency

# Manuscript order: \estauto of table_04 FIRST (paper Table 1), table_01 SECOND (Table 2).
MANUSCRIPT = (
    r"\begin{table}\caption{H1}\centering\estauto{Tables/table_04.tex}{2}{c}\end{table}" "\n"
    r"\begin{table}\caption{H2}\centering\estauto{Tables/table_01.tex}{1}{c}\end{table}" "\n"
)
# table_04 (paper Table 1): a multi-line \specialcell label, a \multicolumn numeric Panel-B row.
FRAG_04 = (
    r"                    &\multicolumn{1}{c}{(1)}         &\multicolumn{1}{c}{(2)}         \\" "\n"
    r"\midrule" "\n"
    r"\specialcell{Treatment\\(lagged)}  &       0.513\sym{***}&       1.798\sym{***}\\" "\n"
    r"                    &     (0.000)         &     (0.000)         \\" "\n"
    r"Observations        &        1,209        &        1,209        \\" "\n"
    r"\midrule" "\n"
    r"\multicolumn{3}{l}{\textit{Panel B}} \\" "\n"
    r"\multicolumn{2}{l}{Asymmetry ratio}          &\multicolumn{1}{c}{1.18}  \\" "\n"
)
FRAG_01 = (
    r"Exposure &       0.480\sym{***}\\" "\n"
    r"         &     (0.007)         \\" "\n"
)


def _setup(tmp_path):
    proj = tmp_path / "project"
    (proj / "Tables").mkdir(parents=True)
    (proj / "results_v2.tex").write_text(MANUSCRIPT, encoding="utf-8")
    (proj / "Tables" / "table_04.tex").write_text(FRAG_04, encoding="utf-8")
    (proj / "Tables" / "table_01.tex").write_text(FRAG_01, encoding="utf-8")
    cfg = Config(project_root=str(proj), manuscript="results_v2.tex", tables_dir="Tables",
                 numbers_artifact="numbers.json",
                 partitions=Partitions(prose=["results_v2.tex"], output=["Tables/*.tex"]),
                 tolerance=Tolerance(display_precision=True, relative=1e-6))
    return proj, cfg


def _run(proj, cfg, tables):
    (proj / "numbers.json").write_text(json.dumps({"tables": tables}), encoding="utf-8")
    check = consistency._table_source_agreement("builtin.table_source_agreement")
    return check(workspace.view(proj, cfg), cfg)


def test_manuscript_map_file_number_is_not_table_number(tmp_path):
    proj, cfg = _setup(tmp_path)
    by_no, _ = consistency._manuscript_table_map(workspace.view(proj, cfg))
    assert by_no[1] == "table_04"   # paper Table 1 is the table_04 fragment, NOT table_01
    assert by_no[2] == "table_01"


def test_specialcell_multiline_label_not_split(tmp_path):
    # The \specialcell{Treatment\\(lagged)} row must stay ONE row with both coef cells,
    # and the label must keep both lines (not collapse to "lagged").
    rows = consistency._fragment_rows(FRAG_04)
    treat = [r for r in rows if "treatment" in r[1]]
    assert treat, [r[1] for r in rows]
    panel, label, coef, paren, stars = treat[0]
    assert "lagged" in label                      # both lines preserved
    assert coef == ["0.513", "1.798"]             # not split by the internal \\
    assert paren == ["0.000", "0.000"]


def test_multicolumn_numeric_cell_is_read():
    assert consistency._cell_to_float(r"\multicolumn{1}{c}{1.18}") == 1.18
    assert consistency._cell_token(r"\multicolumn{1}{c}{1.18}") == "1.18"


def test_full_precision_source_matches_rounded_cell(tmp_path):
    proj, cfg = _setup(tmp_path)
    # Spec BOTH manuscript tables so coverage is full (the fail-closed gate requires it);
    # this test isolates the display-precision match on Table 1.
    r = _run(proj, cfg, {"Table 1": {"Treatment (lagged)": {"coef": ["", "1.7977785"]},
                                     "Asymmetry ratio": {"coef": ["1.18"]},
                                     "Observations": ["1,209", "1,209"]},
                         "Table 2": {"Exposure": {"coef": ["0.480"]}}})
    assert r.status.value == "pass", r.message     # 1.7977785 == displayed 1.798 at 3 dp


def test_paper_number_keying_audits_correct_fragment_and_reports_table_n(tmp_path):
    proj, cfg = _setup(tmp_path)
    r = _run(proj, cfg, {"Table 1": {"Treatment (lagged)": {"coef": ["", "9.999"]}}})
    assert r.status.value == "fail"
    assert any(loc.table == "Table 1" for loc in r.locations)


def test_missing_source_row_fails(tmp_path):
    proj, cfg = _setup(tmp_path)
    r = _run(proj, cfg, {"Table 1": {"PhantomRow": ["", "1.0"]}})
    assert r.status.value == "fail"
    assert any("MISSING_ROW" in (loc.cell or "") for loc in r.locations)


def test_faithful_table_passes(tmp_path):
    proj, cfg = _setup(tmp_path)
    r = _run(proj, cfg, {
        "Table 1": {
            "Treatment (lagged)": {"coef": ["0.513", "1.798"], "paren": ["0.000", "0.000"],
                                   "stars": ["***", "***"]},
            "Asymmetry ratio": {"coef": ["1.18"]},
            "Observations": ["1,209", "1,209"]},
        "Table 2": {
            "Exposure": {"coef": ["0.480"], "paren": ["0.007"], "stars": ["***"]}}})
    assert r.status.value == "pass", r.message


def test_stale_star_is_caught(tmp_path):
    proj, cfg = _setup(tmp_path)
    # source says col 2 should have 0 stars ("0", since "" means skip), but the table
    # displays *** -> FAIL. (col 1 "***" matches the displayed ***.)
    r = _run(proj, cfg, {"Table 1": {
        "Treatment (lagged)": {"coef": ["0.513", "1.798"], "stars": ["***", "0"]}}})
    assert r.status.value == "fail"
    assert any("stars" in (loc.cell or "") for loc in r.locations)


def test_partial_coverage_fails(tmp_path):
    # Only Table 1 specced; Table 2 (table_01) has a displayed fragment but NO source
    # spec. Fail-closed: a manuscript table left unaudited must FAIL, not pass-with-NOTE.
    proj, cfg = _setup(tmp_path)
    r = _run(proj, cfg, {"Table 1": {"Treatment (lagged)": {"coef": ["0.513", "1.798"]}}})
    assert r.status.value == "fail", r.message
    assert any("NO_SOURCE_SPEC" in (loc.cell or "") for loc in r.locations)
    assert any(loc.table == "Table 2" for loc in r.locations)


def test_no_numbers_artifact_is_not_pass(tmp_path):
    # An empty/absent numbers.json must not silently certify: the crux returns a
    # non-PASS status (check_error); the driver's required-checks gate then blocks
    # convergence (see tests/test_required_checks_gate.py).
    proj, cfg = _setup(tmp_path)
    (proj / "numbers.json").write_text("{}", encoding="utf-8")
    check = consistency._table_source_agreement("builtin.table_source_agreement")
    r = check(workspace.view(proj, cfg), cfg)
    assert r.status.value != "pass", r.message
    assert r.status.value == "check_error", r.message


def test_row_coverage_gap_fails(tmp_path):
    # Both tables have a spec and Table 2 is fully covered, but Table 1's Panel B
    # "Asymmetry ratio" ESTIMATE row has no source spec -> row-level coverage FAIL.
    proj, cfg = _setup(tmp_path)
    r = _run(proj, cfg, {
        "Table 1": {"Treatment (lagged)": {"coef": ["0.513", "1.798"]}},
        "Table 2": {"Exposure": {"coef": ["0.480"]}}})
    assert r.status.value == "fail", r.message
    assert any("ROW_NO_SOURCE_SPEC" in (loc.cell or "") for loc in r.locations)


def test_every_numeric_row_required_including_counts(tmp_path):
    # Fail-closed row coverage requires EVERY displayed numeric row, including count /
    # summary rows like "Observations" (a wrong N is exactly what must be caught). Omitting
    # the Observations spec is now a coverage failure, not a silent pass.
    proj, cfg = _setup(tmp_path)
    r = _run(proj, cfg, {
        "Table 1": {"Treatment (lagged)": {"coef": ["0.513", "1.798"]},
                    "Asymmetry ratio": {"coef": ["1.18"]}},
        "Table 2": {"Exposure": {"coef": ["0.480"]}}})
    assert r.status.value == "fail", r.message
    assert any("observations" in (loc.cell or "").lower() for loc in r.locations)


def test_absent_fragment_file_fails(tmp_path):
    # The manuscript \estauto-includes Table 2 (table_01), but its fragment file is
    # absent from the output partition -> fail-closed FRAGMENT_FILE_ABSENT, not a silent
    # drop that would renumber the paper tables.
    proj, cfg = _setup(tmp_path)
    (proj / "Tables" / "table_01.tex").unlink()
    r = _run(proj, cfg, {
        "Table 1": {"Treatment (lagged)": {"coef": ["0.513", "1.798"]},
                    "Asymmetry ratio": {"coef": ["1.18"]}}})
    assert r.status.value == "fail", r.message
    assert any("FRAGMENT_FILE_ABSENT" in (loc.cell or "") for loc in r.locations)
    assert any(loc.table == "Table 2" for loc in r.locations)


def test_cell_to_float_handles_footnotesize_percent_and_times():
    # Parser completeness: a numeric cell wrapped in \footnotesize, or suffixed with \% or
    # $\times$, now coerces to its value, so _fragment_rows emits the row and row-level
    # coverage sees it -- previously these rows were skipped and silently un-audited.
    assert consistency._cell_to_float(r"56.4\%") == 56.4
    assert consistency._cell_to_float(r"3.95$\times$") == 3.95
    assert consistency._cell_to_float(r"\footnotesize 0.017") == 0.017
    assert consistency._cell_to_float(r"\multicolumn{1}{c}{\footnotesize 9.999}") == 9.999
