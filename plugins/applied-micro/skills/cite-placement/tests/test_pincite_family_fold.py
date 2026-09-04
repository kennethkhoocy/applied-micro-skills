r"""Whitespace-folded citation families (audit round 1, MAT-A), and the
manuscript's own line terminator.

MAT-A. `_live_spans` tolerates a whitespace-run WIDTH difference wherever a
blanked `%CITE-PLACED` marker inside the span accounts for it, but every
STORED-side grouping — apply's repeat cardinality, its map reconciliation,
and repin's instance family — grouped by the strict canonical key. Two
stored occurrences whose `citation_raw` differ only in the width of one
whitespace run therefore landed in different families while each still
matched the other's live span, and one marker-bearing copy satisfied both
families' cardinality checks on its own:

  * reconciliation turned {"...#fn1": "111", "...#fn1.2": "222"} into
    {"...#fn1": "568"} — copy 2's page published under copy 1's proposition,
    copy 2's entry deleted;
  * `repin ...#fn1` resolved against copy 2's citation and synced copy 1's
    map entry onto copy 2's page, with both targets still standing.

The fix folds whitespace-run width into the key every one of those sites
groups by, so the stored family is the same equivalence class the live
matcher matches. What must NOT move: a whitespace difference no comment
accounts for is still a different citation (`_live_spans` is untouched), a
citation living only inside a comment still yields no span (r1-F4), the
number-only edit guard still sees a corrected start page (r2-11), and a
family whose live copies do not number its stored occurrences is still
refused loudly.

NEWLINES. cmd_apply read the manuscript with read_text (universal newlines,
so CRLF arrives as LF) and wrote `tex.encode("utf-8")`, silently converting
a CRLF manuscript to LF — a whole-file diff for a two-footnote edit, and on
Windows that is what every editor writes. The terminator is now detected
from the file's BYTES and restored on the write.
"""
import json
import re
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from test_pincite_apply import (BOOK_RAW, _mk_book_placement,  # noqa: E402
                                _run_apply, _write_quotes)
from test_pincite_repin_v2 import _run, _target  # noqa: E402

PAGES = [{"pdf_page": 0, "printed_page": 34,
          "text": "the quotable book passage lives here in chapter five"}]

# the same citation, one whitespace run wider — the shape collect stores when
# the manuscript wrapped the citation differently in two footnote copies
RAW_WIDE = BOOK_RAW.replace("Author, A", "Author,  A")
# and the live copy: the marker the convention writes before a placed
# citation, landing INSIDE it, with copy 2's page on it
LIVE_MARKED = ("\\textsc{A. Author,%CITE-PLACED\n A Long Enough Book Title} "
               "568 (1953)")
MARKED_TEX = "Text here.\\footnote{" + LIVE_MARKED + ".}\n"
# the same footnote with no marker at all: nothing accounts for the width
# difference, so nothing there is RAW_WIDE
PLAIN_TEX = "Text here.\\footnote{" + BOOK_RAW.replace(
    "} (1953)", "} 568 (1953)") + ".}\n"

OID1, OID2 = "author1953book#fn1", "author1953book#fn1.2"


def _mk_fold_family(tmp_path, tex=MARKED_TEX):
    """Two stored occurrences of one book in fn1 whose citations differ only
    in the width of one whitespace run, both stale, both mapped — against a
    footnote carrying ONE copy of the citation."""
    pdir = _mk_book_placement(tmp_path, PAGES, tex=tex)
    rows = [{"occurrence_id": OID1, "cite_key": "author1953book",
             "footnote_number": 1, "citation_raw": RAW_WIDE,
             "context": "stale context", "context_hash": "feedfeedfeed"},
            {"occurrence_id": OID2, "cite_key": "author1953book",
             "footnote_number": 1, "citation_raw": BOOK_RAW,
             "context": "stale context", "context_hash": "feedfeedfeed"}]
    (pdir / "targets.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (pdir / "pincites.json").write_text(
        json.dumps({OID1: "111", OID2: "222"}), encoding="utf-8")
    return pdir


def _pmap(pdir):
    return json.loads((pdir / "pincites.json").read_text(encoding="utf-8"))


def _spans(tex, raw, style="bluebook"):
    from pincite import stages
    from pincite_pass import mask_tex_comments
    from short_form import extract_footnotes
    return stages._live_spans(tex, mask_tex_comments(tex), raw,
                              extract_footnotes(tex)[0], style)


# --- the defect, stored-side --------------------------------------------

def test_the_marker_bearing_copy_answers_to_both_stored_citations():
    """The premise: ONE live copy, two stored strings, both matched. It is
    the stored-side grouping that has to fold, because the live matcher
    cannot tell these two apart and must not try."""
    assert RAW_WIDE != BOOK_RAW
    assert len(_spans(MARKED_TEX, RAW_WIDE)) == 1
    assert _spans(MARKED_TEX, RAW_WIDE) == _spans(MARKED_TEX, BOOK_RAW)


def test_reconciliation_folds_whitespace_siblings_into_one_family(tmp_path):
    """MAT-A, reconciliation. Before the fix this wrote

        {"author1953book#fn1": "568"}

    — copy 2's page assigned to copy 1, copy 2's entry deleted — because the
    strict canonical key put the two stored occurrences in families of one,
    each of which the single marker-bearing copy satisfied on its own.
    """
    pdir = _mk_fold_family(tmp_path)

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    # neither page moves onto the other, and no page the tex carries is
    # invented for either: two stored occupancies, one live copy, refused
    assert _pmap(pdir) == {}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("**pincite-withdrawn**") == 2
    assert "2 stored occurrences share this citation" in report
    assert "the footnote carries 1 unambiguous pincite(s)" in report
    assert "a previous run placed 111" in report
    assert "a previous run placed 222" in report
    assert "568" not in json.dumps(_pmap(pdir))


def test_repin_refuses_a_whitespace_sibling_of_another_family(tmp_path):
    """MAT-A, repin. Before the fix `repin author1953book#fn1` resolved
    against copy 2's marker-bearing citation — one live copy against a
    family of one — and synced copy 1's map entry to copy 2's page (111 ->
    568) while both targets were still standing."""
    pdir = _mk_fold_family(tmp_path)
    tex_before = (tmp_path / "ms.tex").read_bytes()

    r = _run(pdir, OID1)

    assert r.returncode == 1, r.stdout + r.stderr
    assert "carries 1 live cop" in r.stdout
    assert "2 stored occurrence(s)" in r.stdout
    assert OID1 in r.stdout and OID2 in r.stdout
    # every file untouched: a refusal is not a half-repin
    assert _pmap(pdir) == {OID1: "111", OID2: "222"}
    assert _target(pdir, OID1)["context_hash"] == "feedfeedfeed"
    assert _target(pdir, OID1)["citation_raw"] == RAW_WIDE
    assert _target(pdir, OID2)["citation_raw"] == BOOK_RAW
    assert (tmp_path / "ms.tex").read_bytes() == tex_before


def test_the_fold_is_the_tolerance_and_no_wider(tmp_path):
    """The stored-side key folds exactly what `_ws_same` tolerates and
    nothing else — same tokens, same number of runs."""
    from pincite import stages
    fold = lambda s: stages._fold_key("bluebook", s)  # noqa: E731
    assert fold(RAW_WIDE) == fold(BOOK_RAW)
    # a pincited copy is the same citation (canonicalization elides the page)
    assert fold(BOOK_RAW.replace("} (1953)", "} 568 (1953)")) == fold(BOOK_RAW)
    # a token that MOVED, or one that is gone, is a different citation
    assert fold(BOOK_RAW.replace("A Long", "A Short")) != fold(BOOK_RAW)
    assert fold(BOOK_RAW.replace("Author, A", "Author,A")) != fold(BOOK_RAW)
    assert fold("") == ""
    for a, b in ((RAW_WIDE, BOOK_RAW), ("x  y", "x\n y"), ("x y", "xy"),
                 ("x y z", "x  y  z"), ("x y", "x y z")):
        assert (fold(a) == fold(b)) == stages._ws_same(a, b), (a, b)


def test_a_width_difference_no_comment_accounts_for_is_still_a_drift(
        tmp_path):
    """The tolerance is unchanged: with no comment in the span, a citation
    one whitespace run wider is a different citation, and the folded family
    still finds no live copy of it."""
    assert _spans(PLAIN_TEX, RAW_WIDE) == []
    pdir = _mk_fold_family(tmp_path, tex=PLAIN_TEX)

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert _pmap(pdir) == {}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("**pincite-withdrawn**") == 2


def test_each_width_variant_finds_its_own_copy_in_a_mixed_family(tmp_path):
    """A family folded across a width difference is probed with every string
    it is stored under.

    The tolerance is licensed by a comment inside the span, so copy 1 —
    written as the WIDE sibling stored it and carrying no marker — answers to
    that sibling's string and to no other. Probing with the narrow target's
    own string alone found one copy against a family of two and reported the
    whole family drifted, dropping both pages out of the map; each takes the
    page printed on the copy it is ranked to.
    """
    from pincite_pass import context_hash

    from test_pincite_apply import fn_context

    wide34 = RAW_WIDE.replace("} (1953)", "} 34 (1953)")
    marked57 = LIVE_MARKED.replace("568 (1953)", "57 (1953)")
    tex = "Text here.\\footnote{" + wide34 + "; " + marked57 + ".}\n"
    pdir = _mk_book_placement(tmp_path, PAGES, tex=tex)
    ctx = fn_context(tex)
    rows = [{"occurrence_id": OID1, "cite_key": "author1953book",
             "footnote_number": 1, "citation_raw": RAW_WIDE, "context": ctx,
             "context_hash": context_hash(RAW_WIDE, ctx)},
            {"occurrence_id": OID2, "cite_key": "author1953book",
             "footnote_number": 1, "citation_raw": BOOK_RAW, "context": ctx,
             "context_hash": context_hash(BOOK_RAW, ctx)}]
    (pdir / "targets.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    _write_quotes(pdir, [{"occurrence_id": o,
                          "quote": "the quotable book passage lives here",
                          "confidence": "high", "rationale": "on the page"}
                         for o in (OID1, OID2)])

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    # each occurrence keeps the page ITS copy prints, and neither is invented
    assert _pmap(pdir) == {OID1: "34", OID2: "57"}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("**already-pincited**") == 2
    assert "citation-drifted" not in report
    # and the manuscript is untouched: a rerun over placed pincites is a no-op
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == tex


def test_a_citation_only_inside_a_comment_is_still_no_copy(tmp_path):
    """r1-F4 under the folded family: a citation that survives only in a
    comment is not in the manuscript, so it is not one of the copies the
    family is counted against."""
    commented = ("Text here.\\footnote{Prose.\n% " + LIVE_MARKED + ".\n}\n")
    assert _spans(commented, RAW_WIDE) == []
    assert _spans(commented, BOOK_RAW) == []
    pdir = _mk_fold_family(tmp_path, tex=commented)

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert _pmap(pdir) == {}


# --- the manuscript's own line terminator --------------------------------

def _mk_insertable(tmp_path, newline: bytes):
    """A placement whose one target apply will pincite, with the manuscript
    written in `newline` terminators."""
    tex = ("Text here.\\footnote{" + BOOK_RAW + ".}\n"
           "A second line of prose.\n")
    pdir = _mk_book_placement(tmp_path, PAGES, tex=tex)
    _write_quotes(pdir, [{"occurrence_id": OID1, "quote": "the quotable book passage lives here",
                          "confidence": "high", "rationale": "on the page"}])
    p = tmp_path / "ms.tex"
    p.write_bytes(tex.replace("\n", newline.decode()).encode("utf-8"))
    assert p.read_bytes().count(newline) == 2
    return pdir, p


def test_apply_keeps_a_crlf_manuscript_in_crlf(tmp_path):
    """The defect: read_text folded CRLF to LF and the write encoded that
    straight back out, so one pincite rewrote every line in the file."""
    pdir, p = _mk_insertable(tmp_path, b"\r\n")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    body = p.read_bytes()
    assert b"} 34 (1953)" in body               # the edit was made
    assert body.count(b"\r\n") == 2             # and every terminator kept
    assert re.search(rb"(?<!\r)\n", body) is None


def test_apply_keeps_an_lf_manuscript_in_lf(tmp_path):
    """The other direction, which is why the terminator is detected rather
    than forced: on Windows a naive text write would impose CRLF on an LF
    manuscript."""
    pdir, p = _mk_insertable(tmp_path, b"\n")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    body = p.read_bytes()
    assert b"} 34 (1953)" in body
    assert b"\r" not in body


def test_repin_leaves_the_manuscript_byte_identical(tmp_path):
    """repin edits the record, never the tex — including its terminators."""
    pdir, p = _mk_insertable(tmp_path, b"\r\n")
    before = p.read_bytes()

    r = _run(pdir, OID1)

    assert r.returncode == 0, r.stdout + r.stderr
    assert p.read_bytes() == before
