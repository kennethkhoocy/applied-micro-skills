"""Comment-tolerant citation matching.

Live failure, 2026-09-01: the manuscript convention writes a `%CITE-PLACED`
marker line before each placed citation, and a footnote revised after collect
puts one INSIDE a citation collect stored without it. mask_tex_comments blanks
the marker to spaces, so the live part reads
"...documentation.\\n            \\nThe three prior approaches..." against a
stored "...documentation.\\nThe three prior approaches..." — the same citation,
one whitespace run wider. Matching byte for byte found ZERO spans and every
such citation refused with "repin: citation not found verbatim in the live
footnote" (14 of 27 live repins).

What must NOT move: a citation living only inside a comment still yields no
span (r1-F4), the instance ordinals still number the copies, and a whitespace
difference no comment accounts for is still a different citation.
"""
import json
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from test_pincite_apply import (BOOK_RAW, _mk_book_placement,  # noqa: E402
                                _run_apply)
from test_pincite_collect import (KAPLOW_RAW, REPEAT_TEX,  # noqa: E402
                                  run_collect)
from test_pincite_repin_v2 import _run, _target  # noqa: E402

MARKER = "%CITE-PLACED\n"
EAST_RAW = ("Frank Easterbrook, \\textit{The Limits of Antitrust}, "
            "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984)")

# fn20's shape: one `;`-part that is prose AND a citation, so the marker the
# convention writes before the citation lands INSIDE the stored string
PROSE = ("Appendix~A describes the data construction and accompanying "
         "documentation.\n")
FN20_TEX = ("\\documentclass{article}\n\\begin{document}\n"
            "The measurement problem is an old one.\\footnote{%\n"
            + PROSE
            + "The three prior approaches each answer a different question. "
            "\\textit{See} " + KAPLOW_RAW + "; " + EAST_RAW + ".}\n"
            "\\end{document}\n")

MARKED_AT = "The three prior approaches"


def _tex_path(pdir):
    cfg = json.loads((pdir.parent / "run_config.json").read_text(encoding="utf-8"))
    return Path(cfg["output_tex"])


def _insert_marker(pdir, before):
    """Write the marker line the convention puts before a placed citation."""
    p = _tex_path(pdir)
    tex = p.read_text(encoding="utf-8")
    assert tex.count(before) == 1, before
    p.write_text(tex.replace(before, MARKER + before, 1), encoding="utf-8")
    return p


def _quotes(pdir):
    return [json.loads(l) for l in
            (pdir / "quotes.jsonl").read_text(encoding="utf-8").splitlines()
            if l.strip()]


def _seed_quotes(pdir, oids):
    (pdir / "quotes.jsonl").write_text("".join(
        json.dumps({"occurrence_id": o,
                    "context_hash": _target(pdir, o)["context_hash"],
                    "quote": "q-" + o, "confidence": "high"}) + "\n"
        for o in oids), encoding="utf-8")


def _spans(tex, raw, style="bluebook"):
    from pincite import stages
    from pincite_pass import mask_tex_comments
    from short_form import extract_footnotes
    return stages._live_spans(tex, mask_tex_comments(tex), raw,
                              extract_footnotes(tex)[0], style)


# --- the defect ------------------------------------------------------------

def test_bare_repin_survives_a_marker_inside_the_citation(tmp_path):
    """The reproduction. Before the fix this refused with

        repin: citation not found verbatim in the live footnote — edit the
        tex first, or pass the exact --citation

    because the marker widened one whitespace run of the live part.
    """
    pdir = run_collect(tmp_path, tex=FN20_TEX)
    oid, sib_oid = "kaplow1992rules#fn1", "easterbrook1984limits#fn1"
    t, sib = _target(pdir, oid), _target(pdir, sib_oid)
    # the stored citation is prose + citation, and the marker will land in it
    assert MARKED_AT in t["citation_raw"] and PROSE.strip() in t["citation_raw"]
    assert MARKER.strip() not in t["citation_raw"]
    _seed_quotes(pdir, [oid, sib_oid])
    tex_path = _insert_marker(pdir, MARKED_AT)

    r = _run(pdir, oid)

    assert r.returncode == 0, r.stdout + r.stderr
    t2, sib2 = _target(pdir, oid), _target(pdir, sib_oid)
    assert t2["citation_raw"] == t["citation_raw"]      # canonical form kept
    assert t2["context_hash"] != t["context_hash"]      # hash refreshed
    assert sib2["context_hash"] != sib["context_hash"]  # sibling refreshed
    assert "1 quote row(s) re-keyed" in r.stdout
    assert "1 sibling hash(es) refreshed" in r.stdout
    assert {q["occurrence_id"]: q["context_hash"] for q in _quotes(pdir)} == {
        oid: t2["context_hash"], sib_oid: sib2["context_hash"]}
    # the manuscript is untouched: repin edits the record, never the tex
    assert MARKER in tex_path.read_text(encoding="utf-8")


def test_marker_inside_the_citation_does_not_block_a_rebind(tmp_path):
    """--citation and --key ride the same matcher, so both were blocked too."""
    pdir = run_collect(tmp_path, tex=FN20_TEX)
    oid = "kaplow1992rules#fn1"
    t = _target(pdir, oid)
    _insert_marker(pdir, MARKED_AT)
    revised = t["citation_raw"] + " (a revised parenthetical)"
    p = _tex_path(pdir)
    tex = p.read_text(encoding="utf-8")
    # the live footnote now carries the marker, so the edit is made against
    # the marker-bearing form the tex actually holds
    live = t["citation_raw"].replace(MARKED_AT, MARKER + MARKED_AT)
    assert tex.count(live) == 1
    p.write_text(tex.replace(live, live + " (a revised parenthetical)", 1),
                 encoding="utf-8")

    r = _run(pdir, oid, citation=revised)

    assert r.returncode == 0, r.stdout + r.stderr
    assert _target(pdir, oid)["citation_raw"] == revised


# --- what must not move ----------------------------------------------------

def test_a_citation_living_only_in_a_comment_still_yields_no_span(tmp_path):
    """r1-F4. An unescaped %% comments the rest of its line out of the
    manuscript, so a citation sitting in one is not in the footnote at all —
    and the whitespace tolerance must not smuggle it back in, even where the
    blanked run it leaves behind is interior to a live part."""
    pdir = run_collect(tmp_path)
    oid = "kaplow1992rules#fn1"
    raw = _target(pdir, oid)["citation_raw"]
    tex_path = _tex_path(pdir)
    tex = tex_path.read_text(encoding="utf-8")
    assert tex.count(raw) == 1
    # real text on BOTH sides of the comment, so the blanks it leaves are
    # inside the part rather than trimmed off its edge
    tex_path.write_text(tex.replace(
        raw, EAST_RAW + ". %" + raw + "\nSee also the appendix.", 1),
        encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps({oid: "560"}),
                                        encoding="utf-8")
    _seed_quotes(pdir, [oid])
    before = {p.name: p.read_bytes() for p in sorted(pdir.iterdir())
              if p.is_file() and not p.name.startswith(".")}

    for kw in ({}, {"retire": True}):
        r = _run(pdir, oid, **kw)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "not found verbatim" in r.stdout
    assert {p.name: p.read_bytes() for p in sorted(pdir.iterdir())
            if p.is_file() and not p.name.startswith(".")} == before


def test_tolerance_is_licensed_by_a_comment_and_by_nothing_else():
    """The tolerant matcher is a SUPERSET of the byte-for-byte one: with no
    comment in the span it returns exactly what the strict test returned, so a
    whitespace edit nothing accounts for is still a different citation."""
    raw = "Some prose.\n" + KAPLOW_RAW + "."
    assert len(_spans("T.\\footnote{" + raw + "}\n", raw)) == 1
    marked = "Some prose.\n" + MARKER + KAPLOW_RAW + "."
    assert len(_spans("T.\\footnote{" + marked + "}\n", raw)) == 1
    widened = "Some prose.\n \n" + KAPLOW_RAW + "."
    assert _spans("T.\\footnote{" + widened + "}\n", raw) == []
    # and a comment licenses WHITESPACE, never a different citation
    other = "Some prose.\n" + MARKER + EAST_RAW + "."
    assert _spans("T.\\footnote{" + other + "}\n", raw) == []


def _pincite_copy(tex_path, raw, n, pages="568"):
    """Rewrite the n-th live copy of `raw` as apply's insertion would."""
    from pincite.formatter import format_pincite
    tex = tex_path.read_text(encoding="utf-8")
    pincited = format_pincite("bluebook", raw, pages)
    assert pincited and pincited != raw
    i = -1
    for _ in range(n):
        i = tex.index(raw, i + 1)
    tex_path.write_text(tex[:i] + pincited + tex[i + len(raw):],
                        encoding="utf-8")
    return pincited


def test_a_marker_between_two_copies_keeps_the_ordinals_straight(tmp_path):
    """One footnote, one work, two copies, a marker line between them: which
    copy each occurrence is still comes from its ordinal rank."""
    pdir = run_collect(tmp_path, tex=REPEAT_TEX)
    one, two = "kaplow1992rules#fn1", "kaplow1992rules#fn1.2"
    assert _target(pdir, two)["citation_raw"] == KAPLOW_RAW
    tex_path = _tex_path(pdir)
    # copy 2 alone carries a pincite; the marker sits between the two
    _pincite_copy(tex_path, KAPLOW_RAW, 2)
    tex = tex_path.read_text(encoding="utf-8")
    tex_path.write_text(tex.replace("; ", ";\n" + MARKER, 1), encoding="utf-8")
    (pdir / "pincites.json").write_text(
        json.dumps({one: "111", two: "222"}), encoding="utf-8")

    r = _run(pdir, two)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "map entry synced" in r.stdout and "(222 -> 568)" in r.stdout
    # copy 1 is bare, so its entry is nobody's to sync
    r = _run(pdir, one)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "map entry synced" not in r.stdout
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        one: "111", two: "568"}


# --- apply: reconciliation and the insertion refusal ------------------------

MARKED_BOOK_RAW = "Prose before the cite.\n" + BOOK_RAW
QUOTE = "the quotable book passage lives here in chapter five"
BOOK_PAGES = [{"pdf_page": 0, "printed_page": 34, "text": QUOTE}]


def _marked_book_tex(cite):
    return ("Text here.\\footnote{Prose before the cite.\n" + MARKER
            + cite + ".}\n")


def _stale_hash(pdir):
    t = json.loads((pdir / "targets.jsonl").read_text(encoding="utf-8"))
    t["context_hash"] = "feedfeedfeed"
    (pdir / "targets.jsonl").write_text(json.dumps(t) + "\n", encoding="utf-8")


def test_apply_reconciliation_keeps_the_entry_of_a_marked_footnote(tmp_path):
    """A stale target whose footnote carries both the marker and the pincite a
    previous run placed: the entry is kept at the page the TEX carries, not
    withdrawn because the marker made the citation unrecognizable."""
    pincited = BOOK_RAW.replace("} (1953)", "} 34 (1953)")
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES,
                              tex=_marked_book_tex(pincited),
                              raw=MARKED_BOOK_RAW)
    _stale_hash(pdir)
    (pdir / "pincites.json").write_text(json.dumps({"author1953book#fn1": "34"}),
                                        encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "34"}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "map entry kept — the footnote still cites 34" in report
    assert "pincite-withdrawn" not in report


def test_apply_reports_the_marked_citation_instead_of_drifting_it(tmp_path):
    """The citation is FOUND — apply says the comment is in the way of the
    insertion rather than that the citation is gone — and nothing is spliced
    over the marker."""
    from pincite.formatter import extract_pincite
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES,
                              tex=_marked_book_tex(BOOK_RAW),
                              raw=MARKED_BOOK_RAW)
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "author1953book#fn1",
         "context_hash": json.loads(
             (pdir / "targets.jsonl").read_text(encoding="utf-8"))["context_hash"],
         "quote": QUOTE, "confidence": "high",
         "rationale": "x"}) + "\n", encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "**citation-commented**" in report
    assert "citation spans a LaTeX comment" in report
    tex = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert tex == _marked_book_tex(BOOK_RAW)
    assert extract_pincite("bluebook", tex, work_type="book") is None
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_apply_still_inserts_where_no_comment_is_in_the_way(tmp_path):
    """The refusal is about the comment and nothing else: the same prose-plus-
    citation target with no marker in it is pincited as always."""
    pdir = _mk_book_placement(
        tmp_path, BOOK_PAGES,
        tex="Text here.\\footnote{Prose before the cite.\n" + BOOK_RAW + ".}\n",
        raw=MARKED_BOOK_RAW)
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "author1953book#fn1",
         "context_hash": json.loads(
             (pdir / "targets.jsonl").read_text(encoding="utf-8"))["context_hash"],
         "quote": QUOTE, "confidence": "high",
         "rationale": "x"}) + "\n", encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert "} 34 (1953)" in (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "34"}


# --- r14: an own-line comment is a citation boundary -------------------------
#
# collect ends a part at a comment that owns its line, so the citation after a
# marker is stored on its own; the matcher reads the same split first and the
# `;`-only split second, so a citation stored WHOLE before the rule (the tests
# above) keeps matching exactly as it did.


def test_the_finer_split_matches_a_citation_stored_on_its_own():
    marked = "Some prose.\n" + MARKER + KAPLOW_RAW + "."
    tex = "T.\\footnote{" + marked + "}\n"
    assert len(_spans(tex, KAPLOW_RAW + ".")) == 1          # the r14 store
    assert len(_spans(tex, "Some prose.\n" + KAPLOW_RAW + ".")) == 1  # pre-r14 store
    noted = "Some prose.\n% checked against the print\n" + KAPLOW_RAW + "."
    assert len(_spans("T.\\footnote{" + noted + "}\n", KAPLOW_RAW + ".")) == 1
    # the span named is the citation's own, not the prose's
    (a, b), = _spans(tex, KAPLOW_RAW + ".")
    assert tex[a:b] == KAPLOW_RAW + "."
    # a marker INSIDE the citation (after the volume, before the journal) is
    # no boundary: the finer split leaves the part whole, the interior
    # tolerance matches it, and apply/repin refuse it as commented, as before
    crossed = KAPLOW_RAW.replace(", 42 ", ", 42\n" + MARKER)
    assert crossed != KAPLOW_RAW
    full = "T.\\footnote{" + crossed + ".}\n"
    (a, b), = _spans(full, KAPLOW_RAW + ".")
    assert full[a:b] == crossed + "."          # the whole part, marker inside


def test_apply_inserts_into_a_citation_stored_on_its_own_beside_a_marker(tmp_path):
    """The end of the live failure: the target collect now stores for the
    marked footnote is the citation alone, and apply pincites it — nothing
    is refused as commented, and nothing lands behind the %."""
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES,
                              tex=_marked_book_tex(BOOK_RAW), raw=BOOK_RAW)
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "author1953book#fn1",
         "context_hash": json.loads(
             (pdir / "targets.jsonl").read_text(encoding="utf-8"))["context_hash"],
         "quote": QUOTE, "confidence": "high",
         "rationale": "x"}) + "\n", encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms.tex").read_text(encoding="utf-8")
    assert tex == _marked_book_tex(BOOK_RAW.replace("} (1953)", "} 34 (1953)"))
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "34"}
    assert "citation-commented" not in (pdir / "pincite_report.md").read_text(encoding="utf-8")


def test_a_citation_stored_whole_is_still_reported_as_commented_not_drifted(tmp_path):
    """A pre-r14 store (prose+citation) against the marked footnote: found by
    the `;`-only split, refused as commented, and the report now names the
    remedy — a re-collect narrows the target and carries its quote."""
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES,
                              tex=_marked_book_tex(BOOK_RAW),
                              raw=MARKED_BOOK_RAW)
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "author1953book#fn1",
         "context_hash": json.loads(
             (pdir / "targets.jsonl").read_text(encoding="utf-8"))["context_hash"],
         "quote": QUOTE, "confidence": "high",
         "rationale": "x"}) + "\n", encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "**citation-commented**" in report and "re-run collect" in report
    assert "citation-drifted" not in report


def test_a_marker_before_the_terminal_period_names_one_span_not_two():
    """r14r1A ledger: the finer split reads "See K (1990)" and the `;`-only
    split reads "See K (1990) [blank] ." — canonically the same citation.
    The union must not name that one live citation twice."""
    tex = "T.\\footnote{" + KAPLOW_RAW + "\n" + MARKER + ".}\n"
    spans = _spans(tex, KAPLOW_RAW)
    assert len(spans) == 1
    a, b = spans[0]
    # ")" is no closer (r14r3A-M2), so the part stays whole and the one span
    # is the comment-tolerant `;`-part — still one citation, never two
    assert tex[a:b].startswith(KAPLOW_RAW)
