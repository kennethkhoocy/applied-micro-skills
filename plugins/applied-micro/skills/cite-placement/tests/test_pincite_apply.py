import json
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from pincite.page_map import PAGE_MAP_VERSION  # noqa: E402
from pincite_pass import (context_hash, footnote_context,  # noqa: E402
                          mask_tex_comments)
from short_form import extract_footnotes  # noqa: E402

from test_pincite_collect import (  # reuse fixture builders
    CITATIONS, KAPLOW_RAW, REPEAT_MIXED_TEX, REPEAT_SIGNAL_FIRST_TEX,
    REPEAT_TEX, SUBSTRING_CITATIONS, SUBSTRING_TEX, TEX, run_collect)


def fn_context(tex: str, number: int = 1, style: str = "bluebook") -> str:
    """The context collect stores for one footnote of a hand-built fixture:
    the prose before it plus its own body, each citation canonicalized."""
    fn = next(f for f in extract_footnotes(tex) if f.number == number)
    return footnote_context(mask_tex_comments(tex), fn.start, fn.end, style)

# every planted map carries the version stamp extract writes: apply refuses a
# map it cannot attribute to the current mapping logic (r2-5)
PAGES_KAPLOW = {
    "verified": True, "reason": "ok", "cover_pages": 1, "start_page": 557, "no_text_pages": [],
    "map_version": PAGE_MAP_VERSION,
    "pages": [
        {"pdf_page": 1, "printed_page": 557, "text": "Rules are promulgated in advance of conduct."},
        {"pdf_page": 12, "printed_page": 568, "text": "The choice between rules and standards affects the cost of promulgation borne ex ante."},
    ],
}


def _read_targets(pdir):
    return [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def _write_quotes(pdir, quotes):
    """Write locator rows, stamping each with its target's context_hash.

    The locator sub-agents copy the hash verbatim from the target; apply
    discards a row whose hash no longer matches.
    """
    hashes = {t["occurrence_id"]: t["context_hash"] for t in _read_targets(pdir)}
    rows = [{**q, "context_hash": q.get("context_hash", hashes[q["occurrence_id"]])}
            for q in quotes]
    (pdir / "quotes.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_apply_inserts_and_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "heinonline", "pdf": str(wdir / "article.pdf"), "reason": None},
        "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "no DOI, no OA hit"},
    }), encoding="utf-8")
    quotes = [
        {"occurrence_id": "kaplow1992rules#fn1",
         "quote": "The choice between rules and standards affects the cost of promulgation borne ex ante.",
         "confidence": "high", "rationale": "directly states promulgation cost"},
        {"occurrence_id": "kaplow1992rules#fn2", "quote": None,
         "confidence": "low", "rationale": "no single passage; cited for whole framework"},
    ]
    _write_quotes(pdir, quotes)
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in tex          # fn1 pincited
    assert tex.count("557, 568") == 1        # fn2's Kaplow cite untouched
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "inserted" in report and "no-quote" in report and "no-pdf" in report
    assert "borne ex ante" in report          # quote evidence present
    assert "568" in report
    assert "## Unmatched works" not in report  # every record was placed


BOOK_RAW = "\\textsc{A. Author, A Long Enough Book Title} (1953)"
BOOK_TEX = "Text here.\\footnote{" + BOOK_RAW + ".}\n"
BOOK_CONTEXT = fn_context(BOOK_TEX)
BOOK_HASH = context_hash(BOOK_RAW, BOOK_CONTEXT)


def _mk_book_placement(tmp_path, pages, tex=BOOK_TEX, raw=BOOK_RAW):
    """Minimal hand-built placement dir for one book-typed work.

    `tex` is the manuscript apply will read and `raw` the citation the target
    was collected against; they differ wherever a test needs a target the
    manuscript has moved on from.
    """
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({"author1953book": {
        "title": "A Long Enough Book Title", "type": "book",
        "start_page": None, "end_page": None}}), encoding="utf-8")
    (pdir / "targets.jsonl").write_text(json.dumps(
        {"occurrence_id": "author1953book#fn1", "cite_key": "author1953book",
         "footnote_number": 1, "citation_raw": raw, "context": context,
         "context_hash": context_hash(raw, context)}) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"author1953book": {"status": "manual", "pdf": "x", "reason": None}}),
        encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / "author1953book"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(
        {"verified": True, "reason": "ok", "cover_pages": 0, "start_page": None,
         "no_text_pages": [], "pages": pages,
         "map_version": PAGE_MAP_VERSION}), encoding="utf-8")
    return pdir


def _run_apply(tmp_path, pdir):
    return _run(tmp_path, pdir, "apply")


def _rerun_collect(tmp_path, pdir):
    """collect against the manuscript as it now stands (not the pristine fixture)."""
    return _run(tmp_path, pdir, "collect")


def _run(tmp_path, pdir, command):
    return subprocess.run([sys.executable, str(SKILL / "scripts" / "pincite_pass.py"),
                           command, "--config", str(pdir.parent / "run_config.json")],
                          capture_output=True, text=True,
                          env={**__import__("os").environ,
                               "CITE_PLACEMENT_CACHE_ROOT": str(tmp_path / "cache")})


def test_apply_page_unmapped_book(tmp_path):
    # quote sits on a page outside the book's verified anchor envelope
    pdir = _mk_book_placement(tmp_path, [
        {"pdf_page": 0, "printed_page": None,
         "text": "an unanchored front-matter passage that the locator quoted"},
        {"pdf_page": 5, "printed_page": 12, "text": "properly anchored body text"},
    ])
    _write_quotes(pdir, [
        {"occurrence_id": "author1953book#fn1",
         "quote": "an unanchored front-matter passage that the locator quoted",
         "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8").count(BOOK_RAW + ".") == 1
    assert "page-unmapped" in (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_book_pincite_and_pincites_json(tmp_path):
    pdir = _mk_book_placement(tmp_path, [
        {"pdf_page": 3, "printed_page": 119,
         "text": "the quotable book passage lives here in chapter five"},
    ])
    _write_quotes(pdir, [
        {"occurrence_id": "author1953book#fn1",
         "quote": "the quotable book passage lives here in chapter five",
         "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert "Book Title} 119 (1953)." in tex  # before_paren_year insertion
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "119"}


def test_apply_refuses_a_page_map_built_by_outdated_logic(tmp_path):
    # apply reads pages.json straight out of the global cache, where extract's
    # version guard cannot reach it: a map left by an older run — unversioned
    # here — would otherwise feed insertions whose printed numbers the current
    # mapping logic contradicts (r2-5). Only extract may re-verify it.
    pdir = _mk_book_placement(tmp_path, [
        {"pdf_page": 3, "printed_page": 119,
         "text": "the quotable book passage lives here in chapter five"},
    ])
    pj = tmp_path / "cache" / "fulltext" / "author1953book" / "pages.json"
    stale = json.loads(pj.read_text(encoding="utf-8"))
    del stale["map_version"]
    pj.write_text(json.dumps(stale), encoding="utf-8")
    _write_quotes(pdir, [
        {"occurrence_id": "author1953book#fn1",
         "quote": "the quotable book passage lives here in chapter five",
         "confidence": "high", "rationale": "x"}])
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "page-map-unverified" in report
    assert "outdated logic" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_quote_not_found_leaves_general_cite(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "heinonline", "pdf": "x", "reason": None},
         "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "n/a"}}),
        encoding="utf-8")
    _write_quotes(pdir, [
        {"occurrence_id": "kaplow1992rules#fn1",
         "quote": "this fabricated sentence is nowhere in the article at all",
         "confidence": "high", "rationale": "x"}])
    _run_apply(tmp_path, pdir)
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, " not in tex  # nothing inserted
    assert "quote-not-found" in (pdir / "pincite_report.md").read_text(encoding="utf-8")


# --- one citation, one edit ----------------------------------------------

PAGES_CHINA = {
    "verified": True, "reason": "ok", "cover_pages": 0, "start_page": 1,
    "no_text_pages": [], "map_version": PAGE_MAP_VERSION,
    "pages": [{"pdf_page": 14, "printed_page": 14,
               "text": "party committees sit inside the listed firm"}],
}


def test_apply_substring_titles_edit_once(tmp_path, monkeypatch):
    # "Corporate Governance" also matches the China article's citation; only
    # the longer title may claim it, or the two edits splice each other
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path, tex=SUBSTRING_TEX, citations=SUBSTRING_CITATIONS)
    keys = [c["cite_key"] for c in SUBSTRING_CITATIONS]
    for k in keys:                       # both works acquired and mapped, so a
        wdir = tmp_path / "cache" / "fulltext" / k   # second target would edit too
        wdir.mkdir(parents=True)
        (wdir / "pages.json").write_text(json.dumps(PAGES_CHINA), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {k: {"status": "manual", "pdf": "x", "reason": None} for k in keys}),
        encoding="utf-8")
    targets = _read_targets(pdir)
    assert len(targets) == 1             # the citation was assigned once
    _write_quotes(pdir, [{"occurrence_id": t["occurrence_id"],
                          "quote": "party committees sit inside the listed firm",
                          "confidence": "high", "rationale": "x"} for t in targets])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert tex.count(r"L.}\ 1, 14 (2001).") == 1   # exactly one clean insertion
    assert "2001).01)" not in tex                  # the spliced-edit corruption
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    # the unplaced record is accounted for instead of vanishing
    assert "## Unmatched works" in report
    # r1-m2: the near miss keeps the footnote it was declined in and the
    # reason, rather than collapsing into a generic "no footnote match"
    assert "roe2003governance" in report
    assert "(fn 1) — title matched only inside another work's title" in report


OVERLAP_FULL = ("Jane Doe, \\textit{Corporate Governance in China}, "
                "20 \\textsc{J. Corp. L.}\\ 1 (2001)")
OVERLAP_TEX = "Text here.\\footnote{" + OVERLAP_FULL + ".}\n"
OVERLAP_CONTEXT = fn_context(OVERLAP_TEX)
# The live citation, and the same citation as an older targets row recorded it
# — one page ago. Both name the one `;` part the footnote holds.
OVERLAP_LIVE = OVERLAP_FULL + "."
OVERLAP_STALE = OVERLAP_LIVE.replace("1 (2001)", "1, 14 (2001)")


def _mk_overlap_placement(tmp_path):
    """Two targets that resolve to the SAME citation span inside one footnote.

    One row holds the citation as it stands, the other as an earlier run left
    it; a pincite is all that separates them, so both claim the one part.
    """
    (tmp_path / "ms.tex").write_text(OVERLAP_TEX, encoding="utf-8")
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    keys = {"doe2001china": OVERLAP_LIVE, "roe2003governance": OVERLAP_STALE}
    (pdir / "works.json").write_text(json.dumps(
        {k: {"title": k, "type": "article", "start_page": 1, "end_page": None}
         for k in keys}), encoding="utf-8")
    (pdir / "targets.jsonl").write_text("\n".join(json.dumps(
        {"occurrence_id": f"{k}#fn1", "cite_key": k, "footnote_number": 1,
         "citation_raw": raw, "context": OVERLAP_CONTEXT,
         "context_hash": context_hash(raw, OVERLAP_CONTEXT)})
        for k, raw in keys.items()) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {k: {"status": "manual", "pdf": "x", "reason": None} for k in keys}),
        encoding="utf-8")
    for k in keys:
        wdir = tmp_path / "cache" / "fulltext" / k
        wdir.mkdir(parents=True)
        (wdir / "pages.json").write_text(json.dumps(PAGES_CHINA), encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": f"{k}#fn1",
                          "quote": "party committees sit inside the listed firm",
                          "confidence": "high", "rationale": "x"} for k in keys])
    return pdir


def test_apply_rejects_overlapping_edits(tmp_path):
    pdir = _mk_overlap_placement(tmp_path)
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before  # neither applied
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("edit-conflict") == 2
    assert "doe2001china#fn1" in report and "roe2003governance#fn1" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


# --- locator results that no longer describe the manuscript ---------------

def test_apply_rejects_stale_locator_result(tmp_path):
    pdir = _mk_book_placement(tmp_path, [
        {"pdf_page": 3, "printed_page": 119,
         "text": "the quotable book passage lives here in chapter five"},
    ])
    _write_quotes(pdir, [
        {"occurrence_id": "author1953book#fn1", "context_hash": "000000000000",
         "quote": "the quotable book passage lives here in chapter five",
         "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8").count(BOOK_RAW + ".") == 1
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "no-locator-result" in report
    assert "stale locator result (context changed)" in report


# --- rerunning the pass over an already-pincited manuscript ---------------

def test_apply_rerun_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "heinonline", "pdf": "x", "reason": None},
         "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "n/a"}}),
        encoding="utf-8")
    quotes = [{"occurrence_id": "kaplow1992rules#fn1",
               "quote": "The choice between rules and standards affects the cost of "
                        "promulgation borne ex ante.",
               "confidence": "high", "rationale": "x"}]
    _write_quotes(pdir, quotes)
    assert _run_apply(tmp_path, pdir).returncode == 0
    first = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in first

    # full second pass over the pincited manuscript: collect re-reads the tex,
    # the locator re-runs (fresh context hashes), apply must change nothing
    assert _rerun_collect(tmp_path, pdir).returncode == 0
    _write_quotes(pdir, quotes)
    assert _run_apply(tmp_path, pdir).returncode == 0
    assert (tmp_path / "ms_cited.tex").read_text(encoding="utf-8") == first
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "already-pincited" in report
    assert "already cites 568" in report
    # the authoritative map survives the rerun: Phase 6 still needs the pages
    # of occurrences the rerun merely re-confirmed
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "568"}


def test_apply_rerun_with_stale_targets_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "heinonline", "pdf": "x", "reason": None},
         "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "n/a"}}),
        encoding="utf-8")
    quotes = [{"occurrence_id": "kaplow1992rules#fn1",
               "quote": "The choice between rules and standards affects the cost of "
                        "promulgation borne ex ante.",
               "confidence": "high", "rationale": "x"}]
    _write_quotes(pdir, quotes)
    assert _run_apply(tmp_path, pdir).returncode == 0
    first = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")

    # apply again on the SAME (now stale) targets — no re-collect, so the
    # collect-time citation string is gone from the tex; the run must
    # recognize its own insertion rather than report drift (live 2026-08-30)
    assert _run_apply(tmp_path, pdir).returncode == 0
    assert (tmp_path / "ms_cited.tex").read_text(encoding="utf-8") == first
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "footnote already carries this pincite" in report
    assert "citation-drifted" not in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "568"}


# --- the manuscript is the authority ---------------------------------------

QUOTE_557 = "Rules are promulgated in advance of conduct."
QUOTE_568 = ("The choice between rules and standards affects the cost of "
             "promulgation borne ex ante.")
QUOTE_570 = "Standards acquire content only when a court applies them after the fact."

PAGES_KAPLOW_3 = {**PAGES_KAPLOW,
                  "pages": PAGES_KAPLOW["pages"]
                  + [{"pdf_page": 14, "printed_page": 570, "text": QUOTE_570}]}


def _kaplow_placement(tmp_path, pages=PAGES_KAPLOW, tex=TEX, citations=CITATIONS):
    """collect + a verified page map + an acquisition record for Kaplow."""
    pdir = run_collect(tmp_path, tex=tex, citations=citations)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(pages), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "heinonline", "pdf": "x", "reason": None},
         "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "n/a"}}),
        encoding="utf-8")
    return pdir


def test_apply_refuses_when_the_proposition_changed_after_collect(tmp_path):
    # the citation stays put while the sentence it supports is rewritten: the
    # locator's page belongs to the old proposition and must not be inserted
    pdir = _kaplow_placement(tmp_path)
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    ms = tmp_path / "ms_cited.tex"
    ms.write_text(ms.read_text(encoding="utf-8").replace(
        "Rules are costly to promulgate.", "Standards are costly to apply."),
        encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "stale target (manuscript changed since collect)" in report
    assert "568" not in report.split("## fn 1")[1].split("## fn")[0]
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_scrubs_pincites_json_for_occurrences_it_could_not_place(tmp_path):
    # pincites.json is what Phase 6 turns into "Id. at N"; an entry from an
    # earlier run whose occurrence failed this time would cite a stale page
    pdir = _kaplow_placement(tmp_path)
    (pdir / "pincites.json").write_text(json.dumps(
        {"kaplow1992rules#fn1": "568", "otherwork1999#fn7": "42"}), encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1",
                          "quote": "a sentence that is nowhere in this article",
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    # fn1 failed this run, so its page goes; an occurrence this run never
    # processed keeps the page it already had
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"otherwork1999#fn7": "42"}
    assert "quote-not-found" in (pdir / "pincite_report.md").read_text(encoding="utf-8")


EXISTING_PINCITE_TEX = r"""
\documentclass{article}
\begin{document}
Rules are costly to promulgate.\footnote{%CITE-PLACED
\textit{See} Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 570 (1992).}
\end{document}
"""


def test_apply_already_pincited_publishes_the_page_the_tex_carries(tmp_path):
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3,
                             tex=EXISTING_PINCITE_TEX, citations=CITATIONS[:1])
    before = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms_cited.tex").read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "already cites 570; this pass computed 568" in report
    # the map has to say what the manuscript says, or Phase 6's Id. form
    # contradicts the full citation it points back to
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "570"}


# --- one work, two citations, one footnote --------------------------------

def _repeat_quotes(pdir):
    _write_quotes(pdir, [
        {"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
         "confidence": "high", "rationale": "first proposition"},
        {"occurrence_id": "kaplow1992rules#fn1.2", "quote": QUOTE_570,
         "confidence": "high", "rationale": "second proposition"}])


def test_apply_edits_both_repeats_of_one_work_in_a_footnote(tmp_path):
    # both citation strings are identical, so each target must edit its own
    # copy rather than the first one twice
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3, tex=REPEAT_TEX,
                             citations=CITATIONS[:1])
    _repeat_quotes(pdir)
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert tex.count("557, 568 (1992)") == 1
    assert tex.count("557, 570 (1992)") == 1
    assert tex.index("557, 568 (1992)") < tex.index("557, 570 (1992)")
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "568", "kaplow1992rules#fn1.2": "570"}


def test_apply_edits_repeats_with_different_citation_strings(tmp_path):
    # the second copy carries a signal, so the first copy's string is a
    # substring of it; neither edit may land on the other's span
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3, tex=REPEAT_MIXED_TEX,
                             citations=CITATIONS[:1])
    _repeat_quotes(pdir)
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert tex.count("557, 568 (1992)") == 1
    assert tex.count("557, 570 (1992)") == 1
    assert tex.index("557, 568 (1992)") < tex.index("557, 570 (1992)")
    assert "\\textit{see also} Louis Kaplow" in tex
    assert "edit-conflict" not in (pdir / "pincite_report.md").read_text(encoding="utf-8")


def test_apply_edits_repeats_whichever_copy_carries_the_signal(tmp_path):
    # the plain citation also sits INSIDE the see-also one that precedes it;
    # each target must still take its own `;` part, not the first substring
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3,
                             tex=REPEAT_SIGNAL_FIRST_TEX, citations=CITATIONS[:1])
    _repeat_quotes(pdir)
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert tex.count("557, 568 (1992)") == 1
    assert tex.count("557, 570 (1992)") == 1
    assert "\\textit{see also} Louis Kaplow, \\textit{Rules Versus Standards: " \
           "An Economic Analysis}, 42 \\textsc{Duke L.J.}\\ 557, 568 (1992)" in tex
    assert "edit-conflict" not in (pdir / "pincite_report.md").read_text(encoding="utf-8")


def test_apply_declines_two_stale_repeats_with_one_surviving_copy(tmp_path):
    # one copy was pincited and the other replaced by an unrelated citation.
    # Swapping one citation for another is a manuscript edit like any other:
    # the citations are in the context now (r4-M1), so the target is refused
    # before the question of which copy it owns can arise.
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3, tex=REPEAT_TEX,
                             citations=CITATIONS[:1])
    _write_quotes(pdir, [
        {"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
         "confidence": "high", "rationale": "x"},
        {"occurrence_id": "kaplow1992rules#fn1.2", "quote": QUOTE_568,
         "confidence": "high", "rationale": "x"}])
    ms = tmp_path / "ms_cited.tex"
    ms.write_text(ms.read_text(encoding="utf-8").replace(
        KAPLOW_RAW + "; " + KAPLOW_RAW,
        KAPLOW_RAW.replace("557 (1992)", "557, 568 (1992)") + "; Frank Easterbrook, "
        "\\textit{The Limits of Antitrust}, 63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984)"),
        encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("stale target (manuscript changed since collect)") == 2
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_declines_a_repeat_whose_copies_went_missing(tmp_path):
    # rerun on stale targets with only one copy still bare: which copy each
    # target owns is a guess, so neither is edited
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3, tex=REPEAT_TEX,
                             citations=CITATIONS[:1])
    _repeat_quotes(pdir)
    ms = tmp_path / "ms_cited.tex"
    ms.write_text(ms.read_text(encoding="utf-8").replace(
        KAPLOW_RAW + ";", KAPLOW_RAW.replace("557 (1992)", "557, 568 (1992)") + ";", 1),
        encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "1 copies present, 2 expected" in report


# --- a proposition inside the footnote changed (r3-M5) --------------------

DISCURSIVE_TEX = ("Rules are costly to promulgate.\\footnote{%CITE-PLACED\n"
                  + KAPLOW_RAW + "; the cost falls on the legislature ex ante.}\n")


def test_apply_refuses_when_a_proposition_inside_the_footnote_changed(tmp_path):
    # discursive footnotes carry propositions of their own. The citation is
    # untouched, so only a context that reads the footnote body can see that
    # the claim the locator quoted for is gone.
    pdir = _kaplow_placement(tmp_path, tex=DISCURSIVE_TEX, citations=CITATIONS[:1])
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    ms = tmp_path / "ms_cited.tex"
    ms.write_text(ms.read_text(encoding="utf-8").replace(
        "the cost falls on the legislature ex ante",
        "the cost falls on the adjudicating court"), encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "stale target (manuscript changed since collect)" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_still_pincites_a_discursive_footnote_it_left_alone(tmp_path):
    """The control: with the footnote's prose untouched the target is live."""
    pdir = _kaplow_placement(tmp_path, tex=DISCURSIVE_TEX, citations=CITATIONS[:1])
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in tex
    assert "the cost falls on the legislature ex ante" in tex


# --- the page the tex carries, read off the tex (r3-M6) -------------------

def test_apply_publishes_the_page_the_tex_now_carries(tmp_path):
    # collect stored a citation reading 570 and the author then moved it to
    # 571; publishing the stored page would hand Phase 6 an "Id. at 570" the
    # full citation it points back to does not support
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3,
                             tex=EXISTING_PINCITE_TEX, citations=CITATIONS[:1])
    ms = tmp_path / "ms_cited.tex"
    ms.write_text(ms.read_text(encoding="utf-8").replace("557, 570 (1992)",
                                                         "557, 571 (1992)"),
                  encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "the tex now cites 571 where collect saw 570" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "571"}


def test_apply_keeps_a_book_page_the_author_added_by_hand(tmp_path):
    # the target is pincite-free but the tex now carries 119. Scrubbing the
    # occurrence would lose the page for good: Phase 6 declines to extract a
    # book pincite by pattern, so pincites.json is the only place it lives.
    pdir = _mk_book_placement(tmp_path, [
        {"pdf_page": 9, "printed_page": 205,
         "text": "the passage this pass would have cited instead"}])
    ms = tmp_path / "ms.tex"
    ms.write_text(BOOK_TEX.replace("Book Title} (1953)", "Book Title} 119 (1953)"),
                  encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "author1953book#fn1",
                          "quote": "the passage this pass would have cited instead",
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before   # 119 is not overwritten
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "the tex now cites 119 where collect saw no pincite" in report
    assert "this pass computed 205" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"author1953book#fn1": "119"}


def test_apply_scrubs_an_occurrence_whose_citation_really_is_gone(tmp_path):
    # the other half of the rule: with no live citation to read, nothing may
    # be published for the occurrence. The citation is part of the context it
    # was collected against, so replacing it is caught by the context gate.
    pdir = _mk_book_placement(tmp_path, [
        {"pdf_page": 3, "printed_page": 119, "text": "the quotable book passage"}])
    (pdir / "pincites.json").write_text(json.dumps({"author1953book#fn1": "119"}),
                                        encoding="utf-8")
    ms = tmp_path / "ms.tex"
    ms.write_text(BOOK_TEX.replace("A Long Enough Book Title",
                                   "A Wholly Different Book Title"),
                  encoding="utf-8")
    before = ms.read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "author1953book#fn1",
                          "quote": "the quotable book passage",
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert ms.read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "stale target (manuscript changed since collect)" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


# --- a target that answers to two live citations (r4-M3) ------------------

def _book_at(page):
    return BOOK_RAW.replace("Title} (1953)", f"Title}} {page} (1953)")


TWO_COPIES_TEX = ("Text here.\\footnote{" + _book_at(300) + "; "
                  + _book_at(400) + ".}\n")


def test_apply_declines_when_two_live_citations_answer_to_one_target(tmp_path):
    # the footnote cites one work twice and BOTH pages were moved by hand, so
    # neither copy is the collected string any more and the two are alike in
    # everything a pincite does not touch. Picking the first published one
    # citation's page under the other (r4-M3); the target is refused instead.
    pdir = _mk_book_placement(
        tmp_path,
        [{"pdf_page": 3, "printed_page": 119, "text": "the quotable book passage"}],
        tex=TWO_COPIES_TEX, raw=_book_at(119))
    (pdir / "pincites.json").write_text(json.dumps({"author1953book#fn1": "119"}),
                                        encoding="utf-8")
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "author1953book#fn1",
                          "quote": "the quotable book passage",
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "citation-drifted" in report
    assert "2 live citations answer to it" in report
    # and nothing is published for it: the map must not name a page the
    # manuscript cannot be shown to carry at this occurrence
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_resolves_one_live_citation_that_answers_to_the_target(tmp_path):
    """The control: with one copy, the page the tex now carries is published."""
    pdir = _mk_book_placement(
        tmp_path,
        [{"pdf_page": 3, "printed_page": 119, "text": "the quotable book passage"}],
        tex="Text here.\\footnote{" + _book_at(400) + ".}\n", raw=_book_at(119))
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "author1953book#fn1",
                          "quote": "the quotable book passage",
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    assert "the tex now cites 400 where collect saw 119" in \
        (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"author1953book#fn1": "400"}


# --- a citation whose own start page was edited (r2-11) -------------------

CASE_STORED = "\\textit{Roe v. Wade}, 410 U.S. 113 (1973)"
CASE_REPAGED = "\\textit{Roe v. Wade}, 410 U.S. 114 (1973)"
CASE_PINCITED = "\\textit{Roe v. Wade}, 410 U.S. 113, 116 (1973)"
QUOTE_CASE = "The right of privacy is broad enough to encompass the decision."


def _mk_case_placement(tmp_path, tex, raw):
    """Placement for one case-typed work cited in the footnote of `tex`.

    `raw` is the citation as collect stored it; the manuscript carries the
    citation as it now stands, which the two callers make differ.
    """
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({"roe1973wade": {
        "title": "Roe v. Wade", "type": "case", "start_page": 113,
        "end_page": None}}), encoding="utf-8")
    (pdir / "targets.jsonl").write_text(json.dumps(
        {"occurrence_id": "roe1973wade#fn1", "cite_key": "roe1973wade",
         "footnote_number": 1, "citation_raw": raw, "context": context,
         "context_hash": context_hash(raw, context)}) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"roe1973wade": {"status": "manual", "pdf": "x", "reason": None}}),
        encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / "roe1973wade"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(
        {"verified": True, "reason": "ok", "start_page": 113, "no_text_pages": [],
         "map_version": PAGE_MAP_VERSION,
         "pages": [{"pdf_page": 3, "printed_page": 116, "text": QUOTE_CASE}]}),
        encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "roe1973wade#fn1", "quote": QUOTE_CASE,
                          "confidence": "high", "rationale": "x"}])
    return pdir


def test_apply_refuses_a_citation_whose_own_start_page_was_edited(tmp_path):
    # the author corrected the reporter page itself, 113 -> 114. Canonical
    # identity elides the page apparatus whole, so the edit moves neither the
    # context hash nor the canonical form: apply resolved the live citation as
    # this target's and wrote the old map's page beside the new start page,
    # "410 U.S. 114, 113 (1973)" (r2-11). It must refuse loudly instead.
    pdir = _mk_case_placement(
        tmp_path, "Claim.\\footnote{" + CASE_REPAGED + ".}\n", CASE_STORED)
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert tex == before
    assert "114, 113" not in tex and "114, 116" not in tex
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "citation-drifted" in report
    assert "changed beyond its pincite" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_resolves_a_case_whose_only_change_is_its_own_pincite(tmp_path):
    """The control: the rerun case, where this pass wrote the difference.

    The live citation differs from the stored one by nothing but the pincite
    this pass inserted, so it is still the target's citation and the page the
    tex carries is published.
    """
    pdir = _mk_case_placement(
        tmp_path, "Claim.\\footnote{" + CASE_PINCITED + ".}\n", CASE_STORED)
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "footnote already carries this pincite" in report
    assert "citation-drifted" not in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"roe1973wade#fn1": "116"}


# --- a citation that merely CONTAINS the target (r4-M4) -------------------

SEE_ALSO_RAW = "\\textit{see also} " + KAPLOW_RAW
KAPLOW_571 = KAPLOW_RAW.replace("557 (1992)", "557, 571 (1992)")


def _mk_article_placement(tmp_path, tex, raws, pages=PAGES_KAPLOW):
    """Hand-built placement for one article cited by each of `raws`.

    The context is taken from `tex` as it stands, so the manuscript-changed
    gate is satisfied and what the test exercises is the span logic.
    """
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({"kaplow1992rules": {
        "title": "Rules Versus Standards: An Economic Analysis", "type": "article",
        "start_page": 557, "end_page": None}}), encoding="utf-8")
    rows = [{"occurrence_id": "kaplow1992rules#fn1" + ("" if n == 1 else f".{n}"),
             "cite_key": "kaplow1992rules", "footnote_number": 1,
             "citation_raw": raw, "context": context,
             "context_hash": context_hash(raw, context)}
            for n, raw in enumerate(raws, start=1)]
    (pdir / "targets.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "manual", "pdf": "x", "reason": None}}),
        encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(pages), encoding="utf-8")
    return pdir


def test_apply_never_edits_a_citation_that_merely_contains_the_target(tmp_path):
    # the plain citation is gone and its text survives only INSIDE the see-also
    # sibling. A plain substring search found it there and pincited somebody
    # else's citation, publishing that page under this occurrence (r4-M4);
    # collect only ever stores whole `;` parts, so nothing here is a match.
    pdir = _mk_article_placement(
        tmp_path, "Claim.\\footnote{" + SEE_ALSO_RAW + ".}\n", [KAPLOW_RAW])
    (pdir / "pincites.json").write_text(json.dumps({"kaplow1992rules#fn1": "557"}),
                                        encoding="utf-8")
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    assert "568" not in (tmp_path / "ms.tex").read_text(encoding="utf-8")
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "citation-drifted" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_takes_its_own_copy_when_a_sibling_contains_it(tmp_path):
    # the same footnote with the plain citation still there, re-paged by hand.
    # It is the target's own copy — the sibling is a different citation — so
    # the page the tex carries is published and the sibling stays bare.
    pdir = _mk_article_placement(
        tmp_path,
        "Claim.\\footnote{" + KAPLOW_571 + "; " + SEE_ALSO_RAW + ".}\n",
        [KAPLOW_RAW, SEE_ALSO_RAW])
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
                          "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "the tex now cites 571 where collect saw no pincite" in report
    assert "this pass computed 568" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "571"}


TWO_WORKS_TEX = ("Rules are costly to promulgate.\\footnote{%CITE-PLACED\n"
                 + KAPLOW_RAW + "; Frank Easterbrook, \\textit{The Limits of "
                 "Antitrust}, 63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984).}\n")

PAGES_EASTERBROOK = {
    "verified": True, "reason": "ok", "no_text_pages": [],
    "map_version": PAGE_MAP_VERSION,
    "pages": [{"pdf_page": 4, "printed_page": 15,
               "text": "Antitrust rules must be administrable by generalist judges."}],
}


def test_apply_pincites_two_works_in_one_footnote_and_rerun_is_a_no_op(tmp_path,
                                                                       monkeypatch):
    # the ordinary shape: one footnote, two works, both pincited in one run.
    # On the rerun neither collect-time string is in the tex any more, so each
    # target has to find its OWN citation among the two.
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path, tex=TWO_WORKS_TEX, citations=CITATIONS)
    for key, pages in [("kaplow1992rules", PAGES_KAPLOW),
                       ("easterbrook1984limits", PAGES_EASTERBROOK)]:
        wdir = tmp_path / "cache" / "fulltext" / key
        wdir.mkdir(parents=True)
        (wdir / "pages.json").write_text(json.dumps(pages), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {k: {"status": "manual", "pdf": "x", "reason": None}
         for k in ("kaplow1992rules", "easterbrook1984limits")}), encoding="utf-8")
    quotes = [
        {"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
         "confidence": "high", "rationale": "x"},
        {"occurrence_id": "easterbrook1984limits#fn1",
         "quote": "Antitrust rules must be administrable by generalist judges.",
         "confidence": "high", "rationale": "x"}]
    _write_quotes(pdir, quotes)
    assert _run_apply(tmp_path, pdir).returncode == 0
    first = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in first and "Rev.}\\ 1, 15 (1984)" in first
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "568", "easterbrook1984limits#fn1": "15"}

    # rerun on the same (now stale) targets: each is recognized on its own
    # citation, nothing moves, and the map still says what the tex says
    assert _run_apply(tmp_path, pdir).returncode == 0
    assert (tmp_path / "ms_cited.tex").read_text(encoding="utf-8") == first
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("footnote already carries this pincite") == 2
    assert "citation-drifted" not in report and "stale target" not in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"kaplow1992rules#fn1": "568", "easterbrook1984limits#fn1": "15"}


# --- two works whose citations open alike (r4-M3) -------------------------

ALPHA_STORED = ("\\textit{See} Alice Author, \\textit{Alpha Governance Theory}, "
                "10 \\textsc{J.}\\ 100, 110 (2000)")
BETA_STORED = ("\\textit{See} Bob Author, \\textit{Beta Governance Theory}, "
               "20 \\textsc{J.}\\ 200, 221 (2001)")
ALPHA_LIVE = ALPHA_STORED.replace(", 110", ", 111")
BETA_LIVE = BETA_STORED.replace(", 221", ", 222")
QUOTE_ALPHA = "The alpha passage the locator would have chosen."
QUOTE_BETA = "The beta passage the locator would have chosen."


def _mk_two_work_placement(tmp_path, tex, rows, page_of):
    """Placement for two article-typed works cited in one footnote."""
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps(
        {key: {"title": key, "type": "article", "start_page": None,
               "end_page": None} for key, _ in rows}), encoding="utf-8")
    (pdir / "targets.jsonl").write_text("\n".join(json.dumps(
        {"occurrence_id": f"{key}#fn1", "cite_key": key, "footnote_number": 1,
         "citation_raw": raw, "context": context,
         "context_hash": context_hash(raw, context)})
        for key, raw in rows) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {key: {"status": "manual", "pdf": "x", "reason": None}
         for key, _ in rows}), encoding="utf-8")
    for key, (page, quote) in page_of.items():
        wdir = tmp_path / "cache" / "fulltext" / key
        wdir.mkdir(parents=True)
        (wdir / "pages.json").write_text(json.dumps(
            {"verified": True, "reason": "ok", "no_text_pages": [],
             "map_version": PAGE_MAP_VERSION,
             "pages": [{"pdf_page": 1, "printed_page": page, "text": quote}]}),
            encoding="utf-8")
    return pdir


def test_apply_publishes_each_works_own_page_when_citations_open_alike(tmp_path):
    # both citations open "\textit{See}", which the old anchor took for the
    # citation's title: the first hit answered for both, and Beta's occurrence
    # was published at Alpha's page while the tex plainly cited 222 (r4-M3)
    pdir = _mk_two_work_placement(
        tmp_path, "Claim.\\footnote{" + ALPHA_LIVE + "; " + BETA_LIVE + "}\n",
        [("alpha", ALPHA_STORED), ("beta", BETA_STORED)],
        {"alpha": (901, QUOTE_ALPHA), "beta": (902, QUOTE_BETA)})
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    _write_quotes(pdir, [
        {"occurrence_id": "alpha#fn1", "quote": QUOTE_ALPHA,
         "confidence": "high", "rationale": "x"},
        {"occurrence_id": "beta#fn1", "quote": QUOTE_BETA,
         "confidence": "high", "rationale": "x"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == \
        {"alpha#fn1": "111", "beta#fn1": "222"}


# --- locator rows that arrived twice --------------------------------------

def test_apply_duplicate_quote_rows_keep_the_first(tmp_path):
    pdir = _kaplow_placement(tmp_path, pages=PAGES_KAPLOW_3, citations=CITATIONS[:1])
    _write_quotes(pdir, [
        {"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_568,
         "confidence": "high", "rationale": "first row"},
        {"occurrence_id": "kaplow1992rules#fn1", "quote": QUOTE_570,
         "confidence": "high", "rationale": "appended by a rerun"}])
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in tex and "570" not in tex
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "duplicate rows" in report and "kaplow1992rules#fn1" in report


# --- a run where nothing was acquired at all ------------------------------

def test_extract_and_apply_survive_a_missing_acquisition_json(tmp_path):
    pdir = run_collect(tmp_path, tex="No citations here.\\footnote{A bare note.}\n")
    assert not (pdir / "acquisition.json").exists()   # acquire had nothing to do
    assert _run(tmp_path, pdir, "extract").returncode == 0
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "## Unmatched works" in report
    assert "kaplow1992rules" in report and "easterbrook1984limits" in report


# --- acquire: a cached PDF that belongs to another work -------------------

def test_acquire_opens_a_session_when_the_cache_is_another_work(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    import pincite.proxy_session as ps
    from pincite import acquire as aq
    from pincite import stages

    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    work = {"type": "article", "title": "New Work B", "authors": "Ben B.",
            "year": "2020", "journal": "J.", "doi": None, "legal_cite": None,
            "case_cite": None, "start_page": None, "end_page": None}
    (pdir / "works.json").write_text(json.dumps({"w1": work}), encoding="utf-8")
    cdir = aq.cache_dir("w1")
    cdir.mkdir(parents=True)
    (cdir / "article.pdf").write_bytes(b"%PDF-1.4 old work A")
    (cdir / "meta.json").write_text(json.dumps({"title": "Old Work A", "doi": None}),
                                    encoding="utf-8")

    started = []

    class FakeSession:
        def start(self, headed=False):
            started.append(headed)
            return self

        def close(self):
            pass

    monkeypatch.setattr(ps, "ProxySession", FakeSession)
    monkeypatch.setattr(aq, "acquire_work", lambda key, w, cfg, session: {
        "status": "oa" if session else "unacquired", "pdf": None, "reason": None})
    cfg = {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}

    assert stages.cmd_acquire(cfg) == 0
    assert started == [False]   # the stale cache is another work: fetch it properly

    # the same cache, now recorded as this work: no browser is needed
    (cdir / "meta.json").write_text(json.dumps({"title": "New Work B", "doi": None}),
                                    encoding="utf-8")
    (pdir / "acquisition.json").unlink()
    assert stages.cmd_acquire(cfg) == 0
    assert started == [False]


# --- acquire: resuming onto a cache another project replaced (r3-M1) ------

ARTICLE_W = {"type": "article", "title": "Project A's Very Own Article",
             "authors": "Ann A.", "year": "2020", "journal": "J.", "doi": None,
             "legal_cite": None, "case_cite": None,
             "start_page": None, "end_page": None}

CASE_W = {"type": "case", "title": "Roe v. Wade", "authors": "", "year": "1973",
          "journal": "", "doi": None, "legal_cite": None,
          "case_cite": "410 U.S. 113", "start_page": 113, "end_page": None}


def _acq_run(tmp_path, works):
    """A placement dir holding works.json alone, plus its run config."""
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir / "works.json").write_text(json.dumps(works), encoding="utf-8")
    return pdir, {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}


def _acq_row(pdir, row):
    (pdir / "acquisition.json").write_text(json.dumps({"shared": row}),
                                           encoding="utf-8")


def test_acquire_resume_refetches_a_cache_another_project_replaced(tmp_path,
                                                                   monkeypatch):
    # the cache is global and keyed by cite_key alone: project B replaced the
    # entry for this key, so project A's stored success now names B's PDF and
    # B's page map. Resuming must re-acquire, not serve B's pages.
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    import pincite.proxy_session as ps
    from pincite import acquire as aq
    from pincite import stages

    pdir, cfg = _acq_run(tmp_path, {"shared": dict(ARTICLE_W)})
    cdir = aq.cache_dir("shared")
    cdir.mkdir(parents=True)
    (cdir / "article.pdf").write_bytes(b"%PDF-1.4 project B's article")
    (cdir / "meta.json").write_text(json.dumps(
        {"title": "Project B's Entirely Different Article", "doi": None}),
        encoding="utf-8")
    (cdir / "pages.json").write_text(json.dumps(
        {"verified": True, "reason": "ok", "pages": [
            {"pdf_page": 1, "printed_page": 99, "text": "B's page 99"}]}),
        encoding="utf-8")
    _acq_row(pdir, {"status": "oa", "pdf": str(cdir / "article.pdf"), "reason": None})

    started, calls = [], []

    class FakeSession:
        def start(self, headed=False):
            started.append(headed)
            return self

        def close(self):
            pass

    monkeypatch.setattr(ps, "ProxySession", FakeSession)
    monkeypatch.setattr(aq, "acquire_work", lambda key, w, cfg_, session:
                        calls.append(key) or {"status": "unacquired", "pdf": None,
                                              "reason": "re-fetch failed"})
    assert stages.cmd_acquire(cfg) == 0
    assert calls == ["shared"]        # B's cache is not resumed onto
    assert started == [False]         # and a real fetch was set up for it
    assert json.loads((pdir / "acquisition.json").read_text(encoding="utf-8")
                      )["shared"]["status"] == "unacquired"   # loud, not B's PDF

    # the same row over a cache that IS this work's: resumed untouched
    (cdir / "meta.json").write_text(json.dumps(
        {"title": ARTICLE_W["title"], "doi": None}), encoding="utf-8")
    _acq_row(pdir, {"status": "oa", "pdf": str(cdir / "article.pdf"), "reason": None})
    calls.clear()
    assert stages.cmd_acquire(cfg) == 0
    assert calls == []


def test_acquire_resume_refetches_an_opinion_cached_for_another_case(tmp_path,
                                                                     monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    import pincite.proxy_session as ps
    from pincite import acquire as aq
    from pincite import stages

    pdir, cfg = _acq_run(tmp_path, {"shared": dict(CASE_W)})
    cdir = aq.cache_dir("shared")
    cdir.mkdir(parents=True)
    op = cdir / "opinion.json"
    op.write_text(json.dumps({"fmt": "text", "content": "Smith v. Jones ...",
                              "case_cite": "550 F.3d 1049"}), encoding="utf-8")
    _acq_row(pdir, {"status": "case-web", "pdf": None, "opinion": str(op),
                    "reason": None})

    calls = []

    def no_browser(*a, **k):
        raise AssertionError("the case route never opens the proxy browser")

    monkeypatch.setattr(ps, "ProxySession", no_browser)
    monkeypatch.setattr(aq, "acquire_work", lambda key, w, cfg_, session:
                        calls.append(key) or {"status": "unacquired", "pdf": None,
                                              "opinion": None, "reason": "not found"})
    assert stages.cmd_acquire(cfg) == 0
    assert calls == ["shared"]

    op.write_text(json.dumps({"fmt": "text", "content": "Roe v. Wade ...",
                              "case_cite": "410 U.S. 113"}), encoding="utf-8")
    _acq_row(pdir, {"status": "case-web", "pdf": None, "opinion": str(op),
                    "reason": None})
    calls.clear()
    assert stages.cmd_acquire(cfg) == 0
    assert calls == []


# --- extract: a page map that outlived its artifact (r5) -------------------

def test_extract_never_trusts_a_map_whose_artifact_is_gone(tmp_path, monkeypatch):
    # a partial cache reset (obsolete artifact deleted, a lock sparing
    # pages.json) left the replaced work's map beside NO artifact; resume
    # grandfathered the row and extract counted the stale map as verified.
    # A map is derived output: without its source it is deleted, never read.
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    from pincite import acquire as aq
    from pincite import stages

    pdir, cfg = _acq_run(tmp_path, {"shared": dict(ARTICLE_W)})
    cdir = aq.cache_dir("shared")
    cdir.mkdir(parents=True)
    (cdir / "pages.json").write_text(json.dumps(
        {"verified": True, "reason": "ok", "no_text_pages": [], "pages": [
            {"pdf_page": 1, "printed_page": 99, "text": "the replaced work"}]}),
        encoding="utf-8")
    _acq_row(pdir, {"status": "oa", "pdf": str(cdir / "article.pdf"),
                    "reason": None})   # article.pdf does not exist

    assert stages.cmd_extract(cfg) == 0
    pm = json.loads((cdir / "pages.json").read_text(encoding="utf-8"))
    assert pm["verified"] is False
    assert "artifact missing" in pm["reason"]
    assert pm["pages"] == []           # nothing of the stale map survives


def test_extract_still_trusts_a_map_beside_its_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    from pincite import acquire as aq
    from pincite import stages

    pdir, cfg = _acq_run(tmp_path, {"shared": dict(ARTICLE_W)})
    cdir = aq.cache_dir("shared")
    cdir.mkdir(parents=True)
    (cdir / "article.pdf").write_bytes(b"%PDF-1.4 this work")
    good = {"verified": True, "reason": "ok", "no_text_pages": [], "pages": [
        {"pdf_page": 1, "printed_page": 7, "text": "this work's page"}],
        # a map built by the current logic FROM the artifact still on disk is
        # trusted byte-for-byte; one built by older mapping logic (r1-M6) or
        # from a source that has since moved (r2-5) is rebuilt instead
        "map_version": PAGE_MAP_VERSION,
        "src_sig": stages._src_sig(str(cdir / "article.pdf"), None, None)}
    (cdir / "pages.json").write_text(json.dumps(good), encoding="utf-8")
    _acq_row(pdir, {"status": "oa", "pdf": str(cdir / "article.pdf"),
                    "reason": None})

    assert stages.cmd_extract(cfg) == 0   # resume-safe: map kept byte-for-byte
    assert json.loads((cdir / "pages.json").read_text(encoding="utf-8")) == good


# --- article-numbered journals (r13) ---------------------------------------

# The live cite: an Elsevier article number where the first folio would go,
# over a PDF whose own folios run 1-20. Read as a start page it anchored the
# map on a page nobody has, and pincited as one it said "103754, 6" — page 6
# of volume 146.
ARTNUM_RAW = ("João Fonseca et al., \\textit{The Globalization of "
              "Corporate Control}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ "
              "103754 (2023)")
ARTNUM_TEX = "Control travels with ownership.\\footnote{" + ARTNUM_RAW + ".}\n"
ARTNUM_KEY = "fonseca-et-al--globalization-of-corporate-control"
ARTNUM_QUOTE = "Ownership and control diverge most sharply across borders."


def _mk_artnum_placement(tmp_path, work_extra=None, map_extra=None,
                         tex=ARTNUM_TEX, raw=ARTNUM_RAW):
    """A placement dir for one article-numbered work.

    `work_extra` and `map_extra` decide WHICH file carries the article
    number, because either witness has to answer on its own: collect records
    it on the work, and a page map built from a start page outside the folio
    range reports it instead.
    """
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({ARTNUM_KEY: {
        "title": "The Globalization of Corporate Control", "type": "article",
        "legal_cite": "146 J. Fin. Econ. 103754",
        "start_page": None, "end_page": None,
        **(work_extra if work_extra is not None else {"article_number": 103754}),
    }}), encoding="utf-8")
    (pdir / "targets.jsonl").write_text(json.dumps(
        {"occurrence_id": ARTNUM_KEY + "#fn1", "cite_key": ARTNUM_KEY,
         "footnote_number": 1, "citation_raw": raw, "context": context,
         "context_hash": context_hash(raw, context)}) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {ARTNUM_KEY: {"status": "manual", "pdf": "x", "reason": None}}),
        encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / ARTNUM_KEY
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps({
        "verified": True, "reason": "ok", "cover_pages": 0,
        # the folio-driven map every self-numbered copy gets: no start page,
        # printed numbers that are the article's own
        "start_page": None, "no_text_pages": [],
        "pages": [{"pdf_page": 5, "printed_page": 6, "text": ARTNUM_QUOTE}],
        "map_version": PAGE_MAP_VERSION, **(map_extra or {})}),
        encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": ARTNUM_KEY + "#fn1",
                          "quote": ARTNUM_QUOTE, "confidence": "high",
                          "rationale": "states the divergence"}])
    return pdir


def test_apply_pincites_an_article_number_with_at(tmp_path):
    pdir = _mk_artnum_placement(tmp_path)
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert "103754, at 6 (2023)." in tex
    assert "103754, 6" not in tex              # the form that reads as a page
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        ARTNUM_KEY + "#fn1": "6"}


def test_the_article_number_is_no_anchor_from_another_edition(tmp_path):
    """A folio-driven map licenses printed_range, which refuses an anchor
    above the mapped maximum as a different edition's pagination. 103754
    against folios 1-20 fails that test and was never meant to take it: the
    insertion has to happen anyway."""
    pdir = _mk_artnum_placement(tmp_path)
    _run_apply(tmp_path, pdir)
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "inserted" in report and "format-failed" not in report


def test_apply_reads_the_article_number_off_the_page_map_too(tmp_path):
    """Either witness answers on its own. A works.json collected before the
    detection existed carries no article_number; the map built from it does,
    having fallen back to the article's own folios."""
    pdir = _mk_artnum_placement(tmp_path, work_extra={},
                                map_extra={"article_number": 103754})
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert "103754, at 6 (2023)." in (tmp_path / "ms.tex").read_text(encoding="utf-8")


def test_a_rerun_recognizes_its_own_article_number_pincite(tmp_path):
    """The insertion must read back as the pass's own, or a rerun appends the
    page a second time — the failure class every extraction pattern here
    exists to close."""
    pdir = _mk_artnum_placement(tmp_path)
    assert _run_apply(tmp_path, pdir).returncode == 0
    once = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert _run_apply(tmp_path, pdir).returncode == 0
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == once
    assert "already-pincited" in (pdir / "pincite_report.md").read_text(encoding="utf-8")


def test_an_ordinary_article_is_pincited_exactly_as_before(tmp_path,
                                                           monkeypatch):
    """The article-number path is reached by a fact on the work record and by
    nothing else: a work without one keeps the bare comma."""
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "heinonline",
                            "pdf": str(wdir / "article.pdf"), "reason": None}}),
        encoding="utf-8")
    _write_quotes(pdir, [{
        "occurrence_id": "kaplow1992rules#fn1",
        "quote": "The choice between rules and standards affects the cost of "
                 "promulgation borne ex ante.",
        "confidence": "high", "rationale": "x"}])
    assert _run_apply(tmp_path, pdir).returncode == 0
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in tex and "557, at 568" not in tex


# --- the page slot, as every stage settles it ------------------------------

def test_settle_page_slot_records_a_wide_slot_as_a_candidate():
    """Width proposes and the artifact disposes. A wide page slot stays the
    start page here, because that is what the anchored map has to be tried on
    before anything can be said about it (r13-M2)."""
    from pincite.stages import _settle_page_slot
    art = {"legal_cite": "146 J. Fin. Econ. 103754", "start_page": None,
           "end_page": None}
    _settle_page_slot(art)
    assert art["article_number_candidate"] == 103754
    assert art.get("article_number") is None
    assert art["start_page"] == 103754
    ordinary = {"legal_cite": "42 Duke L.J. 557", "start_page": None,
                "end_page": None}
    _settle_page_slot(ordinary)
    assert ordinary["start_page"] == 557
    assert ordinary.get("article_number") is None
    assert ordinary.get("article_number_candidate") is None


def test_settle_page_slot_leaves_a_settled_article_number_alone():
    """Settled means settled: a work extract already adopted an article number
    for keeps it, and its page slot stays empty whatever the cite says. The
    five-digit case is the one a width test gets wrong in both directions."""
    from pincite.stages import _settle_page_slot
    for number, cite in ((103754, "146 J. Fin. Econ. 103754"),
                         (16724, "9 Sci. Rep. 16724")):
        w = {"legal_cite": cite, "article_number": number,
             "start_page": 999, "end_page": 1001}
        _settle_page_slot(w, (557, 629))
        assert w["article_number"] == number
        assert w["start_page"] is None and w["end_page"] is None


def test_settle_page_slot_keeps_the_crossref_range_for_a_candidate():
    """The threshold suppressed the CrossRef lookup outright, which is how a
    consecutively paginated six-digit article lost the page range that maps
    it. A candidate is fetched and kept exactly as an ordinary article is."""
    from pincite.stages import _settle_page_slot
    w = {"legal_cite": "42 Duke L.J. 557", "start_page": None, "end_page": None}
    _settle_page_slot(w, (557, 629))
    assert (w["start_page"], w["end_page"]) == (557, 629)
    wide = {"legal_cite": "8 IEEE Access 126951", "start_page": None,
            "end_page": None}
    _settle_page_slot(wide, (126951, 126964))
    assert (wide["start_page"], wide["end_page"]) == (126951, 126964)
    assert wide["article_number_candidate"] == 126951
    assert wide.get("article_number") is None
    # nothing to fetch falls through to the manuscript's own cite, as before
    fell = {"legal_cite": "42 Duke L.J. 557", "start_page": None,
            "end_page": None}
    _settle_page_slot(fell, (None, None))
    assert fell["start_page"] == 557


def test_settle_page_slot_takes_crossrefs_own_article_number_field():
    """CrossRef's `article-number` is the publisher naming the slot, so it
    settles at any width and empties the page slot the record has none for."""
    from pincite.stages import _settle_page_slot
    w = {"legal_cite": "9 Sci. Rep. 16724", "start_page": None, "end_page": None}
    _settle_page_slot(w, (None, None), article_number=16724)
    assert w["article_number"] == 16724
    assert w["start_page"] is None and w["end_page"] is None


def test_crossref_article_number_reads_a_number_or_an_elocator():
    """CrossRef records the field in whatever type the publisher uses: Nature
    writes a counted number, PLOS an eLocator. Both are the publisher saying
    the page slot holds an ID, so both settle it, and every numeric form is
    normalized to the int the work record stores (r13-M6)."""
    from pincite.stages import _crossref_article_number

    class Aq:
        def __init__(self, payload):
            self.payload = payload

        def http_json(self, url):
            assert url.endswith("/10.1038/s41598-019-53332-w")
            return self.payload

    doi = "10.1038/s41598-019-53332-w"
    assert _crossref_article_number(
        Aq({"message": {"article-number": "16724"}}), doi) == 16724
    assert _crossref_article_number(
        Aq({"message": {"article-number": 16724}}), doi) == 16724
    assert _crossref_article_number(
        Aq({"message": {"article-number": "e0241292"}}), doi) == "e0241292"
    for junk in ({"message": {}}, {"message": {"article-number": ""}},
                 {"message": {"article-number": "no article number"}},
                 {"message": {"article-number": 0}}, {}, None):
        assert _crossref_article_number(Aq(junk), doi) is None


# --- extract settles the candidate against the artifact (r13-M2) -----------

def _header_folio_pdf(path, folios, head="IEEE ACCESS"):
    """A journal offprint printing its folios in the header band — the shape
    the ordinary anchored map reads."""
    import fitz
    doc = fitz.open()
    for folio in folios:
        p = doc.new_page(width=612, height=720)
        p.insert_text((520, 40), str(folio))
        p.insert_text((72, 40), head)
        p.insert_text((72, 200), f"Body of the page printed {folio},")
        p.insert_text((72, 220), "continuing the discussion of the same point.")
    doc.save(str(path))


def _footer_folio_pdf(path, folios, head="J. FIN. ECON."):
    """A self-numbered article printing 1..n at the foot, which is what an
    article-numbered journal's PDF looks like."""
    import fitz
    doc = fitz.open()
    for folio in folios:
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), head)
        p.insert_text((72, 200),
                      f"Body of the page indexed {folio} in this article,")
        p.insert_text((72, 220), "continuing the discussion of the same point.")
        p.insert_text((300, 690), str(folio))
    doc.save(str(path))


def _mk_extract_placement(tmp_path, key, work, build_pdf):
    """A placement dir holding one acquired work, ready for cmd_extract."""
    (tmp_path / "ms.tex").write_text("No footnotes.\n", encoding="utf-8")
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({key: work}, indent=2),
                                     encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / key
    wdir.mkdir(parents=True)
    pdf = wdir / "article.pdf"
    build_pdf(pdf)
    (pdir / "acquisition.json").write_text(json.dumps(
        {key: {"status": "manual", "pdf": str(pdf), "reason": None}}),
        encoding="utf-8")
    return pdir, wdir


def _run_extract(tmp_path, pdir):
    return _run(tmp_path, pdir, "extract")


IEEE_KEY = "author--virtual-capacity"
IEEE_WORK = {"type": "article", "title": "Virtual Capacity of Hybrid Systems",
             "legal_cite": "8 IEEE Access 126951", "start_page": None,
             "end_page": None, "article_number": None,
             "article_number_candidate": 126951}
JFE_WORK = {"type": "article",
            "title": "The Globalization of Corporate Control",
            "legal_cite": "146 J. Fin. Econ. 103754", "start_page": None,
            "end_page": None, "article_number": None,
            "article_number_candidate": 103754}


def test_extract_leaves_a_genuine_wide_folio_an_ordinary_article(tmp_path):
    """The IEEE Access citation the width test misfiled. Its folios ARE
    126951-126964, the anchored map verifies on them, and nothing about the
    work may come back saying article number."""
    pdir, wdir = _mk_extract_placement(
        tmp_path, IEEE_KEY, dict(IEEE_WORK, end_page=126964),
        lambda p: _header_folio_pdf(p, range(126951, 126965)))
    r = _run_extract(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    pm = json.loads((wdir / "pages.json").read_text(encoding="utf-8"))
    assert pm["verified"] is True and pm["article_number"] is None
    assert [p["printed_page"] for p in pm["pages"]][:3] == [126951, 126952, 126953]
    # nothing was settled, so the work record is left exactly as collected —
    # the start page is re-derived from the cite each run, as it always was
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[IEEE_KEY]
    assert w["article_number"] is None
    assert w["article_number_candidate"] == 126951
    assert "article-numbered" not in r.stdout


def test_extract_settles_a_candidate_the_artifacts_folios_refute(tmp_path):
    """The Elsevier case: no page in the PDF is 103754 and the article is
    numbered 1-20, so the anchored map cannot be built and the number is an
    ID. The settlement is recorded on the WORK, which is where Phase 6 and a
    later repin read it."""
    pdir, wdir = _mk_extract_placement(
        tmp_path, ARTNUM_KEY, dict(JFE_WORK),
        lambda p: _footer_folio_pdf(p, range(1, 21)))
    r = _run_extract(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    pm = json.loads((wdir / "pages.json").read_text(encoding="utf-8"))
    assert pm["article_number"] == 103754
    assert pm["article_number_evidence"]           # says which branch ran
    assert [p["printed_page"] for p in pm["pages"]][:3] == [1, 2, 3]
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[ARTNUM_KEY]
    assert w["article_number"] == 103754
    assert w["article_number_candidate"] is None
    assert w["start_page"] is None and w["end_page"] is None
    assert "article-numbered (103754)" in r.stdout


def test_extract_keeps_explicit_metadata_whatever_the_folios_say(tmp_path):
    """A five-digit article number is inside the folio range, so nothing but
    the publisher's own metadata can settle it — and having settled it, no
    later stage may re-derive it from the number's size (r13-M3)."""
    work = {"type": "article", "title": "The Unexpected Importance",
            "legal_cite": "9 Sci. Rep. 16724", "start_page": None,
            "end_page": None, "article_number": 16724,
            "article_number_candidate": None}
    pdir, wdir = _mk_extract_placement(
        tmp_path, "key--fifth-digit", work,
        lambda p: _footer_folio_pdf(p, range(1, 21), head="SCI. REP."))
    r = _run_extract(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    pm = json.loads((wdir / "pages.json").read_text(encoding="utf-8"))
    assert pm["article_number"] == 16724
    assert "explicit metadata" in pm["article_number_evidence"]
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[
        "key--fifth-digit"]
    assert w["article_number"] == 16724 and w["start_page"] is None


def test_a_second_extract_serves_the_settled_map_from_cache(tmp_path):
    """The settlement re-signs the map from the SETTLED record, so the next
    run — which starts from that record — computes the same signature and
    rebuilds nothing."""
    pdir, wdir = _mk_extract_placement(
        tmp_path, ARTNUM_KEY, dict(JFE_WORK),
        lambda p: _footer_folio_pdf(p, range(1, 21)))
    assert _run_extract(tmp_path, pdir).returncode == 0
    first = (wdir / "pages.json").read_bytes()
    r = _run_extract(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert (wdir / "pages.json").read_bytes() == first
    # a cache HIT reports no per-work line at all
    assert "article-numbered (103754)" not in r.stdout


def test_a_cached_map_without_the_article_number_is_rebuilt(tmp_path):
    """A map cached before the work was settled matches on every other input
    and would be served with the key absent, leaving apply to recover it from
    works.json alone. The signature carries the article number so it cannot
    (r13 MINOR)."""
    work = dict(JFE_WORK, article_number=103754, article_number_candidate=None,
                start_page=None, end_page=None)
    pdir, wdir = _mk_extract_placement(
        tmp_path, ARTNUM_KEY, work,
        lambda p: _footer_folio_pdf(p, range(1, 21)))
    from pincite.stages import _src_sig
    pdf = wdir / "article.pdf"
    (wdir / "pages.json").write_text(json.dumps({
        "verified": True, "reason": "ok", "cover_pages": 0, "start_page": None,
        "pages": [], "no_text_pages": [], "map_version": PAGE_MAP_VERSION,
        "src_sig": _src_sig(str(pdf), None, None)}), encoding="utf-8")
    assert _run_extract(tmp_path, pdir).returncode == 0
    pm = json.loads((wdir / "pages.json").read_text(encoding="utf-8"))
    assert pm["article_number"] == 103754      # rebuilt, not served
    assert pm["pages"], "the stale empty map survived the signature check"


# --- repin and reconciliation on an article-numbered citation (r13) --------

def _run_repin(tmp_path, pdir, **opts):
    argv = [sys.executable, str(SKILL / "scripts" / "pincite_pass.py"), "repin",
            "--config", str(pdir.parent / "run_config.json")]
    for name, value in opts.items():
        flag = "--" + name.replace("_", "-")
        argv += [flag] if value is True else [flag, str(value)]
    return subprocess.run(argv, capture_output=True, text=True,
                          env={**__import__("os").environ,
                               "CITE_PLACEMENT_CACHE_ROOT": str(tmp_path / "cache")})


def test_repin_retires_an_article_numbered_pincite_it_wrote(tmp_path):
    """The full round trip. Apply writes "103754, at 6"; the operator edits it
    out; --retire has to recognize the citation as the same one, which it can
    only do if the article-numbered form comes off both sides of the identity
    comparison."""
    pdir = _mk_artnum_placement(tmp_path)
    assert _run_apply(tmp_path, pdir).returncode == 0
    tex_path = tmp_path / "ms.tex"
    assert "103754, at 6 (2023)." in tex_path.read_text(encoding="utf-8")
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8"))
    # the operator takes the pincite back out by hand, which is what --retire
    # records rather than performs
    tex_path.write_text(
        tex_path.read_text(encoding="utf-8").replace("103754, at 6 (", "103754 ("),
        encoding="utf-8")
    r = _run_repin(tmp_path, pdir, occurrence=ARTNUM_KEY + "#fn1", retire=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_repin_stores_a_replacement_citation_canonically(tmp_path):
    """--citation stores the UN-pincited form, which is what makes a citation
    comparable across the pass's own edits. An article-numbered pincite in the
    replacement has to come off, or the stored string carries a page."""
    pdir = _mk_artnum_placement(tmp_path)
    pincited = ARTNUM_RAW.replace("103754 (", "103754, at 6 (")
    (tmp_path / "ms.tex").write_text(
        "Control travels with ownership.\\footnote{" + pincited + ".}\n",
        encoding="utf-8")
    r = _run_repin(tmp_path, pdir, occurrence=ARTNUM_KEY + "#fn1",
                   citation=pincited)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "storing the canonical form" in r.stdout
    stored = _read_targets(pdir)[0]["citation_raw"]
    assert stored == ARTNUM_RAW and ", at 6" not in stored


def test_a_hand_written_article_number_pincite_is_reconciled_not_doubled(tmp_path):
    """The manuscript already carries the page this pass computed. Reading it
    back is what makes apply report already-pincited instead of writing a
    second pincite onto the citation."""
    tex = ("Control travels with ownership.\\footnote{"
           + ARTNUM_RAW.replace("103754 (", "103754, at 6 (") + ".}\n")
    pdir = _mk_artnum_placement(tmp_path, tex=tex, raw=ARTNUM_RAW)
    assert _run_apply(tmp_path, pdir).returncode == 0
    out = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert out == tex                              # untouched
    assert "already-pincited" in (pdir / "pincite_report.md").read_text(
        encoding="utf-8")


# --- a re-collected work keeps the range its map was verified on (r13-M4) --
#
# The stage-crossing defect. collect regenerates works.json from the citation
# records; the CrossRef range lives in neither those nor the manuscript, and
# acquire — resume-safe — fetches nothing for a row it already acquired. So a
# re-collect emptied the range, extract re-derived a start page from the legal
# cite with no end page, and the two surviving folios were no longer enough to
# anchor the map: a verified 126951-126964 map became a positional 1-14 one
# and the citation's own folios were reported as an article number.

from test_pincite_collect import (  # noqa: E402  the same synthetic citation
    IEEE_CITATIONS, IEEE_TEX, IEEE_TITLE, PLOS_CITATIONS, PLOS_TEX)


def _sparse_header_folio_pdf(path, folios, numbered=2, head="IEEE ACCESS"):
    """A scan whose header band survived on only the first `numbered` pages —
    the ordinary OCR outcome. Two anchors verify against a KNOWN end page and
    fall short without one, which is what makes the stored range load-bearing.
    """
    import fitz
    doc = fitz.open()
    for i, folio in enumerate(folios):
        p = doc.new_page(width=612, height=720)
        if i < numbered:
            p.insert_text((520, 40), str(folio))
        p.insert_text((72, 40), head)
        p.insert_text((72, 200), f"Body of the page printed {folio},")
        p.insert_text((72, 220), "continuing the discussion of the same point.")
    doc.save(str(path))


def _acquired(pdir, wdir, key, work_title, doi=None):
    """The cache and acquisition row an earlier acquire would have left."""
    (wdir / "meta.json").write_text(
        json.dumps({"title": work_title, "doi": doi}), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {key: {"status": "manual", "pdf": str(wdir / "article.pdf"),
               "reason": None}}), encoding="utf-8")


def _run_offline(tmp_path, pdir, command):
    """A stage run that can never reach for a browser session."""
    return subprocess.run(
        [sys.executable, str(SKILL / "scripts" / "pincite_pass.py"), command,
         "--config", str(pdir.parent / "run_config.json")],
        capture_output=True, text=True,
        env={**__import__("os").environ,
             "CITE_PLACEMENT_CACHE_ROOT": str(tmp_path / "cache"),
             "PINCITE_NO_BROWSER": "1"})


def test_a_re_collect_and_re_extract_keep_the_verified_wide_folio_map(tmp_path):
    pdir = run_collect(tmp_path, tex=IEEE_TEX, citations=IEEE_CITATIONS)
    works_path = pdir / "works.json"
    works = json.loads(works_path.read_text(encoding="utf-8"))
    # what acquire's CrossRef lookup writes; no test makes the call
    works[IEEE_KEY]["start_page"], works[IEEE_KEY]["end_page"] = 126951, 126964
    works_path.write_text(json.dumps(works, indent=2, ensure_ascii=False),
                          encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / IEEE_KEY
    wdir.mkdir(parents=True)
    _sparse_header_folio_pdf(wdir / "article.pdf", range(126951, 126965))
    _acquired(pdir, wdir, IEEE_KEY, IEEE_TITLE, "10.1109/ACCESS.2020.3008518")

    r = _run_offline(tmp_path, pdir, "extract")
    assert r.returncode == 0, r.stderr
    first_map = (wdir / "pages.json").read_bytes()
    first_works = works_path.read_bytes()
    pm = json.loads(first_map)
    assert pm["verified"] is True and pm["article_number"] is None
    assert [p["printed_page"] for p in pm["pages"]][:2] == [126951, 126952]

    # the cycle that lost it: re-collect, resumed acquire, re-extract
    assert _rerun_collect(tmp_path, pdir).returncode == 0
    ra = _run_offline(tmp_path, pdir, "acquire")
    assert ra.returncode == 0, ra.stderr
    re_ = _run_offline(tmp_path, pdir, "extract")
    assert re_.returncode == 0, re_.stderr
    assert works_path.read_bytes() == first_works
    assert (wdir / "pages.json").read_bytes() == first_map
    w = json.loads(works_path.read_text(encoding="utf-8"))[IEEE_KEY]
    assert (w["start_page"], w["end_page"]) == (126951, 126964)
    assert w["article_number"] is None


def test_a_resumed_acquire_settles_the_page_slot_it_skips(tmp_path):
    """acquire fetches nothing for a row it already has, and left one
    unsettled its start page reached extract as None. Settling from the
    record is the network-free half of what the pending rows get."""
    pdir = run_collect(tmp_path, tex=IEEE_TEX, citations=IEEE_CITATIONS)
    wdir = tmp_path / "cache" / "fulltext" / IEEE_KEY
    wdir.mkdir(parents=True)
    _sparse_header_folio_pdf(wdir / "article.pdf", range(126951, 126965))
    _acquired(pdir, wdir, IEEE_KEY, IEEE_TITLE, "10.1109/ACCESS.2020.3008518")
    r = _run_offline(tmp_path, pdir, "acquire")
    assert r.returncode == 0, r.stderr
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[IEEE_KEY]
    # no CrossRef call was made, so the legal cite is what supplies the start
    assert w["start_page"] == 126951
    assert w["article_number"] is None


# --- an unreadable article-number field is refused, never acted on ----------

def test_an_invalid_article_number_does_not_clear_a_valid_range():
    """`_settle_page_slot` used to empty the page slot on any non-None field,
    while the formatter went on writing an ordinary pincite. The range was
    lost to a value nothing else in the pass believed."""
    from pincite.stages import _article_numbered, _settle_page_slot

    work = {"legal_cite": "42 Duke L.J. 557", "start_page": 557,
            "end_page": 629, "article_number": "103754"}
    _settle_page_slot(work)
    assert (work["start_page"], work["end_page"]) == (557, 629)
    assert _article_numbered(work) is False


def test_extract_refuses_an_unreadable_article_number_before_any_map(tmp_path):
    """Loud and by name, before a single map is written: the field is
    operator-facing, and a work read as ordinary because nobody could parse
    its article number prints the wrong pincite with nobody told."""
    work = dict(JFE_WORK, article_number="one hundred")
    pdir, wdir = _mk_extract_placement(
        tmp_path, ARTNUM_KEY, work,
        lambda p: _footer_folio_pdf(p, range(1, 21)))
    r = _run_extract(tmp_path, pdir)
    assert r.returncode != 0
    assert "article_number" in r.stderr and ARTNUM_KEY in r.stderr
    assert not (wdir / "pages.json").exists()


# --- hint bounds are preflighted for EVERY work before the first map --------

def test_trailing_pages_is_preflighted_before_any_map_is_written(tmp_path):
    """cover_pages was checked here and trailing_pages only inside the
    builder, so an invalid hint on a LATER work refused after the earlier
    works' maps had been written."""
    (tmp_path / "ms.tex").write_text("No footnotes.\n", encoding="utf-8")
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    works, acq = {}, {}
    for key, start in (("first-valid", 1), ("second-invalid", 101)):
        works[key] = {"type": "article", "title": key,
                      "legal_cite": f"1 J. Test {start}", "start_page": start,
                      "end_page": start + 4, "article_number": None,
                      "article_number_candidate": None}
        wdir = tmp_path / "cache" / "fulltext" / key
        wdir.mkdir(parents=True)
        _header_folio_pdf(wdir / "article.pdf", range(start, start + 5),
                          head="J. TEST")
        acq[key] = {"status": "manual", "pdf": str(wdir / "article.pdf"),
                    "reason": None}
    (pdir / "works.json").write_text(json.dumps(works, indent=2),
                                     encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(acq), encoding="utf-8")
    (pdir / "map_hints.json").write_text(json.dumps(
        {"second-invalid": {"trailing_pages": 5}}), encoding="utf-8")
    r = _run_extract(tmp_path, pdir)
    assert r.returncode != 0
    assert "trailing_pages" in r.stderr and "second-invalid" in r.stderr
    assert not (tmp_path / "cache" / "fulltext" / "first-valid"
                / "pages.json").exists()


def test_cover_and_trailing_hints_are_refused_together(tmp_path):
    """Either hint alone leaves pages; the two together do not."""
    pdir, wdir = _mk_extract_placement(
        tmp_path, "author--short", {
            "type": "article", "title": "A Short Work",
            "legal_cite": "1 J. Test 1", "start_page": 1, "end_page": 5,
            "article_number": None, "article_number_candidate": None},
        lambda p: _header_folio_pdf(p, range(1, 6), head="J. TEST"))
    (pdir / "map_hints.json").write_text(json.dumps(
        {"author--short": {"cover_pages": 3, "trailing_pages": 2}}),
        encoding="utf-8")
    r = _run_extract(tmp_path, pdir)
    assert r.returncode != 0
    assert "trailing_pages" in r.stderr and "cover_pages" in r.stderr
    assert not (wdir / "pages.json").exists()


# --- an eLocator work is mapped from its own folios (r13-M6) ---------------

def test_extract_maps_an_elocator_work_from_its_own_folios(tmp_path):
    """A settled article number empties the page slot whatever its type, so
    the PLOS article is mapped exactly as every other self-numbered PDF is."""
    pdir = run_collect(tmp_path, tex=PLOS_TEX, citations=PLOS_CITATIONS)
    key = PLOS_CITATIONS[0]["cite_key"]
    wdir = tmp_path / "cache" / "fulltext" / key
    wdir.mkdir(parents=True)
    _footer_folio_pdf(wdir / "article.pdf", range(1, 11), head="PLOS ONE")
    _acquired(pdir, wdir, key, PLOS_CITATIONS[0]["title"],
              PLOS_CITATIONS[0]["doi"])
    r = _run_extract(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    pm = json.loads((wdir / "pages.json").read_text(encoding="utf-8"))
    assert pm["verified"] is True
    assert pm["article_number"] == "e0241292"
    assert [p["printed_page"] for p in pm["pages"]][:3] == [1, 2, 3]
    w = json.loads((pdir / "works.json").read_text(encoding="utf-8"))[key]
    assert w["article_number"] == "e0241292" and w["start_page"] is None
