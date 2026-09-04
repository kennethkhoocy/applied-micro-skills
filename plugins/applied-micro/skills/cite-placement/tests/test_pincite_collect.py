import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
from pincite_pass import (canonical_citation, context_hash,  # noqa: E402
                          extract_case_cite, footnote_context,
                          mask_tex_comments, work_type)
from short_form import extract_footnotes  # noqa: E402

TEX = r"""
\documentclass{article}
\begin{document}
Rules are costly to promulgate.\footnote{%CITE-PLACED
\textit{See} Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}

Standards defer content to adjudication.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992); Frank Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984).}
\end{document}
"""

CITATIONS = [
    {"cite_key": "kaplow1992rules", "title": "Rules Versus Standards: An Economic Analysis",
     "authors": "Louis Kaplow", "year": "1992", "journal": "Duke Law Journal",
     "doi": "10.2307/1372840"},
    {"cite_key": "easterbrook1984limits", "title": "The Limits of Antitrust",
     "authors": "Frank Easterbrook", "year": "1984", "journal": "Texas Law Review", "doi": ""},
]


def run_collect(tmp_path, tex=TEX, citations=CITATIONS):
    out_tex = tmp_path / "ms_cited.tex"
    out_tex.write_text(tex, encoding="utf-8")
    pdir = tmp_path / "placement"
    pdir.mkdir(exist_ok=True)
    (pdir / "citations.json").write_text(json.dumps(citations), encoding="utf-8")
    cfg = {"pipeline": "footnotes", "input_format": "tex", "output_tex": str(out_tex),
           "citation_style": "bluebook", "pincites": True, "pdf_folder": None,
           "input_tex": str(out_tex), "input_xlsx": "x.xlsx", "project_folder": None,
           "replan": False, "auto_approve": True, "citation_mode": "selective",
           "verify_citations": False}
    (pdir / "run_config.json").write_text(json.dumps(cfg), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SKILL / "scripts" / "pincite_pass.py"),
                        "collect", "--config", str(pdir / "run_config.json")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    # the stage's own report lines, for the tests that read what collect told
    # the operator rather than what it wrote to disk
    run_collect.stdout = r.stdout
    return pdir / "pincite"


def test_collect_targets_and_works(tmp_path):
    pdir = run_collect(tmp_path)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert set(works) == {"kaplow1992rules", "easterbrook1984limits"}
    assert works["kaplow1992rules"]["doi"] == "10.2307/1372840"
    assert works["kaplow1992rules"]["legal_cite"] == "42 Duke L.J. 557"
    rows = [json.loads(l) for l in (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    ids = {r["occurrence_id"] for r in rows}
    assert ids == {"kaplow1992rules#fn1", "kaplow1992rules#fn2", "easterbrook1984limits#fn2"}
    k1 = next(r for r in rows if r["occurrence_id"] == "kaplow1992rules#fn1")
    assert "42 \\textsc{Duke L.J.}" in k1["citation_raw"]
    assert "costly to promulgate" in k1["context"]
    assert "\\footnote" not in k1["context"]


def test_collect_targets_carry_context_hash(tmp_path):
    pdir = run_collect(tmp_path)
    rows = [json.loads(l) for l in (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        assert r["context_hash"] == context_hash(r["citation_raw"], r["context"])
    # the two Kaplow occurrences differ only in context: distinct hashes
    k1, k2 = (next(r for r in rows if r["occurrence_id"] == f"kaplow1992rules#fn{n}")
              for n in (1, 2))
    assert k1["context_hash"] != k2["context_hash"]


def test_collect_idempotent(tmp_path):
    pdir = run_collect(tmp_path)
    before = (pdir / "targets.jsonl").read_text(encoding="utf-8")
    # second run overwrites deterministically, no duplicates
    run_collect(tmp_path)
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8") == before


# --- v2: work typing ------------------------------------------------------

def test_work_type_from_entry_type():
    for entry, want in [("article", "article"), ("techreport", "article"),
                        ("unpublished", "article"), ("book", "book"),
                        ("incollection", "chapter")]:
        rec = {"title": "The Modern Corporation and Private Property",
               "entry_type": entry, "journal": "", "publisher": "Macmillan"}
        assert work_type(rec) == want, entry
    # an entry_type outside the ingest vocabulary falls back to article
    assert work_type({"title": "Something Long Enough", "entry_type": "misc"}) == "article"


def test_work_type_inference_without_entry_type():
    assert work_type({"title": "Rules Versus Standards", "journal": "Duke Law Journal"}) == "article"
    assert work_type({"title": "Ownership of the Firm",
                      "booktitle": "The Economics of Organization"}) == "chapter"
    assert work_type({"title": "The Anatomy of Corporate Law",
                      "publisher": "Oxford University Press"}) == "book"
    assert work_type({"title": "An Untyped Working Draft"}) == "article"
    # booktitle wins over publisher
    assert work_type({"title": "A Chapter With Both", "booktitle": "A Collection",
                      "publisher": "Harvard University Press"}) == "chapter"


def test_work_type_case_titles():
    assert work_type({"title": "Roe v. Wade", "journal": ""}) == "case"
    assert work_type({"title": "Roe v Wade", "journal": ""}) == "case"
    # a case record may carry stray fields; the versus test still wins
    assert work_type({"title": "Marbury v. Madison", "journal": "",
                      "publisher": "West", "entry_type": "book"}) == "case"
    # a journal means an article, whatever the title looks like
    assert work_type({"title": "Rules v. Standards", "journal": "Duke Law Journal"}) == "article"
    # "Versus" spelled out is not the versus pattern
    assert work_type({"title": "Rules Versus Standards: An Economic Analysis",
                      "journal": "Duke Law Journal"}) == "article"


# --- v2: case cite extraction ---------------------------------------------

CASE_RAWS = [
    (r"\textit{See} \textit{Roe v.\ Wade}, 410 U.S. 113 (1973).", "410 U.S. 113"),
    (r"\textit{Smith v.\ Jones}, 550 F.3d 1049 (7th Cir.\ 2008).", "550 F.3d 1049"),
    (r"\textit{In re Caremark Int'l Inc. Deriv. Litig.}, 698 A.2d 959 (Del. Ch. 1996).",
     "698 A.2d 959"),
    (r"\emph{Rucho v.\ Common Cause}, 139 S. Ct. 2551 (2019).", "139 S. Ct. 2551"),
    (r"\textit{Doe v.\ Roe}, 45 F. Supp. 2d 321 (S.D.N.Y.\ 1999).", "45 F. Supp. 2d 321"),
]


def test_extract_case_cite_reporter_forms():
    for raw, want in CASE_RAWS:
        assert extract_case_cite(raw) == want, raw


def test_extract_case_cite_none():
    # no reporter cite at all: the year parenthetical must not become the page
    assert extract_case_cite(r"\textit{Marbury v.\ Madison} (1803).") is None
    assert extract_case_cite(r"\textit{Roe v.\ Wade}, 410 U.S. (1973).") is None
    # law-review cites are \textsc and belong to extract_legal_cite
    assert extract_case_cite(
        r"Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, "
        r"42 \textsc{Duke L.J.}\ 557 (1992).") is None


def test_extract_case_cite_first_page_not_pincite():
    assert extract_case_cite(r"\textit{Roe v.\ Wade}, 410 U.S. 113, 116 (1973).") == "410 U.S. 113"


# --- v2: collect end-to-end on a case footnote ----------------------------

CASE_TEX = r"""
\documentclass{article}
\begin{document}
The right was constitutionalized in 1973.\footnote{%CITE-PLACED
\textit{See} \textit{Roe v.\ Wade}, 410 U.S. 113 (1973).}
\end{document}
"""

CASE_CITATIONS = [
    {"cite_key": "roe1973", "title": "Roe v. Wade", "authors": "", "year": "1973",
     "journal": "", "doi": "", "entry_type": "unpublished"},
    # 8 normalized chars but not a case: still dropped by the length guard
    {"cite_key": "short1999", "title": "Tax Rules", "authors": "A. Author",
     "year": "1999", "journal": "Tax Law Review", "doi": "", "entry_type": "article"},
]


def test_collect_case_work(tmp_path):
    pdir = run_collect(tmp_path, tex=CASE_TEX, citations=CASE_CITATIONS)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert set(works) == {"roe1973"}          # short non-case title dropped
    w = works["roe1973"]
    assert w["type"] == "case"
    assert w["case_cite"] == "410 U.S. 113"
    assert w["start_page"] == 113
    assert w["legal_cite"] is None
    rows = [json.loads(l) for l in (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["roe1973#fn1"]


def test_collect_article_typing_unchanged(tmp_path):
    pdir = run_collect(tmp_path)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    for w in works.values():
        assert w["type"] == "article"
        assert w["case_cite"] is None
        assert w["start_page"] is None


# --- one citation, one work (substring titles) ----------------------------

# "Corporate Governance" is a substring of "Corporate Governance in China":
# both works match this footnote's single citation.
SUBSTRING_TEX = r"""
\documentclass{article}
\begin{document}
Boards there answer to the party.\footnote{%CITE-PLACED
Jane Doe, \textit{Corporate Governance in China}, 20 \textsc{J. Corp. L.}\ 1 (2001).}
\end{document}
"""

SUBSTRING_CITATIONS = [
    {"cite_key": "roe2003governance", "title": "Corporate Governance",
     "authors": "Mark Roe", "year": "2003", "journal": "Yale Law Journal", "doi": "",
     "entry_type": "article"},
    {"cite_key": "doe2001china", "title": "Corporate Governance in China",
     "authors": "Jane Doe", "year": "2001", "journal": "Journal of Corporation Law",
     "doi": "", "entry_type": "article"},
]


def test_collect_longest_title_wins(tmp_path):
    pdir = run_collect(tmp_path, tex=SUBSTRING_TEX, citations=SUBSTRING_CITATIONS)
    rows = [json.loads(l) for l in (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    # the citation belongs to the China article alone; the shorter title,
    # which also sits inside it, gets no target from this raw
    assert [r["occurrence_id"] for r in rows] == ["doe2001china#fn1"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert set(works) == {"doe2001china"}


def test_collect_works_json_only_placed_records(tmp_path):
    unplaced = dict(SUBSTRING_CITATIONS[0], cite_key="never2010placed",
                    title="A Work Nobody Cited Anywhere")
    pdir = run_collect(tmp_path, tex=SUBSTRING_TEX,
                       citations=SUBSTRING_CITATIONS + [unplaced])
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert "never2010placed" not in works       # acquire must not download it
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    # the shorter title WAS in the manuscript, inside the China article's
    # title field, and the footnote and the reason it was refused there are
    # what the operator needs; only the work nothing cites anywhere gets the
    # generic summary (r1-m2)
    assert unmatched == [
        {"cite_key": "never2010placed", "reason": "no footnote match"},
        {"cite_key": "roe2003governance", "footnote": 1,
         "reason": "title matched only inside another work's title"}]


def test_collect_unmatched_records_short_title(tmp_path):
    pdir = run_collect(tmp_path, tex=CASE_TEX, citations=CASE_CITATIONS)
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert unmatched == [{"cite_key": "short1999",
                          "reason": "title too short to match safely"}]


def test_collect_unmatched_empty_when_all_placed(tmp_path):
    pdir = run_collect(tmp_path)
    assert json.loads((pdir / "unmatched.json").read_text(encoding="utf-8")) == []


# --- two works, one title (r2-M7) -----------------------------------------

DUP_TITLE_CITATIONS = [
    {"cite_key": "alice2020", "title": "Corporate Governance Structures",
     "authors": "Alice A.", "year": "2020", "journal": "J.", "entry_type": "article"},
    {"cite_key": "bob2021", "title": "Corporate Governance Structures",
     "authors": "Bob B.", "year": "2021", "journal": "J.", "entry_type": "article"},
]

DUP_TITLE_TEX = (
    "A.\\footnote{Alice A., \\textit{Corporate Governance Structures}, 1 J. 1 (2020).}\n\n"
    "B.\\footnote{Bob B., \\textit{Corporate Governance Structures}, 2 J. 2 (2021).}"
)


def test_collect_equal_titles_resolve_by_author_and_year(tmp_path):
    # the two works share a normalized title, so containment alone cannot say
    # which is cited; the raw names one author and one year each
    pdir = run_collect(tmp_path, tex=DUP_TITLE_TEX, citations=DUP_TITLE_CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == ["alice2020", "bob2021"]
    assert [r["occurrence_id"] for r in rows] == ["alice2020#fn1", "bob2021#fn2"]


AMBIGUOUS_TEX = ("Boards vary.\\footnote{\\textit{Corporate Governance Structures}, "
                 "1 J. 1 (2019).}")


def test_collect_equal_titles_ambiguous_citation_declined(tmp_path):
    # names neither author and neither year: guessing would put one work's
    # page in the other's citation, so neither work claims it
    pdir = run_collect(tmp_path, tex=AMBIGUOUS_TEX, citations=DUP_TITLE_CITATIONS)
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert json.loads((pdir / "works.json").read_text(encoding="utf-8")) == {}
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert {u["cite_key"] for u in unmatched} == {"alice2020", "bob2021"}
    for u in unmatched:
        assert u["reason"] == "ambiguous title match (alice2020, bob2021)"


SAME_YEAR_CITATIONS = [
    dict(DUP_TITLE_CITATIONS[0]),
    dict(DUP_TITLE_CITATIONS[1], cite_key="bob2020", year="2020"),
]

BOTH_NAMED_TEX = ("Boards vary.\\footnote{Alice A. \\& Bob B., "
                  "\\textit{Corporate Governance Structures}, 1 J. 1 (2020).}")


def test_collect_equal_titles_matching_both_declined(tmp_path):
    # the raw names both candidates and both years agree: still ambiguous
    pdir = run_collect(tmp_path, tex=BOTH_NAMED_TEX, citations=SAME_YEAR_CITATIONS)
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert {u["cite_key"] for u in unmatched} == {"alice2020", "bob2020"}
    for u in unmatched:
        assert u["reason"] == "ambiguous title match (alice2020, bob2020)"


YEAR_ONLY_TEX = ("Boards vary.\\footnote{Carol C., \\textit{Corporate Governance "
                 "Structures}, 3 J. 3 (2020).}")


def test_collect_equal_titles_year_alone_never_resolves(tmp_path):
    # r3: a citation to a third author's same-titled work shares only
    # alice2020's year — resolving on the year would file Carol's pincite
    # under Alice's key, so the tie is declined instead
    pdir = run_collect(tmp_path, tex=YEAR_ONLY_TEX, citations=DUP_TITLE_CITATIONS)
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert {u["cite_key"] for u in unmatched} == {"alice2020", "bob2021"}
    for u in unmatched:
        assert u["reason"] == "ambiguous title match (alice2020, bob2021)"


NO_YEAR_CITATIONS = [
    {"cite_key": "alice0000", "title": "Corporate Governance Structures",
     "authors": "Alice A.", "year": "", "journal": "J.", "entry_type": "article"},
    {"cite_key": "bob2021", "title": "Corporate Governance Structures",
     "authors": "Bob B.", "year": "2021", "journal": "J.", "entry_type": "article"},
]

AUTHOR_ONLY_TEX = ("Boards vary.\\footnote{Alice A., \\textit{Corporate Governance "
                   "Structures}, 1 J. 1.}")


def test_collect_equal_titles_author_alone_still_resolves(tmp_path):
    # a work with no recorded year is still claimable when the raw names its
    # author and no other candidate's
    pdir = run_collect(tmp_path, tex=AUTHOR_ONLY_TEX, citations=NO_YEAR_CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == ["alice0000"]


# --- one work cited twice in one footnote (r2-M8) -------------------------

KAPLOW_RAW = ("Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, "
              "42 \\textsc{Duke L.J.}\\ 557 (1992)")

REPEAT_TEX = ("Two distinct points.\\footnote{%CITE-PLACED\n"
              + KAPLOW_RAW + "; " + KAPLOW_RAW + "}\n")

REPEAT_MIXED_TEX = ("Two distinct points.\\footnote{%CITE-PLACED\n"
                    + KAPLOW_RAW + "; \\textit{see also} " + KAPLOW_RAW + ".}\n")

# the same two citations the other way round: the plain copy is now, verbatim,
# a substring of the see-also one that precedes it
REPEAT_SIGNAL_FIRST_TEX = ("Two distinct points.\\footnote{%CITE-PLACED\n"
                           "\\textit{see also} " + KAPLOW_RAW + "; "
                           + KAPLOW_RAW + "}\n")


def test_collect_repeat_in_one_footnote_gets_distinct_ids(tmp_path):
    pdir = run_collect(tmp_path, tex=REPEAT_TEX, citations=CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    # one occurrence id per citation: sharing one would collapse the locator
    # rows and let the first citation's page land on the second
    assert [r["occurrence_id"] for r in rows] == ["kaplow1992rules#fn1",
                                                  "kaplow1992rules#fn1.2"]
    assert rows[0]["citation_raw"] == rows[1]["citation_raw"] == KAPLOW_RAW
    assert rows[0]["footnote_number"] == rows[1]["footnote_number"] == 1


def test_collect_repeat_with_different_raws(tmp_path):
    pdir = run_collect(tmp_path, tex=REPEAT_MIXED_TEX, citations=CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["kaplow1992rules#fn1",
                                                  "kaplow1992rules#fn1.2"]
    assert rows[0]["citation_raw"] == KAPLOW_RAW
    assert rows[1]["citation_raw"] == "\\textit{see also} " + KAPLOW_RAW + "."


# --- LaTeX comments (r2-M10) ----------------------------------------------

COMMENTED_TEX = (
    "Live proposition.\\footnote{%CITE-PLACED\n" + KAPLOW_RAW + ".}\n\n"
    "% Cut draft sentence.\\footnote{Frank Easterbrook, \\textit{The Limits of "
    "Antitrust}, 63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984).}\n")


def test_collect_ignores_commented_out_citation(tmp_path):
    pdir = run_collect(tmp_path, tex=COMMENTED_TEX)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    # a commented citation is not in the manuscript: no target, and nothing
    # for acquire to download on its behalf
    assert set(works) == {"kaplow1992rules"}
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["kaplow1992rules#fn1"]
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert unmatched == [{"cite_key": "easterbrook1984limits",
                          "reason": "no footnote match"}]


INLINE_COMMENT_TEX = ("Live proposition.\\footnote{" + KAPLOW_RAW
                      + "; % Frank Easterbrook, \\textit{The Limits of Antitrust}, "
                        "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984).\n}\n")


def test_collect_ignores_commented_citation_inside_live_manuscriptotnote(tmp_path):
    pdir = run_collect(tmp_path, tex=INLINE_COMMENT_TEX)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == ["kaplow1992rules"]
    assert rows[0]["citation_raw"] == KAPLOW_RAW
    assert "easterbrook1984limits" not in json.loads(
        (pdir / "works.json").read_text(encoding="utf-8"))


SPANNING_COMMENT_TEX = ("Live proposition.\\footnote{Louis Kaplow, "
                        "\\textit{Rules Versus Standards: An Economic Analysis}, "
                        "42 % why this cite\n\\textsc{Duke L.J.}\\ 557 (1992).}\n")


def test_collect_declines_citation_spanning_a_comment(tmp_path):
    # an insertion anchor could land behind the %, where the pincite would
    # never render: the citation is reported rather than pincited
    pdir = run_collect(tmp_path, tex=SPANNING_COMMENT_TEX, citations=CITATIONS[:1])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert unmatched == [{"cite_key": "kaplow1992rules",
                          "reason": "every citation spans a LaTeX comment"}]


def test_collect_skips_a_commented_out_footnote_when_numbering(tmp_path):
    # a commented \footnote is not in the compiled document, so it takes no
    # number; collect and short_form share extract_footnotes, so they agree
    # and the pincites.json keys point at the footnote the reader sees
    tex = ("% \\footnote{Dead cite.}\nLive.\\footnote{" + KAPLOW_RAW + ".}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=CITATIONS[:1])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["kaplow1992rules#fn1"]
    assert [fn.number for fn in extract_footnotes(tex)] == [1]


def test_mask_tex_comments_offsets_escapes_and_markers():
    tex = "a % gone\nb \\% kept % gone too\n%CITE-PLACED\nc"
    masked = mask_tex_comments(tex)
    assert len(masked) == len(tex)
    assert masked.count("\n") == tex.count("\n")
    assert "gone" not in masked and "CITE-PLACED" not in masked
    assert "\\% kept" in masked
    assert masked.index("\\% kept") == tex.index("\\% kept")
    # an escaped percent inside a citation is not a comment
    assert mask_tex_comments("owns 30\\% of the shares") == "owns 30\\% of the shares"


def test_footnote_context_is_prose_before_the_footnote_plus_its_body():
    tex = "Para one.\n\nPara two.\\footnote{Body text.}\n"
    fn = extract_footnotes(tex)[0]
    ctx = footnote_context(tex, fn.start, fn.end, "bluebook")
    assert ctx == "Para one.\n\nPara two.\n\nBody text."


def _context_of(tex, number=1, style="bluebook"):
    fn = next(f for f in extract_footnotes(tex) if f.number == number)
    return footnote_context(mask_tex_comments(tex), fn.start, fn.end, style)


def test_footnote_context_elides_the_pincite_but_keeps_the_citation():
    # discursive footnotes carry propositions of their own; an edit to one
    # must invalidate the locator's page, while this pass's own pincite —
    # which only ever rewrites the locator region — must not (r3-M5)
    tex = "Prose.\\footnote{" + KAPLOW_RAW + "; the point is contested.}\n"
    ctx = _context_of(tex)
    # the citation is in the context, less the page apparatus a pincite lands
    # in: the start page reads exactly as a book's pincite does, so it comes
    # off too and the bare and pincited forms canonicalize alike
    assert ctx.endswith("42 \\textsc{Duke L.J.}\\ (1992); the point is contested.")
    assert _context_of(tex.replace("557 (1992)", "557, 568 (1992)")) == ctx
    assert _context_of(tex.replace("is contested", "is settled")) != ctx
    # every other part of the citation counts as the manuscript's
    for edit, into in [("42 \\textsc", "43 \\textsc"), ("Louis", "Loretta"),
                       ("Duke L.J.", "Yale L.J."), ("(1992)", "(1993)"),
                       ("Rules Versus", "Rules Against")]:
        assert _context_of(tex.replace(edit, into)) != ctx, edit


def test_footnote_context_sees_a_proposition_attached_to_the_citation(tmp_path):
    # r4-M1: the whole `;` part used to be masked out, so an explanation
    # hanging off the citation by a comma was invisible and its edit inherited
    # the old page
    tex = ("Prose.\\footnote{" + KAPLOW_RAW
           + ", explaining that the legislature bears the cost.}\n")
    ctx = _context_of(tex)
    edited = _context_of(tex.replace("legislature", "adjudicating court"))
    assert edited != ctx
    # and the pass's own insertion into that same part still does not count
    assert _context_of(tex.replace("557 (1992)", "557, 568 (1992)")) == ctx


def test_footnote_context_has_no_length_cap():
    # r4-M2: only the first 1,200 body characters were hashed, so a claim
    # past that boundary could be rewritten under the locator's page
    filler = "x" * 1250
    tex = ("Prose.\\footnote{" + KAPLOW_RAW + "; " + filler
           + " the remote proposition is old.}\n")
    ctx = _context_of(tex)
    assert filler in ctx and ctx.endswith("the remote proposition is old.")
    assert _context_of(tex.replace("proposition is old",
                                   "proposition is new")) != ctx


def test_footnote_context_ignores_a_neighbouring_footnote(tmp_path):
    # the prose window runs to the start of this footnote and may cross an
    # earlier one; its body is stripped, so a pincite inserted there is not
    # an edit to this target's context
    tex = ("A claim\\footnote{" + KAPLOW_RAW + ".} and then a second claim"
           "\\footnote{Frank Easterbrook, \\textit{The Limits of Antitrust}, "
           "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984).}\n")
    ctx = _context_of(tex, number=2)
    assert "Duke L.J." not in ctx                  # fn1's body is not in it
    pincited = tex.replace("557 (1992)", "557, 568 (1992)")
    assert _context_of(pincited, number=2) == ctx
    # an edit to the prose between the two footnotes still invalidates
    assert _context_of(tex.replace("a second claim", "a third claim"),
                       number=2) != ctx


def test_footnote_context_elides_every_style_and_work_type():
    """The pincite is invisible whatever shape the citation takes."""
    from pincite.formatter import format_pincite
    cases = [
        ("bluebook", "article", KAPLOW_RAW, "568"),
        ("oscola", "article", "Louis Kaplow, 'Rules Versus Standards' (1992) "
         "42 Duke LJ 557", "568"),
        ("mcgill", "article", 'Louis Kaplow, "Rules" (1992) 42:3 Duke LJ 557',
         "568"),
        ("chicago", "article", 'Louis Kaplow, "Rules," \\textit{Duke Law '
         'Journal} 42 (1992): 557', "568"),
        ("apa", "article", "Kaplow, L. (1992). Rules versus standards. "
         "\\textit{Duke Law Journal, 42}(3), 557--629.", "568"),
        ("bluebook", "book", "\\textsc{A. Author, A Long Book Title} (1953)",
         "119"),
        ("bluebook", "chapter", "Oliver Hart, \\textit{Norms}, in "
         "\\textsc{Handbook of Law and Economics} 101 (A. Editor ed., 2010)",
         "119"),
        ("bluebook", "case", "\\textit{Roe v.\\ Wade}, 410 U.S. 113 (1973)",
         "116"),
    ]
    for style, work_type, raw, pages in cases:
        pincited = format_pincite(style, raw, pages, work_type=work_type)
        assert pincited != raw
        bare = "Prose.\\footnote{" + raw + "; and a proposition.}\n"
        pinned = "Prose.\\footnote{" + pincited + "; and a proposition.}\n"
        assert _context_of(pinned, style=style) == \
            _context_of(bare, style=style), (style, work_type)
        assert _context_of(bare.replace("a proposition", "another claim"),
                           style=style) != _context_of(bare, style=style)


# --- a comment's brace must not close the footnote (r3-M10) ---------------

BRACE_COMMENT_TEX = ("Live proposition.\\footnote{Louis Kaplow, "
                     "\\textit{Rules Versus Standards: An Economic Analysis}, "
                     "42 % why this cite }\n\\textsc{Duke L.J.}\\ 557 (1992).}\n")


def test_extract_footnotes_ignores_a_brace_inside_a_comment():
    fn = extract_footnotes(BRACE_COMMENT_TEX)[0]
    # the footnote ends at the real closing brace, not at the commented one
    assert fn.end == len(BRACE_COMMENT_TEX.rstrip("\n"))
    assert fn.content.endswith("\\textsc{Duke L.J.}\\ 557 (1992).")


# --- numbers that are not pages (r5-M1) -----------------------------------

# "\S\S 1983, 1985 (2018)" has the shape of a pincited article, so the elision
# the canonical form is built on took 1985 for the page this pass writes: an
# edit to the section then left the hash unchanged, and the read-back would
# have published 1986 as the work's page. Statutes are everywhere in a legal
# manuscript, so these are the shapes a real footnote carries.
# (part, the marked number in it, what an author's edit turns it into)
NOT_A_PAGE_PARTS = [
    ("42 U.S.C. \\S\\S 1983, 1985 (2018)", "1985", "1986"),
    ("42 U.S.C. \\S\\S 1983, 1985 (2018)", "1983", "1984"),
    ("42 U.S.C. \\S 1983 (2018)", "1983", "1985"),
    ("\\S\\S 1983, 1985 (2018)", "1985", "1986"),
    ("17 C.F.R. \\S\\S 240, 243 (2019)", "243", "245"),
    ("Securities Exchange Act of 1934 \\S 12(b) (2018)", "12(b)", "13(a)"),
    ("Companies Act 2006, s 172 (2006)", "172", "174"),
    ("\\textsc{Adolf A. Berle, The Modern Corporation} vol.\\ 2 (1992)",
     "vol.\\ 2", "vol.\\ 3"),
    ("\\textsc{Vienna Convention on the Law of Treaties} art.\\ 5 (1969)",
     "art.\\ 5", "art.\\ 6"),
]


@pytest.mark.parametrize("part,marked,into", NOT_A_PAGE_PARTS)
def test_canonical_citation_leaves_a_marked_number_alone(part, marked, into):
    """Canonicalization elides the page apparatus and nothing else, so a part
    whose numbers are sections, volumes or articles canonicalizes to itself."""
    assert canonical_citation("bluebook", part) == part


@pytest.mark.parametrize("part,marked,into", NOT_A_PAGE_PARTS)
def test_canonical_citation_separates_an_edited_marked_number(part, marked,
                                                              into):
    """Every number in these parts belongs to the manuscript, so editing one
    changes the canonical form the context hash is built on. Eliding it hid
    exactly this edit (r5-M1)."""
    edited = part.replace(marked, into)
    assert edited != part
    assert canonical_citation("bluebook", edited) != \
        canonical_citation("bluebook", part)


# The statute sits in the same footnote as the target citation, so it is part
# of what the locator was shown and part of what the hash covers.
STATUTE_TEX = ("Section 1983 supplies the remedy.\\footnote{%CITE-PLACED\n"
               + KAPLOW_RAW + "; 42 U.S.C. \\S\\S 1983, 1985 (2018).}\n")


def _statute_target(tmp_path, tex):
    pdir = run_collect(tmp_path, tex=tex, citations=CITATIONS[:1])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1, rows
    return rows[0]


def _live_hash(tex, row):
    """What apply recomputes at its staleness gate: the STORED citation
    against the context the manuscript now carries."""
    return context_hash(row["citation_raw"], _context_of(tex))


def test_collect_hash_sees_an_edited_statute_section(tmp_path):
    """End to end: the section number the locator was shown is in the hash, so
    editing it makes the stored page stale instead of letting it be
    inherited by a citation that now says something else."""
    row = _statute_target(tmp_path, STATUTE_TEX)
    assert "\\S\\S 1983, 1985 (2018)" in row["context"]
    assert _live_hash(STATUTE_TEX, row) == row["context_hash"]
    assert _live_hash(STATUTE_TEX.replace("1983, 1985", "1983, 1986"),
                      row) != row["context_hash"]
    # the first section of the same run counts too
    assert _live_hash(STATUTE_TEX.replace("1983, 1985", "1984, 1985"),
                      row) != row["context_hash"]
    # and collecting the edited manuscript afresh sees a different footnote
    edited = _statute_target(tmp_path,
                             STATUTE_TEX.replace("1983, 1985", "1983, 1986"))
    assert edited["context_hash"] != row["context_hash"]


def test_collect_hash_still_ignores_this_pass_own_pincite(tmp_path):
    """The other half of the hash's contract, unchanged: the pincite this pass
    inserts into the footnote is invisible to it."""
    row = _statute_target(tmp_path, STATUTE_TEX)
    assert _live_hash(STATUTE_TEX.replace("557 (1992)", "557, 568 (1992)"),
                      row) == row["context_hash"]


def test_collect_declines_a_citation_a_commented_brace_used_to_truncate(tmp_path):
    # the truncated footnote ended mid-citation, so the citation collect stored
    # was "..., 42" and apply pincited it into "42, 568" (r3-M10). Whole, the
    # citation spans a comment and is declined the way every such citation is.
    pdir = run_collect(tmp_path, tex=BRACE_COMMENT_TEX, citations=CITATIONS[:1])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert json.loads((pdir / "unmatched.json").read_text(encoding="utf-8")) == [
        {"cite_key": "kaplow1992rules",
         "reason": "every citation spans a LaTeX comment"}]


# --- metadata bleed between co-cited works (lane 2) -----------------------

# Two whole citations in ONE footnote part: Bluebook separates co-cited
# authorities with a signal and sentence punctuation as readily as with a
# semicolon, and part_spans splits on the semicolon alone. Only the second
# work is screened here, so nothing but the metadata's scope keeps the first
# one's journal cite off its row (live: milhaupt--fn157 absorbed Kotter &
# Lel's "101 J. Fin. Econ. 360").
COCITE_TEX = (
    "Sovereign funds resemble institutions.\\footnote{%CITE-PLACED\n"
    "\\textit{See also} Jason Kotter \\& Ugur Lel, \\textit{Friends or Foes? "
    "Target Selection Decisions of Sovereign Wealth Funds}, 101 "
    "\\textsc{J.\\ Fin.\\ Econ.}\\ 360 (2011) (finding sovereign funds behave "
    "like passive investors).\n"
    "\\textit{Cf.} Curtis J. Milhaupt, \\textit{The Geopolitics of Controlling "
    "Shareholders}, 25 \\textsc{Theoretical Inquiries L.}\\ 161 (2024) "
    "(extending the analysis to geopolitics).}\n")

MILHAUPT_CITATION = {
    "cite_key": "milhaupt2024geo",
    "title": "The Geopolitics of Controlling Shareholders",
    "authors": "Curtis J. Milhaupt", "year": "2024",
    "journal": "Theoretical Inquiries in Law", "doi": "", "entry_type": "article"}

KOTTER_CITATION = {
    "cite_key": "kotterlel2011friends",
    "title": "Friends or Foes? Target Selection Decisions of Sovereign Wealth Funds",
    "authors": "Jason Kotter; Ugur Lel", "year": "2011",
    "journal": "Journal of Financial Economics", "doi": "", "entry_type": "article"}


# the same part, plus a footnote citing the screened work ALONE. The part
# holding two citations is declined (the formatter will not insert into it,
# r2-M2), but its metadata is still read — scoped to the work's own citation,
# which is the whole of r1-M1 — and the second footnote is what keeps the work
# in works.json to read it off.
COCITE_THEN_ALONE_TEX = COCITE_TEX + (
    "\nThe point recurs.\\footnote{%CITE-PLACED\n"
    "Milhaupt, \\textit{The Geopolitics of Controlling Shareholders}, "
    "\\textit{supra} note 1.}\n")


def test_collect_metadata_comes_from_the_works_own_citation(tmp_path):
    pdir = run_collect(tmp_path, tex=COCITE_THEN_ALONE_TEX,
                       citations=[MILHAUPT_CITATION])
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    # the neighbour's cite is the FIRST in the part; read whole, the part
    # published it as this work's — and legal_cite is what start_page, and so
    # the whole page map's offset, is derived from
    assert works["milhaupt2024geo"]["legal_cite"] == "25 Theoretical Inquiries L. 161"
    # fn1 holds two citations and the formatter will not insert into it, so
    # only fn2 is a target
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["milhaupt2024geo#fn2"]


CASE_COCITE_TEX = (
    "Two decisions frame the doctrine.\\footnote{%CITE-PLACED\n"
    "\\textit{See} \\textit{Smith v.\\ Jones}, 550 F.3d 1049 (7th Cir.\\ 2008) "
    "(dismissing the claim).\n"
    "\\textit{Cf.} \\textit{Roe v.\\ Wade}, 410 U.S. 113 (1973) "
    "(recognizing the right).}\n")

# fn2 is a SHORT form carrying no reporter cite of its own, so the metadata
# asserted below can only have come from fn1's scoped region
CASE_COCITE_THEN_ALONE_TEX = CASE_COCITE_TEX + (
    "\nThe right is reaffirmed.\\footnote{%CITE-PLACED\n"
    "\\textit{Roe v.\\ Wade}, \\textit{supra} note 1.}\n")


def test_collect_case_metadata_comes_from_the_works_own_citation(tmp_path):
    pdir = run_collect(tmp_path, tex=CASE_COCITE_THEN_ALONE_TEX,
                       citations=CASE_CITATIONS)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    # the co-cited Smith reporter cite sits before Roe's in the same part
    assert works["roe1973"]["case_cite"] == "410 U.S. 113"
    assert works["roe1973"]["start_page"] == 113
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["roe1973#fn2"]


WP_THEN_CITE_TEX = (
    "Pivotality is measurable.\\footnote{%CITE-PLACED\n"
    "Jonathon Zytnick, \\textit{Voting Power of Shareholders} "
    "(Working Paper, 2026) (measuring pivotality).\n"
    "\\textit{Cf.} Dennis Leech, \\textit{Ownership Concentration and Control}, "
    "27 \\textsc{Nordic J.\\ Pol.\\ Econ.}\\ 33 (2001).}\n\n"
    "It is measured again.\\footnote{%CITE-PLACED\n"
    "Zytnick, \\textit{Voting Power of Shareholders}, \\textit{supra} note 1.}\n")

ZYTNICK_WP_CITATION = {
    "cite_key": "zytnick2026voting", "title": "Voting Power of Shareholders",
    "authors": "Jonathon Zytnick", "year": "2026", "journal": "", "doi": "",
    "entry_type": "unpublished"}


def test_collect_metadata_stops_at_the_citations_year_parenthetical(tmp_path):
    # a working paper has no legal cite of its own, and the co-cited neighbour
    # that follows it has one: no metadata is the only right answer, since the
    # neighbour's would set this work's start_page. fn1's TARGET goes with it
    # (the neighbour's "33 (2001)" is the last anchor in the part, so the
    # pincite would have landed there); fn2 cites the paper alone and keeps
    # its own
    pdir = run_collect(tmp_path, tex=WP_THEN_CITE_TEX,
                       citations=[ZYTNICK_WP_CITATION])
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["zytnick2026voting"]["legal_cite"] is None
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["zytnick2026voting#fn2"]
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u["footnote"]) for u in unmatched] == [
        ("zytnick2026voting", 1)]


def test_collect_declines_a_part_that_cites_two_works(tmp_path):
    # both co-cited works are screened. collect cannot split the part, and
    # apply edits a whole part, so one work's pincite would land in the
    # other's citation: neither claims it, loudly.
    pdir = run_collect(tmp_path, tex=COCITE_TEX,
                       citations=[MILHAUPT_CITATION, KOTTER_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert json.loads((pdir / "works.json").read_text(encoding="utf-8")) == {}
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    # neither work is cited anywhere else, so each is dropped naming the
    # other: "shares a footnote part with" is a different fact, and a
    # different fix, from never having been cited at all
    assert {u["cite_key"]: u["reason"] for u in unmatched} == {
        "milhaupt2024geo":
            "every citation shares a footnote part with kotterlel2011friends",
        "kotterlel2011friends":
            "every citation shares a footnote part with milhaupt2024geo"}


# --- a title that is only part of another work's title (lane 2) -----------

# "Shareholder Voting Power" is a working paper's whole title AND the opening
# of a different author's article title (live: zytnick--fn181 took three
# Dennis Leech citations and one of their journal cites).
SUBTITLE_TEX = (
    "Pivotality is measurable.\\footnote{%CITE-PLACED\n"
    "\\textit{cf.}\\ Jonathon Zytnick, \\textit{Shareholder Voting Power} "
    "(Working Paper, 2026) (measuring pivotality).}\n\n"
    "Ownership is concentrated.\\footnote{%CITE-PLACED\n"
    "Dennis Leech, \\textit{Shareholder Voting Power and Corporate Governance: "
    "A Study of Large British Companies}, 27 \\textsc{Nordic J.\\ Pol.\\ Econ.}"
    "\\ 33 (2001) (applying voting-power indices).}\n")

ZYTNICK_CITATION = {
    "cite_key": "zytnick2026power", "title": "Shareholder Voting Power",
    "authors": "Jonathon Zytnick", "year": "2026", "journal": "", "doi": "",
    "entry_type": "unpublished"}


def test_collect_ignores_a_title_inside_a_longer_title_field(tmp_path):
    pdir = run_collect(tmp_path, tex=SUBTITLE_TEX, citations=[ZYTNICK_CITATION])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    # the second footnote cites Leech, not Zytnick: a pincite there would be
    # Zytnick's page inside Leech's citation
    assert [r["occurrence_id"] for r in rows] == ["zytnick2026power#fn1"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["zytnick2026power"]["legal_cite"] is None
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["footnote"], "another work's title" in u["reason"])
            for u in unmatched] == [(2, True)]


BOOK_FIELD_TEX = (
    "The firm is a nexus of contracts.\\footnote{%CITE-PLACED\n"
    "\\textsc{Frank H. Easterbrook \\& Daniel R. Fischel, The Economic "
    "Structure of Corporate Law} 34 (1991).}\n")

BOOK_FIELD_CITATION = {
    "cite_key": "easterbrook-fischel--economic-structure",
    "title": "The Economic Structure of Corporate Law",
    "authors": "Frank H. Easterbrook; Daniel R. Fischel", "year": "1991",
    "journal": "", "publisher": "Harvard University Press",
    "entry_type": "book"}


def test_collect_keeps_a_title_field_that_names_its_authors(tmp_path):
    # a Bluebook book cite puts the authors INSIDE the small-caps run: the
    # title still ends the field, so the work owns the citation
    pdir = run_collect(tmp_path, tex=BOOK_FIELD_TEX,
                       citations=[BOOK_FIELD_CITATION])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == [
        "easterbrook-fischel--economic-structure"]


# both co-cited works are cited again in short form, so both survive the
# declined part — and the part is where each one's full cite is written
COCITE_BOTH_PLACED_TEX = (
    "Both accounts are contested.\\footnote{%CITE-PLACED\n"
    "\\textit{See} Marcel Kahan \\& Edward B. Rock, \\textit{Systemic "
    "Stewardship with Tradeoffs}, 48 \\textsc{J.\\ Corp.\\ L.}\\ 497 (2023), "
    "against the position Jeffrey Gordon defends in \\textit{Systematic "
    "Stewardship and the Universal Owner}, 12 \\textsc{J.\\ Corp.\\ Fin.}\\ 21 "
    "(2022).}\n\n"
    "Both are cited again.\\footnote{%CITE-PLACED\n"
    "Kahan \\& Rock, \\textit{Systemic Stewardship with Tradeoffs}, "
    "\\textit{supra} note 1; Gordon, \\textit{Systematic Stewardship and the "
    "Universal Owner}, \\textit{supra} note 1.}\n")

COCITE_BOTH_PLACED_CITATIONS = [
    {"cite_key": "kahan-rock--systemic-stewardship",
     "title": "Systemic Stewardship with Tradeoffs",
     "authors": "Marcel Kahan; Edward B. Rock", "year": "2023",
     "journal": "Journal of Corporation Law", "doi": "", "entry_type": "article"},
    {"cite_key": "gordon--systematic-stewardship",
     "title": "Systematic Stewardship and the Universal Owner",
     "authors": "Jeffrey N. Gordon", "year": "2022",
     "journal": "Journal of Corporate Finance", "doi": "", "entry_type": "article"},
]


def test_collect_declined_part_still_gives_each_work_its_own_cite(tmp_path):
    # the target is refused because the part cannot be split; the metadata is
    # not a guess — each cite is bounded by its own title and the next one —
    # and dropping it would cost a work its start page over a citation it
    # really is cited in
    pdir = run_collect(tmp_path, tex=COCITE_BOTH_PLACED_TEX,
                       citations=COCITE_BOTH_PLACED_CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == [
        "kahan-rock--systemic-stewardship#fn2",
        "gordon--systematic-stewardship#fn2"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["kahan-rock--systemic-stewardship"]["legal_cite"] == "48 J. Corp. L. 497"
    assert works["gordon--systematic-stewardship"]["legal_cite"] == "12 J. Corp. Fin. 21"
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [u["footnote"] for u in unmatched] == [1, 1]


# the Treasury shape: the first work is cited in plain text with no cite of
# its own, and the neighbour's journal cite follows in the same part
REPORT_COCITE_TEX = (
    "The survey attributes holdings to the record holder.\\footnote{%CITE-PLACED\n"
    "U.S. Dep't of the Treasury, Report on Foreign Portfolio Holdings of U.S. "
    "Securities (annual) (describing the benchmark survey). \\textit{Cf.} Gur "
    "Aminadav \\& Elias Papaioannou, \\textit{Corporate Control Around the "
    "World}, 75 \\textsc{J.\\ Fin.}\\ 1191 (2020) (tracing controlling "
    "shareholders).}\n\n"
    "Both are cited again.\\footnote{%CITE-PLACED\n"
    "\\textsc{U.S.\\ Dep't of the Treasury}, \\textit{Foreign Portfolio "
    "Holdings of U.S. Securities}, \\textit{supra} note 1; Aminadav \\& "
    "Papaioannou, \\textit{Corporate Control Around the World}, "
    "\\textit{supra} note 1.}\n")

REPORT_COCITE_CITATIONS = [
    {"cite_key": "treasury--foreign-portfolio-holdings",
     "title": "Foreign Portfolio Holdings of U.S. Securities",
     "authors": "U.S. Dep't of the Treasury", "year": "2025", "journal": "",
     "doi": "", "entry_type": "techreport"},
    {"cite_key": "aminadav-papaioannou--corporate-control",
     "title": "Corporate Control Around the World",
     "authors": "Gur Aminadav; Elias Papaioannou", "year": "2020",
     "journal": "Journal of Finance", "doi": "", "entry_type": "article"},
]


def test_collect_report_takes_no_cite_from_the_work_beside_it(tmp_path):
    pdir = run_collect(tmp_path, tex=REPORT_COCITE_TEX,
                       citations=REPORT_COCITE_CITATIONS)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    # live, this report carried "75 J. Fin. 1191" — its neighbour's — which
    # became start_page 1191 and the offset of a page map for a Treasury
    # report that has no such page
    assert works["treasury--foreign-portfolio-holdings"]["legal_cite"] is None
    assert works["aminadav-papaioannou--corporate-control"]["legal_cite"] == "75 J. Fin. 1191"


# the nesting is written the way that still produces one: the shorter title
# is the main title of the longer, and the manuscript prints the subtitle.
# A plain-text "Corporate Governance in China" no longer nests, since a
# following WORD now ends the shorter work's claim on the occurrence (r1-M2).
MIXED_TEX = (
    "Two claims.\\footnote{%CITE-PLACED\n"
    "Jane Doe, \\textit{Corporate Governance: In China} 5 (2001) "
    "(surveying boards). "
    "\\textit{Cf.} Ann Other, \\textit{Something Else Entirely Different}, "
    "20 \\textsc{J.\\ Corp.\\ L.}\\ 1 (2002).}\n\n"
    "Each again.\\footnote{%CITE-PLACED\n"
    "Roe, Corporate Governance, \\textit{supra} note 1; Doe, Corporate "
    "Governance in China, \\textit{supra} note 1; Other, Something Else "
    "Entirely Different, \\textit{supra} note 1.}\n")

MIXED_CITATIONS = SUBSTRING_CITATIONS + [
    {"cite_key": "other2002else", "title": "Something Else Entirely Different",
     "authors": "Ann Other", "year": "2002", "journal": "Journal of Corporation Law",
     "doi": "", "entry_type": "article"},
]


def test_collect_takes_no_metadata_from_a_mixed_part(tmp_path):
    # a part that both co-cites and nests titles has no unambiguous region
    # for anyone in it: no target and no metadata, rather than a guess
    pdir = run_collect(tmp_path, tex=MIXED_TEX, citations=MIXED_CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {r["footnote_number"] for r in rows} == {2}
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert [w["legal_cite"] for w in works.values()] == [None, None, None]


SUBTITLED_FIELD_TEX = (
    "Institutions became universal owners.\\footnote{%CITE-PLACED\n"
    "\\textsc{James P. Hawley \\& Andrew T. Williams, The Rise of Fiduciary "
    "Capitalism: How Institutional Investors Can Make Corporate America More "
    "Democratic} 12 (2000).}\n")

SUBTITLED_FIELD_CITATION = {
    "cite_key": "hawley-williams--rise-of-fiduciary-capitalism",
    "title": "The Rise of Fiduciary Capitalism",
    "authors": "James P. Hawley; Andrew T. Williams", "year": "2000",
    "journal": "", "publisher": "University of Pennsylvania Press",
    "entry_type": "book"}


def test_collect_keeps_a_title_field_carrying_a_longer_subtitle(tmp_path):
    # the screened record keeps the main title; the manuscript prints the
    # subtitle too. The subtitle opens with a colon, so it is the same title.
    pdir = run_collect(tmp_path, tex=SUBTITLED_FIELD_TEX,
                       citations=[SUBTITLED_FIELD_CITATION])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == [
        "hawley-williams--rise-of-fiduciary-capitalism"]


# --- r1-M1: a citation this part does not split FOLLOWS this work's -------

# the live Treasury shape with the neighbour UNSCREENED: nothing in
# citations.json matches the second citation, so the co-citation rule never
# sees it. The report has no year parenthetical of its own, so the metadata
# scan ran on to the article's "(2020)" and stored its journal cite; and
# every insertion mode anchors on the LAST page apparatus at parenthesis
# depth zero, so the report's pincite would have been written after the
# article's 1191.
UNSCREENED_NEIGHBOUR_TEX = (
    "The survey attributes holdings to the record holder.\\footnote{%CITE-PLACED\n"
    "Agency, Annual Ownership Report (annual) (describing the survey). "
    "\\textit{Cf.} Jane Roe, \\textit{Completely Unscreened Study}, "
    "75 \\textsc{J.\\ Fin.}\\ 1191 (2020).}\n\n"
    "The survey is annual.\\footnote{%CITE-PLACED\n"
    "Agency, Annual Ownership Report, \\textit{supra} note 1.}\n")

UNSCREENED_NEIGHBOUR_CITATIONS = [
    {"cite_key": "agency--annual-ownership-report",
     "title": "Annual Ownership Report", "authors": "Agency", "year": "",
     "journal": "", "doi": "", "entry_type": "techreport"}]


def test_collect_declines_a_citation_an_unscreened_one_follows(tmp_path):
    pdir = run_collect(tmp_path, tex=UNSCREENED_NEIGHBOUR_TEX,
                       citations=UNSCREENED_NEIGHBOUR_CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    # fn2 cites the report alone and keeps its target; fn1 does not
    assert [r["occurrence_id"] for r in rows] == [
        "agency--annual-ownership-report#fn2"]
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("agency--annual-ownership-report", 1)]
    assert "not provably inside its own citation" in unmatched[0]["reason"]


def test_collect_takes_no_cite_from_the_unscreened_work_beside_it(tmp_path):
    pdir = run_collect(tmp_path, tex=UNSCREENED_NEIGHBOUR_TEX,
                       citations=UNSCREENED_NEIGHBOUR_CITATIONS)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    # "75 J. Fin. 1191" is the article's; stored here it becomes the report's
    # start_page and the offset its whole page map is built from
    assert works["agency--annual-ownership-report"]["legal_cite"] is None


# --- r1-M2: what makes a title occurrence THIS work's citation ------------

COMMA_PREFIX_TEX = (
    "Institutions hold the shares.\\footnote{%CITE-PLACED\n"
    "Jane Roe, \\textit{Institutions, Corporate Governance}, "
    "20 \\textsc{J.\\ Corp.\\ L.}\\ 1 (2020).}\n")

COMMA_PREFIX_CITATION = {
    "cite_key": "smith--corporate-governance", "title": "Corporate Governance",
    "authors": "John Smith", "year": "2019", "journal": "Other Journal",
    "doi": "", "entry_type": "article"}


def test_collect_refuses_a_title_field_prefixed_by_other_authors(tmp_path):
    # "any prefix ending in a comma is an author run" admitted the first half
    # of a longer title: the field is Roe's whole title, and Smith's work is
    # not cited here at all
    pdir = run_collect(tmp_path, tex=COMMA_PREFIX_TEX,
                       citations=[COMMA_PREFIX_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("smith--corporate-governance", 1)]


LONGER_PLAIN_TEX = (
    "Holdings are attributed to the record holder.\\footnote{%CITE-PLACED\n"
    "U.S. Dep't of the Treasury, Foreign Portfolio Holdings of U.S. "
    "Securities by Country (2024).}\n\n"
    "The benchmark survey runs yearly.\\footnote{%CITE-PLACED\n"
    "U.S. Dep't of the Treasury, Foreign Portfolio Holdings of U.S. "
    "Securities (annual).}\n")

LONGER_PLAIN_CITATION = {
    "cite_key": "treasury--foreign-portfolio-holdings",
    "title": "Foreign Portfolio Holdings of U.S. Securities",
    "authors": "U.S. Dep't of the Treasury", "year": "2025", "journal": "",
    "doi": "", "entry_type": "techreport"}


def test_collect_refuses_a_plain_text_title_that_runs_on(tmp_path):
    # an institutional report is cited in plain text, where no command states
    # the title's boundary — but a following WORD still continues it into a
    # different report's title, and fn1 cites that other report. fn2 IS this
    # report's own citation, and is declined for an unrelated reason: cited
    # "(annual)" it carries no page apparatus at all, so the formatter names
    # no insertion point in it either (r3-M1). The two reasons are what tell
    # the operator which footnote to look at, and for what
    pdir = run_collect(tmp_path, tex=LONGER_PLAIN_TEX,
                       citations=[LONGER_PLAIN_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("treasury--foreign-portfolio-holdings", 1),
        ("treasury--foreign-portfolio-holdings", 2)]
    assert unmatched[0]["reason"] == \
        "title matched only as the opening of a longer run of text"
    assert "names no insertion point" in unmatched[1]["reason"]


PARENTHETICAL_TEX = (
    "Pivotality is measurable.\\footnote{%CITE-PLACED\n"
    "Jane Roe, \\textit{The Actual Cited Article}, 20 \\textsc{J.\\ Corp.\\ L.}"
    "\\ 1 (2020) (comparing Shareholder Voting Power).}\n")

PARENTHETICAL_CITATIONS = [
    {"cite_key": "roe--actual-cited-article",
     "title": "The Actual Cited Article", "authors": "Jane Roe", "year": "2020",
     "journal": "Journal of Corporation Law", "doi": "", "entry_type": "article"},
    ZYTNICK_CITATION,
]


def test_collect_ignores_a_title_named_in_an_explanatory_parenthetical(tmp_path):
    # an insertion anchor is only ever read at parenthesis depth zero, so a
    # title inside an explanatory parenthetical is a mention, not a citation
    # this pass can pincite — and reading it as a second citation declined the
    # citation that really was there (r1-m1)
    pdir = run_collect(tmp_path, tex=PARENTHETICAL_TEX,
                       citations=PARENTHETICAL_CITATIONS)
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["roe--actual-cited-article#fn1"]
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("zytnick2026power", 1)]
    assert "parenthetical" in unmatched[0]["reason"]


EM_DASH_FIELD_TEX = (
    "Ownership separated from control.\\footnote{%CITE-PLACED\n"
    "\\textsc{Adolf A. Berle \\& Gardiner C. Means, The Modern "
    "Corporation---Private Property} 47 (1932).}\n")

EM_DASH_FIELD_CITATION = {
    "cite_key": "berle-means--modern-corporation",
    "title": "The Modern Corporation",
    "authors": "Adolf A. Berle; Gardiner C. Means", "year": "1932",
    "journal": "", "publisher": "Macmillan", "entry_type": "book"}


def test_collect_reads_an_em_dash_ligature_as_a_subtitle(tmp_path):
    # the rule admits an em-dash subtitle; "---" is how a manuscript types one
    pdir = run_collect(tmp_path, tex=EM_DASH_FIELD_TEX,
                       citations=[EM_DASH_FIELD_CITATION])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == ["berle-means--modern-corporation"]


NEAR_MISS_ONLY_TEX = (
    "Ownership is concentrated.\\footnote{%CITE-PLACED\n"
    "Dennis Leech, \\textit{Shareholder Voting Power and Corporate Governance: "
    "A Study of Large British Companies}, 27 \\textsc{Nordic J.\\ Pol.\\ Econ.}"
    "\\ 33 (2001).}\n")


def test_collect_keeps_the_declined_detail_for_a_dropped_work(tmp_path):
    # the work has no accepted target anywhere, but it was DECLINED in a named
    # footnote for a named reason. "no footnote match" is neither, and it is
    # what the operator would otherwise have to re-derive by hand (r1-m2)
    pdir = run_collect(tmp_path, tex=NEAR_MISS_ONLY_TEX,
                       citations=[ZYTNICK_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert unmatched == [{
        "cite_key": "zytnick2026power", "footnote": 1,
        "reason": "title matched only inside another work's title"}]


# --- r2-M1: a citation head is evidence, not the absence of a signal ------

NO_SIGNAL_TEX = (
    "Holdings are reported annually.\\footnote{%CITE-PLACED\n"
    "Agency, Annual Ownership Report (annual). Jane Roe, Completely "
    "Unscreened Study, 75 \\textsc{J.\\ Fin.}\\ 1191 (2020).}\n")

NO_SIGNAL_CITATION = {
    "cite_key": "agency-report", "title": "Annual Ownership Report",
    "authors": "Agency", "year": "", "journal": "", "doi": "",
    "entry_type": "techreport"}


def test_collect_declines_a_neighbour_cited_without_a_signal(tmp_path):
    # Bluebook separates co-cited authorities with sentence punctuation and a
    # signal, but a manuscript writes the second citation's own author run
    # just as often. Reading only the enumerated signals, collect took the
    # whole part as the report's: it stored the article's "75 J. Fin. 1191"
    # as the report's legal cite and authorized a target whose pincite the
    # formatter would have written after the article's 1191 (r2-M1)
    pdir = run_collect(tmp_path, tex=NO_SIGNAL_TEX,
                       citations=[NO_SIGNAL_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert "1191" not in (pdir / "works.json").read_text(encoding="utf-8")
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("agency-report", 1)]
    assert "another citation" in unmatched[0]["reason"]


def test_collect_reads_a_neighbour_head_as_a_metadata_boundary(tmp_path):
    # the same footnote with the SCREENED work cited second: its own citation
    # closes on its own year parenthetical, so the head that declines the
    # report authorizes the article, with the article's own apparatus
    pdir = run_collect(
        tmp_path, tex=NO_SIGNAL_TEX.replace(
            "Completely Unscreened Study", "\\textit{Completely Screened "
            "Study}"),
        citations=[{"cite_key": "roe--screened", "authors": "Jane Roe",
                    "title": "Completely Screened Study", "year": "2020",
                    "journal": "Journal of Finance", "doi": "",
                    "entry_type": "article"}])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["roe--screened#fn1"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["roe--screened"]["legal_cite"] == "75 J. Fin. 1191"


def test_collect_still_reads_an_authors_initial_as_one_citation(tmp_path):
    # the period after a middle initial is not the end of a citation: live,
    # 90 of 205 targets carried one, and reading each as a second citation
    # head would have declined every one of them
    tex = ("Ownership is concentrated.\\footnote{%CITE-PLACED\n"
           "Merritt B. Fox, \\textit{The Rise of Foreign Ownership}, "
           "20 \\textsc{J.\\ Corp.\\ L.}\\ 1 (2020).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=[
        {"cite_key": "fox--rise", "title": "The Rise of Foreign Ownership",
         "authors": "Merritt B. Fox", "year": "2020", "journal": "JCL",
         "doi": "", "entry_type": "article"}])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["fox--rise#fn1"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["fox--rise"]["legal_cite"] == "20 J. Corp. L. 1"


# --- r2-M2: a formatter refusal is not an authorization -------------------

TWO_HEADS_TEX = (
    "Two studies agree.\\footnote{%CITE-PLACED\n"
    "Alice Author, \\textit{The Screened Governance Study}, "
    "10 \\textsc{J.\\ L.}\\ 1 (2020). Bob Writer, "
    "\\textit{A Completely Unscreened Study}, "
    "20 \\textsc{J.\\ L.}\\ 2 (2021).}\n")

TWO_HEADS_CITATION = {
    "cite_key": "screened", "title": "The Screened Governance Study",
    "authors": "Alice Author", "year": "2020", "journal": "Journal of Law",
    "doi": "", "entry_type": "article"}


def test_collect_refuses_a_target_the_formatter_would_not_insert(tmp_path):
    # `insertion_offset(...) is None` is the formatter REFUSING to place a
    # pincite in a part it can see holds two citations. Treating it as
    # authorization left collect and apply inconsistent: a target nothing
    # downstream could ever write (r2-M2)
    pdir = run_collect(tmp_path, tex=TWO_HEADS_TEX,
                       citations=[TWO_HEADS_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("screened", 1)]


# --- r3-M1: the same refusal in a part holding ONE citation ---------------

SINGLE_NONE_RAW = ("Alice Author, \\textit{The Screened Governance Study}, "
                   "10 \\textsc{J.\\ L.} (2020).")

SINGLE_NONE_TEX = ("Claim.\\footnote{%CITE-PLACED\n" + SINGLE_NONE_RAW + "}\n")


def test_collect_refuses_a_lone_citation_the_formatter_will_not_pincite(
        tmp_path):
    # a volume with no page has no page apparatus to anchor on, so both
    # halves of the formatter decline: insertion_offset names no offset and
    # format_pincite writes nothing. Read as "the refusal is about this
    # citation's own shape, so nothing is misplaced", that authorized a
    # target apply can never fill — collect and apply inconsistent by
    # construction, which is what r2-M2 forbade for the two-citation part and
    # what the one-citation path still did (r3-M1)
    from pincite.formatter import format_pincite, insertion_offset
    assert insertion_offset("bluebook", SINGLE_NONE_RAW,
                            work_type="article") is None
    assert format_pincite("bluebook", SINGLE_NONE_RAW, "12",
                          work_type="article") is None
    pdir = run_collect(tmp_path, tex=SINGLE_NONE_TEX,
                       citations=[TWO_HEADS_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("screened", 1)]
    # the decline names the FORMATTER's refusal: no neighbour shares this
    # part, and blaming one would send the operator looking for a citation
    # that is not there
    assert "names no insertion point" in unmatched[0]["reason"]
    assert "another citation shares" not in unmatched[0]["reason"]


def test_a_mixed_record_reports_every_footnote_instead_of_one_summary(
        tmp_path):
    # the work is co-cited in fn1 and cited alone in fn2, where the formatter
    # names no insertion point. Dropped, it used to carry the one-line "every
    # citation shares a footnote part with ..." summary, which is false of
    # fn2 and sends the operator to the wrong footnote for the wrong reason.
    # A summary speaks for every occurrence or it is not written (r3-M1)
    tex = COCITE_TEX + ("\nThe point recurs.\\footnote{%CITE-PLACED\n"
                        "Curtis J. Milhaupt, \\textit{The Geopolitics of "
                        "Controlling Shareholders}, 25 \\textsc{Theoretical "
                        "Inquiries L.} (2024).}\n")
    pdir = run_collect(tmp_path, tex=tex,
                       citations=[MILHAUPT_CITATION, KOTTER_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        # Kotter is co-cited and nothing else, so its summary still stands
        ("kotterlel2011friends", None),
        # Milhaupt is not: each of its footnotes reports its own reason
        ("milhaupt2024geo", 1), ("milhaupt2024geo", 2)]
    assert unmatched[0]["reason"] == ("every citation shares a footnote part "
                                      "with milhaupt2024geo")
    assert "collect splits citations on ';' only" in unmatched[1]["reason"]
    assert "names no insertion point" in unmatched[2]["reason"]


def test_collect_keeps_the_same_citation_once_it_carries_a_page(tmp_path):
    # the happy path the refusal must not swallow: the identical citation
    # with its first page printed is pincitable, and stays a target
    pdir = run_collect(
        tmp_path,
        tex=SINGLE_NONE_TEX.replace("\\textsc{J.\\ L.} (2020)",
                                    "\\textsc{J.\\ L.}\\ 1 (2020)"),
        citations=[TWO_HEADS_CITATION])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["screened#fn1"]
    assert json.loads((pdir / "unmatched.json").read_text(encoding="utf-8")) == []


SCREENED_STUDY_CITATION = {
    "cite_key": "roe--screened", "authors": "Jane Roe",
    "title": "Completely Screened Study", "year": "2020",
    "journal": "Journal of Finance", "doi": "", "entry_type": "article"}


def test_collect_keeps_a_target_whose_offset_stays_in_its_own_citation(
        tmp_path):
    # the neighbour is a second citation the boundary scan sees and the
    # formatter's head count does not, and the pincite still belongs to the
    # screened work: the rule authorizes on the offset, not on the neighbour
    tex = ("Two sources agree.\\footnote{%CITE-PLACED\n"
           "Jane Roe, \\textit{Completely Screened Study}, "
           "75 \\textsc{J.\\ Fin.}\\ 1191 (2020). Agency, Annual Ownership "
           "Report, 12 \\textsc{Stat.\\ Rep.}\\ 4 (annual).}\n")
    pdir = run_collect(tmp_path, tex=tex,
                       citations=[SCREENED_STUDY_CITATION])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["occurrence_id"] for r in rows] == ["roe--screened#fn1"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["roe--screened"]["legal_cite"] == "75 J. Fin. 1191"


def test_collect_declines_when_the_anchor_is_the_citation_in_front(tmp_path):
    # the mirror of r1-M1: a work cited SECOND whose own citation carries no
    # page apparatus takes the anchor of the citation in FRONT of it, so the
    # pincite would be written into the neighbour's "4 (2019)"
    tex = ("Two sources agree.\\footnote{%CITE-PLACED\n"
           "Agency, Annual Ownership Report, 12 \\textsc{Stat.\\ Rep.}\\ 4 "
           "(2019). Jane Roe, \\textit{Completely Screened Study} "
           "(Working Paper, 2020).}\n")
    pdir = run_collect(tmp_path, tex=tex,
                       citations=[SCREENED_STUDY_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("roe--screened", 1)]
    assert "not provably inside its own citation" in unmatched[0]["reason"]


def test_every_authorized_target_has_an_insertion_point_of_its_own(tmp_path):
    """The invariant the rule exists to hold, asserted over a corpus.

    For every target collect authorizes, the formatter names an insertion
    offset, and that offset sits between the head of the work's own citation
    and the head of the next. A refusal authorizes nothing, whatever else
    shares the part (r2-M2, r3-M1).
    """
    import pincite_pass as pp
    from pincite.formatter import insertion_offset
    tex = (TWO_HEADS_TEX + COCITE_THEN_ALONE_TEX + LONGER_PLAIN_TEX
           + SINGLE_NONE_TEX
           # the same lone citation once it prints a first page: the branch a
           # corpus of refusals alone would never reach
           + SINGLE_NONE_TEX.replace("\\textsc{J.\\ L.} (2020)",
                                     "\\textsc{J.\\ L.}\\ 1 (2020)")
           + "Two sources agree.\\footnote{%CITE-PLACED\n"
             "Jane Roe, \\textit{Completely Screened Study}, "
             "75 \\textsc{J.\\ Fin.}\\ 1191 (2020). Agency, Yearly Ownership "
             "Digest, 12 \\textsc{Stat.\\ Rep.}\\ 4 (annual).}\n")
    cits = [TWO_HEADS_CITATION, LONGER_PLAIN_CITATION, MILHAUPT_CITATION,
            SCREENED_STUDY_CITATION]
    pdir = run_collect(tmp_path, tex=tex, citations=cits)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()
            if l.strip()]
    assert len(rows) >= 3
    checked = 0
    for r in rows:
        raw, w = r["citation_raw"], works[r["cite_key"]]
        nrm, idx = pp.norm_offsets(raw)
        spans = pp.title_spans(raw, nrm, idx, pp.norm_title(w["title"]))
        sp = next(s for s in spans
                  if pp.title_is_this_citation(raw, *s, work=w) is None)
        lo, hi = pp.own_citation_bounds(raw, *sp)
        pos = insertion_offset("bluebook", raw, work_type=w["type"])
        assert pos is not None, r["occurrence_id"]
        checked += 1
        assert lo <= pos <= hi, r["occurrence_id"]
    assert checked, "no target exercised the offset-in-bounds branch"


# --- r2-M3: a title occurrence has two edges, and a year owns neither -----

LEADING_BOUNDARY_TEX = (
    "Governance is contested.\\footnote{%CITE-PLACED\n"
    "Jane Roe, Noncorporate Governance, "
    "20 \\textsc{J.\\ Corp.\\ L.}\\ 1 (2019).}\n")

LEADING_BOUNDARY_CITATION = {
    "cite_key": "smith--corporate-governance", "title": "Corporate Governance",
    "authors": "John Smith", "year": "2019", "journal": "Other Journal",
    "doi": "", "entry_type": "article"}


def test_collect_refuses_a_title_that_starts_inside_a_longer_word(tmp_path):
    # "Corporate Governance" is inside "Noncorporate Governance", and the
    # trailing-boundary rule cannot see it: the occurrence needs a raw word
    # boundary at BOTH edges. The head names Jane Roe, and the shared 2019
    # is not evidence that the citation is John Smith's (r2-M3)
    pdir = run_collect(tmp_path, tex=LEADING_BOUNDARY_TEX,
                       citations=[LEADING_BOUNDARY_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert "20 J. Corp. L. 1" not in (pdir / "works.json").read_text(
        encoding="utf-8")
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("smith--corporate-governance", 1)]


def test_collect_refuses_a_plain_head_naming_another_author_despite_the_year(
        tmp_path):
    # the same year, and a head that names somebody else: a year an unrelated
    # citation happens to share is never evidence of whose citation this is.
    # Both title edges are clean here, so the year fallback is the only thing
    # that ever admitted the occurrence
    tex = ("Governance is contested.\\footnote{%CITE-PLACED\n"
           "Jane Roe, Corporate Governance, "
           "20 \\textsc{J.\\ Corp.\\ L.}\\ 1 (2019).}\n")
    pdir = run_collect(tmp_path, tex=tex,
                       citations=[LEADING_BOUNDARY_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [u["cite_key"] for u in unmatched] == [
        "smith--corporate-governance"]


def test_collect_still_accepts_a_plain_title_whose_head_names_nobody(tmp_path):
    # a head naming nobody at all is the head of the citation itself, so the
    # title rule admits the occurrence — asserted on the rule, because what
    # declines the target here is the formatter and not the head: cited
    # "(annual)" the citation has no page apparatus to anchor on (r3-M1).
    # Whose citation it is and whether a pincite can go in it are two
    # different facts, and the reason on the row is the one that says which
    import pincite_pass as pp
    raw = ("\\textit{See} Foreign Portfolio Holdings of U.S. Securities "
           "(annual).")
    work = {"title": LONGER_PLAIN_CITATION["title"],
            "authors": LONGER_PLAIN_CITATION["authors"]}
    nrm, idx = pp.norm_offsets(raw)
    sp = pp.title_spans(raw, nrm, idx, pp.norm_title(work["title"]))[0]
    assert pp.title_is_this_citation(raw, *sp, work=work) is None

    tex = "The survey runs yearly.\\footnote{%CITE-PLACED\n" + raw + "}\n"
    pdir = run_collect(tmp_path, tex=tex, citations=[LONGER_PLAIN_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert [(u["cite_key"], u.get("footnote")) for u in unmatched] == [
        ("treasury--foreign-portfolio-holdings", 1)]
    assert "names no insertion point" in unmatched[0]["reason"]


# --- r2-m1: a shared given name is not an author ---------------------------

SHARED_TOKEN_TEX = (
    "Ownership separated from control.\\footnote{%CITE-PLACED\n"
    "\\textsc{John Roe, Corporate Governance} 5 (2019).}\n")

SHARED_TOKEN_CITATION = {
    "cite_key": "smith--corporate-governance", "title": "Corporate Governance",
    "authors": "John Smith", "year": "2019", "journal": "",
    "publisher": "Publisher", "entry_type": "book"}


def test_collect_refuses_an_author_prefix_sharing_only_a_given_name(tmp_path):
    # the small-caps book form puts the authors in the title's own command,
    # so the prefix is admitted — but "John Smith" and "John Roe" intersect
    # on "john", and any-one-token matching admitted the wrong author (r2-m1)
    pdir = run_collect(tmp_path, tex=SHARED_TOKEN_TEX,
                       citations=[SHARED_TOKEN_CITATION])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    unmatched = json.loads((pdir / "unmatched.json").read_text(encoding="utf-8"))
    assert unmatched == [{
        "cite_key": "smith--corporate-governance", "footnote": 1,
        "reason": "title matched behind an author run that is not this work's"}]


@pytest.mark.parametrize("head,authors", [
    ("Frank H. Easterbrook \\& Daniel R. Fischel",
     "Frank H. Easterbrook; Daniel R. Fischel"),
    ("Adolf A. Berle, Jr.\\ \\& Gardiner C. Means",
     "Adolf A. Berle, Jr.; Gardiner C. Means"),
    ("J.N.K.\\ Rao \\& Isabel Molina", "J.N.K. Rao; Isabel Molina"),
    ("James Crawford", "James Crawford"),
    ("U.S. Dep't of the Treasury", "U.S. Department of the Treasury"),
])
def test_collect_still_accepts_the_live_author_prefixes(tmp_path, head, authors):
    # every author prefix the live manuscript sets inside a small-caps title
    # command, plus the institutional form the same rule has to admit
    tex = ("Ownership separated from control.\\footnote{%CITE-PLACED\n"
           "\\textsc{" + head + ", A Long Enough Book Title} 47 (1932).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=[
        {"cite_key": "book--work", "title": "A Long Enough Book Title",
         "authors": authors, "year": "1932", "journal": "",
         "publisher": "Macmillan", "entry_type": "book"}])
    rows = [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["cite_key"] for r in rows] == ["book--work"]


# --- article-numbered journals (r13) ---------------------------------------

# Elsevier prints an article number where a journal cite normally prints the
# article's first folio. Live: this article's real folios are 1-20, and
# reading 103754 as a start page anchored its page map on a page nobody has.
ARTNUM_TEX = (
    "Control travels with ownership across borders.\\footnote{%CITE-PLACED\n"
    "João Fonseca et al., \\textit{The Globalization of Corporate "
    "Control}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754 (2023).}\n")
ARTNUM_CITATIONS = [
    {"cite_key": "fonseca-et-al--globalization-of-corporate-control",
     "title": "The Globalization of Corporate Control",
     "authors": "João Fonseca", "year": "2023",
     "journal": "Journal of Financial Economics", "doi": ""},
]
ARTNUM_KEY = "fonseca-et-al--globalization-of-corporate-control"


def test_collect_records_an_article_number_candidate_not_a_verdict(tmp_path):
    """Width is a suspicion. Collect records the wide slot as a CANDIDATE and
    changes nothing else, because a wide first folio is real too (IEEE Access
    126951-126964) and only the artifact tells the two apart."""
    pdir = run_collect(tmp_path, tex=ARTNUM_TEX, citations=ARTNUM_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[ARTNUM_KEY]
    assert w["article_number_candidate"] == 103754
    assert w["article_number"] is None       # unsettled until extract looks
    # the page slot is untouched, which is what keeps the CrossRef range and
    # the anchored map attempt alive for the folio case (r13-M2)
    assert w["start_page"] is None and w["end_page"] is None
    # and the cite itself is what the manuscript prints, article number and all
    assert w["legal_cite"] == "146 J. Fin. Econ. 103754"


# The IEEE Access article the audit reproduced against: six digits in the page
# slot, and consecutively paginated 126951-126964 all the same.
IEEE_TITLE = ("Virtual Capacity of Hybrid Energy Storage Systems Using "
              "Adaptive State of Charge Range Control")
IEEE_TEX = (
    "Storage smooths intermittency.\\footnote{%CITE-PLACED\n"
    "X. Author, \\textit{" + IEEE_TITLE + "}, 8 \\textsc{IEEE Access}\\ "
    "126951 (2020).}\n")
IEEE_CITATIONS = [{"cite_key": "author--virtual-capacity", "title": IEEE_TITLE,
                   "authors": "X. Author", "year": "2020",
                   "journal": "IEEE Access",
                   "doi": "10.1109/ACCESS.2020.3008518"}]

# Scientific Reports numbers its articles in five digits, which is inside the
# folio range: only the publisher's own metadata can say what 16724 is.
SCIREP_TITLE = ("The Unexpected Importance of the Fifth Digit During Stone "
                "Tool Production")
SCIREP_RAW = ("A. Key et al., \\textit{" + SCIREP_TITLE + "}, "
              "9 \\textsc{Sci.\\ Rep.}\\ 16724 (2019)")
SCIREP_TEX = ("The fifth digit mattered.\\footnote{%CITE-PLACED\n"
              + SCIREP_RAW + ".}\n")
SCIREP_CITATIONS = [{"cite_key": "key--fifth-digit", "title": SCIREP_TITLE,
                     "authors": "A. Key", "year": "2019",
                     "journal": "Scientific Reports", "doi": "",
                     "article_number": 16724}]


def test_a_wide_first_folio_is_a_candidate_and_keeps_its_page_slot(tmp_path):
    """The six-digit folio that made the threshold untenable. Nothing about
    the record may say article number: the work is consecutively paginated and
    its CrossRef page range is what maps it."""
    pdir = run_collect(tmp_path, tex=IEEE_TEX, citations=IEEE_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "author--virtual-capacity"]
    assert w["article_number"] is None
    assert w["article_number_candidate"] == 126951
    assert w["legal_cite"] == "8 IEEE Access 126951"
    # the DOI survives, so acquire still asks CrossRef for the page range the
    # threshold used to suppress
    assert w["doi"] == "10.1109/ACCESS.2020.3008518"


def test_explicit_metadata_settles_an_article_number_at_any_width(tmp_path):
    """A citation record naming an article number is the publisher speaking,
    and it outranks the width test that reads 16724 as an ordinary folio."""
    pdir = run_collect(tmp_path, tex=SCIREP_TEX, citations=SCIREP_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "key--fifth-digit"]
    assert w["article_number"] == 16724
    assert w["article_number_candidate"] is None
    # settled means the page slot is empty: the work is mapped from its own
    # folios, as every self-numbered PDF is
    assert w["start_page"] is None and w["end_page"] is None
    assert w["legal_cite"] == "9 Sci. Rep. 16724"


def test_explicit_metadata_is_named_as_explicit_in_the_report(tmp_path):
    run_collect(tmp_path, tex=SCIREP_TEX, citations=SCIREP_CITATIONS)
    out = run_collect.stdout
    assert "article-numbered (explicit)" in out and "16724" in out
    assert "candidate" not in out


@pytest.mark.parametrize("tex,citations", [
    (ARTNUM_TEX, ARTNUM_CITATIONS), (IEEE_TEX, IEEE_CITATIONS),
    (SCIREP_TEX, SCIREP_CITATIONS), (TEX, CITATIONS)],
    ids=["candidate", "wide-folio", "explicit", "ordinary"])
def test_a_second_collect_writes_the_same_works_file(tmp_path, tex, citations):
    """collect is deterministic and re-runnable: an operator who re-collects
    after editing one footnote must not find every work's record moved."""
    pdir = run_collect(tmp_path, tex=tex, citations=citations)
    first = (pdir / "works.json").read_bytes()
    run_collect(tmp_path, tex=tex, citations=citations)
    assert (pdir / "works.json").read_bytes() == first


def test_collect_reads_the_page_slot_whole(tmp_path):
    """The number is read to its end, not to a four-digit cap. Truncated, it
    came back as 1037 — a plausible page nobody could tell from a real one,
    and one no size test would ever have flagged."""
    pdir = run_collect(tmp_path, tex=ARTNUM_TEX, citations=ARTNUM_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[ARTNUM_KEY]
    assert w["legal_cite"].endswith(" 103754")


def test_collect_names_article_number_candidates_in_its_report(tmp_path):
    """An article-numbered work is mapped and pincited unlike every other
    article, and nothing downstream says so: extract reports only "no
    start-page metadata", which is what a working paper reports too. A
    CANDIDATE is named as one — the operator must not read a suspicion as the
    verdict extract has yet to reach."""
    run_collect(tmp_path, tex=ARTNUM_TEX, citations=ARTNUM_CITATIONS)
    out = run_collect.stdout
    assert "article-number candidate" in out
    assert "article-numbered (explicit)" not in out
    assert "103754" in out and ARTNUM_KEY in out


def test_an_ordinary_journal_cite_records_no_article_number(tmp_path):
    pdir = run_collect(tmp_path)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["kaplow1992rules"]["legal_cite"] == "42 Duke L.J. 557"
    assert all(w["article_number"] is None for w in works.values())
    assert all(w["start_page"] is None for w in works.values())


def test_a_five_digit_page_is_a_page_not_an_article_number(tmp_path):
    """The boundary case from the other side: five digits is the widest real
    folio, and reading one whole must not turn it into an article number."""
    tex = ("The rule was proposed in June.\\footnote{%CITE-PLACED\n"
           "An Agency, \\textit{A Long Enough Rulemaking Title}, 90 "
           "\\textsc{Fed.\\ Reg.}\\ 26185 (2025).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=[
        {"cite_key": "agency--rulemaking", "year": "2025",
         "title": "A Long Enough Rulemaking Title", "authors": "An Agency",
         "journal": "Federal Register", "doi": ""}])
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "agency--rulemaking"]
    assert w["legal_cite"] == "90 Fed. Reg. 26185"
    assert w["article_number"] is None


def test_the_article_numbered_pincite_survives_canonicalization(tmp_path):
    """canonical_citation is what the context hash and apply's identity
    comparison are built on, and a pincite it cannot see makes a citation's
    identity move under this pass's own insertion. The article-numbered form
    is one more shape it strips to the same fixed point as the bare cite."""
    bare = ("João Fonseca et al., \\textit{The Globalization of "
            "Corporate Control}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754 "
            "(2023)")
    pincited = bare.replace("103754 (", "103754, at 6 (")
    assert canonical_citation("bluebook", pincited) == \
        canonical_citation("bluebook", bare)
    # and the ordinary form of the same insertion still reaches it too
    assert canonical_citation("bluebook", bare.replace("103754 (", "103754, 6 (")) == \
        canonical_citation("bluebook", bare)


# --- a re-collect keeps what an earlier run settled (r13-M4) ----------------
#
# collect regenerates works.json from the citation records and the manuscript.
# Neither holds a page range: CrossRef's is fetched once, by acquire, and only
# for the rows it actually acquires. So a re-collect reset every acquired
# work's range and acquire — resume-safe, and right to be — skipped the rows
# that already had an artifact, which left extract with a start page and no
# end page. A verified 126951-126964 map became a positional 1-14 one.


def _settle_range(pdir, key, start, end):
    """works.json as acquire leaves it after a CrossRef lookup."""
    path = pdir / "works.json"
    works = json.loads(path.read_text(encoding="utf-8"))
    works[key]["start_page"], works[key]["end_page"] = start, end
    path.write_text(json.dumps(works, indent=2, ensure_ascii=False),
                    encoding="utf-8")
    return path.read_bytes()


def test_a_re_collect_keeps_the_page_range_acquire_settled(tmp_path):
    pdir = run_collect(tmp_path, tex=IEEE_TEX, citations=IEEE_CITATIONS)
    before = _settle_range(pdir, "author--virtual-capacity", 126951, 126964)
    run_collect(tmp_path, tex=IEEE_TEX, citations=IEEE_CITATIONS)
    # byte-identical: an unchanged citation's record does not move at all
    assert (pdir / "works.json").read_bytes() == before
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "author--virtual-capacity"]
    assert (w["start_page"], w["end_page"]) == (126951, 126964)


def test_a_re_collect_keeps_a_settled_article_number(tmp_path):
    """extract adopts an article number from the page map and writes it to the
    work; the next collect has no witness of its own for it."""
    pdir = run_collect(tmp_path, tex=ARTNUM_TEX, citations=ARTNUM_CITATIONS)
    path = pdir / "works.json"
    works = json.loads(path.read_text(encoding="utf-8"))
    works[ARTNUM_KEY]["article_number"] = 103754
    works[ARTNUM_KEY]["article_number_candidate"] = None
    path.write_text(json.dumps(works, indent=2, ensure_ascii=False),
                    encoding="utf-8")
    before = path.read_bytes()
    run_collect(tmp_path, tex=ARTNUM_TEX, citations=ARTNUM_CITATIONS)
    assert path.read_bytes() == before
    w = json.loads(path.read_text(encoding="utf-8"))[ARTNUM_KEY]
    assert w["article_number"] == 103754 and w["start_page"] is None
    # and the report says where the number came from, since no column names it
    assert "article-numbered (carried forward)" in run_collect.stdout


def test_a_changed_citation_drops_the_carried_range(tmp_path):
    """The range was derived from the old citation. An edited page slot is a
    different citation, and carrying its range would pin the map to a number
    the manuscript no longer prints."""
    pdir = run_collect(tmp_path, tex=IEEE_TEX, citations=IEEE_CITATIONS)
    _settle_range(pdir, "author--virtual-capacity", 126951, 126964)
    run_collect(tmp_path, tex=IEEE_TEX.replace("126951", "126961"),
                citations=IEEE_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "author--virtual-capacity"]
    assert w["start_page"] is None and w["end_page"] is None
    assert w["legal_cite"] == "8 IEEE Access 126961"


def test_explicit_metadata_outranks_a_carried_range(tmp_path):
    """A citation record naming an article number is this run's own answer,
    and the stale range from before the column was filled in must not survive
    beside it."""
    pdir = run_collect(tmp_path, tex=SCIREP_TEX, citations=[
        dict(SCIREP_CITATIONS[0], article_number=None)])
    _settle_range(pdir, "key--fifth-digit", 500, 512)
    run_collect(tmp_path, tex=SCIREP_TEX, citations=SCIREP_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "key--fifth-digit"]
    assert w["article_number"] == 16724
    assert w["start_page"] is None and w["end_page"] is None


def test_an_unacquired_work_carries_nothing(tmp_path):
    """Nothing to carry is not an error, and a first collect writes the same
    record it always did."""
    pdir = run_collect(tmp_path)
    first = (pdir / "works.json").read_bytes()
    run_collect(tmp_path)
    assert (pdir / "works.json").read_bytes() == first
    assert "kept the settled page range" not in run_collect.stdout


# --- eLocators are article numbers of string type (r13-M6) ------------------

PLOS_TITLE = "A Long Study Published with an Electronic Locator Instead"
PLOS_RAW = ("A. Author, \\textit{" + PLOS_TITLE + "}, 15 \\textsc{PLOS "
            "One}\\ e0241292 (2020)")
PLOS_TEX = ("Replication mattered.\\footnote{%CITE-PLACED\n"
            + PLOS_RAW + ".}\n")
PLOS_KEY = "author--plos-elocator"
PLOS_CITATIONS = [{"cite_key": PLOS_KEY, "title": PLOS_TITLE,
                   "authors": "A. Author", "year": "2020",
                   "journal": "PLOS One",
                   "doi": "10.1371/journal.pone.0241292"}]


def test_explicit_metadata_settles_an_elocator(tmp_path):
    pdir = run_collect(tmp_path, tex=PLOS_TEX, citations=[
        dict(PLOS_CITATIONS[0], article_number="e0241292")])
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[PLOS_KEY]
    assert w["article_number"] == "e0241292"
    assert w["article_number_candidate"] is None
    assert w["start_page"] is None and w["end_page"] is None


def test_the_citation_itself_settles_an_elocator(tmp_path):
    """A printed first folio is a number, so a page slot that is not one is no
    folio at any width: letters are evidence, where a wide number is only a
    suspicion."""
    pdir = run_collect(tmp_path, tex=PLOS_TEX, citations=PLOS_CITATIONS)
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[PLOS_KEY]
    assert w["article_number"] == "e0241292"
    assert w["start_page"] is None


def test_a_supplement_folio_is_not_read_as_an_elocator(tmp_path):
    """The other letter-and-digit token a page slot really can hold. "S15" is
    page S15 of a supplement, and emptying its page slot would map the work
    positionally instead — so the citation string alone settles only a shape
    no supplement has."""
    title = "A Long Enough Supplement Article Title for Matching"
    tex = ("Dose response was linear.\\footnote{%CITE-PLACED\n"
           "A. Author, \\textit{" + title + "}, 23 \\textsc{J.\\ Med.}\\ "
           "S15 (2020).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=[
        {"cite_key": "author--supplement", "title": title,
         "authors": "A. Author", "year": "2020", "journal": "J. Med.",
         "doi": ""}])
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "author--supplement"]
    assert w["article_number"] is None
    assert w["article_number_candidate"] is None


def test_collect_refuses_an_unreadable_article_number(tmp_path):
    """A value the record names and nothing here can read is an
    operator-facing mistake. Silently ignored, the work is pincited as an
    ordinary article and nobody is told."""
    out_tex = tmp_path / "ms_cited.tex"
    out_tex.write_text(SCIREP_TEX, encoding="utf-8")
    pdir = tmp_path / "placement"
    pdir.mkdir(exist_ok=True)
    (pdir / "citations.json").write_text(json.dumps([
        dict(SCIREP_CITATIONS[0], article_number="not a number")]),
        encoding="utf-8")
    (pdir / "run_config.json").write_text(json.dumps({
        "output_tex": str(out_tex), "citation_style": "bluebook"}),
        encoding="utf-8")
    r = subprocess.run([sys.executable, str(SKILL / "scripts" / "pincite_pass.py"),
                        "collect", "--config", str(pdir / "run_config.json")],
                       capture_output=True, text=True)
    assert r.returncode != 0
    assert "article_number" in r.stderr and "key--fifth-digit" in r.stderr


def test_an_empty_article_number_column_is_no_article_number(tmp_path):
    """ingest writes "" for every row of a column a work has no value in, and
    a blank cell is the ordinary case, not a refusal."""
    pdir = run_collect(tmp_path, citations=[
        dict(rec, article_number="") for rec in CITATIONS])
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert all(w["article_number"] is None for w in works.values())


def test_a_hand_written_at_pincite_canonicalizes_to_the_bare_form():
    """canonical_citation tries every shape, the article-numbered one
    included, and the widened grammar is what lets it reach a pincite written
    after a comma-grouped page. Left half-stripped, the citation's identity
    moved under a pincite the pass had not even written: "26,185, at (2025)"
    was the old canonical form of the pincited cite against "(2025)" for the
    bare one, so the two hashed differently."""
    bare = "90 \\textsc{Fed.\\ Reg.}\\ 26,185 (2025)"
    for style in ("bluebook", "chicago", "oscola"):
        for pincited in (bare.replace("26,185 (", "26,185, at 6 ("),
                         bare.replace("26,185 (", "26,185, 26,190 (")):
            assert canonical_citation(style, pincited) == \
                canonical_citation(style, bare)


# --- an own-line comment ends a citation part (r14) -------------------------
#
# The manuscript convention writes a %CITE-PLACED marker line above each placed
# citation, and a discursive footnote puts prose, the marker and the citation in
# ONE `;`-part. Read whole, that part spanned a comment and could only be
# refused (eleven live targets, 2026-09-02). A comment that owns its line is a
# boundary of the citation split, exactly as a `;` is; a comment that trails
# live text on its line, or sits inside a brace group, still refuses the span.

EAST_RAW = ("Frank Easterbrook, \\textit{The Limits of Antitrust}, "
            "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984)")

MARKED_PROSE_TEX = (
    "Live proposition.\\footnote{%\n"
    "Prose that introduces the citations and cites nothing itself.\n"
    "%CITE-PLACED\n"
    "See " + KAPLOW_RAW + " (making the point);\n"
    "%CITE-PLACED\n"
    "see also " + EAST_RAW + " (making a related point).\n"
    "Closing prose after the citations.}\n")


def _rows(pdir):
    return [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()
            if l.strip()]


def test_collect_ends_a_part_at_a_marker_line(tmp_path):
    pdir = run_collect(tmp_path, tex=MARKED_PROSE_TEX)
    raws = {r["occurrence_id"]: r["citation_raw"] for r in _rows(pdir)}
    assert raws == {
        "kaplow1992rules#fn1": "See " + KAPLOW_RAW + " (making the point)",
        # the `;` still cuts, and the prose after the last citation stays
        # in that citation's part, as it always did
        "easterbrook1984limits#fn1": "see also " + EAST_RAW
        + " (making a related point).\nClosing prose after the citations."}
    assert json.loads((pdir / "unmatched.json").read_text(encoding="utf-8")) == []
    # the stored string is a verbatim slice of the manuscript
    for raw in raws.values():
        assert raw in MARKED_PROSE_TEX


def test_an_authors_own_line_note_is_a_boundary_too(tmp_path):
    tex = ("Live proposition.\\footnote{% jg-c10\n"
           "Prose first.\n% the citation below was checked against the 1992 print\n"
           + KAPLOW_RAW + ".}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=CITATIONS[:1])
    assert [r["citation_raw"] for r in _rows(pdir)] == [KAPLOW_RAW + "."]


def test_a_comment_trailing_live_text_still_refuses_the_span(tmp_path):
    # "42 % why this cite" — the citation continues past the comment on the
    # next line, so an anchor could land behind the %: refused, as before
    pdir = run_collect(tmp_path, tex=SPANNING_COMMENT_TEX, citations=CITATIONS[:1])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""


def test_an_own_line_comment_inside_a_brace_group_still_refuses_the_span(tmp_path):
    tex = ("Live proposition.\\footnote{Louis Kaplow, \\textit{Rules Versus "
           "Standards: An Economic Analysis\n% a note inside the title group\n}, "
           "42 \\textsc{Duke L.J.}\\ 557 (1992).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=CITATIONS[:1])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert json.loads((pdir / "unmatched.json").read_text(encoding="utf-8")) == [
        {"cite_key": "kaplow1992rules",
         "reason": "every citation spans a LaTeX comment"}]


def test_the_context_hash_is_computed_over_the_semicolon_split(tmp_path):
    """The boundary rule moves no stored hash: the context canonicalizes over
    the `;`-only split, so a target's hash is what it was before r14 — and
    what it stays when a comment line is added to a NEIGHBOURING part."""
    pdir = run_collect(tmp_path, tex=MARKED_PROSE_TEX)
    row = next(r for r in _rows(pdir) if r["cite_key"] == "kaplow1992rules")
    tex = MARKED_PROSE_TEX
    masked = mask_tex_comments(tex)
    fn = extract_footnotes(tex)[0]
    ctx = footnote_context(masked, fn.start, fn.end, "bluebook")
    assert context_hash(row["citation_raw"], ctx) == row["context_hash"]


# --- a located quote survives the narrowing (r14) ---------------------------

PROSE_TEX = ("Live proposition.\\footnote{%\n"
             "Prose that introduces the citation.\n"
             "See " + KAPLOW_RAW + " (making the point).}\n")
MARKED_AT = "See " + KAPLOW_RAW


def _seed_quote(pdir, oid, text="the located passage"):
    t = next(r for r in _rows(pdir) if r["occurrence_id"] == oid)
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": oid, "context_hash": t["context_hash"],
         "quote": text, "confidence": "high", "rationale": "x"}) + "\n",
        encoding="utf-8")
    return t


def _quotes(pdir):
    return [json.loads(l) for l in
            (pdir / "quotes.jsonl").read_text(encoding="utf-8").splitlines()
            if l.strip()]


def _mark(tmp_path, tex):
    (tmp_path / "ms_cited.tex").write_text(
        tex.replace(MARKED_AT, "%CITE-PLACED\n" + MARKED_AT, 1), encoding="utf-8")


def test_recollect_carries_a_located_quote_across_a_narrowed_citation(tmp_path):
    """Collected as prose+citation, located, then the placement stage wrote a
    marker line between the two: the re-collected target is the citation
    alone, hashes differently, and its quote follows it."""
    pdir = run_collect(tmp_path, tex=PROSE_TEX, citations=CITATIONS[:1])
    oid = "kaplow1992rules#fn1"
    old = _seed_quote(pdir, oid)
    assert old["citation_raw"].startswith("Prose that introduces")
    _mark(tmp_path, PROSE_TEX)
    # re-collect against the marked manuscript (run_collect rewrites the tex
    # it is given, so hand it the marked one)
    marked = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    run_collect(tmp_path, tex=marked, citations=CITATIONS[:1])
    new = next(r for r in _rows(pdir) if r["occurrence_id"] == oid)
    assert new["citation_raw"] == "See " + KAPLOW_RAW + " (making the point)."
    assert new["context_hash"] != old["context_hash"]
    # the proposition is unchanged: the marker blanks to a wider whitespace
    # run in the masked body the context is built from, and nothing else
    assert " ".join(new["context"].split()) == " ".join(old["context"].split())
    assert [q["context_hash"] for q in _quotes(pdir)] == [new["context_hash"]]
    assert "re-keyed the located quote(s) of kaplow1992rules#fn1" in run_collect.stdout


def test_a_quote_is_not_carried_when_the_proposition_moved_too(tmp_path):
    pdir = run_collect(tmp_path, tex=PROSE_TEX, citations=CITATIONS[:1])
    oid = "kaplow1992rules#fn1"
    old = _seed_quote(pdir, oid)
    edited = PROSE_TEX.replace("Live proposition.", "A different proposition.")
    _mark(tmp_path, edited)
    marked = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    run_collect(tmp_path, tex=marked, citations=CITATIONS[:1])
    new = next(r for r in _rows(pdir) if r["occurrence_id"] == oid)
    assert new["context"] != old["context"]
    assert [q["context_hash"] for q in _quotes(pdir)] == [old["context_hash"]]
    assert "re-keyed" not in run_collect.stdout


def test_a_row_already_keyed_to_the_new_hash_is_not_duplicated(tmp_path):
    pdir = run_collect(tmp_path, tex=PROSE_TEX, citations=CITATIONS[:1])
    oid = "kaplow1992rules#fn1"
    old = _seed_quote(pdir, oid)
    _mark(tmp_path, PROSE_TEX)
    marked = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    # a fresh locate already wrote a row under the hash the narrowed target
    # will carry: compute it the way collect will
    masked = mask_tex_comments(marked)
    fn = extract_footnotes(marked)[0]
    new_hash = context_hash("See " + KAPLOW_RAW + " (making the point).",
                            footnote_context(masked, fn.start, fn.end, "bluebook"))
    with open(pdir / "quotes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"occurrence_id": oid, "context_hash": new_hash,
                            "quote": "the fresh passage", "confidence": "high",
                            "rationale": "y"}) + "\n")
    run_collect(tmp_path, tex=marked, citations=CITATIONS[:1])
    qs = _quotes(pdir)
    # the fresh row supersedes the stale one, which is dropped rather than
    # left in front of it (apply reads the first row) — r14r1A ledger
    assert [q["context_hash"] for q in qs] == [new_hash]
    assert [q["quote"] for q in qs] == ["the fresh passage"]


def test_collect_without_a_prior_run_writes_no_quotes_file(tmp_path):
    pdir = run_collect(tmp_path, tex=MARKED_PROSE_TEX)
    assert not (pdir / "quotes.jsonl").exists()


def test_a_comment_inside_an_unfinished_citation_is_no_boundary(tmp_path):
    """A marker line between a citation's volume and its journal: cut there,
    the front half carries the title and a number the formatter reads as
    page apparatus, and the pincite would land after the volume. The text
    before the comment does not close a citation, so the part stays whole,
    spans a comment, and is refused as it always was."""
    tex = ("Live proposition.\\footnote{Louis Kaplow, \\textit{Rules Versus "
           "Standards: An Economic Analysis}, 42\n%CITE-PLACED\n"
           "\\textsc{Duke L.J.}\\ 557 (1992).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=CITATIONS[:1])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    assert json.loads((pdir / "unmatched.json").read_text(encoding="utf-8")) == [
        {"cite_key": "kaplow1992rules",
         "reason": "every citation spans a LaTeX comment"}]
    # a comment after sentence punctuation IS one — including a closed
    # parenthetical or a bracket label followed by their period or semicolon
    for closer in (" (making the point).", " [hereinafter \\textit{Rules}];", "?", "!"):
        tex2 = ("Live proposition.\\footnote{Prose first" + closer
                + "\n%CITE-PLACED\n" + KAPLOW_RAW + ".}\n")
        pdir = run_collect(tmp_path, tex=tex2, citations=CITATIONS[:1])
        assert [r["citation_raw"] for r in _rows(pdir)] == [KAPLOW_RAW + "."], closer
    # a bare ")" / "]" / ":" is not: the fragment before could be an
    # unfinished citation the formatter would pincite (r14r3A-M2)
    for frag in ("\\textit{A Practical Treatise on Rulemaking} (2d ed. 2020)",
                 "\\textit{A Practical Treatise on Rulemaking}, 42 [hereinafter Treatise]",
                 "Rule 42:"):
        tex3 = "Live proposition.\\footnote{" + frag + "\n%CITE-PLACED\n" + KAPLOW_RAW + ".}\n"
        pdir = run_collect(tmp_path, tex=tex3, citations=CITATIONS[:1])
        assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == "", frag


def test_collect_targets_an_article_designator_cite_when_the_record_names_the_number(tmp_path):
    """The citation record's explicit article number is what lets the
    formatter accept "art.\\ 8" as the anchor; collect passes it, so the
    target exists (r14-B). Without the number the same citation is declined
    as it was."""
    raw = ("Joel Slawotsky, \\textit{Incipient Activism of Sovereign Wealth Funds "
           "and the Need to Update Securities Laws}, 2015 \\textsc{Int'l Rev.\\ L.}, "
           "no.\\ 2, art.\\ 8, https://doi.org/10.5339/irl.2015.swf.8 (arguing the point)")
    tex = "Live proposition.\\footnote{%CITE-PLACED\n" + raw + ".}\n"
    rec = {"cite_key": "slawotsky2015", "title": "Incipient Activism of Sovereign "
           "Wealth Funds and the Need to Update Securities Laws", "authors": "Joel Slawotsky",
           "year": "2015", "journal": "Int'l Rev. L.", "doi": "10.5339/irl.2015.swf.8"}
    pdir = run_collect(tmp_path, tex=tex, citations=[rec])
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8").strip() == ""
    pdir = run_collect(tmp_path, tex=tex, citations=[dict(rec, article_number=8)])
    rows = _rows(pdir)
    assert [r["occurrence_id"] for r in rows] == ["slawotsky2015#fn1"]
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert works["slawotsky2015"]["article_number"] == 8


# --- r14 round-1A: the carry's refusals ----------------------------------

# two citations of one work in ONE part: the second in the working-paper
# shape (no number before its year), so the part counts one head and the
# wide target is authorized with its anchor inside the first citation
TWICE_TEX = ("Live proposition.\\footnote{%\n"
             "First point. See " + KAPLOW_RAW + " (first point).\n"
             "Second point. See Louis Kaplow, \\textit{Rules Versus Standards: "
             "An Economic Analysis} (1992) (second point).}\n")


def test_a_family_that_grew_under_the_narrowing_carries_no_quote(tmp_path):
    """r14r1A-M2: one wide target held two citations of one work; a marker
    between them makes two targets, and which one the quote was located for
    cannot be told — no carry, said out loud."""
    pdir = run_collect(tmp_path, tex=TWICE_TEX, citations=CITATIONS[:1])
    rows = _rows(pdir)
    assert [r["occurrence_id"] for r in rows] == ["kaplow1992rules#fn1"]
    _seed_quote(pdir, "kaplow1992rules#fn1", "the second point's passage")
    marked = TWICE_TEX.replace("\nSecond point.", "\n%CITE-PLACED\nSecond point.")
    (tmp_path / "ms_cited.tex").write_text(marked, encoding="utf-8")
    run_collect(tmp_path, tex=marked, citations=CITATIONS[:1])
    rows = _rows(pdir)
    assert [r["occurrence_id"] for r in rows] == ["kaplow1992rules#fn1", "kaplow1992rules#fn1.2"]
    live = {(r["occurrence_id"], r["context_hash"]) for r in rows}
    assert not any((q["occurrence_id"], q["context_hash"]) in live for q in _quotes(pdir))
    assert "changed in number" in run_collect.stdout


def test_a_trailing_comment_in_the_region_withholds_the_carry(tmp_path):
    """r14r1A-M3: "now%\\nhere" renders "nowhere"; the masked context shows
    blanks a whitespace fold cannot tell from the space it replaced. A
    comment trailing live text anywhere in the footnote's region withholds
    the carry."""
    tex = ("The rule is now here.\\footnote{%\n"
           "Prose that introduces the citation.\n"
           "See " + KAPLOW_RAW + " (making the point).}\n")
    pdir = run_collect(tmp_path, tex=tex, citations=CITATIONS[:1])
    old = _seed_quote(pdir, "kaplow1992rules#fn1")
    edited = tex.replace("now here.", "now%\nhere.").replace(
        "\nSee " + KAPLOW_RAW, "\n%CITE-PLACED\nSee " + KAPLOW_RAW)
    (tmp_path / "ms_cited.tex").write_text(edited, encoding="utf-8")
    run_collect(tmp_path, tex=edited, citations=CITATIONS[:1])
    new = next(r for r in _rows(pdir) if r["occurrence_id"] == "kaplow1992rules#fn1")
    assert new["citation_raw"] == "See " + KAPLOW_RAW + " (making the point)."
    assert [q["context_hash"] for q in _quotes(pdir)] == [old["context_hash"]]
    assert "trails live text" in run_collect.stdout


def test_a_space_that_became_a_line_break_is_not_folded_away(tmp_path):
    from pincite_pass import _fold_context
    assert _fold_context("a.\n            \nb") == _fold_context("a.\nb")
    assert _fold_context("now \nhere") != _fold_context("now here")
    assert _fold_context("now\nhere") != _fold_context("now here")


def test_a_fresh_row_under_the_new_hash_supersedes_the_stale_one(tmp_path):
    pdir = run_collect(tmp_path, tex=PROSE_TEX, citations=CITATIONS[:1])
    oid = "kaplow1992rules#fn1"
    _seed_quote(pdir, oid)
    _mark(tmp_path, PROSE_TEX)
    marked = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    masked = mask_tex_comments(marked)
    fn = extract_footnotes(marked)[0]
    new_hash = context_hash("See " + KAPLOW_RAW + " (making the point).",
                            footnote_context(masked, fn.start, fn.end, "bluebook"))
    with open(pdir / "quotes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"occurrence_id": oid, "context_hash": new_hash,
                            "quote": "the fresh passage", "confidence": "high",
                            "rationale": "y"}) + "\n")
    run_collect(tmp_path, tex=marked, citations=CITATIONS[:1])
    qs = _quotes(pdir)
    assert [(q["context_hash"], q["quote"]) for q in qs] == [(new_hash, "the fresh passage")]
    assert "stale quote row dropped" in run_collect.stdout


def test_part_boundary_matrix():
    """part_spans directly: CRLF, a marker at the head and the tail, an
    escaped percent, a comment inside a brace group, a comment holding ";"
    and "}", a \\url{} ending, a URL-digit ending (loud, no boundary)."""
    from short_form import part_spans
    from pincite_pass import mask_tex_comments as mask
    def parts(body):
        m = mask(body)
        return [body[a:b] for a, b in part_spans(m, raw=body)]
    assert parts("Prose.\r\n%CITE-PLACED\r\nSee X.") == ["Prose.", "See X."]
    assert parts("%CITE-PLACED\nSee X.\n%CITE-PLACED\n") == ["See X."]
    assert parts("Rate of 5\\% here.\n%CITE-PLACED\nSee X.") == ["Rate of 5\\% here.", "See X."]
    assert parts("A, \\textit{T\n% note\n}, 1 J. 2 (1990).") == ["A, \\textit{T\n% note\n}, 1 J. 2 (1990)."]
    assert parts("Prose.\n% see; also }\nSee X.") == ["Prose.", "See X."]
    # a brace, a quote or a bare URL digit closes nothing: the part stays
    # whole (loud) — a brace can end a reporter group before its page, and
    # a numeric quoted title ends a title (r14r2A-N4)
    assert len(parts("See \\url{https://a.org/x}\n%CITE-PLACED\nSee Y.")) == 1
    assert len(parts("See https://a.org/1\n%CITE-PLACED\nSee Y.")) == 1
    osc = "Alice Author, \\textit{Title} (1992) 42 \\textit{Duke LJ}\n% verify the start page\n557"
    assert parts(osc) == [osc]
    assert len(parts("Author, `Catch 22'\n% note\n(1992) 42 Duke LJ 557")) == 1


def test_an_old_trailing_comment_removed_at_the_same_time_withholds_the_carry(tmp_path):
    """r14r2A-N2: the OLD manuscript rendered "nowhere" ("now%\\nhere"); the
    new one renders "now here" ("now\\nhere") and adds the marker. The old
    context holds the blanked comment at the end of a text line; the fold
    keeps that line as it is, so the contexts differ and nothing is carried."""
    old_tex = ("The rule is now%\nhere.\\footnote{%\n"
               "Prose that introduces the citation.\n"
               "See " + KAPLOW_RAW + " (making the point).}\n")
    pdir = run_collect(tmp_path, tex=old_tex, citations=CITATIONS[:1])
    old = _seed_quote(pdir, "kaplow1992rules#fn1")
    new_tex = old_tex.replace("now%\nhere.", "now\nhere.").replace(
        "\nSee " + KAPLOW_RAW, "\n%CITE-PLACED\nSee " + KAPLOW_RAW)
    (tmp_path / "ms_cited.tex").write_text(new_tex, encoding="utf-8")
    run_collect(tmp_path, tex=new_tex, citations=CITATIONS[:1])
    new = next(r for r in _rows(pdir) if r["occurrence_id"] == "kaplow1992rules#fn1")
    assert new["citation_raw"] == "See " + KAPLOW_RAW + " (making the point)."
    assert [q["context_hash"] for q in _quotes(pdir)] == [old["context_hash"]]
    assert "re-keyed" not in run_collect.stdout


def test_fold_context_drops_blank_lines_and_nothing_else():
    from pincite_pass import _fold_context
    assert _fold_context("a.\n            \nb") == "a.\nb"
    assert _fold_context("now \nhere") != _fold_context("now\nhere")
    assert _fold_context("now \nhere") != _fold_context("now here")
    assert _fold_context("a.\n\nb") == _fold_context("a.\nb")   # a paragraph break is whitespace too


def test_collect_reports_a_located_quote_whose_target_is_gone(tmp_path):
    """r14r2A-N3: the author removed footnote 1's citation of a work still
    cited in footnote 2; the fn1 quote is keyed to a hash no target will
    carry, and nothing downstream would ever mention it."""
    two = ("Live proposition.\\footnote{%CITE-PLACED\n" + KAPLOW_RAW + ".}\n\n"
           "Second proposition.\\footnote{%CITE-PLACED\n" + KAPLOW_RAW + ".}\n")
    pdir = run_collect(tmp_path, tex=two, citations=CITATIONS[:1])
    _seed_quote(pdir, "kaplow1992rules#fn1")
    one = two.replace("\\footnote{%CITE-PLACED\n" + KAPLOW_RAW + ".}", "\\footnote{A discursive note.}", 1)
    (tmp_path / "ms_cited.tex").write_text(one, encoding="utf-8")
    run_collect(tmp_path, tex=one, citations=CITATIONS[:1])
    assert [r["occurrence_id"] for r in _rows(pdir)] == ["kaplow1992rules#fn2"]
    assert "NO target any more" in run_collect.stdout
    assert "kaplow1992rules#fn1" in run_collect.stdout


def test_a_literal_trailing_space_cannot_impersonate_an_old_trailing_comment(tmp_path):
    """r14r3A-M1: old "now%\\nhere" (renders "nowhere") masks to "now \\nhere";
    a new "now \\nhere" with a literal trailing space (renders "now here") is
    byte-identical after masking. The old context's trailing blank after text
    withholds the carry."""
    old_tex = ("The rule is now%\nhere.\\footnote{%\n"
               "Prose that introduces the citation.\n"
               "See " + KAPLOW_RAW + " (making the point).}\n")
    pdir = run_collect(tmp_path, tex=old_tex, citations=CITATIONS[:1])
    old = _seed_quote(pdir, "kaplow1992rules#fn1")
    new_tex = old_tex.replace("now%\nhere.", "now \nhere.").replace(
        "\nSee " + KAPLOW_RAW, "\n%CITE-PLACED\nSee " + KAPLOW_RAW)
    (tmp_path / "ms_cited.tex").write_text(new_tex, encoding="utf-8")
    run_collect(tmp_path, tex=new_tex, citations=CITATIONS[:1])
    assert [q["context_hash"] for q in _quotes(pdir)] == [old["context_hash"]]
    assert "end of a text line" in run_collect.stdout


def test_a_comment_is_a_boundary_only_when_the_next_text_opens_a_citation():
    """r14r4A-M3: the front half ending in a period is not enough — "42 Duke
    L. Rev." before a marker and "557 (1992)" after it is one citation, and
    OSCOLA's after-last-number mode would have pincited the front half."""
    from short_form import part_spans
    from pincite_pass import mask_tex_comments as mask
    def parts(body):
        m = mask(body)
        return [body[a:b] for a, b in part_spans(m, raw=body)]
    whole = ["A, \\textit{Title}, 42 Duke L. Rev.\n%CITE-PLACED\n557 (1992).",
             "A, \\textit{Title} (2d ed.\n%CITE-PLACED\n2020).",
             "A, Rule 42.\n%CITE-PLACED\n557 (2020).",
             "A, Rule 42?\n%CITE-PLACED\nat 12.",
             "A, \\textit{Title}, 42 J.\n%CITE-PLACED\nsupra note 3."]
    for body in whole:
        assert parts(body) == [body], body
    # and every opener the manuscript convention uses after a marker cuts
    for opener in ("See Y.", "see also Y.", "cf. Y.", "Cf. Y.", "But see Y.", "Id. at 3.",
                   "\\textsc{Bd.} Y.", "Second, prose here.", "``Quoted'' title."):
        body = "See X (1992).\n%CITE-PLACED\n" + opener
        assert parts(body) == ["See X (1992).", opener], opener
    # a trailing marker before the closing brace still ends the body cleanly
    assert parts("See X (1992).\n%CITE-PLACED\n") == ["See X (1992)."]
