#!/usr/bin/env python3
"""Phase 6 carry-through of pincites into Id./ibid and supra short forms.

The first occurrence keeps its full pincited citation; a repeat renders the
style's short form plus that occurrence's own pages, except when the pages
are identical to the immediately preceding citation's (bare Id./ibid).
Pincite-free citations must be untouched by this machinery.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

import short_form  # noqa: E402
from short_form import _DEFAULT_PINCITE, load_style, pincite_suffix  # noqa: E402

TEX = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 568 (1992).}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 570 (1992).}
C.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 570 (1992).}
D.\footnote{%CITE-PLACED
Frank Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984).}
E.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 601 (1992).}
\end{document}
"""

# Same five placements, no pincites anywhere: the regression sentinel.
TEX_NO_PINCITES = TEX.replace("557, 568 (1992)", "557 (1992)") \
                     .replace("557, 570 (1992)", "557 (1992)") \
                     .replace("557, 601 (1992)", "557 (1992)")

# OSCOLA shape: pincite trails the citation, no end punctuation.
TEX_OSCOLA = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 568}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 570}
C.\footnote{%CITE-PLACED
Frank Easterbrook, \textit{The Limits of Antitrust} (1984) 63 Tex L Rev 1}
D.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 601}
\end{document}
"""

# McGill shape: "at" pincite before the terminal period.
TEX_MCGILL = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42:3 Duke LJ 557 at 568.}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42:3 Duke LJ 557 at 570.}
C.\footnote{%CITE-PLACED
Frank Easterbrook, \textit{The Limits of Antitrust} (1984) 63 Tex L Rev 1.}
D.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42:3 Duke LJ 557 at 601.}
\end{document}
"""

# Chicago shape: volume before (year), start page last, pincite after it.
TEX_CHICAGO = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards}, Duke Law Journal 42 (1992): 557, 568.}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards}, Duke Law Journal 42 (1992): 557, 570.}
C.\footnote{%CITE-PLACED
Frank Easterbrook, \textit{The Limits of Antitrust}, Texas Law Review 63 (1984): 1.}
D.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards}, Duke Law Journal 42 (1992): 557, 601.}
\end{document}
"""


# A book cite: pages sit before the year parenthetical, with no start page.
TEX_BOOK = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
\textsc{Adolf A. Berle \& Gardiner C. Means, The Modern Corporation and Private Property} 119 (1932).}
B.\footnote{%CITE-PLACED
\textsc{Adolf A. Berle \& Gardiner C. Means, The Modern Corporation and Private Property} 205 (1932).}
\end{document}
"""

# A pinpointed citation followed immediately by a GENERAL repeat of the same
# work: a bare Id./ibid here would import fn1's pincite onto a placement that
# was meant to stay general.
TEX_GENERAL_REPEAT = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 568 (1992).}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}
\end{document}
"""

# The mirror image: a general citation, then a pinpointed repeat. "Id. at 570"
# is right here, so this must keep working.
TEX_PINPOINT_AFTER_GENERAL = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 570 (1992).}
\end{document}
"""

TEX_OSCOLA_GENERAL_REPEAT = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 568}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557}
\end{document}
"""

# A DOI/URL tail behind the pincite: the end-anchored OSCOLA extraction has to
# look past it, and no insertion may land inside it.
DOI = "https://doi.org/10.1007/s11142-011-9160-9"

TEX_OSCOLA_URL = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 568 <DOI>}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 570 <DOI>}
\end{document}
""".replace("DOI", DOI)

# APA: page ranges take "pp.", single pages "p.".
TEX_APA_RANGE = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules versus standards} (1992). Duke Law Journal, 42(3), 557--629, pp. 568--569. DOI}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules versus standards} (1992). Duke Law Journal, 42(3), 557--629, pp. 570--571. DOI}
C.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules versus standards} (1992). Duke Law Journal, 42(3), 557--629, p. 601. DOI}
\end{document}
""".replace("DOI", DOI)

# An explanatory parenthetical behind the pincite: OSCOLA extraction is
# end-anchored, so it has to look past the parenthetical the same way it looks
# past a DOI, and the insertion must never land on the parenthetical's digits.
TEX_OSCOLA_EXPL = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 568 (discussing 3 models)}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards} (1992) 42 Duke LJ 557, 570 (discussing 3 models)}
\end{document}
"""

# A scheme-less DOI tail, which carries the same anchor-stealing digits as a
# https:// one and none of the marks that used to identify it.
BARE_DOI = "doi:10.1000/182"

TEX_CHICAGO_BARE_DOI = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards}, Duke Law Journal 42 (1992): 557, 568, BARE}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards}, Duke Law Journal 42 (1992): 557, 570, BARE}
\end{document}
""".replace("BARE", BARE_DOI)

# A chapter whose year parenthetical carries the editor.
TEX_CHAPTER = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Oliver Hart, \textit{Norms and the Theory of the Firm}, in \textsc{Handbook of Law and Economics} 101, 119 (A. Editor ed., 2010).}
B.\footnote{%CITE-PLACED
Oliver Hart, \textit{Norms and the Theory of the Firm}, in \textsc{Handbook of Law and Economics} 101, 125 (A. Editor ed., 2010).}
\end{document}
"""

KAPLOW = "kaplow1992rules"
WORKS_ARTICLE = {KAPLOW: {"title": "Rules Versus Standards: An Economic Analysis",
                          "type": "article"}}
BERLE = "berle1932modern"
WORKS_BOOK = {BERLE: {"title": "The Modern Corporation and Private Property",
                      "type": "book"}}
HART = "hart2010norms"
WORKS_CHAPTER = {HART: {"title": "Norms and the Theory of the Firm",
                        "type": "chapter"}}


def write_pincite_dir(tmp_path, works=None, pincites=None) -> Path:
    """Lay down the pincite pass's artefacts next to the manuscript."""
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True, exist_ok=True)
    if works is not None:
        (pdir / "works.json").write_text(json.dumps(works), encoding="utf-8")
    if pincites is not None:
        (pdir / "pincites.json").write_text(json.dumps(pincites), encoding="utf-8")
    return pdir


def run_short_form(tmp_path, tex: str, style: str) -> str:
    src = tmp_path / "ms.tex"
    src.write_text(tex, encoding="utf-8")
    r = subprocess.run([sys.executable, str(SKILL / "scripts" / "short_form.py"),
                        "--input", str(src), "--output", str(src),
                        "--style", style, "--skill-dir", str(SKILL)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return src.read_text(encoding="utf-8")


def footnote_text(out: str, label: str) -> str:
    """Contents of the footnote the fixtures introduce with "A.", "B.", ..."""
    opener = f"{label}.\\footnote{{"
    pos = out.index(opener) + len(opener)
    start, depth = pos, 1
    while depth:
        if out[pos] == "{":
            depth += 1
        elif out[pos] == "}":
            depth -= 1
        pos += 1
    return out[start:pos - 1]


def test_bluebook_short_forms_carry_pincites(tmp_path):
    out = run_short_form(tmp_path, TEX, "bluebook")
    # fn2: same work, immediately preceding, DIFFERENT page -> Id. at 570
    assert "\\textit{Id.} at 570" in out
    # fn3: same work, same page as fn2 -> bare Id.
    assert out.count("\\textit{Id.} at 570") == 1
    # fn5: non-adjacent repeat with its own pincite -> supra ... , at 601
    assert "supra} note 1, at 601" in out
    # first occurrence keeps its full pincited citation
    assert "557, 568 (1992)" in out


def test_bluebook_same_page_repeat_is_bare_id(tmp_path):
    out = run_short_form(tmp_path, TEX, "bluebook")
    assert "\\footnote{%CITE-PLACED\n\\textit{Id.}}" in out


def test_pincite_free_input_keeps_bare_short_forms(tmp_path):
    """The helper must be inert on pincite-free raws (byte-identity gate)."""
    out = run_short_form(tmp_path, TEX_NO_PINCITES, "bluebook")
    assert "\\textit{Id.} at" not in out
    assert "supra} note 1, at" not in out
    assert "supra} note 1." in out
    assert out.count("\\textit{Id.}") == 2  # fn2 and fn3 both bare


def test_oscola_carries_pincites(tmp_path):
    out = run_short_form(tmp_path, TEX_OSCOLA, "oscola")
    assert "ibid 570" in out          # fn2: different page
    assert "(n 1) 601" in out         # fn4: cross-ref with its own page
    assert "557, 568" in out          # fn1 keeps its full pincited citation


def test_mcgill_carries_pincites(tmp_path):
    out = run_short_form(tmp_path, TEX_MCGILL, "mcgill")
    assert "\\textit{Ibid} at 570" in out
    assert "supra note 1 at 601" in out


def test_chicago_carries_pincites(tmp_path):
    out = run_short_form(tmp_path, TEX_CHICAGO, "chicago")
    assert "Ibid., 570" in out
    assert "557, 568." in out         # fn1 untouched


def test_pincite_suffix_helper_is_empty_without_pincite():
    bare = ("Louis Kaplow, \\textit{Rules Versus Standards}, "
            "42 \\textsc{Duke L.J.}\\ 557 (1992).")
    for style_id in ("bluebook", "oscola", "chicago", "apa", "mcgill"):
        style = load_style(style_id, str(SKILL))
        assert pincite_suffix(style, bare, "id") == "", style_id
        assert pincite_suffix(style, bare, "supra") == "", style_id


def test_pincite_suffix_helper_uses_style_templates():
    pincited = ("Louis Kaplow, \\textit{Rules Versus Standards}, "
                "42 \\textsc{Duke L.J.}\\ 557, 568 (1992).")
    style = load_style("bluebook", str(SKILL))
    assert pincite_suffix(style, pincited, "id") == " at 568"
    assert pincite_suffix(style, pincited, "supra") == ", at 568"


def test_pincite_suffix_helper_survives_unknown_style():
    """A style JSON the formatter does not know must not crash Phase 6."""
    style = load_style("bluebook", str(SKILL))
    style.style_id = "not_a_real_style"
    pincited = ("Louis Kaplow, \\textit{Rules Versus Standards}, "
                "42 \\textsc{Duke L.J.}\\ 557, 568 (1992).")
    assert pincite_suffix(style, pincited, "id") == ""


def test_style_config_defaults_when_json_lacks_pincite_block():
    style = load_style("no_such_style_file", str(SKILL))
    assert style.pincite == _DEFAULT_PINCITE


# ── v2: the pincite map is authoritative ─────────────────────────────


def test_pincites_json_supplies_pages_the_citation_lacks(tmp_path):
    """Tier 1: pages come from the map, not from the citation string."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn2": "570", f"{KAPLOW}#fn5": "601"})
    out = run_short_form(tmp_path, TEX_NO_PINCITES, "bluebook")
    assert "\\textit{Id.} at 570" in out
    assert "supra} note 1, at 601" in out


def test_pincites_json_wins_over_the_citation_string(tmp_path):
    """The map is per occurrence; a stale page in the raw never overrides it."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568", f"{KAPLOW}#fn2": "570",
                                f"{KAPLOW}#fn3": "570", f"{KAPLOW}#fn5": "999"})
    out = run_short_form(tmp_path, TEX, "bluebook")
    assert "\\textit{Id.} at 570" in out          # fn2
    assert "\\footnote{%CITE-PLACED\n\\textit{Id.}}" in out  # fn3, page repeats
    assert "supra} note 1, at 999" in out         # fn5, raw still says 601
    assert "at 601" not in out


def test_book_without_a_map_entry_gets_no_pincite(tmp_path):
    """A book the pass left alone carries nothing: pattern extraction would
    read a title ending in a number as a page."""
    write_pincite_dir(tmp_path, works=WORKS_BOOK, pincites={})
    out = run_short_form(tmp_path, TEX_BOOK, "bluebook")
    assert "\\textit{Id.} at" not in out
    assert "\\textit{Id.}" in out


def test_book_extraction_is_the_fallback_when_no_map_exists(tmp_path):
    """Tier 2: works.json alone makes extraction type-aware."""
    write_pincite_dir(tmp_path, works=WORKS_BOOK)
    out = run_short_form(tmp_path, TEX_BOOK, "bluebook")
    assert "\\textit{Id.} at 205" in out


def test_untyped_work_reads_as_an_article(tmp_path):
    """works.json from an older run has no "type" key."""
    write_pincite_dir(tmp_path, works={KAPLOW: {"title": WORKS_ARTICLE[KAPLOW]["title"]}})
    out = run_short_form(tmp_path, TEX, "bluebook")
    assert "\\textit{Id.} at 570" in out
    assert "supra} note 1, at 601" in out


def test_absent_pincite_dir_reads_title_adjacent_pincites(tmp_path):
    """No pincite pass: extraction is untyped, but a page sitting between the
    title and the year parenthetical still reads as the pincite it is — the
    r1-M10 shape fix made the unpaginated form tolerate its own inserted page,
    so the untyped route now carries a book pinpoint into Id. instead of
    silently dropping it (v1 emitted a bare Id. here)."""
    out = run_short_form(tmp_path, TEX_BOOK, "bluebook")
    assert not (tmp_path / "placement" / "pincite").exists()
    assert "\\textit{Id.} at 205" in out


# ── A general repeat after a pinpointed citation is never a bare ibid ──


def test_general_repeat_after_pincite_uses_supra_not_id(tmp_path):
    """Bare Id. would silently carry fn1's page 568 into fn2, which the
    quote matcher deliberately left general."""
    out = run_short_form(tmp_path, TEX_GENERAL_REPEAT, "bluebook")
    fn2 = footnote_text(out, "B")
    assert "\\textit{Id.}" not in fn2
    assert fn2 == "%CITE-PLACED\nKaplow, \\textit{supra} note 1."


def test_general_repeat_after_pincite_uses_oscola_cross_ref_not_ibid(tmp_path):
    out = run_short_form(tmp_path, TEX_OSCOLA_GENERAL_REPEAT, "oscola")
    fn2 = footnote_text(out, "B")
    assert "ibid" not in fn2
    assert "Kaplow (n 1)" in fn2
    assert "568" not in fn2


def test_general_repeat_after_a_mapped_pincite_also_uses_supra(tmp_path):
    """Tier 1: the preceding pincite comes from pincites.json, not the raw."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568"})
    out = run_short_form(tmp_path, TEX_NO_PINCITES, "bluebook")
    # fn2 repeats fn1, which the map pinpoints; fn2 itself has no entry
    assert footnote_text(out, "B") == "%CITE-PLACED\nKaplow, \\textit{supra} note 1."
    # fn3 repeats fn2, and neither is pinpointed, so it stays a bare Id.
    assert footnote_text(out, "C") == "%CITE-PLACED\n\\textit{Id.}"


def test_pinpointed_repeat_after_a_general_citation_stays_id(tmp_path):
    """The reverse order is a genuine Id. at N — only the import direction
    was wrong."""
    out = run_short_form(tmp_path, TEX_PINPOINT_AFTER_GENERAL, "bluebook")
    assert "\\textit{Id.} at 570" in out


# ── DOI/URL tails behind the pincite ─────────────────────────────────


def test_oscola_short_forms_see_past_a_url_tail(tmp_path):
    """OSCOLA extraction is end-anchored; without stripping the DOI the
    pincite is invisible and fn2 renders as a bare ibid."""
    out = run_short_form(tmp_path, TEX_OSCOLA_URL, "oscola")
    assert "ibid 570" in out
    assert out.count(DOI) == 1  # fn1 keeps its own; fn2 became a short form


def test_chicago_short_forms_see_past_a_bare_doi_tail(tmp_path):
    """A scheme-less "doi:10.…" is held back the same way "https://…" is."""
    out = run_short_form(tmp_path, TEX_CHICAGO_BARE_DOI, "chicago")
    assert "570" in footnote_text(out, "B")
    assert out.count(BARE_DOI) == 1  # fn1 keeps its own; fn2 became a short form


# ── explanatory parentheticals behind the pincite ────────────────────


def test_oscola_short_forms_see_past_an_explanatory_parenthetical(tmp_path):
    out = run_short_form(tmp_path, TEX_OSCOLA_EXPL, "oscola")
    assert "ibid 570" in out
    assert "568" in footnote_text(out, "A")  # fn1 keeps its full citation


# ── chapters with an editor in the year parenthetical ────────────────


def test_chapter_pincites_carry_through_an_editor_parenthetical(tmp_path):
    """Tier 2 extraction has to read "101, 119 (A. Editor ed., 2010)"; the
    bare-year pattern saw nothing and fn2 fell back to a bare Id."""
    write_pincite_dir(tmp_path, works=WORKS_CHAPTER)
    out = run_short_form(tmp_path, TEX_CHAPTER, "bluebook")
    assert "\\textit{Id.} at 125" in out


def test_chapter_without_a_map_entry_gets_no_pincite(tmp_path):
    """Tier 1 still wins: an empty map means the pass placed nothing here."""
    write_pincite_dir(tmp_path, works=WORKS_CHAPTER, pincites={})
    out = run_short_form(tmp_path, TEX_CHAPTER, "bluebook")
    assert "\\textit{Id.} at" not in out
    assert "\\textit{Id.}" in out


# ── APA: pp. for a range, p. for a single page ───────────────────────


def test_apa_short_form_pincites_use_pp_for_ranges(tmp_path):
    out = run_short_form(tmp_path, TEX_APA_RANGE, "apa")
    assert footnote_text(out, "B") == "%CITE-PLACED\nKaplow (1992), pp. 570--571."
    # a single page keeps the singular abbreviation
    assert footnote_text(out, "C") == "%CITE-PLACED\nKaplow (1992), p. 601."


def test_pincite_suffix_helper_pluralizes_apa_ranges():
    style = load_style("apa", str(SKILL))
    single = ("Louis Kaplow, \\textit{Rules versus standards} (1992). "
              "Duke Law Journal, 42(3), 557--629, p. 568.")
    ranged = ("Louis Kaplow, \\textit{Rules versus standards} (1992). "
              "Duke Law Journal, 42(3), 557--629, pp. 568--569.")
    assert pincite_suffix(style, single, "id") == ", p. 568"
    assert pincite_suffix(style, single, "supra") == ", p. 568"
    assert pincite_suffix(style, ranged, "id") == ", pp. 568--569"
    assert pincite_suffix(style, ranged, "supra") == ", pp. 568--569"


# ── v2.1: bracketed paragraph pinpoints carry through unmangled ──────


def test_bracketed_paragraph_pages_flow_through_short_forms(tmp_path):
    """pincites.json stays authoritative, so the short forms take the map's
    string verbatim: "Id. at [14]", "supra note 1, at [16]"."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "[12]", f"{KAPLOW}#fn2": "[14]",
                                f"{KAPLOW}#fn5": "[16]–[18]"})
    out = run_short_form(tmp_path, TEX_NO_PINCITES, "bluebook")
    assert footnote_text(out, "B") == "%CITE-PLACED\n\\textit{Id.} at [14]."
    assert footnote_text(out, "E") == \
        "%CITE-PLACED\nKaplow, \\textit{supra} note 1, at [16]–[18]."


def test_repeated_paragraph_pinpoint_is_still_a_bare_id(tmp_path):
    """Equal pinpoints collapse to a bare Id., bracketed or not."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn2": "[14]", f"{KAPLOW}#fn3": "[14]"})
    out = run_short_form(tmp_path, TEX_NO_PINCITES, "bluebook")
    assert footnote_text(out, "C") == "%CITE-PLACED\n\\textit{Id.}"


def test_pincite_suffix_helper_passes_brackets_through_verbatim(tmp_path,
                                                               monkeypatch):
    """A bracketed pinpoint is not a page range, so no style pluralizes it
    and none of them reformat it."""
    pdir = write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                             pincites={f"{KAPLOW}#fn1": "[14]",
                                       f"{KAPLOW}#fn2": "[14]–[16]"})
    monkeypatch.setattr(short_form, "_pincites", short_form.PinciteIndex(pdir))
    raw = ("Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, "
           "42 \\textsc{Duke L.J.}\\ 557 (1992).")
    for style_id, id_sfx, supra_sfx in [
        ("bluebook", " at [14]", ", at [14]"),
        ("mcgill", " at [14]", " at [14]"),
        ("oscola", " [14]", " [14]"),
        ("chicago", ", [14]", ", [14]"),
        ("apa", ", p. [14]", ", p. [14]"),
    ]:
        style = load_style(style_id, str(SKILL))
        assert pincite_suffix(style, raw, "id", 1) == id_sfx, style_id
        assert pincite_suffix(style, raw, "supra", 1) == supra_sfx, style_id
        assert pincite_suffix(style, raw, "id", 2) == \
            id_sfx.replace("[14]", "[14]–[16]"), style_id


# ── one work cited twice in ONE footnote (r3-M8) ─────────────────────

KAPLOW_BARE = ("Louis Kaplow, \\textit{Rules Versus Standards: An Economic "
               "Analysis}, 42 \\textsc{Duke L.J.}\\ 557 (1992)")

TEX_TWICE_IN_ONE_FOOTNOTE = ("\\documentclass{article}\n\\begin{document}\n"
                             "A.\\footnote{%CITE-PLACED\n"
                             + KAPLOW_BARE + "; " + KAPLOW_BARE + ".}\n"
                             "\\end{document}\n")


def test_second_instance_in_a_footnote_reads_its_own_map_entry(tmp_path):
    """collect suffixes the second citation of a work in one footnote; Phase 6
    has to ask for that id, or the second proposition silently takes the
    first's page."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568", f"{KAPLOW}#fn1.2": "570"})
    out = run_short_form(tmp_path, TEX_TWICE_IN_ONE_FOOTNOTE, "bluebook")
    fn1 = footnote_text(out, "A")
    assert fn1.endswith("Kaplow, \\textit{supra} note 1, at 570.")
    assert "568" not in fn1          # the first instance's page stays put
    assert KAPLOW_BARE in fn1        # the first citation is still the full one


def test_a_missing_suffixed_entry_never_falls_back_to_the_first(tmp_path):
    """No entry for the second instance means the pass placed no pincite
    there: the short form carries none rather than the first one's page."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568"})
    out = run_short_form(tmp_path, TEX_TWICE_IN_ONE_FOOTNOTE, "bluebook")
    fn1 = footnote_text(out, "A")
    assert fn1.endswith("Kaplow, \\textit{supra} note 1.")
    assert "568" not in fn1


# ── a brace inside a comment must not truncate a footnote (r3-M10) ───

TEX_BRACE_COMMENT = ("\\documentclass{article}\n\\begin{document}\n"
                     "A.\\footnote{%CITE-PLACED\n"
                     + KAPLOW_BARE.replace("557 (1992)", "557, 568 (1992)")
                     + ".}\n"
                     "B.\\footnote{%CITE-PLACED\n"
                     + KAPLOW_BARE.replace("557 (1992)", "557, 570 (1992)")
                     + ". % check the pin cite }\n}\n"
                     "\\end{document}\n")


def test_phase_6_rewrites_a_footnote_a_commented_brace_used_to_truncate(tmp_path):
    out = run_short_form(tmp_path, TEX_BRACE_COMMENT, "bluebook")
    assert footnote_text(out, "B") == "%CITE-PLACED\n\\textit{Id.} at 570."
    assert out.count("\\footnote{") == 2
    assert "}\n}" not in out          # the truncated rewrite orphaned a brace
    assert out.endswith("\\end{document}\n")


def test_case_citations_are_not_short_formed_today(tmp_path):
    """Documented gap, unchanged by this work: parse_citation needs an author
    before the title, so an authorless case citation is skipped outright and
    Phase 6 never reaches the pincite machinery for it."""
    tex = ("\\documentclass{article}\n\\begin{document}\n"
           "A.\\footnote{%CITE-PLACED\n\\textit{Kwek Kee Seng v Chua Say Tiong}"
           " [2007] SGCA 37 at [14].}\n"
           "B.\\footnote{%CITE-PLACED\n\\textit{Kwek Kee Seng v Chua Say Tiong}"
           " [2007] SGCA 37 at [16].}\n"
           "\\end{document}\n")
    out = run_short_form(tmp_path, tex, "bluebook")
    assert out == tex  # both footnotes left exactly as written


def test_range_suffix_falls_back_when_a_style_defines_no_plural_form():
    """Only APA distinguishes; every other style reuses its single template."""
    pincited = ("Louis Kaplow, \\textit{Rules Versus Standards}, "
                "42 \\textsc{Duke L.J.}\\ 557, 568--69 (1992).")
    style = load_style("bluebook", str(SKILL))
    assert pincite_suffix(style, pincited, "id") == " at 568--69"
    assert pincite_suffix(style, pincited, "supra") == ", at 568--69"


# ── a commented-out citation is no citation at all (r4-F7) ───────────
#
# collect counts a work's instances over the COMMENT-MASKED footnote body, so
# Phase 6 has to number them over the same view: counting the raw parts hands
# the commented copy the live citation's map entry and pushes every live
# instance behind it onto an id collect never wrote.

SUPRA_570 = "Kaplow, \\textit{supra} note 1, at 570."

TEX_COMMENTED_DUPLICATE_FIRST = (
    "\\documentclass{article}\n\\begin{document}\n"
    "A.\\footnote{%CITE-PLACED\n"
    "% " + KAPLOW_BARE + ";\n"
    + KAPLOW_BARE + "; " + KAPLOW_BARE + ".}\n"
    "\\end{document}\n")

TEX_COMMENTED_DUPLICATE_BETWEEN = (
    "\\documentclass{article}\n\\begin{document}\n"
    "A.\\footnote{%CITE-PLACED\n"
    + KAPLOW_BARE + "; % hidden duplicate: " + KAPLOW_BARE + ";\n"
    + KAPLOW_BARE + ".}\n"
    "\\end{document}\n")

TEX_FULLY_COMMENTED_FOOTNOTE = (
    "\\documentclass{article}\n\\begin{document}\n"
    "A.\\footnote{%CITE-PLACED\n% " + KAPLOW_BARE + ".\n}\n"
    "B.\\footnote{%CITE-PLACED\n" + KAPLOW_BARE + ".}\n"
    "\\end{document}\n")

EASTERBROOK_BARE = ("Frank Easterbrook, \\textit{The Limits of Antitrust}, "
                    "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984)")

# No %CITE-PLACED marker either: not one comment anywhere in the file.
TEX_COMMENT_FREE = ("\\documentclass{article}\n\\begin{document}\n"
                    "A.\\footnote{" + KAPLOW_BARE + ".}\n"
                    "B.\\footnote{" + EASTERBROOK_BARE + ".}\n"
                    "\\end{document}\n")

TEX_COMMENT_FREE_REPEAT = ("\\documentclass{article}\n\\begin{document}\n"
                           "A.\\footnote{" + KAPLOW_BARE + "; "
                           + KAPLOW_BARE + ".}\n"
                           "\\end{document}\n")

# A comment OPENS inside one citation's span and live text follows it: collect
# declines that occurrence outright, so it holds no id in the map.
KAPLOW_SPLIT_BY_COMMENT = (
    "Louis Kaplow, % the pin cite is on the next line\n"
    "\\textit{Rules Versus Standards: An Economic Analysis}, "
    "42 \\textsc{Duke L.J.}\\ 557, 571 (1992)")

TEX_CITATION_SPANNING_A_COMMENT = (
    "\\documentclass{article}\n\\begin{document}\n"
    "A.\\footnote{%CITE-PLACED\n"
    + KAPLOW_BARE + "; " + KAPLOW_SPLIT_BY_COMMENT + ".}\n"
    "\\end{document}\n")


def test_a_commented_duplicate_before_the_live_pair_does_not_shift_ids(tmp_path):
    """collect ids the two LIVE citations fn1 and fn1.2. Counting the raw parts
    made the commented copy instance 1, so the live pair read fn1.2 and fn1.3 —
    the first live citation took the second's page and, rebuilt onto one line
    behind a %, commented the whole footnote out."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568", f"{KAPLOW}#fn1.2": "570"})
    out = run_short_form(tmp_path, TEX_COMMENTED_DUPLICATE_FIRST, "bluebook")
    fn1 = footnote_text(out, "A")
    assert fn1 == "%CITE-PLACED\n" + KAPLOW_BARE + "; " + SUPRA_570
    assert "%" not in fn1[len("%CITE-PLACED"):]  # nothing live sits behind a %
    assert out.count("570") == 1


def test_a_commented_duplicate_between_live_instances_takes_no_page(tmp_path):
    """The r4-F7 counterexample: 570 belongs to the live repeat, and a citation
    inside a comment gets no instance number, no pincite and no short form."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568", f"{KAPLOW}#fn1.2": "570"})
    out = run_short_form(tmp_path, TEX_COMMENTED_DUPLICATE_BETWEEN, "bluebook")
    fn1 = footnote_text(out, "A")
    assert fn1 == "%CITE-PLACED\n" + KAPLOW_BARE + "; " + SUPRA_570
    assert "hidden duplicate" not in out
    assert out.count("\\textit{supra}") == 1  # the live repeat, and only it


def test_a_fully_commented_footnote_body_is_no_citation_at_all(tmp_path):
    """A footnote whose every citation is commented out holds none: the live
    citation in the next footnote is still a first occurrence, not a supra
    pointing at a note that cites nothing."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568"})
    out = run_short_form(tmp_path, TEX_FULLY_COMMENTED_FOOTNOTE, "bluebook")
    assert out == TEX_FULLY_COMMENTED_FOOTNOTE  # both footnotes as written
    assert "supra" not in out


def test_a_citation_a_comment_opens_inside_reads_only_its_own_text(tmp_path):
    """collect declines an occurrence a comment opens inside, so it holds no id:
    Phase 6 must not spend an instance number on it or read another
    occurrence's entry — its pages come from its own text."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568", f"{KAPLOW}#fn1.2": "999"})
    out = run_short_form(tmp_path, TEX_CITATION_SPANNING_A_COMMENT, "bluebook")
    fn1 = footnote_text(out, "A")
    assert fn1 == ("%CITE-PLACED\n" + KAPLOW_BARE
                   + "; Kaplow, \\textit{supra} note 1, at 571.")
    assert "999" not in out


def test_a_comment_free_document_is_byte_identical(tmp_path):
    """The masked view has to be the raw one when there is nothing to mask."""
    out = run_short_form(tmp_path, TEX_COMMENT_FREE, "bluebook")
    assert out == TEX_COMMENT_FREE


def test_a_comment_free_footnote_parses_byte_for_byte_from_the_raw(tmp_path):
    """Every citation's raw is the raw split's part, unchanged, and the two
    instances still number 1 and 2."""
    pdir = write_pincite_dir(tmp_path, works=WORKS_ARTICLE, pincites={})
    saved = short_form._pincites
    short_form._pincites = short_form.PinciteIndex(pdir)
    try:
        fn = short_form.extract_footnotes(TEX_COMMENT_FREE_REPEAT)[0]
        short_form.parse_footnote_citations(fn, load_style("bluebook", str(SKILL)))
    finally:
        short_form._pincites = saved
    assert [c.raw for c in fn.citations] == short_form.split_citations(fn.content)
    assert [c.instance for c in fn.citations] == [1, 2]
    assert [c.footnote for c in fn.citations] == [1, 1]


# --- article-numbered works reach Phase 6 too (r13-M1) ---------------------

# The audit's failing input: two consecutive full citations to an
# article-numbered journal, pincited at pages 6 and 7. Read without the
# work's article number, the second footnote's "103754, at 7" is no pincite
# at all and the short form silently carries page 6 forward.
FONSECA = "fonseca-et-al--globalization-of-corporate-control"
ARTNUM_RAW = ("João Fonseca et al., \\textit{The Globalization of Corporate "
              "Control}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754")
TEX_ARTNUM = (
    "A.\\footnote{%CITE-PLACED\n" + ARTNUM_RAW + ", at 6 (2023).}\n"
    "B.\\footnote{%CITE-PLACED\n" + ARTNUM_RAW + ", at 7 (2023).}\n"
    "C.\\footnote{%CITE-PLACED\n"
    "Frank Easterbrook, \\textit{The Limits of Antitrust}, 63 "
    "\\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984).}\n"
    "D.\\footnote{%CITE-PLACED\n" + ARTNUM_RAW + ", at 9 (2023).}\n")
WORKS_ARTNUM = {FONSECA: {"title": "The Globalization of Corporate Control",
                          "type": "article", "article_number": 103754}}


def test_phase_6_reads_an_article_numbered_pincite(tmp_path):
    """The reproduction. An empty pincites.json is the real fallback case:
    a pincite present in the manuscript but absent from the map has only the
    citation string to be read from, and reading it needs the flag."""
    write_pincite_dir(tmp_path, works=WORKS_ARTNUM, pincites={})
    out = run_short_form(tmp_path, TEX_ARTNUM, "bluebook")
    assert "\\textit{Id.} at 7" in out             # was a bare Id., page 6
    assert "supra} note 1, at 9" in out
    assert "103754, at 6 (2023)" in out            # fn1 keeps its full cite


def test_phase_6_index_reads_the_page_off_an_article_numbered_cite(tmp_path):
    """The index itself, which is where the flag was dropped."""
    pdir = write_pincite_dir(tmp_path, works=WORKS_ARTNUM, pincites={})
    idx = short_form.PinciteIndex(pdir)
    assert idx.article_numbers == {FONSECA: 103754}
    raw = ARTNUM_RAW + ", at 7 (2023)"
    assert idx.pages_for("bluebook", raw, 2) == "7"
    # and the un-pincited form still carries nothing
    assert idx.pages_for("bluebook", ARTNUM_RAW + " (2023)", 2) is None


def test_phase_6_takes_the_settled_number_at_any_width(tmp_path):
    """A five-digit article number is inside the folio range, so only the
    work record can say what it is — and Phase 6 has no page map to ask."""
    key = "key--fifth-digit"
    raw = ("A. Key et al., \\textit{The Unexpected Importance of the Fifth "
           "Digit}, 9 \\textsc{Sci.\\ Rep.}\\ 16724")
    tex = ("A.\\footnote{%CITE-PLACED\n" + raw + ", at 6 (2019).}\n"
           "B.\\footnote{%CITE-PLACED\n" + raw + ", at 7 (2019).}\n")
    works = {key: {"title": "The Unexpected Importance of the Fifth Digit",
                   "type": "article", "article_number": 16724}}
    write_pincite_dir(tmp_path, works=works, pincites={})
    assert "\\textit{Id.} at 7" in run_short_form(tmp_path, tex, "bluebook")


def test_phase_6_ignores_an_article_number_field_that_is_not_a_number(tmp_path):
    """A hand-edited works.json is an input like any other: presence answers,
    but only presence of a positive integer."""
    for junk in (None, True, "103754", 0, -1):
        pdir = write_pincite_dir(tmp_path, works={FONSECA: {
            "title": "The Globalization of Corporate Control",
            "type": "article", "article_number": junk}})
        assert short_form.PinciteIndex(pdir).article_numbers == {}


def test_an_ordinary_article_is_unchanged_by_the_flag_machinery(tmp_path):
    """The regression sentinel: a work with no article number reads exactly
    as it did before Phase 6 learned the field."""
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE, pincites={})
    out = run_short_form(tmp_path, TEX, "bluebook")
    assert "\\textit{Id.} at 570" in out
    assert "supra} note 1, at 601" in out


# --- Phase 6 reads a settled article number of any width or shape ----------
#
# (r13-M5/M6/M7.) Phase 6 has no page map: on the fallback path the citation
# string is all it has, and an extraction that cannot read the pass's own
# ", at 7" hands the short form no page at all. The three shapes that used to
# fail: an article number narrower than five digits, an eLocator, and a
# journal whose name carries a lowercase connective.

def _two_cites_tex(raw: str, tail: str = " (2023)") -> str:
    """Two consecutive full citations to one work, pincited 6 then 7."""
    return ("A.\\footnote{%CITE-PLACED\n" + raw + ", at 6" + tail + ".}\n"
            "B.\\footnote{%CITE-PLACED\n" + raw + ", at 7" + tail + ".}\n")


SCIREP_TITLE_770 = ("Estimating the Proportion of Variation in Susceptibility "
                    "Captured by Common SNPs")
SCIREP_RAW_770 = ("J. Yang et al., \\textit{" + SCIREP_TITLE_770 + "}, 2 "
                  "\\textsc{Sci.\\ Rep.}\\ 770")

PLOS_TITLE_E = "A Long Study Published with an Electronic Locator Instead"
PLOS_RAW_E = ("A. Author, \\textit{" + PLOS_TITLE_E + "}, 15 \\textsc{PLOS "
              "One}\\ e0241292")


@pytest.mark.parametrize("num", ["5", "770", "4913", "16724", "1234567",
                                 "e0241292"])
def test_phase_6_reads_a_settled_article_number_of_any_width(tmp_path, num):
    key = "author--any-width"
    title = "A Long Article Title Long Enough to Match Safely"
    raw = ("A. Author, \\textit{" + title + "}, 146 \\textsc{J.\\ Fin.\\ "
           "Econ.}\\ " + num)
    works = {key: {"title": title, "type": "article",
                   "article_number": num if num.startswith("e") else int(num)}}
    write_pincite_dir(tmp_path, works=works, pincites={})
    out = run_short_form(tmp_path, _two_cites_tex(raw), "bluebook")
    assert "\\textit{Id.} at 7" in out
    assert num + ", at 6 (2023)" in out


def test_phase_6_reads_a_three_digit_article_number(tmp_path):
    """The audit's own input: Scientific Reports article 770. The formatter
    wrote "770, at 7" and read back None, so the second footnote rendered a
    bare Id. and silently carried page 6 forward."""
    key = "yang--common-snps"
    works = {key: {"title": SCIREP_TITLE_770, "type": "article",
                   "article_number": 770}}
    pdir = write_pincite_dir(tmp_path, works=works, pincites={})
    assert short_form.PinciteIndex(pdir).article_numbers == {key: 770}
    out = run_short_form(tmp_path, _two_cites_tex(SCIREP_RAW_770, " (2012)"),
                         "bluebook")
    assert "\\textit{Id.} at 7" in out


def test_phase_6_reads_an_elocator(tmp_path):
    key = "author--plos-elocator"
    works = {key: {"title": PLOS_TITLE_E, "type": "article",
                   "article_number": "e0241292"}}
    pdir = write_pincite_dir(tmp_path, works=works, pincites={})
    assert short_form.PinciteIndex(pdir).article_numbers == {key: "e0241292"}
    out = run_short_form(tmp_path, _two_cites_tex(PLOS_RAW_E, " (2020)"),
                         "bluebook")
    assert "\\textit{Id.} at 7" in out


def test_phase_6_reads_an_oscola_elife_elocator(tmp_path):
    """"eLife e64909" is the formatter's own eLocator example, and a slot
    grammar that wanted a capitalised opening token left Phase 6 emitting a
    bare "ibid" over it (r13r3-M2)."""
    key = "author--elife"
    title = "A Long Article Title Long Enough to Match Safely"
    raw = ("A. Author, \\textit{" + title + "} (2024) 15 eLife e64909")
    works = {key: {"title": title, "type": "article",
                   "article_number": "e64909"}}
    write_pincite_dir(tmp_path, works=works, pincites={})
    tex = ("A.\\footnote{%CITE-PLACED\n" + raw + ", at 6.}\n"
           "B.\\footnote{%CITE-PLACED\n" + raw + ", at 7.}\n")
    out = run_short_form(tmp_path, tex, "oscola")
    assert "ibid 7" in out


def test_phase_6_reads_an_oscola_journal_name_with_a_connective(tmp_path):
    """"Frontiers in Psychology" is not a run of capitalised words, and the
    slot grammar that required one left Phase 6 emitting a bare "ibid"."""
    key = "author--frontiers"
    title = "A Long Article Title Long Enough to Match Safely"
    raw = ("A. Author, \\textit{" + title + "} (2024) 15 Frontiers in "
           "Psychology 1234567")
    works = {key: {"title": title, "type": "article",
                   "article_number": 1234567}}
    write_pincite_dir(tmp_path, works=works, pincites={})
    tex = ("A.\\footnote{%CITE-PLACED\n" + raw + ", at 6.}\n"
           "B.\\footnote{%CITE-PLACED\n" + raw + ", at 7.}\n")
    out = run_short_form(tmp_path, tex, "oscola")
    assert "ibid 7" in out


# --- r14: instance numbers follow collect's comment-aware split --------------
#
# collect ends a citation part at a comment that owns its line, so the citation
# after a marker in a prose-and-marker-and-citation `;`-part is instance 1 of
# its work; a repeat later in the footnote is instance 2 and reads ITS entry.
# Counting the `;`-parts alone (a part a comment opens inside took no number)
# made the repeat instance 1 and handed it the first citation's page.

TEX_MARKER_CUT_THEN_REPEAT = (
    "\\documentclass{article}\n\\begin{document}\n"
    "A.\\footnote{%\n"
    "Prose before the citation.\n"
    "%CITE-PLACED\n"
    + KAPLOW_BARE + "; " + KAPLOW_BARE + ".}\n"
    "\\end{document}\n")


def test_a_repeat_after_a_marker_cut_part_reads_its_own_entry(tmp_path):
    write_pincite_dir(tmp_path, works=WORKS_ARTICLE,
                      pincites={f"{KAPLOW}#fn1": "568", f"{KAPLOW}#fn1.2": "570"})
    out = run_short_form(tmp_path, TEX_MARKER_CUT_THEN_REPEAT, "bluebook")
    fn1 = footnote_text(out, "A")
    assert fn1.endswith("Kaplow, \\textit{supra} note 1, at 570.")
    assert "568" not in fn1
    assert "Prose before the citation." in fn1     # the prose part is not lost
    assert KAPLOW_BARE in fn1


def test_numbering_over_the_finer_split_matches_collect(tmp_path):
    pdir = write_pincite_dir(tmp_path, works=WORKS_ARTICLE, pincites={})
    saved = short_form._pincites
    short_form._pincites = short_form.PinciteIndex(pdir)
    try:
        fn = short_form.extract_footnotes(TEX_MARKER_CUT_THEN_REPEAT)[0]
        short_form.parse_footnote_citations(fn, load_style("bluebook", str(SKILL)))
    finally:
        short_form._pincites = saved
    assert [c.instance for c in fn.citations] == [1, 2]
    assert [c.footnote for c in fn.citations] == [1, 1]
    # a citation a comment opens INSIDE (trailing live text on the line) is
    # still uncounted: no id in the map, pages from its own text
    fn2 = short_form.extract_footnotes(TEX_CITATION_SPANNING_A_COMMENT)[0]
    short_form._pincites = short_form.PinciteIndex(pdir)
    try:
        short_form.parse_footnote_citations(fn2, load_style("bluebook", str(SKILL)))
    finally:
        short_form._pincites = saved
    assert [c.footnote for c in fn2.citations] == [1, None]


def test_two_works_across_a_marker_in_one_part_take_no_map_entry(tmp_path):
    """r14r1A-M1: fn2 holds an Easterbrook repeat, a marker line and a
    longer-titled Kaplow citation with no semicolon between. cite_key names
    Kaplow (a screened title inside the part), parse_citation reads
    Easterbrook (the first title): the part must take no number and no map
    entry, so the Id. carries Easterbrook's OWN pages (none here), never
    Kaplow's 902."""
    works = {KAPLOW: {"title": "Rules Versus Standards: An Economic Analysis",
                      "type": "article"},
             "east": {"title": "The Limits of Antitrust", "type": "article"}}
    write_pincite_dir(tmp_path, works=works,
                      pincites={"east#fn1": "801", "east#fn2": "805",
                                f"{KAPLOW}#fn2": "902"})
    tex = ("\\documentclass{article}\n\\begin{document}\n"
           "A.\\footnote{%CITE-PLACED\n" + EASTERBROOK_BARE + ".}\n"
           "B.\\footnote{%CITE-PLACED\n" + EASTERBROOK_BARE + ".\n"
           "%CITE-PLACED\n" + KAPLOW_BARE + ".}\n"
           "\\end{document}\n")
    out = run_short_form(tmp_path, tex, "bluebook")
    assert "902" not in out
    assert "805" not in out          # no id in the map: pages from its own text


def test_phase_6_numbering_matrix(tmp_path):
    """Boundary matrix through parse_footnote_citations: CRLF, a marker at the
    head and at the tail, an escaped percent, a comment inside a brace group,
    a comment holding ";" and "}". Instances match collect's numbering."""
    pdir = write_pincite_dir(tmp_path, works=WORKS_ARTICLE, pincites={})
    cases = {
        "crlf": ("Prose.\r\n%CITE-PLACED\r\n" + KAPLOW_BARE + "; " + KAPLOW_BARE + ".", [1, 2]),
        "tail": (KAPLOW_BARE + "; " + KAPLOW_BARE + ".\n%CITE-PLACED\n", [1, 2]),
        "escaped": ("Rate of 5\\% here.\n%CITE-PLACED\n" + KAPLOW_BARE + ".", [1]),
        "comment holds ; and }": ("Prose.\n% see; also }\n" + KAPLOW_BARE + ".", [1]),
    }
    saved = short_form._pincites
    short_form._pincites = short_form.PinciteIndex(pdir)
    try:
        for name, (body, want) in cases.items():
            fn = short_form.extract_footnotes("A.\\footnote{" + body + "}\n")[0]
            short_form.parse_footnote_citations(fn, load_style("bluebook", str(SKILL)))
            assert [c.instance for c in fn.citations] == want, name
            assert all(c.footnote == 1 for c in fn.citations), name
    finally:
        short_form._pincites = saved


def test_a_nested_title_does_not_lend_the_first_citation_the_second_works_page(tmp_path):
    """r14r2A-N1: fn2 repeats an UNSCREENED work whose title is a substring
    of the sole screened work's title cited after a marker in the same
    `;`-part. The parsed (first) title sits outside the numbered sub-part,
    so the part takes no map entry: never "Id. at 902"."""
    works = {"long": {"title": "The Limits of Antitrust and Competition Policy",
                      "type": "article"}}
    short = ("Frank Easterbrook, \\textit{The Limits of Antitrust}, "
             "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984)")
    longc = ("Ann Author, \\textit{The Limits of Antitrust and Competition Policy}, "
             "70 \\textsc{Yale L.J.}\\ 900 (1990)")
    write_pincite_dir(tmp_path, works=works, pincites={"long#fn2": "902"})
    tex = ("\\documentclass{article}\n\\begin{document}\n"
           "A.\\footnote{%CITE-PLACED\n" + short + ".\n}\n"
           "B.\\footnote{%CITE-PLACED\n" + short + ".\n"
           "%CITE-PLACED\n" + longc + ".}\n"
           "\\end{document}\n")
    out = run_short_form(tmp_path, tex, "bluebook")
    assert "902" not in out
    # the same footnote, CRLF, through the parser: the part takes no number
    pdir = write_pincite_dir(tmp_path, works=works, pincites={})
    saved = short_form._pincites
    short_form._pincites = short_form.PinciteIndex(pdir)
    try:
        body = "%CITE-PLACED\r\n" + short + ".\r\n%CITE-PLACED\r\n" + longc + "."
        fn = short_form.extract_footnotes("B.\\footnote{" + body + "}\r\n")[0]
        short_form.parse_footnote_citations(fn, load_style("bluebook", str(SKILL)))
    finally:
        short_form._pincites = saved
    assert [c.footnote for c in fn.citations] == [None]
