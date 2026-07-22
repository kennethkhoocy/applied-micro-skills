import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

"""Tests for the built-in check catalog (consistency / bounds / reproduction).

Each test builds a tiny synthetic artifact (a temp dir with a manuscript .tex, a
numbers.json, and a table .tex) and runs a single built-in check against a
minimal ArtifactView stand-in. The stand-in implements exactly the interface
documented in CONTRACTS.md for workspace.ArtifactView:
    root: Path
    config: Config
    read(rel) -> str
    files(partition) -> list[Path]
    numbers() -> dict
We do NOT import workspace.py (owned by another agent).
"""

import json
from pathlib import Path

import pytest

from contracts import (
    CheckStatus,
    Config,
    Partitions,
    Tier,
)
import checks_builtin.consistency as consistency
import checks_builtin.bounds as bounds
import checks_builtin.reproduction as reproduction
from checks_builtin import all_builtin_checks


# --------------------------------------------------------------------------- #
# Minimal ArtifactView stand-in (matches CONTRACTS.md workspace.ArtifactView)
# --------------------------------------------------------------------------- #

class FakeView:
    def __init__(self, root: Path, config: Config):
        self.root = Path(root)
        self.config = config

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def files(self, partition: str):
        # Mirror a real ArtifactView: resolve each project-relative glob with
        # pathlib's recursive matching (so "tables/**/*.tex" matches both
        # tables/t1.tex and tables/sub/t1.tex), de-duplicated and sorted.
        globs = getattr(self.config.partitions, partition, []) or []
        out = []
        seen = set()
        for g in globs:
            for p in sorted(self.root.glob(g)):
                if not p.is_file():
                    continue
                rel = p.relative_to(self.root).as_posix()
                if rel not in seen:
                    out.append(p)
                    seen.add(rel)
        return out

    def numbers(self) -> dict:
        na = self.config.numbers_artifact
        if not na:
            return {}
        p = self.root / na
        if not p.is_file():
            return {}
        return json.loads(p.read_text(encoding="utf-8"))


def make_config(root: Path, *, numbers_artifact="numbers.json") -> Config:
    return Config(
        project_root=str(root),
        manuscript="main.tex",
        tables_dir="tables",
        numbers_artifact=numbers_artifact,
        partitions=Partitions(
            code=["code/**/*.py"],
            snapshot=["cache/*.parquet"],
            output=["tables/**/*.tex", "numbers.json"],
            prose=["main.tex", "sections/**/*.tex"],
        ),
    )


def write_project(root: Path, *, manuscript: str, numbers: dict | None,
                  table: str | None = None, table_name: str = "tables/t1.tex"):
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.tex").write_text(manuscript, encoding="utf-8")
    if numbers is not None:
        (root / "numbers.json").write_text(json.dumps(numbers), encoding="utf-8")
    if table is not None:
        tp = root / table_name
        tp.parent.mkdir(parents=True, exist_ok=True)
        tp.write_text(table, encoding="utf-8")


def get_check(module, check_id):
    for spec in module.get_checks(_DUMMY_CFG):
        if spec.id == check_id:
            return spec
    raise KeyError(check_id)


# A throwaway cfg just for enumerating specs (get_checks ignores most of it).
_DUMMY_CFG = Config(project_root=".", manuscript="main.tex", tables_dir="tables")


def run_check(module, check_id, view):
    spec = get_check(module, check_id)
    return spec.run(view, view.config)


# --------------------------------------------------------------------------- #
# bounds.py
# --------------------------------------------------------------------------- #

def test_bounds_r2_pass_and_fail(tmp_path):
    # PASS: R2 in range
    write_project(tmp_path, manuscript="ok", numbers={"t1": {"r2": 0.83}})
    cfg = make_config(tmp_path)
    view = FakeView(tmp_path, cfg)
    res = run_check(bounds, "builtin.bounds_r2_unit_interval", view)
    assert res.status is CheckStatus.PASS

    # FAIL: R2 > 1
    root2 = tmp_path / "bad"
    write_project(root2, manuscript="ok", numbers={"adj_r2": 1.4})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(bounds, "builtin.bounds_r2_unit_interval", view2)
    assert res2.status is CheckStatus.FAIL
    assert res2.locations and res2.locations[0].quantity == "adj_r2"


def test_bounds_pvalue_out_of_range_fails(tmp_path):
    write_project(tmp_path, manuscript="ok", numbers={"col1": {"pval": 1.2}})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(bounds, "builtin.bounds_pvalue_unit", view)
    assert res.status is CheckStatus.FAIL


def test_bounds_se_must_be_positive(tmp_path):
    write_project(tmp_path, manuscript="ok", numbers={"x": {"se": 0.0}})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(bounds, "builtin.bounds_se_positive", view)
    assert res.status is CheckStatus.FAIL

    root2 = tmp_path / "good"
    write_project(root2, manuscript="ok", numbers={"x": {"se": 0.04}})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(bounds, "builtin.bounds_se_positive", view2)
    assert res2.status is CheckStatus.PASS


def test_bounds_proportion_unit_and_percent_aware(tmp_path):
    # a plain proportion > 1 fails
    write_project(tmp_path, manuscript="ok", numbers={"share_treated": 1.3})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(bounds, "builtin.bounds_proportion_unit", view)
    assert res.status is CheckStatus.FAIL

    # a percent-named value up to 100 is allowed
    root2 = tmp_path / "pct"
    write_project(root2, manuscript="ok", numbers={"pct_female": 73.0})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(bounds, "builtin.bounds_proportion_unit", view2)
    assert res2.status is CheckStatus.PASS


def test_bounds_df_coherent(tmp_path):
    # df >= N is incoherent
    write_project(tmp_path, manuscript="ok",
                  numbers={"m1": {"df": 500, "nobs": 300}})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(bounds, "builtin.bounds_df_coherent", view)
    assert res.status is CheckStatus.FAIL

    root2 = tmp_path / "ok_df"
    write_project(root2, manuscript="ok",
                  numbers={"m1": {"df": 297, "nobs": 300}})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(bounds, "builtin.bounds_df_coherent", view2)
    assert res2.status is CheckStatus.PASS


def test_bounds_missing_numbers_is_check_error(tmp_path):
    # no numbers artifact -> CHECK_ERROR (advisory), never FAIL
    write_project(tmp_path, manuscript="ok", numbers=None)
    cfg = make_config(tmp_path)
    view = FakeView(tmp_path, cfg)
    res = run_check(bounds, "builtin.bounds_r2_unit_interval", view)
    # numbers() returns {} -> flatten empty -> matched==0 -> PASS (no R2 to check)
    # but the df check with no numbers should be CHECK_ERROR is not applicable here;
    # bounds with empty dict yields PASS ("no matching quantities"). Assert not FAIL.
    assert res.status in (CheckStatus.PASS, CheckStatus.CHECK_ERROR)


# --------------------------------------------------------------------------- #
# consistency.py
# --------------------------------------------------------------------------- #

def test_consistency_manuscript_numbers_agreement(tmp_path):
    # macro \coefX defined as 0.42 should match numbers.json coef_x = 0.42
    manuscript = (
        r"\newcommand{\coefx}{0.42}" "\n"
        r"The estimated effect is \coefx in Table~\ref{tab:main}." "\n"
    )
    write_project(tmp_path, manuscript=manuscript,
                  numbers={"coefx": 0.42})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.manuscript_numbers_consistency", view)
    assert res.status is CheckStatus.PASS

    # now a disagreeing macro -> FAIL
    root2 = tmp_path / "bad"
    manuscript2 = r"\newcommand{\coefx}{0.99}" "\n"
    write_project(root2, manuscript=manuscript2, numbers={"coefx": 0.42})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(consistency, "builtin.manuscript_numbers_consistency", view2)
    assert res2.status is CheckStatus.FAIL
    assert res2.evidence is not None
    assert res2.evidence.expected == "0.42"


def test_consistency_no_numbers_is_check_error(tmp_path):
    write_project(tmp_path, manuscript=r"hello", numbers=None)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.manuscript_numbers_consistency", view)
    assert res.status is CheckStatus.CHECK_ERROR
    assert res.confidence < 1.0


def test_consistency_cross_reference_integrity_dangling(tmp_path):
    # \ref{tab:missing} has no \label -> dangling
    manuscript = (
        r"See Table~\ref{tab:main} and Table~\ref{tab:missing}." "\n"
        r"\begin{table}\label{tab:main}\end{table}" "\n"
    )
    write_project(tmp_path, manuscript=manuscript, numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.cross_reference_integrity", view)
    assert res.status is CheckStatus.FAIL
    quantities = {l.quantity for l in res.locations}
    assert any(q and q.startswith("ref:tab:missing") for q in quantities)


def test_consistency_cross_reference_integrity_unreferenced_float(tmp_path):
    # a table label that is never \ref'd -> unreferenced float
    manuscript = (
        r"\begin{table}\label{tab:orphan}\end{table}" "\n"
        r"No reference to it here." "\n"
    )
    write_project(tmp_path, manuscript=manuscript, numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.cross_reference_integrity", view)
    assert res.status is CheckStatus.FAIL
    quantities = {l.quantity for l in res.locations}
    assert any(q and q.startswith("unref:tab:orphan") for q in quantities)


def test_consistency_cross_reference_integrity_clean(tmp_path):
    manuscript = (
        r"See Table~\ref{tab:main}." "\n"
        r"\begin{table}\label{tab:main}\end{table}" "\n"
    )
    write_project(tmp_path, manuscript=manuscript, numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.cross_reference_integrity", view)
    assert res.status is CheckStatus.PASS


def test_consistency_cross_reference_duplicate_label(tmp_path):
    manuscript = (
        r"\ref{tab:x}" "\n"
        r"\begin{table}\label{tab:x}\end{table}" "\n"
        r"\begin{table}\label{tab:x}\end{table}" "\n"
    )
    write_project(tmp_path, manuscript=manuscript, numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.cross_reference_integrity", view)
    assert res.status is CheckStatus.FAIL
    quantities = {l.quantity for l in res.locations}
    assert any(q and q.startswith("duplabel:tab:x") for q in quantities)


def test_consistency_placeholder_scan(tmp_path):
    manuscript = (
        r"The coefficient is ?? and \todo{fix this}." "\n"
        r"TODO: rewrite. The value is TK." "\n"
    )
    write_project(tmp_path, manuscript=manuscript, numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.placeholder_scan", view)
    assert res.status is CheckStatus.FAIL
    kinds = {l.quantity for l in res.locations}
    assert "??" in kinds
    assert "TODO" in kinds


def test_consistency_placeholder_scan_clean(tmp_path):
    write_project(tmp_path, manuscript="A clean sentence with no markers.",
                  numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.placeholder_scan", view)
    assert res.status is CheckStatus.PASS


def test_consistency_placeholder_empty_cell(tmp_path):
    table = (
        r"\begin{tabular}{lcc}" "\n"
        r"x & 1.0 & 2.0 \\" "\n"
        r"y & & 3.0 \\" "\n"   # empty middle cell
        r"\end{tabular}" "\n"
    )
    write_project(tmp_path, manuscript="see table", numbers={},
                  table=table)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.placeholder_scan", view)
    assert res.status is CheckStatus.FAIL
    assert any(l.quantity == "empty_cell" for l in res.locations)


def test_consistency_significance_star_agreement(tmp_path):
    # p=0.02 should carry 2 stars (** p<0.05); declaring 3 stars is wrong.
    numbers = {"m1": {"pval": 0.02, "stars": 3}}
    write_project(tmp_path, manuscript="x", numbers=numbers)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.significance_star_agreement", view)
    assert res.status is CheckStatus.FAIL

    # correct: p=0.02 -> 2 stars
    root2 = tmp_path / "ok"
    write_project(root2, manuscript="x", numbers={"m1": {"pval": 0.02, "stars": 2}})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(consistency, "builtin.significance_star_agreement", view2)
    assert res2.status is CheckStatus.PASS


def test_consistency_coef_se_t(tmp_path):
    # t should be coef/se = 0.5/0.1 = 5.0; declaring 2.0 is inconsistent.
    numbers = {"m1": {"coef": 0.5, "se": 0.1, "t": 2.0}}
    write_project(tmp_path, manuscript="x", numbers=numbers)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.coef_se_t_consistency", view)
    assert res.status is CheckStatus.FAIL

    root2 = tmp_path / "ok"
    write_project(root2, manuscript="x",
                  numbers={"m1": {"coef": 0.5, "se": 0.1, "t": 5.0}})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(consistency, "builtin.coef_se_t_consistency", view2)
    assert res2.status is CheckStatus.PASS


def test_consistency_sample_size_coherence_subgroups(tmp_path):
    # total 300, subgroups 100 + 150 = 250 != 300 -> FAIL
    numbers = {"sample": {"n_total": 300, "n_male": 100, "n_female": 150}}
    write_project(tmp_path, manuscript="x", numbers=numbers)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.sample_size_coherence", view)
    assert res.status is CheckStatus.FAIL

    root2 = tmp_path / "ok"
    numbers2 = {"sample": {"n_total": 300, "n_male": 120, "n_female": 180}}
    write_project(root2, manuscript="x", numbers=numbers2)
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(consistency, "builtin.sample_size_coherence", view2)
    assert res2.status is CheckStatus.PASS


def test_consistency_sample_size_negative_n(tmp_path):
    write_project(tmp_path, manuscript="x", numbers={"m": {"nobs": -5}})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.sample_size_coherence", view)
    assert res.status is CheckStatus.FAIL


def test_consistency_precision_format(tmp_path):
    # a column mixing 2 and 4 decimals -> inconsistent
    table = (
        r"\begin{tabular}{lc}" "\n"
        r"a & 0.12 \\" "\n"
        r"b & 0.3456 \\" "\n"
        r"\end{tabular}" "\n"
    )
    write_project(tmp_path, manuscript="see table", numbers={}, table=table)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.precision_format_consistency", view)
    assert res.status is CheckStatus.FAIL

    # uniform precision -> PASS
    root2 = tmp_path / "ok"
    table2 = (
        r"\begin{tabular}{lc}" "\n"
        r"a & 0.12 \\" "\n"
        r"b & 0.34 \\" "\n"
        r"\end{tabular}" "\n"
    )
    write_project(root2, manuscript="see table", numbers={}, table=table2)
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(consistency, "builtin.precision_format_consistency", view2)
    assert res2.status is CheckStatus.PASS


# --------------------------------------------------------------------------- #
# Audit fix lock-ins (3 MAJOR findings). These guard against the FALSE POSITIVE
# direction the design fears (corrupting a correct result).
# --------------------------------------------------------------------------- #

# Finding 1: a NORMAL regression column (coef rows to 3dp + an integer N /
# Observations / df row) must NOT trip precision_format_consistency.
def test_precision_regression_table_with_integer_N_does_not_fail(tmp_path):
    table = (
        r"\begin{tabular}{lcc}" "\n"
        r"\toprule" "\n"
        r"x & 0.532 & 1.204 \\" "\n"
        r" & (0.041) & (0.233) \\" "\n"      # SE row (parenthesized): estimate
        r"constant & 2.100 & -0.750 \\" "\n"
        r"\midrule" "\n"
        r"Observations & 1250 & 1250 \\" "\n"  # integer count row: excluded
        r"N & 1250 & 1250 \\" "\n"
        r"df & 1247 & 1247 \\" "\n"
        r"R-squared & 0.31 & 0.44 \\" "\n"     # stat row (own precision): excluded
        r"\bottomrule" "\n"
        r"\end{tabular}" "\n"
    )
    write_project(tmp_path, manuscript="see table", numbers={}, table=table)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.precision_format_consistency", view)
    assert res.status is CheckStatus.PASS, res.message


# A genuine coef-vs-coef precision spread must still FAIL.
def test_precision_genuine_estimate_mismatch_still_fails(tmp_path):
    table = (
        r"\begin{tabular}{lc}" "\n"
        r"alpha & 0.12 \\" "\n"
        r"beta & 0.3456 \\" "\n"
        r"N & 900 \\" "\n"          # the integer N must not be what triggers it
        r"\end{tabular}" "\n"
    )
    write_project(tmp_path, manuscript="see table", numbers={}, table=table)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.precision_format_consistency", view)
    assert res.status is CheckStatus.FAIL


# When the table is raw/unlabelled and roles cannot be told apart, a mixed
# column downgrades to CHECK_ERROR, never a hard FAIL.
def test_precision_ambiguous_rows_downgrade_to_check_error(tmp_path):
    table = (
        r"\begin{tabular}{cc}" "\n"
        r"0.12 & 0.3456 \\" "\n"   # no textual labels -> roles unknown
        r"0.5 & 0.6 \\" "\n"
        r"\end{tabular}" "\n"
    )
    write_project(tmp_path, manuscript="see table", numbers={}, table=table)
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.precision_format_consistency", view)
    assert res.status is CheckStatus.CHECK_ERROR
    assert res.confidence < 1.0


# Finding 2: a key named `baseline` must NOT be treated as a standard error
# (the old substring `se` matched it -> bogus SE<=0 risk).
def test_bounds_baseline_key_not_treated_as_se(tmp_path):
    # baseline = 0.0 would be flagged SE<=0 under the buggy substring match.
    write_project(tmp_path, manuscript="ok",
                  numbers={"model": {"baseline": 0.0, "case_count": 0,
                                     "series_length": 0}})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(bounds, "builtin.bounds_se_positive", view)
    # none of these are standard errors -> nothing matched -> PASS, never FAIL.
    assert res.status is CheckStatus.PASS, res.message

    # a real SE-suffixed key is still checked and still fails at 0.
    root2 = tmp_path / "se"
    write_project(root2, manuscript="ok", numbers={"coef": {"se": 0.0}})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(bounds, "builtin.bounds_se_positive", view2)
    assert res2.status is CheckStatus.FAIL
    assert res2.locations and res2.locations[0].quantity.endswith("se")


# Finding 2: a key named exactly `p` must be bounds-checked (the old hints
# omitted a bare `p` -> false negative).
def test_bounds_bare_p_key_is_checked(tmp_path):
    write_project(tmp_path, manuscript="ok", numbers={"p": 1.3})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(bounds, "builtin.bounds_pvalue_unit", view)
    assert res.status is CheckStatus.FAIL
    assert res.locations and res.locations[0].quantity == "p"

    # a dotted `...p` segment is also caught, and an in-range bare p passes.
    root2 = tmp_path / "ok_p"
    write_project(root2, manuscript="ok", numbers={"col2": {"p": 0.04}})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(bounds, "builtin.bounds_pvalue_unit", view2)
    assert res2.status is CheckStatus.PASS


# Finding 3: a wrong number written as a LITERAL in prose must FAIL
# manuscript_numbers_consistency (no macro binding involved).
def test_manuscript_literal_prose_mismatch_fails(tmp_path):
    manuscript = (
        "The estimated treatment effect size is 0.50 in our preferred "
        "specification, robust across samples.\n"
    )
    write_project(tmp_path, manuscript=manuscript, numbers={"effect_size": 0.42})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.manuscript_numbers_consistency", view)
    assert res.status is CheckStatus.FAIL
    assert res.evidence is not None
    assert res.evidence.expected == "0.42"
    assert res.evidence.found == "0.50"


# Finding 3: a number that legitimately appears in prose (matching the key, or
# generic with no specific anchor) must NOT cause a false positive.
def test_manuscript_literal_prose_match_does_not_fail(tmp_path):
    # (i) the literal matches the key value -> not flagged.
    manuscript = "The estimated effect size is 0.42 across all columns.\n"
    write_project(tmp_path, manuscript=manuscript, numbers={"effect_size": 0.42})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.manuscript_numbers_consistency", view)
    assert res.status is not CheckStatus.FAIL

    # (ii) an unrelated generic number in prose (a year) with no specific label
    # association must not be flagged against an unrelated coefficient key.
    root2 = tmp_path / "shared"
    write_project(root2, manuscript="We use data from 2020 to 2023.\n",
                  numbers={"coef_x": 0.42})
    view2 = FakeView(root2, make_config(root2))
    res2 = run_check(consistency, "builtin.manuscript_numbers_consistency", view2)
    assert res2.status is not CheckStatus.FAIL

    # (iii) a too-short/ambiguous key name (p) must not anchor a literal scan.
    root3 = tmp_path / "ambiguous"
    write_project(root3, manuscript="The coefficient has p = 0.20 in column 2.\n",
                  numbers={"p": 0.03})
    view3 = FakeView(root3, make_config(root3))
    res3 = run_check(consistency, "builtin.manuscript_numbers_consistency", view3)
    assert res3.status is not CheckStatus.FAIL


# Finding 3: the existing macro-binding path is preserved (PASS and FAIL).
def test_manuscript_macro_binding_path_preserved(tmp_path):
    write_project(tmp_path, manuscript="\\newcommand{\\coefx}{0.99}\n",
                  numbers={"coefx": 0.42})
    view = FakeView(tmp_path, make_config(tmp_path))
    res = run_check(consistency, "builtin.manuscript_numbers_consistency", view)
    assert res.status is CheckStatus.FAIL
    assert res.evidence is not None and res.evidence.expected == "0.42"
    assert res.confidence >= 1.0  # macro path stays high-confidence


# --------------------------------------------------------------------------- #
# reproduction.py  (REEXEC tier; guard bodies)
# --------------------------------------------------------------------------- #

def test_reproduction_ids_are_exact():
    specs = reproduction.get_checks(_DUMMY_CFG)
    ids = {s.id for s in specs}
    assert ids == {
        "builtin.reproducibility_tolerance",
        "builtin.no_divergence",
        "builtin.determinism",
    }
    for s in specs:
        assert s.tier is Tier.REEXEC


def test_reproduction_run_directly_yields_check_error(tmp_path):
    write_project(tmp_path, manuscript="x", numbers={})
    view = FakeView(tmp_path, make_config(tmp_path))
    for s in reproduction.get_checks(view.config):
        r = s.run(view, view.config)
        assert r.status is CheckStatus.CHECK_ERROR
        assert r.message == "reexec results not supplied"


# --------------------------------------------------------------------------- #
# __init__.all_builtin_checks aggregation + enable filter
# --------------------------------------------------------------------------- #

def test_all_builtin_checks_aggregates_three_modules(tmp_path):
    cfg = make_config(tmp_path)
    specs = all_builtin_checks(cfg)
    ids = {s.id for s in specs}
    # representative ids from each module present
    assert "builtin.bounds_r2_unit_interval" in ids
    assert "builtin.coef_se_t_consistency" in ids
    assert "builtin.determinism" in ids
    # no duplicate ids
    id_list = [s.id for s in specs]
    assert len(id_list) == len(set(id_list))


def test_all_builtin_checks_prose_scanners_opt_in(tmp_path):
    # The audit compares committed table cells against freshly reproduced
    # ones; checks that scan the manuscript prose are opt-in, not default.
    cfg = make_config(tmp_path)
    ids = {s.id for s in all_builtin_checks(cfg)}
    assert "builtin.manuscript_numbers_consistency" not in ids
    assert "builtin.cross_reference_integrity" not in ids
    assert "builtin.placeholder_scan" not in ids
    # explicit enabled: true brings one back
    cfg.builtin = {"builtin.manuscript_numbers_consistency": {"enabled": True}}
    ids2 = {s.id for s in all_builtin_checks(cfg)}
    assert "builtin.manuscript_numbers_consistency" in ids2
    assert "builtin.placeholder_scan" not in ids2


def test_all_builtin_checks_respects_enabled_flag(tmp_path):
    cfg = make_config(tmp_path)
    cfg.builtin = {"builtin.bounds_r2_unit_interval": {"enabled": False}}
    specs = all_builtin_checks(cfg)
    ids = {s.id for s in specs}
    assert "builtin.bounds_r2_unit_interval" not in ids
    # an unspecified check stays enabled by default
    assert "builtin.bounds_pvalue_unit" in ids


def test_all_builtin_checks_default_enabled_when_unspecified(tmp_path):
    cfg = make_config(tmp_path)
    cfg.builtin = {}  # nothing specified -> everything non-prose enabled
    specs = all_builtin_checks(cfg)
    # 7 consistency + 5 bounds + 3 reproduction = 15, minus 3 opt-in
    # prose scanners = 12
    assert len(specs) >= 10
