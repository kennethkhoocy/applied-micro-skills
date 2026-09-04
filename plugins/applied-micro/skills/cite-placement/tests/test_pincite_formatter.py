import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.formatter import (ARTICLE_NUMBER_MIN, citation_heads,  # noqa: E402
                               format_pages, format_pincite, extract_pincite,
                               is_article_number, strip_pincite,
                               _split_url_tail)

BB = "Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, 42 \\textsc{Duke L.J.}\\ 557 (1992)"
BB_PAREN = "Jeffrey N. Gordon, \\textit{The Rise}, 59 \\textsc{Stan.\\ L.\\ Rev.}\\ 1465 (2007) (tracing the history)"
OSC = "Louis Kaplow, 'Rules Versus Standards' (1992) 42 Duke LJ 557"
MCG = "Louis Kaplow, \"Rules Versus Standards\" (1992) 42:3 Duke LJ 557"
APA = "Kaplow, L. (1992). Rules versus standards: An economic analysis. \\textit{Duke Law Journal, 42}(3), 557--629."
CHI = "Louis Kaplow, \"Rules Versus Standards: An Economic Analysis,\" \\textit{Duke Law Journal} 42 (1992): 557"

# v2 work types (Bluebook only; other styles are unsupported for now).
BOOK = ("\\textsc{Adolf A. Berle \\& Gardiner C. Means, The Modern Corporation "
        "and Private Property} (1932)")
BOOK_ED = "\\textsc{Richard A. Posner, Economic Analysis of Law} (3d ed. 2010)"
BOOK_REV_ED = "\\textsc{Milton Friedman, Capitalism and Freedom} (rev. ed. 1968)"
CHAPTER = ("Oliver Hart, \\textit{Norms and the Theory of the Firm}, in "
           "\\textsc{Handbook of Law and Economics} 101 (2010)")
# The same chapter with the editor inside the year parenthetical — the common
# Bluebook form, which a bare-year anchor cannot see.
CHAPTER_ED = ("Oliver Hart, \\textit{Norms and the Theory of the Firm}, in "
              "\\textsc{Handbook of Law and Economics} 101 (A. Editor ed., 2010)")
CASE = "\\textit{Roe v. Wade}, 410 U.S. 113 (1973)"


def test_format_pages_single_and_ranges():
    assert format_pages("bluebook", [568]) == "568"
    assert format_pages("bluebook", [568, 569]) == "568--69"
    assert format_pages("bluebook", [599, 600, 601]) == "599--601"
    assert format_pages("bluebook", [1465, 1466]) == "1465--66"
    assert format_pages("apa", [568, 569]) == "568--569"  # APA: no eliding


def test_bluebook_insert_before_year():
    out = format_pincite("bluebook", BB, "568")
    assert out == "Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, 42 \\textsc{Duke L.J.}\\ 557, 568 (1992)"


def test_bluebook_insert_with_trailing_parenthetical():
    out = format_pincite("bluebook", BB_PAREN, "1478")
    assert ", 59 \\textsc{Stan.\\ L.\\ Rev.}\\ 1465, 1478 (2007) (tracing" in out


def test_oscola_appends_after_last_number():
    assert format_pincite("oscola", OSC, "568").endswith("557, 568")


def test_mcgill_uses_at():
    assert format_pincite("mcgill", MCG, "568").endswith("557 at 568")


def test_apa_appends_after_range():
    assert format_pincite("apa", APA, "568").endswith("557--629, p. 568.")


def test_chicago_insert_no_year_parens_falls_back_to_last_number():
    assert format_pincite("chicago", CHI, "568").endswith("557, 568")


def test_no_insertion_point_returns_none():
    assert format_pincite("bluebook", "Louis Kaplow, \\textit{Some Book}", "12") is None


def test_extract_roundtrip_all_styles():
    for style, raw in [("bluebook", BB), ("oscola", OSC), ("mcgill", MCG), ("apa", APA), ("chicago", CHI)]:
        pincited = format_pincite(style, raw, "568")
        assert extract_pincite(style, pincited) == "568", style
        assert extract_pincite(style, raw) is None, style


def test_extract_roundtrip_range():
    pincited = format_pincite("bluebook", BB, "568--69")
    assert extract_pincite("bluebook", pincited) == "568--69"


# ── v2: books, chapters, cases ───────────────────────────────────────


def test_work_type_defaults_to_article():
    assert format_pincite("bluebook", BB, "568", work_type="article") == \
        format_pincite("bluebook", BB, "568")
    assert extract_pincite("bluebook", format_pincite("bluebook", BB, "568"),
                           work_type="article") == "568"


def test_bluebook_book_inserts_before_year_parenthetical():
    out = format_pincite("bluebook", BOOK, "119", work_type="book")
    assert out.endswith("Private Property} 119 (1932)")


def test_bluebook_book_handles_edition_parentheticals():
    assert format_pincite("bluebook", BOOK_ED, "42", work_type="book").endswith(
        "Economic Analysis of Law} 42 (3d ed. 2010)")
    assert format_pincite("bluebook", BOOK_REV_ED, "12", work_type="book").endswith(
        "Capitalism and Freedom} 12 (rev. ed. 1968)")


def test_bluebook_book_without_year_parenthetical_returns_none():
    """No year parenthetical, no insertion point — and no fallback."""
    assert format_pincite("bluebook", "\\textsc{Some Book} 451", "119",
                          work_type="book") is None


def test_bluebook_chapter_inserts_after_start_page():
    out = format_pincite("bluebook", CHAPTER, "119", work_type="chapter")
    assert out.endswith("\\textsc{Handbook of Law and Economics} 101, 119 (2010)")


def test_bluebook_chapter_without_start_page_returns_none():
    """A chapter with no start page before the year has nothing to pincite."""
    raw = "Oliver Hart, \\textit{Norms}, in \\textsc{Handbook} (2010)"
    assert format_pincite("bluebook", raw, "119", work_type="chapter") is None


def test_bluebook_chapter_with_an_editor_in_the_year_parenthetical():
    """Live Bluebook form: "(A. Editor ed., 2010)" carries no bare year, which
    the old before_year anchor read as format-failed."""
    out = format_pincite("bluebook", CHAPTER_ED, "119", work_type="chapter")
    assert out.endswith("\\textsc{Handbook of Law and Economics} 101, 119 "
                        "(A. Editor ed., 2010)")


def test_bluebook_chapter_editor_form_round_trips():
    out = format_pincite("bluebook", CHAPTER_ED, "119", work_type="chapter")
    assert extract_pincite("bluebook", out, work_type="chapter") == "119"
    assert extract_pincite("bluebook", CHAPTER_ED, work_type="chapter") is None


def test_bluebook_chapter_editor_form_without_start_page_returns_none():
    """No start page in front of the parenthetical, nothing to pincite — the
    paren-year anchor must not fall back to the title."""
    raw = "Oliver Hart, \\textit{Norms}, in \\textsc{Handbook} (A. Editor ed., 2010)"
    assert format_pincite("bluebook", raw, "119", work_type="chapter") is None


def test_bluebook_chapter_anchors_on_its_own_start_page():
    """A trailing cross-reference brings its own year parenthetical; the last
    one that follows a start page is still the chapter's."""
    tail = ". Cited in Jones (2001) 5 L Rev 9"
    out = format_pincite("bluebook", CHAPTER_ED + tail, "119",
                         work_type="chapter")
    assert out == CHAPTER_ED.replace("101 (", "101, 119 (") + tail
    assert extract_pincite("bluebook", out, work_type="chapter") == "119"


def test_bluebook_case_follows_the_article_rule():
    out = format_pincite("bluebook", CASE, "116", work_type="case")
    assert out == "\\textit{Roe v. Wade}, 410 U.S. 113, 116 (1973)"


def test_unsupported_style_type_combos_return_none():
    for style, work_type, raw in [("chicago", "book", BOOK),
                                  ("oscola", "book", BOOK),
                                  ("apa", "case", CASE),
                                  ("mcgill", "chapter", CHAPTER),
                                  ("bluebook", "statute", CASE)]:
        assert format_pincite(style, raw, "119", work_type=work_type) is None, \
            (style, work_type)
        assert extract_pincite(style, raw, work_type=work_type) is None, \
            (style, work_type)


def test_book_chapter_case_extract_roundtrip():
    for work_type, raw in [("book", BOOK), ("book", BOOK_ED),
                           ("chapter", CHAPTER), ("case", CASE)]:
        pincited = format_pincite("bluebook", raw, "119", work_type=work_type)
        assert extract_pincite("bluebook", pincited, work_type=work_type) == "119", \
            work_type
        assert extract_pincite("bluebook", raw, work_type=work_type) is None, work_type


def test_book_extract_roundtrip_range():
    pincited = format_pincite("bluebook", BOOK, "119--21", work_type="book")
    assert extract_pincite("bluebook", pincited, work_type="book") == "119--21"


def test_book_extract_ignores_a_braced_title_number():
    """The \\textsc{} brace keeps a title number off the book pattern."""
    raw = "\\textsc{Ray Bradbury, Fahrenheit 451} (1953)"
    assert extract_pincite("bluebook", raw, work_type="book") is None


def test_book_extract_false_matches_an_unbraced_title_number():
    """Documented false positive: nothing distinguishes a trailing title number
    from a pincite, so book extraction is only ever a fallback behind the
    authoritative pincites.json map (short_form.PinciteIndex)."""
    raw = "Ray Bradbury, Fahrenheit 451 (1953)"
    assert extract_pincite("bluebook", raw, work_type="book") == "451"


# ── APA page abbreviation: p. for one page, pp. for a range ──────────


def test_apa_uses_pp_for_a_range():
    assert format_pincite("apa", APA, "568--569").endswith("557--629, pp. 568--569.")


def test_apa_uses_p_for_a_single_page():
    assert format_pincite("apa", APA, "568").endswith("557--629, p. 568.")


def test_apa_extraction_accepts_both_abbreviations():
    assert extract_pincite("apa", format_pincite("apa", APA, "568")) == "568"
    assert extract_pincite("apa", format_pincite("apa", APA, "568--569")) \
        == "568--569"
    # a hand-written ", p. 568--569" (the pre-fix output) still reads back
    assert extract_pincite("apa", APA[:-1] + ", p. 568--569.") == "568--569"


def test_only_apa_distinguishes_the_range_separator():
    """No other style has a plural page form, so its separator never changes."""
    assert format_pincite("bluebook", BB, "568--69").endswith("557, 568--69 (1992)")
    assert format_pincite("mcgill", MCG, "568--69").endswith("557 at 568--69")


# ── Trailing DOI/URL tails are never insertion anchors ───────────────

# A DOI full of digit-hyphen-digit runs: _RANGE_PAT and the last-number
# modes both find anchors inside it if the tail is not held back.
DOI = "https://doi.org/10.1007/s11142-011-9160-9"
# The same hazard without a scheme in front of it.
BARE_DOI = "doi:10.1000/182"
WWW = "www.jstor.org/stable/1372645"
# The same tails as manuscripts capitalize them.
UPPER_DOI = "DOI:10.1000/182"
MIXED_DOI = "Doi: 10.1000/182"
UPPER_URL = "HTTPS://doi.org/10.1007/s11142-011-9160-9"
UPPER_WWW = "WWW.jstor.org/stable/1372645"

APA_DOI = APA + " " + DOI
APA_URL_CMD = APA + " \\url{" + DOI + "}"
OSC_URL = OSC + " <" + DOI + ">"
CHI_URL = CHI + ". " + DOI
MCG_URL = MCG + ". " + DOI
BB_URL = BB + ". " + DOI


def test_apa_insertion_lands_before_the_doi_tail():
    out = format_pincite("apa", APA_DOI, "568")
    assert out == (APA[:-1] + ", p. 568." + " " + DOI)
    assert DOI in out and out.endswith(DOI)
    # nothing was spliced into the DOI itself
    assert out.count(DOI) == 1


def test_apa_insertion_survives_a_url_command_wrapper():
    out = format_pincite("apa", APA_URL_CMD, "568")
    assert out.endswith("\\url{" + DOI + "}")
    assert "557--629, p. 568." in out


def test_last_number_styles_never_anchor_inside_a_url():
    for style, raw, expected in [("oscola", OSC_URL, "557, 568 <"),
                                 ("chicago", CHI_URL, "557, 568. "),
                                 ("mcgill", MCG_URL, "557 at 568. ")]:
        out = format_pincite(style, raw, "568")
        assert expected + DOI in out, style
        assert out.count(DOI) == 1, style


def test_bluebook_year_anchor_is_unaffected_by_a_url_tail():
    out = format_pincite("bluebook", BB_URL, "568")
    assert out == BB.replace("557 (1992)", "557, 568 (1992)") + ". " + DOI


@pytest.mark.parametrize("style", ["bluebook", "oscola", "chicago", "apa", "mcgill"])
def test_url_only_citation_has_no_insertion_point(style):
    assert format_pincite(style, DOI, "568") is None
    assert format_pincite(style, "\\url{" + DOI + "}", "568") is None
    assert format_pincite(style, BARE_DOI, "568") is None
    assert format_pincite(style, WWW, "568") is None
    # capitalized spellings are the same tail
    for tail in (UPPER_DOI, MIXED_DOI, UPPER_URL, UPPER_WWW):
        assert format_pincite(style, tail, "568") is None, tail


# ── bare (scheme-less) DOI and www tails ─────────────────────────────

# The r2 reproduction: "doi:10.1000/182" carries the digits a last-number
# anchor lands on, and no "https://" to recognize it by.
CHI_BARE_DOI = 'Louis Kaplow, "Rules," Journal 42 (1992): 557, ' + BARE_DOI


def test_chicago_bare_doi_tail_is_never_an_anchor():
    out = format_pincite("chicago", CHI_BARE_DOI, "568")
    assert out == ('Louis Kaplow, "Rules," Journal 42 (1992): 557, 568, '
                   + BARE_DOI)
    assert out.endswith(BARE_DOI)  # the tail came through untouched
    assert extract_pincite("chicago", out) == "568"
    assert extract_pincite("chicago", CHI_BARE_DOI) is None


@pytest.mark.parametrize("tail", [BARE_DOI, WWW, UPPER_DOI, MIXED_DOI,
                                  UPPER_URL, UPPER_WWW])
@pytest.mark.parametrize("style,raw", [("bluebook", BB), ("oscola", OSC),
                                       ("mcgill", MCG), ("apa", APA),
                                       ("chicago", CHI)])
def test_bare_tails_are_held_back_in_every_style(style, raw, tail):
    """The pincite lands where it would with no tail at all, and the tail is
    re-appended byte for byte."""
    out = format_pincite(style, raw + " " + tail, "568")
    assert out == format_pincite(style, raw, "568") + " " + tail, style
    assert extract_pincite(style, out) == "568", style


def test_chained_tails_are_all_held_back():
    """A citation may end in more than one such token."""
    raw = OSC + ". " + BARE_DOI + " " + DOI
    out = format_pincite("oscola", raw, "568")
    assert out == OSC + ", 568. " + BARE_DOI + " " + DOI
    assert extract_pincite("oscola", out) == "568"


def test_url_only_citation_has_no_insertion_point_for_typed_works():
    for work_type in ("book", "chapter", "case"):
        assert format_pincite("bluebook", DOI, "119", work_type=work_type) is None


# ── format -> extract round trip over every supported pair ───────────

# (style, work type, raw) for every combination format_pincite supports.
SUPPORTED = [
    ("bluebook", "article", BB),
    ("bluebook", "article", BB_PAREN),
    ("oscola", "article", OSC),
    ("mcgill", "article", MCG),
    ("apa", "article", APA),
    ("chicago", "article", CHI),
    ("bluebook", "book", BOOK),
    ("bluebook", "book", BOOK_ED),
    ("bluebook", "book", BOOK_REV_ED),
    ("bluebook", "chapter", CHAPTER),
    ("bluebook", "chapter", CHAPTER_ED),
    ("bluebook", "case", CASE),
]

# OSCOLA hangs the URL off an access parenthetical, so the tail split falls
# INSIDE a bracket rather than after the citation's last group.
ACCESS_PAREN = " (accessed 30 August 2026, https://example.org/x)."

TAILS = ["", " " + DOI, " \\url{" + DOI + "}", " " + BARE_DOI, " " + WWW,
         " " + UPPER_DOI, ACCESS_PAREN]


@pytest.mark.parametrize("style,work_type,raw", SUPPORTED)
@pytest.mark.parametrize("pages", ["568", "568--69", "119--121"])
@pytest.mark.parametrize("tail", TAILS)
def test_round_trip_every_supported_pair(style, work_type, raw, pages, tail):
    """Whatever format_pincite writes, extract_pincite reads back — and the
    URL tail comes through untouched, with the pincite ahead of it."""
    pincited = format_pincite(style, raw + tail, pages, work_type=work_type)
    assert pincited is not None, (style, work_type)
    assert extract_pincite(style, pincited, work_type=work_type) == pages, \
        (style, work_type, pages, pincited)
    if tail:
        assert pincited.endswith(tail), (style, work_type)
        assert pincited.count(tail) == 1, (style, work_type)
        assert pincited[: -len(tail)] == format_pincite(
            style, raw, pages, work_type=work_type
        ), (style, work_type)


@pytest.mark.parametrize("style,work_type,raw", SUPPORTED)
@pytest.mark.parametrize("tail", TAILS)
def test_unpincited_citations_extract_to_none(style, work_type, raw, tail):
    """The other half of the round trip: a citation with no pincite in it
    must not read back as one (books excepted — see _EXTRACT_BOOK)."""
    assert extract_pincite(style, raw + tail, work_type=work_type) is None, \
        (style, work_type)


# ── a URL inside an access parenthetical (the r3 counterexample) ─────

# Cutting the tail at the URL hands the head an unmatched "(", which
# _paren_depths ignores, so the access year reads as a depth-zero anchor.
OSC_ACCESS = OSC + ACCESS_PAREN


def test_oscola_access_parenthetical_never_takes_the_anchor():
    """The r3 reproduction: the pincite belongs after the start page 557, not
    after the access date."""
    out = format_pincite("oscola", OSC_ACCESS, "568")
    assert out == OSC + ", 568" + ACCESS_PAREN
    assert "2026, 568" not in out
    # the parenthetical and its URL come through byte for byte
    assert out.endswith(ACCESS_PAREN)
    assert out.count(ACCESS_PAREN) == 1
    assert extract_pincite("oscola", out) == "568"
    assert extract_pincite("oscola", OSC_ACCESS) is None


@pytest.mark.parametrize("paren", [
    ACCESS_PAREN,
    " (accessed 30 August 2026, <" + DOI + ">)",
    " (last visited 3 Feb 2020, " + BARE_DOI + ")",
    " (see " + UPPER_DOI + ")",
    " (\\url{" + DOI + "})",
])
@pytest.mark.parametrize("style,work_type,raw", SUPPORTED)
def test_url_bearing_parenthetical_leaves_the_anchor_alone(style, work_type,
                                                           raw, paren):
    """A trailing parenthetical that happens to carry a URL behaves like any
    other trailing parenthetical: the pincite lands where it would without it
    and the group is reproduced byte for byte."""
    out = format_pincite(style, raw + paren, "119", work_type=work_type)
    assert out == format_pincite(style, raw, "119",
                                 work_type=work_type) + paren, \
        (style, work_type, out)
    assert extract_pincite(style, out, work_type=work_type) == "119", \
        (style, work_type, out)


def test_a_citation_that_is_only_an_access_parenthetical_is_format_failed():
    """Nothing outside the bracket to anchor on, so no guess."""
    raw = "(accessed 30 August 2026, https://example.org/x)"
    for style in ("bluebook", "oscola", "chicago", "mcgill", "apa"):
        assert format_pincite(style, raw, "568") is None, style


# ── _split_url_tail keeps head + tail byte-identical and balanced ────

SPLIT_CORPUS = [
    "", "   ", DOI, BARE_DOI, WWW, UPPER_DOI, MIXED_DOI, UPPER_URL, UPPER_WWW,
    "\\url{" + DOI + "}",
    OSC, OSC_ACCESS, OSC + " (discussing 3 models)",
    BB, BB + ". " + DOI, BB + " " + UPPER_DOI,
    APA, APA + " " + DOI, APA + " \\url{" + DOI + "}",
    CHI + ". " + DOI, MCG + ". " + DOI, OSC + " <" + DOI + ">",
    OSC + ". " + BARE_DOI + " " + DOI,
    OSC + " (accessed 2026, " + BARE_DOI + ") " + DOI,
    OSC + " (accessed 2026, " + DOI + ") (and again, " + WWW + ")",
    BOOK, BOOK_ED, CHAPTER, CHAPTER_ED, CASE,
    # unbalanced input stays exactly as unbalanced as it arrived
    "Louis Kaplow, 'Rules (Versus Standards' (1992) 42 Duke LJ 557",
    "Louis Kaplow, 'Rules (Versus Standards' (1992) 42 Duke LJ 557 " + DOI,
    "Louis Kaplow, 'Rules (Versus' 42 Duke LJ 557 (accessed 2026, " + DOI,
]


def _unmatched_opens(s):
    depth = 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
    return depth


@pytest.mark.parametrize("raw", SPLIT_CORPUS)
def test_split_url_tail_is_lossless_and_never_unbalances_the_head(raw):
    head, tail = _split_url_tail(raw)
    assert head + tail == raw, raw
    # the split may only leave the head as unbalanced as raw already was
    assert _unmatched_opens(head) <= _unmatched_opens(raw), (head, raw)


# ── numbers inside parentheticals are never insertion anchors ────────

# The r2 reproduction: the "3" of an explanatory parenthetical is not the
# citation's start page, and anchoring on it wrecks the sentence.
OSC_EXPL = OSC + " (discussing 3 models)"


def test_oscola_pincite_goes_before_an_explanatory_parenthetical():
    out = format_pincite("oscola", OSC_EXPL, "568")
    assert out == OSC + ", 568 (discussing 3 models)"
    assert "discussing 3, 568" not in out


def test_explanatory_parenthetical_round_trips():
    out = format_pincite("oscola", OSC_EXPL, "568")
    assert extract_pincite("oscola", out) == "568"
    assert extract_pincite("oscola", OSC_EXPL) is None


@pytest.mark.parametrize("style,work_type,raw", SUPPORTED)
@pytest.mark.parametrize("paren", [" (discussing 3 models)",
                                   " (citing Smith (1999) 12 J 34)"])
def test_trailing_parentheticals_never_take_the_anchor(style, work_type, raw,
                                                       paren):
    """Whatever sits in a trailing parenthetical — including a nested year —
    the pincite lands where it would without it, and reads back."""
    pincited = format_pincite(style, raw + paren, "119", work_type=work_type)
    assert pincited == format_pincite(style, raw, "119",
                                      work_type=work_type) + paren, \
        (style, work_type, pincited)
    assert extract_pincite(style, pincited, work_type=work_type) == "119", \
        (style, work_type, pincited)
    assert extract_pincite(style, raw + paren, work_type=work_type) is None, \
        (style, work_type)


def test_a_number_only_inside_a_parenthetical_is_format_failed():
    """No depth-zero anchor means no guess: the caller reports format-failed."""
    raw = "Louis Kaplow, 'Rules Versus Standards' (discussing 3 models)"
    for style in ("bluebook", "oscola", "chicago", "mcgill"):
        assert format_pincite(style, raw, "568") is None, style
    # APA anchors on a range, which is equally off limits inside a parenthetical
    assert format_pincite("apa", "Kaplow, L. (see 557--629).", "568") is None


def test_nested_year_parenthetical_is_not_a_book_anchor():
    """before_paren_year takes the outermost year parenthetical, not a year
    quoted inside an explanatory one."""
    raw = ("\\textsc{Adolf A. Berle \\& Gardiner C. Means, The Modern "
           "Corporation and Private Property} (1932) (citing Smith (1999))")
    out = format_pincite("bluebook", raw, "119", work_type="book")
    assert out == raw.replace("Property} (1932)", "Property} 119 (1932)")


def test_unbalanced_parenthesis_still_finds_an_anchor():
    """A stray bracket must not drag the rest of the citation out of reach."""
    raw = "Louis Kaplow, 'Rules (Versus Standards' (1992) 42 Duke LJ 557"
    assert format_pincite("oscola", raw, "568").endswith("557, 568")


# ── v2.1: paragraph pinpoints (Commonwealth judgments) ───────────────

# Neutral citations: no reporter, no start page, paragraph-numbered judgment.
SGCA = "\\textit{Kwek Kee Seng v Chua Say Tiong} [2007] SGCA 37"
UKSC = "\\textit{R (Miller) v Prime Minister} [2019] UKSC 41"
JUDGMENT_URL = "https://www.elitigation.sg/gd/s/2007_SGCA_37"


def test_format_pages_para_is_bracketed_and_unelided():
    assert format_pages("bluebook", [14], unit="para") == "[14]"
    assert format_pages("bluebook", [14, 15, 16], unit="para") == "[14]–[16]"
    assert format_pages("bluebook", [100, 102], unit="para") == "[100]–[102]"
    # pages would elide 1465--66 here; paragraphs never do
    assert format_pages("bluebook", [1465, 1466], unit="para") == "[1465]–[1466]"


def test_format_pages_para_is_style_independent():
    for style in ("bluebook", "oscola", "chicago", "apa", "mcgill"):
        assert format_pages(style, [14, 16], unit="para") == "[14]–[16]", style


def test_format_pages_page_unit_is_unchanged():
    for style in ("bluebook", "apa"):
        for pages in ([568], [568, 569], [599, 600, 601]):
            assert format_pages(style, pages, unit="page") == \
                format_pages(style, pages), (style, pages)


def test_para_pincite_trails_the_whole_citation():
    """A neutral cite has no reporter comma to insert into."""
    assert format_pincite("bluebook", SGCA, "[14]", work_type="case",
                          unit="para") == SGCA + " at [14]"
    assert format_pincite("bluebook", UKSC, "[14]–[16]", work_type="case",
                          unit="para") == UKSC + " at [14]–[16]"


def test_para_pincite_goes_ahead_of_terminal_punctuation():
    assert format_pincite("bluebook", SGCA + ".", "[14]", work_type="case",
                          unit="para") == SGCA + " at [14]."


def test_para_pincite_goes_ahead_of_a_judgment_url():
    out = format_pincite("bluebook", SGCA + " " + JUDGMENT_URL, "[14]",
                         work_type="case", unit="para")
    assert out == SGCA + " at [14] " + JUDGMENT_URL


def test_para_pincite_on_a_url_only_citation_is_none():
    for raw in (JUDGMENT_URL, "\\url{" + JUDGMENT_URL + "}", "   ", ""):
        assert format_pincite("bluebook", raw, "[14]", work_type="case",
                              unit="para") is None, raw


def test_para_extraction_recognizes_an_existing_pinpoint():
    """Rerun idempotency: an already-pincited case must not read as general."""
    assert extract_pincite("bluebook", SGCA, work_type="case") is None
    assert extract_pincite("bluebook", SGCA + " at [14]", work_type="case") == "[14]"
    assert extract_pincite("bluebook", SGCA + " at [14]–[16]",
                           work_type="case") == "[14]–[16]"
    # tolerated hand-written separators and trailing punctuation
    assert extract_pincite("bluebook", SGCA + " at [14]-[16].",
                           work_type="case") == "[14]-[16]"
    assert extract_pincite("bluebook", SGCA + " at [14]--[16]",
                           work_type="case") == "[14]--[16]"


def test_para_extraction_leaves_the_neutral_cite_year_alone():
    """"[2007]" is bracketed too, but it is not preceded by " at "."""
    assert extract_pincite("bluebook", UKSC, work_type="case") is None
    assert extract_pincite("bluebook", "[2019] UKSC 41", work_type="case") is None


def test_case_extraction_still_reads_the_us_reporter_form():
    """The two case forms coexist: para first, then US reporter pages."""
    us = format_pincite("bluebook", CASE, "116", work_type="case")
    assert extract_pincite("bluebook", us, work_type="case") == "116"


@pytest.mark.parametrize("pages", ["[14]", "[14]–[16]", "[1465]–[1466]"])
@pytest.mark.parametrize("tail", ["", ".", " " + JUDGMENT_URL, ACCESS_PAREN])
@pytest.mark.parametrize("raw", [SGCA, UKSC])
def test_para_round_trip(raw, pages, tail):
    pincited = format_pincite("bluebook", raw + tail, pages, work_type="case",
                              unit="para")
    assert pincited is not None
    assert extract_pincite("bluebook", pincited, work_type="case") == pages
    assert pincited.endswith(tail) if tail else True


def test_para_unit_is_ignored_by_every_other_pair():
    """Only (bluebook, case) has a paragraph rule for now; the rest pincite
    exactly as they do for pages."""
    for style, work_type, raw in SUPPORTED:
        if (style, work_type) == ("bluebook", "case"):
            continue
        assert format_pincite(style, raw, "119", work_type=work_type,
                              unit="para") == format_pincite(
            style, raw, "119", work_type=work_type), (style, work_type)


def test_non_bluebook_case_stays_unsupported_for_paragraphs():
    for style in ("oscola", "chicago", "apa", "mcgill"):
        assert format_pincite(style, SGCA, "[14]", work_type="case",
                              unit="para") is None, style
        assert extract_pincite(style, SGCA + " at [14]",
                               work_type="case") is None, style


def test_page_unit_is_the_default_for_cases():
    assert format_pincite("bluebook", CASE, "116", work_type="case") == \
        format_pincite("bluebook", CASE, "116", work_type="case", unit="page")


# --- court-prefixed year parentheticals (live 2026-08-30: "(Del.\ 1986)") ----


REVLON_RAW = (r"\textit{Revlon, Inc.\ v.\ MacAndrews \& Forbes Holdings, "
              r"Inc.}, 506 A.2d 173" "\n" r"(Del.\ 1986).")


# ── strip_pincite: format_pincite undone ─────────────────────────────


@pytest.mark.parametrize("style,work_type,raw", SUPPORTED)
@pytest.mark.parametrize("pages", ["568", "568--69", "119--121"])
@pytest.mark.parametrize("tail", TAILS)
def test_strip_pincite_undoes_every_insertion(style, work_type, raw, pages,
                                              tail):
    """Whatever format_pincite writes, strip_pincite takes back out — byte for
    byte, tail and trailing parentheticals included. This is what lets the
    context hash treat a citation as unchanged across this pass's own edit."""
    pincited = format_pincite(style, raw + tail, pages, work_type=work_type)
    assert strip_pincite(style, pincited, work_type=work_type) == raw + tail, \
        (style, work_type, pages, pincited)


@pytest.mark.parametrize("pages", ["[14]", "[14]–[16]"])
@pytest.mark.parametrize("raw", [SGCA, UKSC, SGCA + ".", SGCA + " " + JUDGMENT_URL])
def test_strip_pincite_undoes_a_paragraph_pinpoint(raw, pages):
    pincited = format_pincite("bluebook", raw, pages, work_type="case",
                              unit="para")
    assert strip_pincite("bluebook", pincited, work_type="case",
                         unit="para") == raw


@pytest.mark.parametrize("style,work_type,raw", SUPPORTED)
@pytest.mark.parametrize("tail", TAILS)
def test_strip_pincite_leaves_an_unpincited_citation_alone(style, work_type,
                                                           raw, tail):
    """Nothing to undo, nothing removed (books excepted — see below)."""
    if work_type == "book":
        return
    assert strip_pincite(style, raw + tail, work_type=work_type) == raw + tail


def test_strip_pincite_inherits_the_book_false_positive():
    """A title number reads as a book pincite, exactly as extract_pincite
    documents; canonical_citation carries the same known limit."""
    raw = "Ray Bradbury, Fahrenheit 451 (1953)"
    assert extract_pincite("bluebook", raw, work_type="book") == "451"
    assert strip_pincite("bluebook", raw, work_type="book") == \
        "Ray Bradbury, Fahrenheit (1953)"
    # the braced form is safe, here as there
    assert strip_pincite("bluebook", "\\textsc{Ray Bradbury, Fahrenheit 451} (1953)",
                         work_type="book") == \
        "\\textsc{Ray Bradbury, Fahrenheit 451} (1953)"


def test_strip_pincite_refuses_a_form_it_would_not_have_written():
    """A hand-written pinpoint that fails the round trip is left in place: the
    elision is only ever the exact inverse of an insertion."""
    hand = APA[:-1] + ", p. 568--569."          # APA writes "pp." for a range
    assert extract_pincite("apa", hand) == "568--569"
    assert strip_pincite("apa", hand) == hand
    # a number that is not a pinpoint at all is never taken for one
    assert strip_pincite("bluebook", BB) == BB
    assert strip_pincite("bluebook", CHAPTER, work_type="chapter") == CHAPTER


def test_strip_pincite_on_unsupported_pairs_is_the_identity():
    for style, work_type, raw in [("chicago", "book", BOOK),
                                  ("apa", "case", CASE),
                                  ("mcgill", "chapter", CHAPTER),
                                  ("bluebook", "statute", CASE)]:
        assert strip_pincite(style, raw, work_type=work_type) == raw, \
            (style, work_type)


def test_strip_pincite_is_idempotent():
    """Stripping a stripped citation changes nothing more."""
    for style, work_type, raw in SUPPORTED:
        once = strip_pincite(style, format_pincite(style, raw, "119",
                                                   work_type=work_type),
                             work_type=work_type)
        assert strip_pincite(style, once, work_type=work_type) == once, \
            (style, work_type)


def test_case_pincite_with_court_in_the_year_parenthetical():
    got = format_pincite("bluebook", REVLON_RAW, "182", work_type="case")
    assert got == (r"\textit{Revlon, Inc.\ v.\ MacAndrews \& Forbes "
                   r"Holdings, Inc.}, 506 A.2d 173, 182" "\n" r"(Del.\ 1986).")


def test_case_pincite_bare_year_unchanged():
    got = format_pincite("bluebook", "410 U.S. 113 (1973).", "116",
                         work_type="case")
    assert got == "410 U.S. 113, 116 (1973)."


def test_case_extract_with_court_in_the_year_parenthetical():
    pincited = format_pincite("bluebook", REVLON_RAW, "182", work_type="case")
    assert extract_pincite("bluebook", pincited, work_type="case") == "182"
    assert extract_pincite("bluebook", REVLON_RAW, work_type="case") is None


def test_case_round_trip_both_year_forms():
    for raw in (REVLON_RAW, "410 U.S. 113 (1973)."):
        for pages in ("116", "116--17"):
            pincited = format_pincite("bluebook", raw, pages, work_type="case")
            assert extract_pincite("bluebook", pincited, work_type="case") == pages


# ── numbers that are not pages (r5-M1) ───────────────────────────────

# A statute cite has the exact shape of a pincited article and a volume the
# shape of a pincited book, so byte-level reversibility alone elided the
# section and the volume as "the page this pass wrote": an edit to the section
# then left the context hash untouched and the read-back offered 1985 as the
# work's page. Statutes are everywhere in a legal manuscript, so this is a
# live shape rather than a crafted one.
STATUTE = "42 U.S.C. \\S\\S 1983, 1985 (2018)"
STATUTE_BARE = "\\S\\S 1983, 1985 (2018)"
STATUTE_SIGN = "42 U.S.C. §§ 1983, 1985 (2018)"
STATUTE_ONE = "42 U.S.C. \\S 1983 (2018)"
CFR = "17 C.F.R. \\S\\S 240, 243 (2019)"
ACT_SECTION = ("Securities Exchange Act of 1934 \\S 12(b), 15 U.S.C. "
               "\\S 78l(b) (2018)")
UK_SECTION = "Companies Act 2006, s 172 (2006)"
UK_SECTIONS = "Companies Act 2006, ss 171, 172 (2006)"
PARA_SIGN = "\\textsc{Restatement of Contracts} ¶¶ 90, 92 (1981)"
PARA_CMD = "\\textsc{Restatement of Contracts} \\P 90 (1981)"
VOLUME = ("\\textsc{Adolf A. Berle, The Modern Corporation} vol.\\ 2 (1992)")
VOLUMES = "\\textsc{A Collected Edition} vols.\\ 2, 3 (1992)"
ISSUE = "\\textsc{A Serial Publication} no.\\ 6 (2007)"
TREATY_ARTICLE = ("\\textsc{Vienna Convention on the Law of Treaties} "
                  "art.\\ 5 (1969)")
TREATY_ARTICLES = "\\textsc{Vienna Convention} arts.\\ 31, 32 (1969)"
CLAUSE = "\\textsc{Model Contract} cl.\\ 7 (2015)"

NOT_A_PAGE = [STATUTE, STATUTE_BARE, STATUTE_SIGN, STATUTE_ONE, CFR,
              ACT_SECTION, UK_SECTION, UK_SECTIONS, PARA_SIGN, PARA_CMD,
              VOLUME, VOLUMES, ISSUE, TREATY_ARTICLE, TREATY_ARTICLES, CLAUSE]


@pytest.mark.parametrize("raw", NOT_A_PAGE)
@pytest.mark.parametrize("work_type", ["article", "book", "chapter", "case"])
def test_a_marked_number_is_never_read_as_a_pincite(raw, work_type):
    """Nothing behind a section, paragraph, volume, issue, article or clause
    marker is a page, however exactly it fits the shape of one."""
    assert extract_pincite("bluebook", raw, work_type=work_type) is None, raw


@pytest.mark.parametrize("raw", NOT_A_PAGE)
@pytest.mark.parametrize("work_type", ["article", "book", "chapter", "case"])
def test_a_marked_number_is_never_elided(raw, work_type):
    """The elision is what the context hash is built on: a section number that
    came off here made an edit to the section invisible to the hash."""
    assert strip_pincite("bluebook", raw, work_type=work_type) == raw, raw


@pytest.mark.parametrize("raw", NOT_A_PAGE)
@pytest.mark.parametrize("style", ["bluebook", "oscola", "chicago", "apa",
                                   "mcgill"])
def test_a_marked_number_is_never_pincited(raw, style):
    """The other half: a number this module will not read as a page is one it
    will not write a page after. "42 U.S.C. \\S\\S 1983, 568 (2018)" reads as a
    section, so the citation is format-failed instead."""
    assert format_pincite(style, raw, "568") is None, (style, raw)


@pytest.mark.parametrize("raw,work_type", [(VOLUME, "book"), (ISSUE, "book"),
                                           (TREATY_ARTICLE, "book"),
                                           (CLAUSE, "book"),
                                           (STATUTE, "chapter"),
                                           (STATUTE, "case")])
def test_a_marked_number_is_never_pincited_for_typed_works(raw, work_type):
    assert format_pincite("bluebook", raw, "119", work_type=work_type) is None


def test_a_statute_shape_edit_changes_the_stripped_form():
    """What the fix is for: the section number stays in the canonical form, so
    an edit to it is visible to whatever compares two citations."""
    edited = STATUTE.replace("1985", "1986")
    assert strip_pincite("bluebook", STATUTE) != strip_pincite("bluebook", edited)
    assert strip_pincite("bluebook", VOLUME, work_type="book") != \
        strip_pincite("bluebook", VOLUME.replace("vol.\\ 2", "vol.\\ 3"),
                      work_type="book")


def test_a_genuine_pincite_after_a_journal_cite_is_unaffected():
    """The control: the shape this module does write still extracts, elides
    and re-inserts exactly as it did."""
    pincited = format_pincite("bluebook", BB, "568")
    assert pincited == BB.replace("557 (1992)", "557, 568 (1992)")
    assert extract_pincite("bluebook", pincited) == "568"
    assert strip_pincite("bluebook", pincited) == BB
    assert extract_pincite("bluebook", BB) is None


def test_a_paragraph_pinpoint_still_trails_a_section_numbered_cite():
    """A paragraph pinpoint claims nothing about the numbers already in the
    citation — it is appended whole — so no marker stands in its way."""
    raw = "\\textit{R (Miller) v Prime Minister} [2019] UKSC 41"
    assert format_pincite("bluebook", raw, "[14]", work_type="case",
                          unit="para") == raw + " at [14]"


# An explicit page token is provenance on its own, whatever sits in front of it.
APA_VOL = ("Kaplow, L. (1992). Rules versus standards. \\textit{Duke Law "
           "Journal}, vol.\\ 2, pp. 568--569.")
MCG_VOL = "Louis Kaplow, \"Rules\" (1992) 42 Duke LJ, vol.\\ 2 at 568"


def test_an_explicit_page_token_survives_a_volume_marker():
    """APA's "pp." and McGill's "at" say "page" themselves; a volume in front
    of them is not the marker of the number that follows."""
    assert extract_pincite("apa", APA_VOL) == "568--569"
    assert extract_pincite("mcgill", MCG_VOL) == "568"


# Reporter and journal abbreviations end in a letter and a period, which is
# what a bare section marker looks like. None of them may block a page.
REPORTER_PINCITES = [
    ("case", "\\textit{Roe v. Wade}, 410 U.S. 113, 116 (1973)", "116"),
    ("case", "\\textit{Smith v Jones} [1990] Ch. 623, 630 (1990)", "630"),
    ("case", "\\textit{A Claims Case}, 12 Ct. Cl. 345, 350 (1901)", "350"),
    ("article", "Jane Doe, \\textit{Title}, 42 Harv. Bus. Rev. 557, "
     "568 (1992)", "568"),
    ("article", "Jane Doe, \\textit{Title}, 42 F. Cas. 557, 568 (1992)", "568"),
]


@pytest.mark.parametrize("work_type,raw,pages", REPORTER_PINCITES)
def test_reporter_abbreviations_are_not_section_markers(work_type, raw, pages):
    assert extract_pincite("bluebook", raw, work_type=work_type) == pages


# ── a pincite follows the citation's title ───────────────────────────

# A volume in front of the title has the book pattern's shape ("42 (1992)"),
# and no marker introduces it; where the citation names its title in a command
# the position alone settles it.
PRE_TITLE_VOL = "Symposium, 42 (1992) \\textsc{Duke L.J.} 557"


def test_a_number_before_the_title_command_is_never_a_pincite():
    assert extract_pincite("bluebook", PRE_TITLE_VOL, work_type="book") is None
    assert strip_pincite("bluebook", PRE_TITLE_VOL, work_type="book") == \
        PRE_TITLE_VOL


def test_a_citation_with_no_title_command_is_unconstrained_by_position():
    """Hand-written citations carry no title command, and extraction there is
    exactly what it was — the documented Fahrenheit false positive included."""
    assert extract_pincite("bluebook", "Symposium, 42 (1992) Duke L.J. 557",
                           work_type="book") == "42"
    assert extract_pincite("bluebook", "Ray Bradbury, Fahrenheit 451 (1953)",
                           work_type="book") == "451"
    assert extract_pincite("bluebook", "410 U.S. 113, 116 (1973)",
                           work_type="case") == "116"


# ── every insertion mode round-trips on its nominal shape ────────────

# (style, work type, unit, raw, pages) for every rule in the three tables.
# Bluebook short-form references back to an earlier footnote (live 2026-08-30:
# the before_year fallback anchored ON the note number and wrote "supra note 1,
# 477", a form no reader parses and strip cannot round-trip).
SUPRA = ("Kahan \\& Rock, \\textit{Systemic Stewardship with Tradeoffs}, "
         "\\textit{supra} note 25 (arguing that stewardship has tradeoffs)")
SUPRA_BARE = "See Berle \\& Means, supra note 12."

NOMINAL_SHAPES = [
    ("bluebook", "article", "page", BB, "568"),
    ("chicago", "article", "page", CHI, "568"),
    ("oscola", "article", "page", OSC, "568"),
    ("mcgill", "article", "page", MCG, "568"),
    ("apa", "article", "page", APA, "568"),
    ("bluebook", "book", "page", BOOK, "119"),
    ("bluebook", "chapter", "page", CHAPTER_ED, "119"),
    ("bluebook", "case", "page", CASE, "116"),
    ("bluebook", "case", "para", SGCA, "[14]"),
    # the supra SHAPE overrides the (style, work type) rule — one entry per
    # work type it must be independent of
    ("bluebook", "article", "page", SUPRA, "522"),
    ("bluebook", "book", "page", SUPRA_BARE, "119"),
]


def test_nominal_shapes_cover_every_insertion_mode():
    """The round trip below is only a guarantee if it exercises every rule
    this module has: a mode added without a nominal shape fails here."""
    from pincite.formatter import (PARA_RULES, STYLE_RULES, WORK_TYPE_RULES,
                                   _SUPRA_RULE)
    defined = ({(s, "article", "page") for s in STYLE_RULES}
               | {(s, w, "page") for s, w in WORK_TYPE_RULES}
               | {(s, w, "para") for s, w in PARA_RULES})
    assert {(s, w, u) for s, w, u, _raw, _p in NOMINAL_SHAPES} == defined
    modes = ({r["mode"] for r in STYLE_RULES.values()}
             | {r["mode"] for r in WORK_TYPE_RULES.values()}
             | {r["mode"] for r in PARA_RULES.values()}
             | {_SUPRA_RULE["mode"]})
    assert modes == {"before_year", "after_last_number", "before_paren_year",
                     "after_range", "at_end", "after_supra_note"}


@pytest.mark.parametrize("style,work_type,unit,raw,pages", NOMINAL_SHAPES)
def test_every_insertion_mode_still_round_trips(style, work_type, unit, raw,
                                                pages):
    """format -> extract -> strip on the shape each rule was written for: the
    provenance test may refuse a section number, never a page."""
    pincited = format_pincite(style, raw, pages, work_type=work_type, unit=unit)
    assert pincited is not None and pincited != raw, (style, work_type, unit)
    assert extract_pincite(style, pincited, work_type=work_type) == pages
    assert strip_pincite(style, pincited, work_type=work_type, unit=unit) == raw
    assert extract_pincite(style, raw, work_type=work_type) is None


def test_supra_pincite_hangs_off_the_note_number_with_at():
    out = format_pincite("bluebook", SUPRA, "522")
    assert out == ("Kahan \\& Rock, \\textit{Systemic Stewardship with "
                   "Tradeoffs}, \\textit{supra} note 25, at 522 (arguing "
                   "that stewardship has tradeoffs)")
    # terminal punctuation stays behind the pincite
    assert (format_pincite("bluebook", SUPRA_BARE, "119")
            == "See Berle \\& Means, supra note 12, at 119.")


def test_supra_shape_declines_under_styles_without_the_convention():
    for style in ("oscola", "chicago", "mcgill", "apa"):
        assert format_pincite(style, SUPRA, "522") is None
        assert extract_pincite(style, SUPRA + ", at 522") is None


def test_a_note_number_is_never_a_bare_insertion_anchor():
    # the shape override handles supra; anything else note-introduced
    # ("infra note 30") must format-fail, not take a bare page after "30"
    raw = "See discussion \\textit{infra} note 30"
    assert format_pincite("bluebook", raw, "99") is None


# One part carrying BOTH a year-bearing citation and someone else's supra
# reference — two citations the collector could not split (live 2026-08-30,
# fn32: the sentences are joined by a period, so the `;`-splitter sees one
# part).
MIXED = ("But see Margaret M. Blair \\& Lynn A. Stout, \\textit{A Team "
         "Production Theory of Corporate Law}, 85 \\textsc{Va.\\ L.\\ Rev.}\\ "
         "247 (1999) (contesting the analytics).\nHansmann \\& Kraakman, "
         "\\textit{supra} note 7.")


def test_a_mixed_supra_part_declines_insertion():
    # where the pincite belongs is a guess between the two citations
    assert format_pincite("bluebook", MIXED, "260") is None


def test_a_mixed_supra_part_still_strips_like_it_always_did():
    # the supra machinery must not change these parts' canonical form: the
    # year-anchored apparatus stays governed by the (style, work type) rules,
    # so the book rule's fixed-point strip of the start page still happens
    stripped = strip_pincite("bluebook", MIXED, work_type="book")
    assert " 247 (1999)" not in stripped and "(1999)" in stripped
    assert "supra} note 7" in stripped              # the supra ref untouched


def test_the_malformed_bare_supra_page_never_reads_back_as_a_pincite():
    # the live-run defect frozen: "supra note 1, 477" is not this module's
    # output, so nothing may extract 477 from it or strip it away silently
    raw = ("See La Porta et al., \\textit{Corporate Ownership Around the "
           "World}, \\textit{supra} note 1, 477 (identifying ultimate "
           "controlling shareholders)")
    assert extract_pincite("bluebook", raw) is None
    assert strip_pincite("bluebook", raw) == raw


# --- two citations in one `;` part (live 2026-08-30, fn47 / fn141) ----------

TWO_YEARS = ("Barbara Novick, \\textit{``The Goldilocks Dilemma''}, 120 "
             "\\textsc{Colum.\\ L.\\ Rev.\\ F.}\\ 80 (2020) (disputing the "
             "capacity objection).\nSecond, restraint may live in boards.\n"
             "See Edward B. Rock, \\textit{Saints and Sinners}, 44 "
             "\\textsc{UCLA L.\\ Rev.}\\ 1009 (1997)")
TWO_SUPRAS = ("Rosenthal \\& Mucciolo, \\textit{supra} note 20 (estimating the "
              "foreign share).\nAminadav \\& Papaioannou, \\textit{Corporate "
              "Control Around the World}, \\textit{supra} note 20 (tracing "
              "ultimate owners)")


@pytest.mark.parametrize("part", [TWO_YEARS, TWO_SUPRAS])
def test_a_part_carrying_two_citations_declines_insertion(part):
    # every mode anchors on the LAST year/supra, which is the other work's
    # citation: the live run wrote Novick's page onto Rock and Aminadav's
    # onto Ferreira & Matos before this guard existed
    assert citation_heads(part) == 2
    assert format_pincite("bluebook", part, "81") is None


def test_a_part_carrying_two_citations_still_strips_and_extracts():
    # the guard is insertion-only: the canonical form of such a part (what
    # the context hash and the rerun identity check read) does not move
    assert strip_pincite("bluebook", TWO_YEARS) == TWO_YEARS   # no pincite to strip
    assert extract_pincite("bluebook", TWO_YEARS) is None
    assert extract_pincite("bluebook", TWO_SUPRAS) is None


def test_a_bare_year_cross_reference_is_not_a_second_head():
    # "Cited in Jones (2001) 5 L Rev 9" trails a chapter citation in an
    # existing fixture; no number precedes its year, so it is no citation head
    assert citation_heads("in \\textsc{Handbook} 101 (A. Editor ed., 2010). "
                          "Cited in Jones (2001) 5 L Rev 9") == 1


def test_one_citation_with_a_nested_year_is_still_one_head():
    one = ("Lucian A. Bebchuk \\& Scott Hirst, \\textit{Index Funds}, 119 "
           "\\textsc{Colum.\\ L.\\ Rev.}\\ 2029 (2019) (citing Novick (2020) "
           "for the contrary view)")
    assert citation_heads(one) == 1
    assert format_pincite("bluebook", one, "2037") is not None


# --- working papers, URLs mid-citation, table designators (live 2026-08-30) --

WP = ("See Curtis J. Milhaupt, Mariana Pargendler \\& Dan W. Puchniak, "
      "\\textit{Corporate National Identity} (Eur. Corp. Governance Inst., "
      "Law Working Paper No. 930/2026), https://ssrn.com/abstract=6784058 "
      "(developing the four-facet account)")
MANUSCRIPT = ("see also John Armour \\& Jeffrey N. Gordon, \\textit{The "
              "Berle-Means Corporation in the 21st Century} (Oct.\\ 21, 2009) "
              "(unpublished manuscript), https://law.yale.edu/files/"
              "Armour\\_BerleMeansCorp091021.pdf (restating the thesis)")


def test_a_working_paper_pincite_hangs_off_the_title_not_the_ssrn_id():
    out = format_pincite("bluebook", WP, "45")
    assert out == WP.replace("Identity} (Eur.", "Identity} 45 (Eur.")
    assert "6784058, 45" not in out
    assert extract_pincite("bluebook", out) == "45"
    assert extract_pincite("bluebook", WP) is None
    assert strip_pincite("bluebook", out) == WP


def test_an_unpublished_manuscript_pincite_never_lands_inside_the_url():
    out = format_pincite("bluebook", MANUSCRIPT, "42")
    assert out == MANUSCRIPT.replace("Century} (Oct.", "Century} 42 (Oct.")
    assert "091021, 42" not in out


def test_a_number_inside_a_url_token_never_reads_as_a_page():
    raw = "\\textit{T} (Working Paper, 2025), https://ssrn.com/abstract=3904316"
    # the tail split hides that URL from the anchor search; mid-citation it
    # is the URL token test that refuses it
    mid = raw + " (making the point)"
    assert format_pincite("bluebook", mid, "3") == mid.replace("{T} (", "{T} 3 (")


def test_a_table_designator_is_not_a_page_anchor():
    z1 = ("\\textsc{Bd.\\ of Governors}, \\textit{Financial Accounts} (Fed.\\ "
          "Rsrv.\\ Statistical Release Z.1), tbl.\\ L.224 (corporate equities)")
    assert format_pincite("bluebook", z1, "132") is None
    assert format_pincite("bluebook", "\\textit{T}, 12 \\textsc{J.}\\ 224 (2008)", "230") \
        == "\\textit{T}, 12 \\textsc{J.}\\ 224, 230 (2008)"   # "J." is not a designator


def test_an_italicized_signal_is_not_the_title():
    # "\textit{cf.}" precedes the real title command; the working-paper
    # shape must read past it (live fn210 was format-failed for this)
    raw = ("\\textit{cf.}\\ Luigi Zingales, \\textit{How to Implement Shareholder "
           "Democracy} (Working Paper, 2024), https://ssrn.com/abstract=5039736 "
           "(proposing mechanisms)")
    assert format_pincite("bluebook", raw, "1") == raw.replace("Democracy} (", "Democracy} 1 (")
    assert extract_pincite("bluebook", raw.replace("Democracy} (", "Democracy} 1 (")) == "1"


def test_the_working_paper_anchor_is_the_first_parenthetical_after_the_title():
    # a preceding sibling citation in the same part carries "(last visited
    # ..., 2026)"; the pincite still hangs off the target's own title
    raw = ("Ass'n of the Lux.\\ Fund Indus., Luxembourg Fund Industry Statistics, "
           "https://www.alfi.lu/en-gb/pages/industry-statistics/luxembourg (last "
           "visited Aug.\\ 28, 2026). See also Roland Beck et al., \\textit{The "
           "Geography of Capital Allocation in the Euro Area} (Nat'l Bureau of "
           "Econ.\\ Rsch., Working Paper No. 32275, 2024) (looking through funds)")
    assert format_pincite("bluebook", raw, "12") == raw.replace("Area} (Nat", "Area} 12 (Nat")


def test_the_working_paper_shape_leaves_journal_and_book_cites_alone():
    art = "\\textit{T}, 119 \\textsc{Colum.\\ L.\\ Rev.}\\ 2029 (2019) (showing X)"
    assert format_pincite("bluebook", art, "2037") == art.replace("2029 (", "2029, 2037 (")
    book = "\\textsc{Title} (1932)"
    assert format_pincite("bluebook", book, "119", work_type="book") == "\\textsc{Title} 119 (1932)"


# --- five-digit pages, comma grouping, and the mixed-pagination guard -------


def test_bluebook_five_digit_pages_are_comma_grouped():
    from pincite.formatter import format_pages
    assert format_pages("bluebook", [26186]) == "26,186"
    assert format_pages("bluebook", [26186, 26187]) == "26,186--87"
    assert format_pages("bluebook", [186]) == "186"
    assert format_pages("chicago", [26186]) == "26186"  # other styles stay bare


def test_federal_register_pincite_round_trips():
    raw = ("Order of June 13, 2025, 90 Fed.\\ Reg.\\ 26,185 (June 20, 2025) "
           "(approving the acquisition)")
    out = format_pincite("bluebook", raw, "26,186", printed_range=(26185, 26187))
    assert out == raw.replace("26,185 (", "26,185, 26,186 (")
    # a pincite extraction must read its own insertion back, or a rerun
    # over the pincited manuscript re-inserts it (the paren opens with a
    # date, not the bare year)
    assert extract_pincite("bluebook", out) == "26,186"


def test_supra_pincite_with_comma_grouped_page_reads_back():
    raw = "See Order, \\textit{supra} note 12, at 26,185"
    assert extract_pincite("bluebook", raw) == "26,185"


def test_anchor_outside_the_printed_range_is_refused():
    # the citation paginates the N.Y. Times original ("at 32"); the acquired
    # copy is an SSRN reprint self-numbered 2-6 — appending its folio would
    # mix two paginations in one cite ("at 32, 6")
    raw = ("Milton Friedman, \\textit{The Social Responsibility of Business}, "
           "\\textsc{N.Y.\\ Times Mag.}, Sept.\\ 13, 1970, at 32 "
           "(assigning the control of corporate harm to law)")
    assert format_pincite("bluebook", raw, "6", printed_range=(2, 6)) is None
    # with no printed_range (a metadata-anchored map) the insert stands
    assert format_pincite("bluebook", raw, "126") is not None


def test_anchor_inside_the_printed_range_is_inserted():
    raw = "\\textit{T}, 119 \\textsc{Colum.\\ L.\\ Rev.}\\ 2029 (2019) (showing X)"
    out = format_pincite("bluebook", raw, "2037", printed_range=(2029, 2060))
    assert out == raw.replace("2029 (", "2029, 2037 (")


def test_anchor_below_the_printed_range_is_still_inserted():
    # a partial folio envelope routinely starts after the work's first page;
    # only an anchor ABOVE the map's top marks another edition's pagination
    raw = "\\textit{T}, 63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984) (showing X)"
    out = format_pincite("bluebook", raw, "15", printed_range=(15, 15))
    assert out == raw.replace("1 (", "1, 15 (")


def test_letter_prefixed_anchor_is_exempt_from_the_guard():
    # "e25995" is an article ID, not a page — it carries no pagination for
    # the self-numbered copy (pages 1-6) to contradict
    raw = ("Stefania Vitali et al., \\textit{The Network of Global Corporate "
           "Control}, 6 \\textsc{PLoS ONE} e25995 (2011) (computing control)")
    out = format_pincite("bluebook", raw, "1", printed_range=(1, 6))
    assert out == raw.replace("e25995 (", "e25995, 1 (")


# --- round-1 audit fixes (r1-M7..M10, 2026-08-31) ----------------------------


def test_apa_comma_grouped_range_is_not_spliced():
    # r1-M8: _RANGE_PAT must match a comma-grouped range WHOLE, or the
    # after_range mode splices its pincite mid-number
    raw = "Agency. (2025). Rule. Federal Register, 90, 26,185--26,190."
    out = format_pincite("apa", raw, "26186", printed_range=(26185, 26190))
    assert out == ("Agency. (2025). Rule. Federal Register, 90, "
                   "26,185--26,190, p. 26186.")
    assert extract_pincite("apa", out) == "26186"


def test_last_number_fallback_pincite_reads_back():
    # r1-M9 (live fn91): no "N (year)" anchor, so the before_year fallback
    # appends after "at 1" — a rerun must read that "at 1, 3" back
    from pincite.formatter import strip_pincite
    raw = "A, \\textit{T}, 98 \\textsc{J.}, no.\\ 1 (May 2012), at 1"
    one = format_pincite("bluebook", raw, "3")
    assert one == raw + ", 3"
    assert extract_pincite("bluebook", one) == "3"
    assert strip_pincite("bluebook", one) == raw
    # the unpincited form still reads as carrying no pincite
    assert extract_pincite("bluebook", raw) is None


def test_bare_year_report_pincite_reads_back():
    # r1-M10 (live Morrison): "Title} (2012)" takes the working-paper shape;
    # the inserted page must not flip the shape out from under extraction
    from pincite.formatter import strip_pincite
    raw = "A, Cong.\\ Rsch.\\ Serv., R1, \\textit{T} (2012) (using the survey)"
    one = format_pincite("bluebook", raw, "3")
    assert one == "A, Cong.\\ Rsch.\\ Serv., R1, \\textit{T} 3 (2012) (using the survey)"
    assert extract_pincite("bluebook", one) == "3"
    assert strip_pincite("bluebook", one) == raw


def test_an_exhibit_decimal_is_never_a_fallback_anchor():
    # r2 ledger (U.S. Steel 8-K fn12): the live run spliced ", 7" onto
    # "ex. 3.1" — a decimal fragment ("item 1.01", "ex. 3.1") numbers an
    # exhibit or item, never a page, even with only annotations after it
    raw = (r"United States Steel Corp., Current Report (Form 8-K), "
           r"item 1.01 \& ex. 3.1 (June 18, 2025)")
    assert format_pincite("bluebook", raw, "7") is None


def test_chapter_anchor_outside_the_printed_range_is_refused():
    # r1-M7: a chapter's own start page far above a self-numbered copy's
    # printed range paginates a different edition, exactly as the
    # number-appending modes' anchors do
    raw = "A, \\textit{Ch.}, in \\textsc{Book} 101 (2010)"
    assert format_pincite("bluebook", raw, "5", work_type="chapter",
                          printed_range=(1, 30)) is None
    # matching editions still insert
    assert format_pincite("bluebook", raw, "105", work_type="chapter",
                          printed_range=(95, 130)) is not None


# --- round-2 audit fixes (r2-7, r2-9, r2-10, 2026-08-31) --------------------


@pytest.mark.parametrize("raw", [
    "A, \\textit{T}, 12 \\textsc{J.} (2024)",
    "A, \\textit{T}, 12 \\textsc{J.} (2024) (making the point)",
    "A, \\textit{T}, 12 \\textsc{J.} (2024) [hereinafter \\textit{T}]",
])
def test_a_journal_volume_is_not_a_before_year_fallback_anchor(raw):
    """r2-7: a citation with no page apparatus at all offers the before_year
    fallback nothing but the journal VOLUME, and the fallback spliced the page
    onto it — "12, 5 \\textsc{J.} (2024)", which extract_pincite cannot read
    back, so a rerun double-inserts. Format-failed is the designed outcome."""
    assert format_pincite("bluebook", raw, "5") is None
    # and nothing about the unpincited string reads as carrying a page
    assert extract_pincite("bluebook", raw) is None


def test_the_before_year_fallback_still_takes_a_page_after_annotations():
    """r2-7 control: everything behind the "at 1" anchor is annotation — a
    trailing parenthetical and a [hereinafter] group — so the fallback is
    still the citation's own page apparatus and the pincite lands after it."""
    raw = ("A, \\textit{T}, 98 \\textsc{J.}, no.\\ 1 (May 2012), at 1 "
           "(documenting the redesign) [hereinafter SLT]")
    assert format_pincite("bluebook", raw, "3") == \
        raw.replace("at 1 (", "at 1, 3 (")


# The live fn91 shape: an explanatory parenthetical AND a "[hereinafter ...]"
# bracket group behind the "at 1" the pincite hangs off.
FN91 = ("See Erika Brandner, Fang Cai \\& Ruth A. Judson, \\textit{Improving "
        "the Measurement of Cross-Border Securities Holdings: The Treasury "
        "International Capital SLT}, 98 \\textsc{Fed.\\ Rsrv.\\ Bull.}, "
        "no.\\ 1 (May 2012), at 1 (documenting the redesign and the "
        "measurement gaps it was meant to close) [hereinafter "
        "\\textit{Improving the Measurement}]")


def test_a_hereinafter_bracket_group_never_hides_the_pincite():
    """r2-9 (live fn91): the end-anchored "at 1, 3" pattern only ever sees the
    end of the citation once the trailing annotations are peeled, and the peel
    took "(...)" groups but not "[...]" ones — so extraction returned None on
    the module's own output and a rerun appended the page a second time."""
    one = format_pincite("bluebook", FN91, "3")
    assert one == FN91.replace("at 1 (documenting", "at 1, 3 (documenting")
    assert extract_pincite("bluebook", one) == "3"
    assert strip_pincite("bluebook", one) == FN91
    assert extract_pincite("bluebook", FN91) is None


@pytest.mark.parametrize("pages", ["3", "3--5", "26,185"])
def test_a_bracket_annotation_round_trips_on_the_fallback_shape(pages):
    """The same shape over the page forms the fallback writes."""
    raw = ("A, \\textit{T}, 98 \\textsc{J.}, no.\\ 1 (May 2012), at 1 "
           "(discussing the redesign) [hereinafter SLT]")
    one = format_pincite("bluebook", raw, pages)
    assert one == raw.replace("at 1 (", "at 1, " + pages + " (")
    assert extract_pincite("bluebook", one) == pages
    assert strip_pincite("bluebook", one) == raw


def test_the_bracket_peel_leaves_a_paragraph_pinpoint_readable():
    """r2-9 control: a paragraph pinpoint IS a trailing bracket group, so the
    peel would take it off — the untrimmed head is tried first, and
    _EXTRACT_PARA matches there."""
    assert extract_pincite("bluebook", SGCA + " at [14]",
                           work_type="case") == "[14]"
    assert extract_pincite("bluebook", SGCA + " at [14]–[16]",
                           work_type="case") == "[14]–[16]"
    assert extract_pincite("bluebook", SGCA + " at [14].",
                           work_type="case") == "[14]"
    assert extract_pincite("bluebook", SGCA, work_type="case") is None
    out = format_pincite("bluebook", SGCA, "[14]", work_type="case",
                         unit="para")
    assert strip_pincite("bluebook", out, work_type="case",
                         unit="para") == SGCA


@pytest.mark.parametrize("pages", ["3--5", "26,185", "26,185--90"])
def test_bare_year_report_pincite_reads_back_for_multi_page_runs(pages):
    """r2-10: _is_unpaginated_form's title-adjacent exclusion tolerated only a
    SCALAR inserted page, so a range or a comma-grouped page flipped the
    pincited string out of the shape — _YEAR_PAT anchored on the run's tail
    number and the text in front of it read as apparatus. Extraction then
    returned None on the module's own output and a rerun double-inserted."""
    raw = "A, Cong.\\ Rsch.\\ Serv., R1, \\textit{T} (2012) (using the survey)"
    one = format_pincite("bluebook", raw, pages)
    assert one == raw.replace("\\textit{T} (", "\\textit{T} " + pages + " (")
    assert extract_pincite("bluebook", one) == pages
    assert strip_pincite("bluebook", one) == raw
    assert extract_pincite("bluebook", raw) is None


def test_a_journal_apparatus_still_reads_as_paginated_with_a_range():
    """r2-10 control: the tolerance is for the page THIS shape's own rule
    inserts, so a genuine "42 \\textsc{Duke L.J.}\\ 557 (1992)" apparatus must
    keep reading as paginated whatever page run sits in the citation."""
    one = format_pincite("bluebook", BB, "568--69")
    assert one == BB.replace("557 (1992)", "557, 568--69 (1992)")
    assert extract_pincite("bluebook", one) == "568--69"
    assert strip_pincite("bluebook", one) == BB
    # a comma-grouped page apparatus reads the same way
    fed = ("Order of June 13, 2025, 90 Fed.\\ Reg.\\ 26,185 (June 20, 2025) "
           "(approving the acquisition)")
    two = format_pincite("bluebook", fed, "26,186--90")
    assert two == fed.replace("26,185 (", "26,185, 26,186--90 (")
    assert extract_pincite("bluebook", two) == "26,186--90"


# --- r2-12: reading accepts every dash a manuscript joins a range with ------

# A hyphen, the LaTeX "--", an en dash. Writing stays canonical ("--"), but a
# citation arrives with whichever the author typed, and _PAGES accepted only
# the middle one.
DASHES = ["-", "--", "–"]


@pytest.mark.parametrize("dash", DASHES)
def test_an_issue_paginated_range_reads_its_pincite_back(dash):
    """r2-12: the end-anchored "at N, P" pattern has to cross the citation's
    OWN page range to reach the pincite, and _PAGES stopped at the first
    number of a hyphen- or en-dash-joined one. "at 115-120" took its pincite
    ("at 115-120, 122") and extraction then returned None on the module's own
    output, so a rerun appended the page a second time ("..., 122, 123") —
    silent, non-idempotent citation corruption."""
    raw = ("A, \\textit{T}, 98 \\textsc{J.}, no.\\ 1 (May 2012), at 115"
           + dash + "120")
    one = format_pincite("bluebook", raw, "122")
    assert one == raw + ", 122"
    assert extract_pincite("bluebook", one) == "122"
    assert strip_pincite("bluebook", one) == raw
    # the unpincited citation still carries no pincite of its own, whichever
    # dash joins its range
    assert extract_pincite("bluebook", raw) is None


@pytest.mark.parametrize("dash", DASHES)
def test_a_hand_written_range_pincite_reads_back_on_the_report_shape(dash):
    """The other reading path over a page RUN: the working-paper/report shape
    reads the title-adjacent pages, and its pattern needs the whole run to
    know where the year parenthetical starts. A hand-written "3-5" was
    invisible there on exactly the same terms."""
    bare = "A, Cong.\\ Rsch.\\ Serv., R1, \\textit{T} (2012)"
    raw = bare.replace("\\textit{T} (", "\\textit{T} 3" + dash + "5 (")
    assert extract_pincite("bluebook", raw) == "3" + dash + "5"
    assert strip_pincite("bluebook", raw) == bare


@pytest.mark.parametrize("dash", DASHES)
def test_a_dashed_apparatus_range_round_trips_before_the_year(dash):
    """The before_year shape over the same three variants: the citation's own
    range sits in front of the anchor, and the pincite the module writes after
    it must read back and strip back whichever dash joins it."""
    raw = BB.replace("557 (1992)", "557" + dash + "58 (1992)")
    one = format_pincite("bluebook", raw, "568")
    assert one == raw.replace(dash + "58 (", dash + "58, 568 (")
    assert extract_pincite("bluebook", one) == "568"
    assert strip_pincite("bluebook", one) == raw


@pytest.mark.parametrize("dash", DASHES)
def test_a_dashed_range_is_still_the_pincite_the_module_writes(dash):
    """A range given to format_pincite verbatim (a caller's own page string,
    not format_pages output) reads back as itself under every dash."""
    pages = "568" + dash + "69"
    one = format_pincite("bluebook", BB, pages)
    assert one == BB.replace("557 (", "557, " + pages + " (")
    assert extract_pincite("bluebook", one) == pages
    assert strip_pincite("bluebook", one) == BB


# (style, citation, the page run to re-dash) for every remaining style.
DASH_STYLES = [
    ("oscola", OSC, "557", "557{d}58"),
    ("mcgill", MCG, "557", "557{d}58"),
    ("chicago", CHI, "557", "557{d}58"),
    ("apa", APA, "557--629", "557{d}629"),
]


@pytest.mark.parametrize("dash", DASHES)
@pytest.mark.parametrize("style,base,old,tmpl", DASH_STYLES,
                         ids=[s for s, _, _, _ in DASH_STYLES])
def test_every_style_reads_a_dashed_apparatus_range(dash, style, base, old,
                                                    tmpl):
    """_PAGES is what every style's extraction pattern crosses the citation's
    own page run with, so the dash tolerance has to hold across all of them —
    format, extract and strip stay exact inverses whichever dash the author
    typed."""
    raw = base.replace(old, tmpl.format(d=dash))
    one = format_pincite(style, raw, "568")
    assert one is not None
    assert extract_pincite(style, one) == "568"
    assert strip_pincite(style, one) == raw


# --- article-numbered journals (r13) ---------------------------------------

# Elsevier and its imitators print an ARTICLE NUMBER where a journal cite
# normally prints the article's first folio. The live case: this article's
# real folios are 1-20, and 103754 is an ID.
ARTNUM = ("João Fonseca et al., \\textit{The Globalization of Corporate "
          "Control}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754 (2023)")
ARTNUM_CHI = ("João Fonseca et al., \"The Globalization of Corporate "
              "Control,\" \\textit{Journal of Financial Economics} 146 "
              "(2023): 103754")
ARTNUM_OSC = ("João Fonseca and others, 'The Globalization of Corporate "
              "Control' (2023) 146 J Fin Econ 103754")
ARTNUM_MCG = ("João Fonseca, \"The Globalization of Corporate Control\" "
              "(2023) 146:1 J Fin Econ 103754")


def test_is_article_number_is_a_candidate_test_not_a_verdict():
    """Five digits is the widest real page ("90 Fed. Reg. 26,185"), so the
    suspicion starts exactly one past it — a SUSPICION, because IEEE Access
    is consecutively paginated into six digits and nothing but the artifact
    tells the two apart. Bools are ints in Python and must not slip through a
    field that is read back as a number."""
    assert ARTICLE_NUMBER_MIN == 100000
    assert is_article_number(103754) and is_article_number(ARTICLE_NUMBER_MIN)
    assert not is_article_number(ARTICLE_NUMBER_MIN - 1)
    assert not is_article_number(557) and not is_article_number(0)
    assert not is_article_number(None) and not is_article_number(True)
    assert not is_article_number("103754")


def test_bluebook_article_number_takes_at_before_the_page():
    """The defect this exists for: "103754, 6" reads as page 6 of volume 146.
    Bluebook cites into an article-numbered journal with "at"."""
    out = format_pincite("bluebook", ARTNUM, "6", article_numbered=True)
    assert out == ("João Fonseca et al., \\textit{The Globalization of "
                   "Corporate Control}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ "
                   "103754, at 6 (2023)")
    # and with nothing on the work record saying so, the old form: this
    # module never infers the fact from the number's own size
    assert format_pincite("bluebook", ARTNUM, "6") == out.replace(", at 6", ", 6")


def test_article_number_pincite_round_trips_page_and_range():
    for pages in ("6", "6--8", format_pages("bluebook", [6, 7, 8])):
        one = format_pincite("bluebook", ARTNUM, pages, article_numbered=True)
        assert one == ARTNUM.replace("103754 (", "103754, at " + pages + " (")
        assert extract_pincite("bluebook", one, article_numbered=True) == pages
        assert strip_pincite("bluebook", one, article_numbered=True) == ARTNUM
    # an unpincited article-numbered cite carries nothing to read
    assert extract_pincite("bluebook", ARTNUM, article_numbered=True) is None
    assert strip_pincite("bluebook", ARTNUM, article_numbered=True) == ARTNUM


# (style, citation) for every style whose article rule joins the pincite to
# the page slot with a bare comma. McGill and APA name their own pinpoint and
# are excluded by _PINPOINT_SEP_PAT rather than by a list.
ARTNUM_STYLES = [("bluebook", ARTNUM), ("chicago", ARTNUM_CHI),
                 ("oscola", ARTNUM_OSC)]


@pytest.mark.parametrize("style,raw", ARTNUM_STYLES,
                         ids=[s for s, _ in ARTNUM_STYLES])
def test_every_comma_joined_style_writes_at_after_an_article_number(style, raw):
    one = format_pincite(style, raw, "6", article_numbered=True)
    assert one is not None and ", at 6" in one
    assert extract_pincite(style, one, article_numbered=True) == "6"
    assert strip_pincite(style, one, article_numbered=True) == raw


def test_mcgill_already_names_its_pinpoint_and_is_left_alone():
    """McGill joins with " at " whatever the slot holds, so an article number
    needs no adaptation and gets none: the separator is not doubled."""
    one = format_pincite("mcgill", ARTNUM_MCG, "6", article_numbered=True)
    assert one == ARTNUM_MCG + " at 6"
    assert one == format_pincite("mcgill", ARTNUM_MCG, "6")
    assert extract_pincite("mcgill", one, article_numbered=True) == "6"
    assert strip_pincite("mcgill", one, article_numbered=True) == ARTNUM_MCG


def test_an_ordinary_cite_still_reads_back_under_the_flag():
    """The flag is a fact about the WORK, so a citation whose slot holds a
    real folio meets it only through an operator's error. Reading such a
    citation must not change: the ordinary patterns are tried too, and the
    article-number ones match nothing in it."""
    one = format_pincite("bluebook", BB, "568")
    assert extract_pincite("bluebook", one) == "568"
    assert extract_pincite("bluebook", one, article_numbered=True) == "568"
    assert extract_pincite("bluebook", BB, article_numbered=True) is None


def test_a_supra_short_form_is_unchanged_by_an_article_number():
    """A supra reference already hangs its pages off ", at " and repeats no
    page apparatus, so an article-numbered work's supra form is byte for byte
    what it always was."""
    plain = format_pincite("bluebook", SUPRA, "522")
    assert format_pincite("bluebook", SUPRA, "522", article_numbered=True) == plain
    assert extract_pincite("bluebook", plain, article_numbered=True) == "522"
    assert strip_pincite("bluebook", plain, article_numbered=True) == SUPRA
    bare = format_pincite("bluebook", SUPRA_BARE, "119", article_numbered=True)
    assert bare == "See Berle \\& Means, supra note 12, at 119."


def test_a_note_number_is_never_read_as_an_article_number():
    """The article-number patterns key on ", at ", which is the joiner a supra
    reference uses as well. What keeps them apart is the SLOT: an article
    number stands between the volume and the journal's name, where a note
    number never does."""
    mixed = ("Blair \\& Stout, \\textit{supra} note 7, at 15. See Kaplow, "
             "\\textit{Rules}, 42 \\textsc{Duke L.J.}\\ 557 (1992)")
    assert extract_pincite("bluebook", mixed, article_numbered=True) is None


def test_a_federal_register_page_is_protected_by_the_flag_not_by_its_width():
    """A comma-grouped Federal Register page sits in the same slot an article
    number does, so nothing about the STRING tells the two apart — which is
    why the flag, and not the number's shape, is what decides. The work is
    never flagged (its page slot is a page, settled by no metadata and by no
    page map), so the default reading is the one it gets."""
    fedreg = "90 \\textsc{Fed.\\ Reg.}\\ 26,185, at 6 (2025)"
    assert extract_pincite("bluebook", fedreg) is None
    # and under the flag the slot's value is read at ANY width, because a
    # caller passing it has settled that the slot holds an article number:
    # narrowing this to five digits and up cost Scientific Reports' 770 its
    # read-back and left Phase 6 emitting a bare "Id." (r13-M5)
    assert extract_pincite("bluebook", fedreg, article_numbered=True) == "6"


def test_a_self_numbered_map_does_not_veto_an_article_number_anchor():
    """printed_range refuses an anchor that paginates a different edition, a
    test built for start pages that an article number can never pass and was
    never meant to take. Without the exemption the live cite (folios 1-20,
    anchor 103754) would format-fail."""
    assert format_pincite("bluebook", ARTNUM, "6", article_numbered=True,
                          printed_range=(1, 20)) is not None
    # the veto still holds for a genuine start page against the same map
    assert format_pincite("bluebook", BB, "6", printed_range=(1, 20)) is None


# A five-digit article number is INSIDE the folio range: Scientific Reports
# numbers its articles there, and only the publisher's own metadata says so.
ARTNUM_5 = ("A. Key et al., \\textit{The Unexpected Importance of the Fifth "
            "Digit During Stone Tool Production}, 9 \\textsc{Sci.\\ Rep.}\\ "
            "16724 (2019)")


def test_a_five_digit_article_number_round_trips(tmp_path=None):
    """Settled explicitly, it must read back or a rerun writes the page in a
    second time — the failure class every extraction pattern here closes."""
    one = format_pincite("bluebook", ARTNUM_5, "6", article_numbered=True)
    assert one == ARTNUM_5.replace("16724 (", "16724, at 6 (")
    assert extract_pincite("bluebook", one, article_numbered=True) == "6"
    assert strip_pincite("bluebook", one, article_numbered=True) == ARTNUM_5


def test_an_identifier_tail_is_no_article_number_anchor():
    """A DOI suffix, a URL path segment, an SSRN id and an accession number
    all take a ", at 9" tail as readily as an article number does, and none
    of them sits in a journal slot. Tying the patterns to the slot is what
    keeps the flag from reading a page out of an identifier (r13 MINOR)."""
    tails = {
        "doi": ", DOI 10.1234/123456, at 9",
        "url": ", https://example.org/record/123456, at 9",
        "ssrn": ", SSRN 123456, at 9",
        "accession": ", accession no. 123456, at 9",
        "arxiv": ", arXiv:2301.123456, at 9",
    }
    for name, tail in tails.items():
        raw = ARTNUM + tail
        assert extract_pincite("bluebook", raw, article_numbered=True) is None, name
        # and the string is left whole: nothing to strip is nothing removed
        assert strip_pincite("bluebook", raw, article_numbered=True) == raw, name


def test_a_supra_short_form_keeps_reading_its_own_pincite():
    """The control. A supra reference takes the same ", at 9" joiner, and the
    shape owns its reading: the supra pattern runs alone, whatever the flag
    says, so the article-number patterns can neither help nor displace it. A
    note number past the supra pattern's own four-digit cap is unreadable
    exactly as it was before the flag existed — no footnote is numbered
    103754, and the flag must not invent a page there."""
    assert extract_pincite("bluebook", "Smith, \\textit{supra} note 7, at 9",
                           article_numbered=True) == "9"
    wide = "Smith, \\textit{supra} note 103754, at 9"
    assert extract_pincite("bluebook", wide) is None
    assert extract_pincite("bluebook", wide, article_numbered=True) is None


def test_an_article_numbered_cite_pincites_through_a_url_tail():
    """APA is not the only style that ends in a URL, and the tail is held
    back from every search: the pincite belongs in the citation's own
    apparatus, ahead of it."""
    raw = ARTNUM + ", https://doi.org/10.1016/j.jfineco.2023.103754"
    one = format_pincite("bluebook", raw, "6", article_numbered=True)
    assert one == raw.replace("103754, https", "103754, at 6, https") or \
        one == raw.replace("103754 (2023)", "103754, at 6 (2023)")
    assert extract_pincite("bluebook", one, article_numbered=True) == "6"
    assert strip_pincite("bluebook", one, article_numbered=True) == raw


def test_an_article_numbered_cite_pincites_through_a_full_date_parenthetical():
    """The year parenthetical may carry more than the year, and the anchor
    reads it whole: "(June 20, 2023)" must not offer 20 as the page."""
    raw = ARTNUM.replace("(2023)", "(June 20, 2023)")
    one = format_pincite("bluebook", raw, "6", article_numbered=True)
    assert one == raw.replace("103754 (", "103754, at 6 (")
    assert extract_pincite("bluebook", one, article_numbered=True) == "6"
    assert strip_pincite("bluebook", one, article_numbered=True) == raw


def test_apa_article_numbers_stay_unsupported_and_fail_loudly():
    """LEDGER (r13 MINOR): APA prints "Article 103754." and carries no page
    range, so its after_range rule finds no insertion point — with the flag
    or without it. The flag introduces no new failure, and the decline is the
    loud one apply reports as format-failed, never a silent wrong page."""
    apa = ("Fonseca, J. (2023). The globalization of corporate control. "
           "\\textit{Journal of Financial Economics, 146}, Article 103754.")
    assert format_pincite("apa", apa, "6", article_numbered=True) is None
    assert format_pincite("apa", apa, "6") is None


# --- width decides nothing, and a style's own output always reads back ------
#
# (r13-M5/M6/M7.) The article-number patterns used to require five digits and
# a journal name of capitalised words only. Both are properties of the STRING,
# and neither is what settles an article number: a settled three-digit one
# (Scientific Reports 770) formatted and then extracted as None, and so did
# "Frontiers in Psychology 1234567". Formatting a pincite the module cannot
# read back moves the citation's canonical form under the pass's own
# insertion — the context hash changes, apply stops recognizing its own edit,
# and Phase 6 emits a bare "Id."/"ibid" with the page dropped.

# One citation per style, with the journal's name and the article number left
# as <journal> and <num>, so the matrix below is the SAME work written four
# ways. Substituted by replace(), not format(): every one of these strings is
# full of LaTeX braces.
ARTNUM_TEMPLATES = {
    "bluebook": ("A. Author et al., \\textit{A Long Article Title Goes "
                 "Here}, 146 \\textsc{<journal>}\\ <num> (2023)"),
    "chicago": ("A. Author et al., \"A Long Article Title Goes Here,\" "
                "\\textit{<journal>} 146 (2023): <num>"),
    "oscola": ("A. Author and others, 'A Long Article Title Goes Here' "
               "(2023) 146 <journal> <num>"),
    "mcgill": ("A. Author, \"A Long Article Title Goes Here\" (2023) 146:1 "
               "<journal> <num>"),
}

# Journal names that really occur. The lowercase connectives are the point:
# "Frontiers in Psychology" and "Journal of Financial Economics" are not runs
# of capitalised words, and neither is a French title with an accent in it.
ARTNUM_JOURNALS = ["J. Fin. Econ.", "Frontiers in Psychology",
                   "Journal of Financial Economics",
                   "Proceedings of the National Academy of Sciences",
                   "PLOS One", "Annales de Démographie Historique",
                   # a lowercase-initial name, a comma-bearing one and a
                   # lowercase foreign one: the capitalised-opening grammar
                   # rejected eLife, the formatter's own eLocator example
                   # (r13r3-M2)
                   "eLife", "Journal of Law, Economics, and Organization",
                   "npj Digital Medicine", "annales d'histoire économique",
                   # an ampersand as LaTeX writes it and as a hand edit leaves
                   # it, and a name in another script: a Latin-letter-per-token
                   # grammar rejected all three (r13r4-M1)
                   "Accounting \\& Finance", "Accounting & Finance",
                   "Вестник гражданского права"]

# 1, 3, 4, 5, 6 and 7 digits, and the eLocator a PLOS-style journal prints
# instead. Nature's online-only titles number in four and five digits, and
# Scientific Reports' 770 is three.
ARTNUM_WIDTHS = ["5", "770", "4913", "16724", "103754", "1234567", "e0241292"]


def artnum_cite(style: str, journal: str, num: str) -> str:
    return (ARTNUM_TEMPLATES[style].replace("<journal>", journal)
            .replace("<num>", num))


@pytest.mark.parametrize("style", sorted(ARTNUM_TEMPLATES))
@pytest.mark.parametrize("journal", ARTNUM_JOURNALS)
@pytest.mark.parametrize("num", ARTNUM_WIDTHS)
def test_an_article_number_pincite_round_trips_whatever_it_looks_like(
        style, journal, num):
    """format -> extract -> strip, over every (style, journal name, article
    number) the pass can meet. What the module writes, the module reads."""
    raw = artnum_cite(style, journal, num)
    one = format_pincite(style, raw, "6", article_numbered=True)
    assert one is not None and one != raw
    assert extract_pincite(style, one, article_numbered=True) == "6"
    assert strip_pincite(style, one, article_numbered=True) == raw


@pytest.mark.parametrize("num", ARTNUM_WIDTHS)
def test_every_comma_joined_style_writes_at_after_any_article_number(num):
    """The separator rewrite is what tells the page apart from the number, and
    it applies at every width: "770, 6" reads as page 6 of volume 146 exactly
    as "103754, 6" does."""
    for style in ("bluebook", "chicago", "oscola"):
        raw = artnum_cite(style, "J. Fin. Econ.", num)
        assert ", at 6" in format_pincite(style, raw, "6",
                                          article_numbered=True)


@pytest.mark.parametrize("journal", ARTNUM_JOURNALS)
def test_a_journal_name_with_connectives_reads_back_unflagged_too(journal):
    """The widened name grammar reaches only the article-number patterns. An
    ordinary OSCOLA cite into the same journal is read exactly as before."""
    raw = artnum_cite("oscola", journal, "557")
    one = format_pincite("oscola", raw, "560")
    assert one == raw + ", 560"
    assert extract_pincite("oscola", one) == "560"
    assert strip_pincite("oscola", one) == raw


def test_an_elocator_is_an_article_number_of_string_type():
    """PLOS prints "e0241292" where a first folio would go. Letters make it no
    folio at any width, and the pincite hangs off it exactly as it does off a
    counted number."""
    raw = artnum_cite("bluebook", "PLOS One", "e0241292")
    one = format_pincite("bluebook", raw, "6", article_numbered=True)
    assert one == raw.replace("e0241292 (", "e0241292, at 6 (")
    assert extract_pincite("bluebook", one, article_numbered=True) == "6"
    assert strip_pincite("bluebook", one, article_numbered=True) == raw


def test_settled_article_number_reads_a_number_or_an_elocator():
    """THE reader every stage shares. Two stages disagreeing about a field is
    how a valid CrossRef range was emptied by a value the formatter went on
    ignoring (r13 MINOR)."""
    from pincite.formatter import settled_article_number as settled

    assert settled(103754) == 103754 and settled(770) == 770
    assert settled("e0241292") == "e0241292" and settled("E123") == "E123"
    assert settled(" e0241292 ") == "e0241292"
    # a run of digits written as a string is a hand edit, not a witness: the
    # writer normalizes every numeric form to an int before it is stored
    assert settled("103754") is None
    for junk in (None, 0, -3, True, False, "", "   ", "not a number",
                 "e" * 40 + "1", 12.5, [770], {"n": 770}):
        assert settled(junk) is None


def test_article_number_metadata_normalizes_every_numeric_form():
    """A spreadsheet cell reads back as an int, a float or a run of digits
    depending on how it was formatted, and none of those is a different
    fact."""
    from pincite.formatter import article_number_from_metadata as norm

    assert norm(103754) == 103754 and norm("103754") == 103754
    assert norm(103754.0) == 103754 and norm(" 16724 ") == 16724
    assert norm("e0241292") == "e0241292"
    for junk in (None, "", "  ", 0, -1, True, 103754.5, "n/a", "art. 5"):
        assert norm(junk) is None


# --- r14: an institutional author before the title; an article designator ---

TREASURY = ("\\textsc{U.S.\\ Dep't of the Treasury}, \\textit{Foreign Portfolio "
            "Holdings of U.S.\\ Securities} (2025) (annual report of the survey)")


def test_a_small_caps_author_before_the_title_is_not_the_title():
    # the report/working-paper shape hangs the pincite off the TITLE; read as
    # the title, the author group hid the real one (live fn129)
    out = format_pincite("bluebook", TREASURY, "13")
    assert out == TREASURY.replace("Securities} (2025)", "Securities} 13 (2025)")
    assert extract_pincite("bluebook", out) == "13"
    assert extract_pincite("bluebook", TREASURY) is None
    assert strip_pincite("bluebook", out) == TREASURY
    # the same author-then-title shape, typed as a book, round-trips too
    assert format_pincite("bluebook", TREASURY, "13", work_type="book") == out
    assert strip_pincite("bluebook", out, work_type="book") == TREASURY


def test_a_single_small_caps_group_holding_author_and_title_is_unchanged():
    book = ("\\textsc{Frank H. Easterbrook \\& Daniel R. Fischel, The Economic "
            "Structure of Corporate Law} (1991) (treating corporate law as contract)")
    assert format_pincite("bluebook", book, "12", work_type="book") == \
        book.replace("Law} (1991)", "Law} 12 (1991)")
    # a small-caps author followed by anything but a title command is read as
    # it always was: a journal name followed by its page is the ordinary form
    art = "\\textit{T}, 119 \\textsc{Colum.\\ L.\\ Rev.}\\ 2029 (2019)"
    assert format_pincite("bluebook", art, "2037") == art.replace("2029 (", "2029, 2037 (")


def test_a_supra_after_an_institutional_author_still_hangs_off_the_note():
    raw = ("\\textsc{U.S.\\ Dep't of the Treasury}, \\textit{Foreign Portfolio "
           "Holdings of U.S.\\ Securities}, \\textit{supra} note 129 (reporting)")
    assert format_pincite("bluebook", raw, "25") == raw.replace("note 129 (", "note 129, at 25 (")


SLAWOTSKY = ("See also Joel Slawotsky, \\textit{Incipient Activism of Sovereign "
             "Wealth Funds}, 2015 \\textsc{Int'l Rev.\\ L.}, no.\\ 2, art.\\ 8, "
             "https://doi.org/10.5339/irl.2015.swf.8 (arguing the point)")


def test_an_article_designator_anchors_an_article_numbered_pincite():
    out = format_pincite("bluebook", SLAWOTSKY, "28", article_numbered=True)
    assert out == SLAWOTSKY.replace("art.\\ 8, https", "art.\\ 8, at 28, https")
    assert extract_pincite("bluebook", out, article_numbered=True) == "28"
    assert extract_pincite("bluebook", SLAWOTSKY, article_numbered=True) is None
    assert strip_pincite("bluebook", out, article_numbered=True) == SLAWOTSKY
    # a range, and the plain "Art." spelling
    rng = format_pincite("bluebook", SLAWOTSKY.replace("art.\\ 8", "Art. 8"),
                         "28--29", article_numbered=True)
    assert rng.endswith("Art. 8, at 28--29, https://doi.org/10.5339/irl.2015.swf.8 "
                        "(arguing the point)")
    assert extract_pincite("bluebook", rng, article_numbered=True) == "28--29"


def test_an_article_designator_is_still_no_page_for_an_ordinary_work():
    # the exemption is the article-number rule's alone: "art. 8" is a
    # designator, not a page, everywhere else (r5)
    assert format_pincite("bluebook", SLAWOTSKY, "28") is None
    stat = "42 U.S.C. \\S\\S 1983, 1985 (2018)"
    assert format_pincite("bluebook", stat, "3", article_numbered=True) is None


def test_insertion_offset_reads_the_designator_only_for_an_article_numbered_work():
    from pincite.formatter import insertion_offset
    assert insertion_offset("bluebook", SLAWOTSKY) is None
    pos = insertion_offset("bluebook", SLAWOTSKY, article_numbered=True)
    assert pos is not None and SLAWOTSKY[:pos].endswith("art.\\ 8")
    # a bare number in the slot: the flag moves nothing (collect asked
    # without it before r14 and must get the same offset with it)
    art = "\\textit{T}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754 (2023)"
    assert insertion_offset("bluebook", art) == insertion_offset("bluebook", art, article_numbered=True)


# --- r14 round-1B fixes -----------------------------------------------------

def test_designator_spacing_variants_all_round_trip():
    """r14r1B-M1: whatever gap the insertion accepts between "art." and its
    number, the read-back reads and the strip removes."""
    from pincite_pass import canonical_citation
    for gap in ("\\ ", " ", "~", ""):
        raw = ("A, \\textit{T}, 2015 \\textsc{Int'l Rev.\\ L.}, no.\\ 2, art." + gap
               + "8 (2025)")
        out = format_pincite("bluebook", raw, "28", article_numbered=True)
        assert out == raw.replace("8 (2025)", "8, at 28 (2025)"), gap
        assert extract_pincite("bluebook", out, article_numbered=True) == "28", gap
        assert strip_pincite("bluebook", out, article_numbered=True) == raw, gap
        # the context hash's fixed point does not move under the insertion
        assert canonical_citation("bluebook", out) == canonical_citation("bluebook", raw), gap
        rng = format_pincite("bluebook", raw, "28--29", article_numbered=True)
        assert extract_pincite("bluebook", rng, article_numbered=True) == "28--29", gap
        assert strip_pincite("bluebook", rng, article_numbered=True) == raw, gap


def test_the_designator_anchor_is_bluebook_only():
    """r14r1B-M2: Chicago's and OSCOLA's article-number slots read no
    designator back, so their rules decline instead of writing a pincite a
    rerun would double-insert."""
    chi = "A, \\textit{T}, \\textit{Journal} 12, no. 2 (2025): art. 8"
    assert format_pincite("chicago", chi, "28", article_numbered=True) is None
    osc = "A, \\textit{T} (2015) 2 Intl Rev L art. 8"
    assert format_pincite("oscola", osc, "28", article_numbered=True) is None
    # and a bare number in either slot is written and read as before
    chi2 = "A, \\textit{T}, \\textit{Journal} 146 (2023): 103754"
    out = format_pincite("chicago", chi2, "6", article_numbered=True)
    assert out == chi2 + ", at 6"
    assert extract_pincite("chicago", out, article_numbered=True) == "6"


def test_a_volume_led_small_caps_group_is_not_an_author():
    """r14r1B-M3: the author skip needs the group to open the citation."""
    raw = "42 \\textsc{Law Review}, \\textit{Symposium Issue} 557 (2025)"
    out = format_pincite("bluebook", raw, "568")
    assert out == "42 \\textsc{Law Review}, \\textit{Symposium Issue} 557, 568 (2025)"
    assert extract_pincite("bluebook", out) == "568"
    assert strip_pincite("bluebook", out) == raw
    # a signal before the author group still opens the citation
    for lead in ("", "See ", "see also ", "\\textit{cf.}\\ ", "\\textit{See}, \\textit{e.g.}, "):
        raw = lead + TREASURY
        out = format_pincite("bluebook", raw, "13")
        assert out == raw.replace("Securities} (2025)", "Securities} 13 (2025)"), lead
        assert strip_pincite("bluebook", out) == raw, lead


def test_url_tail_partition_invariants():
    """Direct tests of the URL cut: head is a prefix, head + tail is the
    input, and real apparatus after a URL keeps the URL in the head."""
    from pincite.formatter import _split_url_tail
    cases = [
        "\\textit{T}, https://a.org/x (last visited Aug. 1, 2026) [hereinafter \\textit{T}]",
        "\\textit{T}, https://a.org/x, https://b.org/y (note)",
        "\\textit{T} (2020) (accessed 30 August 2026, https://a.org/x).",
        "\\textit{T}, www.a.org/x, 42 \\textsc{J.}\\ 1 (1990)",
    ]
    for raw in cases:
        head, tail = _split_url_tail(raw)
        assert raw.startswith(head) and head + tail == raw, raw
    # the URL followed by real apparatus stays in the head
    assert _split_url_tail(cases[3])[1] == ""
    # both URLs go to the tail when only an annotation follows them
    assert _split_url_tail(cases[1])[0] == "\\textit{T},"


# --- r14 round-2B fixes -----------------------------------------------------

def test_issue_apparatus_before_the_designator_reads_back():
    """r14r2B-M4: whatever stands between the journal name and "art." is the
    slot's issue apparatus; the pincite the insertion writes after the
    designator must read back and strip."""
    from pincite_pass import canonical_citation
    for issue in ("no.\\ 2", "no. Supp. 2", "nos. 2--3", "no. 2, supp. 1", "no. 2--3"):
        raw = "A, \\textit{T}, 2015 \\textsc{J.}, " + issue + ", art. 8 (2025)"
        out = format_pincite("bluebook", raw, "28", article_numbered=True)
        assert out == raw.replace("art. 8 (2025)", "art. 8, at 28 (2025)"), issue
        assert extract_pincite("bluebook", out, article_numbered=True) == "28", issue
        assert strip_pincite("bluebook", out, article_numbered=True) == raw, issue
        assert canonical_citation("bluebook", out) == canonical_citation("bluebook", raw), issue
    # no designator at all: the plain slot, as before
    plain = "A, \\textit{T}, 146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754 (2023)"
    out = format_pincite("bluebook", plain, "6", article_numbered=True)
    assert extract_pincite("bluebook", out, article_numbered=True) == "6"
    assert strip_pincite("bluebook", out, article_numbered=True) == plain


def test_a_url_inside_a_structural_parenthetical_stays_in_the_head():
    """r14r2B-M5: the annotation cut is for a URL at depth zero; a URL inside
    the year parenthetical keeps the year visible to the read-back."""
    from pincite_pass import canonical_citation
    from pincite.formatter import _split_url_tail
    raw = "A, \\textit{T}, 42 \\textsc{J.}\\ 557 (2025, https://x.test/1) (arguing)"
    assert _split_url_tail(raw) == (raw, "")
    out = format_pincite("bluebook", raw, "568")
    assert out == raw.replace("557 (", "557, 568 (")
    assert extract_pincite("bluebook", out) == "568"
    assert strip_pincite("bluebook", out) == raw
    assert canonical_citation("bluebook", out) == canonical_citation("bluebook", raw)
    # the sibling shapes: a working paper, a book and a case with the URL
    # inside their structural parenthetical and an annotation after it
    wp = "A, \\textit{T} (Working Paper, 2025, https://ssrn.com/abstract=1) (making the point)"
    out = format_pincite("bluebook", wp, "3")
    assert out == wp.replace("{T} (", "{T} 3 (") and extract_pincite("bluebook", out) == "3"
    assert strip_pincite("bluebook", out) == wp
    book = "\\textsc{Author, A Long Enough Title} (2d ed. 2020, https://x.test/b) (noting)"
    out = format_pincite("bluebook", book, "12", work_type="book")
    assert out == book.replace("Title} (", "Title} 12 (")
    assert extract_pincite("bluebook", out, work_type="book") == "12"
    assert strip_pincite("bluebook", out, work_type="book") == book
    # and a depth-zero URL followed by an annotation is still the tail
    dz = "A, \\textit{T}, 2015 \\textsc{J.}, no. 2, art. 8, https://x.test/1 (arguing)"
    out = format_pincite("bluebook", dz, "28", article_numbered=True)
    assert out == dz.replace("art. 8, https", "art. 8, at 28, https")
    assert extract_pincite("bluebook", out, article_numbered=True) == "28"


def test_small_caps_author_and_title_book_and_chapter_start_page():
    book = "\\textsc{A. Author}, \\textsc{A Long Enough Book Title} (2020)"
    out = format_pincite("bluebook", book, "12", work_type="book")
    assert out == book.replace("Title} (", "Title} 12 (")
    assert extract_pincite("bluebook", out, work_type="book") == "12"
    assert strip_pincite("bluebook", out, work_type="book") == book
    ch = "\\textsc{Author}, \\textit{Chapter}, in \\textsc{Book} 101 (E. Editor ed., 2010)"
    out = format_pincite("bluebook", ch, "119", work_type="chapter")
    assert out == ch.replace("101 (", "101, 119 (")
    assert extract_pincite("bluebook", out, work_type="chapter") == "119"
    # no start page: the chapter rule still declines rather than pincite the title
    assert format_pincite("bluebook", ch.replace(" 101 (", " ("), "119", work_type="chapter") is None


# --- r14 round-3B fixes -----------------------------------------------------

def test_a_nested_citations_page_is_never_read_as_the_outer_pincite():
    """r14r3B-M6: a citation quoted inside a parenthetical carries its own
    pincite; the outer work's read-back must see only depth-zero apparatus."""
    from pincite_pass import canonical_citation
    outer = ("A, \\textit{A Long Enough Article Title}, 2015 \\textsc{J.} 103754 (2023) "
             "(citing B, \\textit{Nested Study}, 2015 \\textsc{Other J.}, no. Supp. 2, "
             "art. 8, at 28 (2025))")
    out = format_pincite("bluebook", outer, "6", article_numbered=True)
    assert out == outer.replace("103754 (2023)", "103754, at 6 (2023)")
    assert extract_pincite("bluebook", out, article_numbered=True) == "6"
    assert extract_pincite("bluebook", outer, article_numbered=True) is None
    assert strip_pincite("bluebook", out, article_numbered=True) == outer
    assert canonical_citation("bluebook", out) == canonical_citation("bluebook", outer)
    # the ordinary shape had the same hole
    ordinary = ("A, \\textit{T}, 42 \\textsc{J.}\\ 557 (2020) "
                "(citing B, \\textit{N}, 12 \\textsc{Other J.}\\ 1, 5 (2019))")
    out = format_pincite("bluebook", ordinary, "568")
    assert out == ordinary.replace("557 (2020)", "557, 568 (2020)")
    assert extract_pincite("bluebook", out) == "568"
    assert extract_pincite("bluebook", ordinary) is None
    assert strip_pincite("bluebook", out) == ordinary
    # other styles: a nested pincite inside a parenthetical is ignored too
    chi = "A, \\textit{T}, \\textit{Journal} 42 (1992): 557 (citing B, \\textit{N}, \\textit{Other} 12 (1990): 1, 5)"
    out = format_pincite("chicago", chi, "568")
    assert extract_pincite("chicago", out) == "568" and strip_pincite("chicago", out) == chi


def test_the_designator_slot_fails_fast_on_a_near_miss():
    import time
    body = "A, \\textit{T}, 2015 \\textsc{J.}" + ", x" * 500 + ", article 8, at 28 (2025)"
    assert len(body) > 1000
    t0 = time.perf_counter()
    for _ in range(20):
        assert extract_pincite("bluebook", body, article_numbered=True) is None
    assert time.perf_counter() - t0 < 2.0
    # and the real designator route still reads through issue apparatus
    real = "A, \\textit{T}, 2015 \\textsc{J.}, no. Supp. 2, art. 8, at 28 (2025)"
    assert extract_pincite("bluebook", real, article_numbered=True) == "28"


def test_chapter_strip_and_case_with_a_url_in_its_court_parenthetical():
    from pincite_pass import canonical_citation
    ch = "\\textsc{Author}, \\textit{Chapter}, in \\textsc{Book} 101 (E. Editor ed., 2010)"
    out = format_pincite("bluebook", ch, "119", work_type="chapter")
    assert strip_pincite("bluebook", out, work_type="chapter") == ch
    assert canonical_citation("bluebook", out) == canonical_citation("bluebook", ch)
    case = "\\textit{Roe v. Wade}, 410 U.S. 113 (1973, https://x.test/roe) (holding)"
    out = format_pincite("bluebook", case, "116", work_type="case")
    assert out == case.replace("113 (", "113, 116 (")
    assert extract_pincite("bluebook", out, work_type="case") == "116"
    assert strip_pincite("bluebook", out, work_type="case") == case


# --- r14 round-4B (cap) fixes ------------------------------------------------

def test_a_citation_wrapped_whole_in_parentheses_still_reads_its_pincite():
    """r14r4B-M7: the depth test is relative to the citation's own base."""
    wrapped = "(A, \\textit{A Long Enough Article Title}, 42 \\textsc{J.}\\ 557, 568 (2020))"
    assert extract_pincite("bluebook", wrapped) == "568"
    apa = "(A. (1992). A long enough article title. \\textit{Duke Law Journal, 42}(3), 557--629, pp. 5-6.)"
    assert extract_pincite("apa", apa) == "5-6"
    # and a nested citation's page is still not the outer's
    outer = ("A, \\textit{T}, 42 \\textsc{J.}\\ 557, 568 (2020) "
             "(citing B, \\textit{N}, 12 \\textsc{Other J.}\\ 1, 5 (2019))")
    assert extract_pincite("bluebook", outer) == "568"


def test_format_pincite_writes_only_what_reads_back():
    """r14r4B-M8: every non-None result extracts as the pages written and
    strips back to the input — the inverse contract enforced at the write."""
    from pincite_pass import canonical_citation
    for issue in ("vol. 2, no. 3", "Issue 2", "no. Supp. 2", "Special Issue", "vols. 2--3, no. 1"):
        raw = "A, \\textit{A Long Enough Article Title}, 2015 \\textsc{J.}, " + issue + ", art. 8 (2025)"
        out = format_pincite("bluebook", raw, "28", article_numbered=True)
        if out is None:
            continue                       # declined loudly: acceptable
        assert extract_pincite("bluebook", out, article_numbered=True) == "28", issue
        assert strip_pincite("bluebook", out, article_numbered=True) == raw, issue
        assert canonical_citation("bluebook", out) == canonical_citation("bluebook", raw), issue
    # the common apparatus forms are written, not declined
    for issue in ("vol. 2, no. 3", "Issue 2", "no. Supp. 2"):
        raw = "A, \\textit{A Long Enough Article Title}, 2015 \\textsc{J.}, " + issue + ", art. 8 (2025)"
        assert format_pincite("bluebook", raw, "28", article_numbered=True) is not None, issue
    # the guard is general: a sweep over every style and shape used above
    cases = [
        ("bluebook", "A, \\textit{T}, 42 \\textsc{J.}\\ 557 (2020)", "568", "article"),
        ("bluebook", TREASURY, "13", "article"),
        ("bluebook", SLAWOTSKY, "28", "article"),
        ("chicago", "A, \\textit{T}, \\textit{Journal} 42 (1992): 557", "568", "article"),
        ("oscola", "A, \\textit{T} (1992) 42 Duke LJ 557", "568", "article"),
        ("mcgill", "A, \\textit{T} (1992) 42:3 Duke LJ 557", "568", "article"),
        ("apa", "A. (1992). T. \\textit{Duke Law Journal, 42}(3), 557--629", "5-6", "article"),
        ("bluebook", "\\textsc{Author, A Long Enough Book Title} (1932)", "119", "book"),
    ]
    for style, raw, pages, wt in cases:
        art = raw is SLAWOTSKY
        out = format_pincite(style, raw, pages, work_type=wt, article_numbered=art)
        assert out is not None, (style, raw)
        assert extract_pincite(style, out, work_type=wt, article_numbered=art) == pages, (style, raw)
        assert strip_pincite(style, out, work_type=wt, article_numbered=art) == raw, (style, raw)
