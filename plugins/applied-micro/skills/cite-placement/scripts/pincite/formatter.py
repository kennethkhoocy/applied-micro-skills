"""Style-aware pincite insertion into formatted citation strings.

The LLM never touches these strings: pages come from quote matching
(quotes.py) and the mechanics here are pure string surgery, unit-tested
per style. extract_pincite() is the exact inverse of format_pincite()
and is what Phase 6 uses to carry pages into Id./supra forms.

Both halves agree on which numbers a citation's pages can be at all
(_reads_as_a_page): a run introduced by a section, article, clause,
paragraph or volume marker is none of them, however exactly it fits the
shape of a pincite, and neither half will read or write one there.

Rules are keyed by (style, work type) — article (the default, working
papers included), book, chapter, case. A pair with no rule is
unsupported: format_pincite returns None and the caller reports
format-failed rather than guessing an insertion point.

Pinpoints come in two units. Pages are the default. Commonwealth
judgments pinpoint by PARAGRAPH instead (case_pages.build_para_map marks
those maps "unit": "para"), which renders bracketed and unelided —
"[14]", "[14]–[16]" — and trails the whole citation, since a neutral
cite such as "[2007] SGCA 37" has no reporter start page to hang a
pincite off.
"""
import re

_YEAR_PAT = re.compile(r"(\d{1,4})(\s*\((?:18|19|20)\d{2}\))")
# A year parenthetical that may carry more than the year: "(3d ed. 2010)".
_PAREN_YEAR_PAT = re.compile(r"(\s*)\([^()]*(?:18|19|20)\d{2}[^()]*\)")
# five-digit pages are real (90 Fed. Reg. 26,185) and Bluebook prints them
# with commas, so a page number is a comma-grouped run or up to five digits
_NUM_SRC = r"\d{1,3}(?:,\d{3})+|\d{1,5}"
_NUM_PAT = re.compile(_NUM_SRC)

# An article-numbered journal (Elsevier, PLOS, eLife, Nature's online-only
# titles) prints an ARTICLE NUMBER where a journal cite normally prints the
# article's first folio: "146 \textsc{J.\ Fin.\ Econ.}\ 103754 (2023)", whose
# real folios are 1-20. Such an article is paginated 1..n in its own PDF, so
# its pages come from that pagination and the citation reads "103754, at 6" —
# the article number keeps the slot and the "at" is what tells the page apart
# from it. Without the "at", "103754, 6" reads as page 6 of volume 146.
#
# WIDTH IS ONLY A SUSPICION. A number past the widest real folio is a
# CANDIDATE and nothing more: "8 \textsc{IEEE Access}\ 126951 (2020)" is a
# genuine six-digit first folio (the article runs 126951-126964), and reading
# its width as a verdict turned an ordinary consecutively paginated citation
# into an article-numbered one and suppressed its CrossRef page range
# (r13-M2). What settles the question is EVIDENCE, and it is settled outside
# this module: explicit metadata (a citation record's or CrossRef's own
# article-number field) at any width, or else the page map, which tries the
# ordinary anchored map first and reports an article number only when the
# number is nowhere in the artifact's folios. Everything here keys off that
# settled status, never off the number's size at format time.
ARTICLE_NUMBER_MIN = 100000

# An eLocator is the OTHER shape a self-numbered journal prints in the page
# slot: PLOS's "e0241292", eLife's "e64909", a preprint server's "E123". Its
# letters are what make it evidence rather than suspicion — a printed folio is
# a number, so a slot that is not one cannot be a first folio, whatever its
# width. Bounded to a leading letter run, one digit, and alphanumerics after,
# so an ordinary word in the slot ("at", "art") matches nothing.
ELOCATOR_SRC = r"[A-Za-z]{1,3}\d[A-Za-z0-9]*"
_ELOCATOR_PAT = re.compile(ELOCATOR_SRC + r"\Z")
ELOCATOR_MAX_LEN = 24


def is_article_number(value) -> bool:
    """Whether a number in a journal cite's page slot is WIDE ENOUGH to be an
    article-number candidate — past the widest folio a journal prints.

    A candidate is a question, not an answer: collect records one and the
    page map settles it against the artifact. Nothing formats or canonicalizes
    on the strength of this test, where the citation string is all there is
    and a hand-written pincite would be indistinguishable from the apparatus
    it hangs off.
    """
    return (isinstance(value, int) and not isinstance(value, bool)
            and value >= ARTICLE_NUMBER_MIN)


def settled_article_number(value):
    """The article number a WORK RECORD settles, normalized, or None.

    THE reader every stage shares, so no two of them can disagree about what
    a field means: a value one accepted and another rejected settled the page
    slot for the code that empties start_page while the formatter went on
    writing an ordinary pincite, which silently cost a valid CrossRef range
    (r13 MINOR). Two shapes are witnesses and nothing else is — a positive
    int (Elsevier's 103754, Nature's 16724) and an eLocator string (PLOS's
    "e0241292"). A run of digits written as a STRING is not one: works.json
    is written from `article_number_from_metadata`, which turns every numeric
    form into an int, so a digit string in the field is a hand edit whose
    intent nothing here can read, and guessing at it is what "clears a valid
    range silently" means.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        s = value.strip()
        if s and not s.isdigit() and len(s) <= ELOCATOR_MAX_LEN \
                and _ELOCATOR_PAT.match(s):
            return s
    return None


def article_number_from_metadata(value):
    """The article number a piece of RAW METADATA names, normalized, or None.

    The writer's side of `settled_article_number`: a citation record's field,
    CrossRef's, a spreadsheet cell. Those arrive in whatever type their
    source used — a numeric cell reads back as an int or a float, a
    text-formatted one as a run of digits — so every numeric form is
    normalized to the int the work record stores, and an eLocator keeps its
    letters. Anything else is no article number, and the caller reports it
    rather than storing it.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        value = int(value) if value.is_integer() else None
    elif isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    return settled_article_number(value)
# What joins the two halves of a page range. READING accepts all three forms a
# manuscript uses \u2014 a plain hyphen, the LaTeX "--", an en dash \u2014 while WRITING
# stays canonical: _elide and format_pages emit "--" and nothing here changes
# that. Reading a narrower set than the module can write a pincite after is
# silent non-idempotent corruption: "at 115-120" took its pincite ("at
# 115-120, 122") but _PAGES stopped at "115", so extraction returned None on
# the module's own output and a rerun appended the page again ("..., 122,
# 123") (r2-12). "--" leads the alternation so a LaTeX dash is consumed whole.
_DASH = r"(?:--|[-\u2013])"
# both ends comma-grouped too: "26,185--26,190" must match WHOLE, or the
# after_range mode splices its pincite mid-number ("26,185--26, p. X,190" \u2014 r1-M8)
_RANGE_PAT = re.compile(rf"(?:{_NUM_SRC}){_DASH}(?:{_NUM_SRC})")
_PAGES = rf"(?:{_NUM_SRC})(?:{_DASH}(?:{_NUM_SRC}))?"
_IS_RANGE_PAT = re.compile(rf"\d\s*{_DASH}\s*\d")

# A trailing DOI/URL is never an insertion anchor. APA citations end in one,
# and a DOI such as "s11142-011-9160-9" is full of digit-hyphen-digit runs
# that _RANGE_PAT would otherwise read as a page range; the last-number modes
# would anchor inside it just as readily. The tail is held back from every
# search and re-appended untouched. Bare forms count: "doi:10.1000/182" and
# "www.jstor.org/stable/1372645" carry the same digits without a scheme.
# Case-insensitive because manuscripts write "DOI:10.1000/182" and "HTTPS://"
# as readily as the lowercase forms, and a tail that is not recognized is a
# tail that stays corruptible.
_URL_TAIL_PAT = re.compile(
    r"(?:\s+|^)(?:\\url\{|[<(])?(?:https?://|doi:\s*10\.|www\.)\S*\s*$",
    re.IGNORECASE,
)

# Numbers a pincite may be appended to end the citation's own apparatus:
# "... 101" before an editor parenthetical, say. Used to keep the chapter rule
# declining when there is no start page to hang the pincite off.
_NUM_END_PAT = re.compile(r"\d\s*$")

# Trailing sentence punctuation, which an end-appended pinpoint goes ahead of.
_TERMINAL_PUNCT_PAT = re.compile(r"[.,;:]*\s*$")

# mode: where the pincite goes. sep: what joins it to the start page,
# sep_range (optional): the same for a multi-page pincite, where APA wants
# "pp." in place of "p.".
STYLE_RULES = {
    "bluebook": {"mode": "before_year", "sep": ", ", "elide": True},
    # chicago notes puts the volume before the (year) — "42 (1992): 557" —
    # so before_year would pincite the volume; the start page is the LAST number.
    "chicago": {"mode": "after_last_number", "sep": ", ", "elide": True},
    "oscola": {"mode": "after_last_number", "sep": ", ", "elide": True},
    "mcgill": {"mode": "after_last_number", "sep": " at ", "elide": True},
    "apa": {"mode": "after_range", "sep": ", p. ", "sep_range": ", pp. ",
            "elide": False},
}

# Non-article rules, keyed by (style, work type). Missing pair = unsupported.
WORK_TYPE_RULES = {
    # A pincited case reads like a pincited article — "410 U.S. 113, 116
    # (1973)" — but its year parenthetical usually carries the court
    # ("(Del. 1986)"), which the article rule's bare-year anchor misses
    # (live 2026-08-30: the pincite landed INSIDE "(Del. 1986, 182)");
    # the paren-year anchor accepts both.
    ("bluebook", "case"): {"mode": "before_paren_year", "sep": ", ",
                           "elide": True},
    # A book has no start page to hang the pincite off, so the pages go
    # straight before the year parenthetical: "... Private Property} 119 (1932)".
    ("bluebook", "book"): {"mode": "before_paren_year", "sep": " ", "elide": True},
    # A chapter carries its own start page before the year ("in \textsc{...}
    # 101 (2010)"), but that parenthetical often carries the editor too
    # ("(A. Editor ed., 2010)"), which a bare-year anchor misses. The paren-year
    # anchor accepts both and lands in the same place on a bare year; with no
    # start page in front of it there is nothing to pincite, so
    # require_number_before declines rather than pincite the title.
    ("bluebook", "chapter"): {"mode": "before_paren_year", "sep": ", ",
                              "elide": True, "require_number_before": True},
}

# Paragraph-unit rules, keyed the same way. A pair listed here overrides its
# page rule when the caller passes unit="para"; every other pair ignores the
# unit for now and pincites exactly as it does for pages.
PARA_RULES = {
    # "\textit{Kwek Kee Seng v Chua Say Tiong} [2007] SGCA 37 at [14]".
    ("bluebook", "case"): {"mode": "at_end", "sep": " at ", "elide": False},
}

# A separator that already names what follows it as a pinpoint: McGill's
# " at ", APA's ", p. "/", pp. ". A rule joined by one of these needs no
# adaptation for an article number, because the reader is told which of the
# two numbers is the page either way.
_PINPOINT_SEP_PAT = re.compile(r"(?:\bat|\bpp?\.)\s*$", re.IGNORECASE)


def _article_number_rule(rule: dict | None) -> dict | None:
    """`rule`, adapted for a citation whose page slot holds an ARTICLE NUMBER.

    Only the separator moves. Where a style joins the pincite to the start
    page with a bare comma — Bluebook's "557, 568", Chicago's and OSCOLA's
    ": 557, 568" — that comma reads as "and also at", which is exactly wrong
    after an article number: "146 \\textsc{J.\\ Fin.\\ Econ.}\\ 103754, 6
    (2023)" says page 6 of volume 146. Bluebook writes such a pincite with
    "at" ("103754, at 6"), and the same reasoning applies to every style
    whose separator carries no pinpoint token of its own; McGill and APA
    already name theirs and keep it.

    The MODE is untouched, so the offset the pincite is written at is the
    one the style always used — which is why insertion_offset need not know
    about article numbers, and collect can ask it before it knows.
    """
    if rule is None:
        return None
    # the marker travels with the rule: _format_with_rule uses it to tell an
    # article number apart from a start page that contradicts a self-numbered
    # copy, a test no article number can pass or should have to
    out = dict(rule, article_number=True)
    if not _PINPOINT_SEP_PAT.search(rule["sep"]):
        out["sep"] = ", at "
        if out.get("sep_range"):
            out["sep_range"] = ", at "
    return out


def _designator_rule(rule: dict | None, style_id: str) -> dict | None:
    """`rule`, marked to accept an ARTICLE DESIGNATOR as its anchor — only
    where the style's slot grammar reads the designator back. Bluebook's
    does (_ARTNUM_SLOT); Chicago's and OSCOLA's do not, and an anchor the
    read-back cannot see is a pincite a rerun double-inserts and Phase 6
    cannot strip (r14r1B-M2), so those styles decline loudly instead."""
    if rule is None:
        return None
    return dict(rule, designator=True) if style_id == "bluebook" else rule


# A short-form reference back to an earlier footnote: "\textit{supra} note
# 25", plain "supra note 25". Whatever the work's type, its pincite hangs off
# the note number as ", at 522" — the "at" is what tells the page apart from
# the note number — so this SHAPE overrides the (style, work type) rule
# entirely. The generic modes must never touch it: before_year's last-number
# fallback anchors ON the note number and wrote "supra note 1, 477" (live
# 2026-08-30), a form no Bluebook reader parses and strip_pincite cannot
# round-trip. Styles other than Bluebook have no "supra note" convention, so
# a supra-shaped citation under them is format-failed rather than guessed.
_SUPRA_NOTE_PAT = re.compile(r"(?:^|(?<=[\s(\[{~,;]))supra\}?\s+note\s+\d{1,4}")
_SUPRA_RULE = {"mode": "after_supra_note", "sep": ", at ", "elide": True}


def _is_supra_form(text: str) -> bool:
    """The citation IS a supra short form — it carries a supra-note reference
    and no year-bearing parenthetical of its own (a supra form never repeats
    the year). A part carrying BOTH is two citations the collector could not
    split ("Blair \\& Stout, ... 247 (1999) ... Hansmann \\& Kraakman,
    \\textit{supra} note 7." — live 2026-08-30, fn32): the supra reference in
    it is somebody else's citation, not this one's page apparatus."""
    return (_SUPRA_NOTE_PAT.search(text) is not None
            and _PAREN_YEAR_PAT.search(text) is None)


def _shape_rule(style_id: str, head: str, work_type: str,
                unit: str = "page", for_insert: bool = False,
                article_numbered: bool = False) -> dict | None:
    """The rule for this citation, shape overrides included.

    On the mixed shape (supra reference AND a year-bearing citation in one
    part) insertion declines — where the pincite belongs is a guess between
    two citations — while strip/extract keep reading the year-anchored
    apparatus exactly as the (style, work type) rule always did, so the
    canonical form of such a part is unchanged by the supra machinery.

    `article_numbered` says the caller's WORK RECORD holds an article number
    where a first folio would be, and adapts the page rule accordingly. It
    reaches only the (style, work type) rule: a supra short form already
    hangs its pages off ", at " and pincites an article-numbered work exactly
    as it pincites any other, and the working-paper shape carries no page
    apparatus for an article number to occupy.
    """
    if for_insert and citation_heads(head) > 1:
        # Two citations in one `;` part (sentence-separated: "Novick, ...
        # (2020) (disputing ...). Second, ... See Rock, ... 1009 (1997)" —
        # live 2026-08-30, fn47/fn141): every mode anchors on the LAST
        # depth-zero year/supra, so the page would land on whichever
        # citation comes last, not the target's. Declined; strip/extract are
        # untouched so the part's canonical form does not move.
        return None
    def typed() -> dict | None:
        rule = _rule(style_id, work_type, unit)
        if article_numbered and work_type == "article" and unit == "page":
            return _designator_rule(_article_number_rule(rule), style_id)
        return rule

    if _SUPRA_NOTE_PAT.search(head):
        if not _is_supra_form(head):
            return None if for_insert else typed()
        return _SUPRA_RULE if style_id == "bluebook" else None
    if (style_id == "bluebook" and work_type == "article" and unit == "page"
            and _is_unpaginated_form(head)):
        # Bluebook only: OSCOLA's "Title (1992) 42 Duke LJ 557" also puts a
        # year parenthetical right after the title, and its own rule reads it
        return _WP_RULE
    return typed()


# A working paper, unpublished manuscript or report is cited with no page
# apparatus at all — "\textit{Title} (Working Paper, 2025), https://ssrn...",
# "\textit{Title} (Oct.\ 21, 2009) (unpublished manuscript)" — so the article
# rule finds no "N (year)" anchor and its last-number fallback lands on
# whatever digits come last: the SSRN id, a filename (live 2026-08-30, ten
# footnotes). Bluebook 17.2.3 hangs such a pincite off the title, exactly as
# the book shape does ("Title 3 (Working Paper, 2025)"), anchored on the
# FIRST year-bearing parenthetical after the title so a later explanatory
# parenthetical that happens to mention a year cannot pull it rightwards.
_WP_RULE = {"mode": "before_paren_year", "sep": " ", "elide": True, "first": True}
_AFTER_TITLE_PAREN_YEAR = re.compile(
    rf"\s*(?:{_PAGES})?\s*\([^()]*(?:18|19|20)\d{{2}}[^()]*\)")

# Any PREFIX of the page run this shape's own rule inserts, up to the number a
# candidate "N (year)" anchored on: the leading space, as much of the run as
# precedes that number, and the comma or dash that joins the two halves of a
# comma-grouped page or a range ("} 3--5 (2012)" leaves " 3--" in front of the
# 5; "} 26,185 (2012)" leaves " 26," in front of the 185).
_INSERTED_PAGE_PREFIX = re.compile(
    rf"\s*(?:{_PAGES})?[,\s]*{_DASH}?\s*")

# The article designator a journal slot can print its article number under:
# "art.\\ 8", "Art. 12", "art.~8", "art.8". The GAP between the designator and
# its number is one grammar for the anchor test here and the read-back slot
# below (_ARTNUM_SLOT), so whatever spacing the insertion accepts the
# extraction reads (r14r1B-M1). Only an article-numbered Bluebook work reads
# the designator as its anchor.
_DESIGNATOR_SRC = r"[Aa]rts?\.(?:\\?[\s~])*"
_ARTICLE_DESIGNATOR_PAT = re.compile(
    r"(?:^|[\s(\[{~,;])" + _DESIGNATOR_SRC + r"\d[\d,]*\s*$")


def _is_unpaginated_form(text: str) -> bool:
    """The title is followed directly by a year-bearing parenthetical (an
    already-inserted page allowed in between) and the citation carries no
    depth-zero "N (year)" of its own.

    A "N (year)" whose number sits IMMEDIATELY after the title region is not
    the citation's own apparatus — it is the page this shape's rule inserts
    ("Title} 3 (2012)"), and reading it as apparatus flipped the pincited
    string out of this shape, so extraction stopped finding the page it had
    just written and a rerun double-inserted (r1-M10).

    That exclusion has to cover the whole page run, not just a scalar page
    (r2-10). _YEAR_PAT anchors on the run's LAST number, so a range or a
    comma-grouped page leaves the rest of the run in front of it — " 3--" of
    "} 3--5 (2012)", " 26," of "} 26,185 (2012)" — which is still nothing but
    the page this shape wrote. Any OTHER content between the title and the
    number is a genuine page apparatus ("42 \\textsc{Duke L.J.}\\ 557
    (1992)") and takes the citation out of this shape, as it always did."""
    end = _title_region_end(text)
    if end is None:
        return False
    for m in _depth0_matches(_YEAR_PAT, text, _paren_depths(text)):
        if not _INSERTED_PAGE_PREFIX.fullmatch(text[end:m.start(1)]):
            return False
    return _AFTER_TITLE_PAREN_YEAR.match(text, end) is not None


def citation_heads(head: str) -> int:
    """How many citations a part carries: its depth-zero year parentheticals
    that follow a number ("80 (2020)", "101 (A. Editor ed., 2010)" — a bare
    "Jones (2001)" cross-reference carries no page apparatus and is not one)
    plus its depth-zero supra-note references. One is a citation; more is a
    part the collector could not split, where an insertion is a guess."""
    depths = _paren_depths(head)
    years = [m for m in _depth0_matches(_PAREN_YEAR_PAT, head, depths)
             if _NUM_END_PAT.search(head[: m.start(1)])]
    return len(years) + len(_depth0_matches(_SUPRA_NOTE_PAT, head, depths))


def _rule(style_id: str, work_type: str, unit: str = "page") -> dict | None:
    """Rule for this pair, or None when the combination is unsupported."""
    if unit == "para":
        para = PARA_RULES.get((style_id, work_type))
        if para is not None:
            return para
    if work_type == "article":
        return STYLE_RULES[style_id]  # unknown style still raises, as in v1
    return WORK_TYPE_RULES.get((style_id, work_type))


def _elide(a: int, b: int) -> str:
    sa, sb = str(a), str(b)
    if len(sa) == len(sb) and len(sa) > 2 and sa[:-2] == sb[:-2]:
        return f"{sa}--{sb[-2:]}"
    return f"{sa}--{sb}"


def format_pages(style_id: str, pages: list[int], unit: str = "page") -> str:
    pages = sorted(set(pages))
    if unit == "para":
        # Paragraph pinpoints are bracketed and never elided, in every style:
        # "[14]", "[14]–[16]".
        if len(pages) == 1:
            return f"[{pages[0]}]"
        return f"[{pages[0]}]–[{pages[-1]}]"
    def _group(s: str) -> str:
        # Bluebook prints five-digit pages with commas ("90 Fed. Reg.
        # 26,185, 26,186"); other styles and shorter pages stay bare
        if style_id != "bluebook":
            return s
        return re.sub(r"\d{5,}", lambda m: f"{int(m.group(0)):,}", s)
    if len(pages) == 1:
        return _group(str(pages[0]))
    a, b = pages[0], pages[-1]
    if STYLE_RULES[style_id]["elide"]:
        return _group(_elide(a, b))
    return _group(f"{a}--{b}")


# --- provenance: which numbers are the citation's page apparatus -----------

# Walked leftwards from a candidate anchor: the digits themselves, a dashed or
# elided range, a comma-separated list of either, and the spacing that joins
# the run to whatever introduces it (plain, "~", LaTeX "\ "). The list has to
# be crossed whole: in "\S\S 1983, 1985" it is the "\S\S" in front of 1983,
# not the comma in the middle, that says what these numbers are.
_NUM_RUN_PAT = re.compile(r"(?:\d|[,\s~]|[-\u2013\u2014]|\\[ ,;])*$")

# LaTeX spacing left dangling once the run is taken off ("vol.\ 2" cuts at
# "vol.\"), so the marker in front of it is still recognizable.
_SPACING_TAIL_PAT = re.compile(r"[\s~\\]*$")

# Tokens whose number is a section, article, clause, paragraph, volume or
# issue rather than a page. A statute cite carries the exact shape of a
# pincited article ("42 U.S.C. \S\S 1983, 1985 (2018)" against "42
# \textsc{Duke L.J.}\ 557, 568 (1992)") and "vol.\ 2 (1992)" the shape of a
# pincited book, so byte-level reversibility alone would elide 1985 or 2 as
# "the page this pass wrote": the edit that changed a section number would
# then leave the context hash untouched, and the read-back would publish that
# section as the target work's page (r5-M1).
#
# Bare "s"/"ss"/"cl." are matched in lower case only, and every bare token
# needs a non-letter in front of it: "410 U.S. 113" and a journal's "Harv.
# Bus. Rev." both end in a letter-plus-period that would otherwise read as a
# section marker. "ch." is deliberately absent — "[1990] Ch. 623" is a law
# report whose number IS a page.
_BOUND = r"(?:^|(?<=[\s(\[{~,;]))"
_NOT_A_PAGE_PAT = re.compile(
    r"(?:"
    r"(?:\\S|\\P|\u00a7|\u00b6)+"                 # \S, \S\S, \P, §, §§, ¶
    r"|U\.\s*S\.\s*C\.(?:\s*[AS]\.)?"             # U.S.C., U.S.C.A., U.S.C.S.
    r"|C\.\s*F\.\s*R\."
    r"|" + _BOUND + r"(?:[Vv]ols?|[Nn]os?|[Aa]rts?|[Ss]ecs?|[Pp]aras?)\."
    r"|" + _BOUND + r"(?:cls?|ss?)\.?"
    r"|" + _BOUND + r"[Nn]otes?"        # "supra note 25", "supra notes 3, 5"
    # "tbl.\ L.224", "fig. A.3": a table/figure designator, with or without
    # its letter prefix, numbers a table — the live run wrote "tbl.\ L.224,
    # 132" (2026-08-30, fn298) before this alternative existed
    r"|" + _BOUND + r"(?:[Tt]bls?|[Ff]igs?|[Aa]pps?)\.(?:[\s~\\]*[A-Z]\.?)?"
    r")$"
)

# A number that sits inside a URL or DOI token is that token's own digits —
# an SSRN abstract id, a filename — never a page: the live run anchored ten
# working-paper pincites on "abstract=6784058" and one inside a filename
# (2026-08-30, fn16/fn223) because the URL was not at the tail.
_URL_TOKEN_PAT = re.compile(
    r"^(?:\\url\{|[<(\[])?(?:https?://|www\.|doi:\s*10\.|10\.\d{4,}/)",
    re.IGNORECASE,
)

# An explicit page or pinpoint token in front of the number is provenance on
# its own: APA writes ", p. 568" and McGill " at 568", and both keep meaning
# a page when a volume happens to sit in front of them ("vol.\ 2, pp. 568").
_PAGE_TOKEN_PAT = re.compile(r"(?:^|[\s(\[])(?:at|pp?\.)\s*$", re.IGNORECASE)

# The citation's title, as the placer writes it. A pincite always follows it.
_TITLE_CMD_PAT = re.compile(r"\\(?:textit|textsc|emph)\s*\{")
# What follows a small-caps AUTHOR group rather than a title: a comma and the
# title command — the institutional-author form of a report or a book,
# "\textsc{U.S.\ Dep't of the Treasury}, \textit{Foreign Portfolio Holdings
# of U.S.\ Securities} (2025)". Read as the title, the author group left the
# real title between "the title" and the year parenthetical, so the shape
# that hangs a pincite off the title never saw it (live fn129, r14).
_AUTHOR_LEAD_PAT = re.compile(r"\s*,\s*\\(?:textit|textsc|emph)\s*\{")


def _opens_citation(lead: str) -> bool:
    """Whether `lead` — the text before a candidate author group — holds
    nothing but a signal: empty, "See", "see also", "\\textit{cf.}\\", with
    the punctuation and spacing around it. A volume, a name or any other
    apparatus in front of the group means the group is not the author."""
    bare = re.sub(r"\\(?:textit|emph)\s*\{([^{}]*)\}", r"\1", lead)
    # commas and spacing go; a period stays, because "cf." and "e.g." carry
    # theirs, and _SIGNAL_PAT wants them
    bare = bare.replace("\\", " ").strip(" \t\r\n,;:~")
    return not bare or _SIGNAL_PAT.fullmatch(bare) is not None


def _title_region_end(text: str) -> int | None:
    """Offset just past the first \\textit/\\textsc/\\emph{...} group, or None.

    None means the citation carries no title command — a bare "410 U.S. 113
    (1973)", a hand-written book cite — and nothing here constrains it.
    """
    pos = 0
    while True:
        m = _TITLE_CMD_PAT.search(text, pos)
        if not m:
            return None
        depth, end = 1, None
        for i in range(m.end(), len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end is None:
            return None               # unbalanced: no title region to speak of
        # an italicized signal ("\textit{cf.}\ Luigi Zingales, \textit{How
        # to ...}") is not the title: skip it and read the next command (live
        # 2026-08-30, fn210 — the working-paper shape never saw the title)
        if _SIGNAL_PAT.fullmatch(text[m.end():end - 1].strip()):
            pos = end
            continue
        # nor is a small-caps author group that a title command follows
        # ("\\textsc{Author}, \\textit{Title}"). An author OPENS the citation:
        # nothing but a signal may stand before the group, so a volume-led
        # "42 \\textsc{Law Review}, \\textit{Symposium Issue} 557 (2025)" keeps
        # its small-caps group as the title region and its ordinary
        # placement (r14r1B-M3). A book whose author and title share ONE
        # small-caps group ("\\textsc{Berle \\& Means, The Modern Corporation}
        # (1932)") is followed by no title command and is read as before.
        if m.group(0).startswith("\\textsc") and _AUTHOR_LEAD_PAT.match(text, end) \
                and _opens_citation(text[:m.start()]):
            pos = end
            continue
        return end


_SIGNAL_PAT = re.compile(
    r"(?:see|see also|see generally|see,? e\.g\.,?|but see|but cf\.|cf\.|e\.g\.,?|"
    r"accord|contra|compare|with|id\.|ibid\.?|supra|infra)",
    re.IGNORECASE,
)


def _reads_as_a_page(text: str, run_end: int,
                     page_start: int | None = None) -> bool:
    """Whether the number run ending at `run_end` is the citation's own pages.

    Both halves of the module ask this — extraction of the run a pattern
    matched, insertion of the anchor a pincite would be spliced onto — so a
    number the one refuses to read as a page is a number the other refuses to
    write one after, and format/extract stay each other's inverse.

    Two cheap tests settle it. What introduces the run: a section, article,
    clause, paragraph or volume marker in front of it means the number counts
    something other than pages. And where the run sits: a pincite follows the
    citation's title, so a number in front of the title command is not one.
    `page_start`, where the caller has it, is the offset of the pincite group
    itself, which is what an explicit "p."/"at" token would sit against.
    """
    token_at = run_end if page_start is None else page_start
    if _PAGE_TOKEN_PAT.search(text[:token_at]):
        return True
    run = _NUM_RUN_PAT.search(text[:run_end])
    if _NOT_A_PAGE_PAT.search(_SPACING_TAIL_PAT.sub("", text[:run.start()])):
        return False
    # a run opening right after "digit." is a decimal's fractional part —
    # an exhibit or item number ("item 1.01 \& ex. 3.1"), never a page
    # (r2 ledger: the live run spliced ", 7" onto an 8-K's "ex. 3.1")
    if re.search(r"\d\.$", text[:run.start()]):
        return False
    tok_start = max(text.rfind(ws, 0, run.start()) for ws in " \t\n") + 1
    if _URL_TOKEN_PAT.match(text[tok_start:run.start()]):
        return False
    title_end = _title_region_end(text)
    return title_end is None or run.start() >= title_end


def _last_page_match(pattern: re.Pattern, raw: str) -> re.Match | None:
    """The last match whose number reads as the citation's page apparatus.

    At parenthesis depth zero only: every insertion mode writes the pincite
    outside the citation's parentheticals, so a page group inside one is a
    NESTED citation's ("(citing B, ..., art. 8, at 28 (2025))"), and taking
    the last match wherever it sat handed the outer work that page — the
    read-back then failed to see its own ", at 6", the strip left it, and the
    canonical form moved (r14r3B-M6; the ordinary Bluebook shape misread a
    nested "1, 5 (2019)" the same way).
    """
    depths = _paren_depths(raw)
    # relative to the citation's BASE depth — the least depth any character
    # outside the parentheses themselves sits at — so a citation an author
    # wrapped whole in parentheses still reads its own pincite (r14r4B-M7)
    # while a citation nested inside another's parenthetical does not
    base = min((d for ch, d in zip(raw, depths) if ch not in "() \t\r\n"),
               default=0)
    m = None
    for m_ in pattern.finditer(raw):
        if depths[m_.start(1)] != base:
            continue
        # a match that opens with the explicit page token carries its own
        # provenance; the number-run heuristics look BEHIND the match and
        # on the issue-paginated form ("..., no.\\ 1, 2020, at 115, 122")
        # land on the issue/date apparatus, where "no." vetoes the real
        # pincite (live fn98, 2026-09-01)
        if (m_.group(0).lstrip().lower().startswith(("at ", "p. ", "pp. "))
                or _reads_as_a_page(raw, m_.start(), m_.start(1))):
            m = m_
    return m


def _matched_paren_spans(s: str) -> list[tuple[int, int]]:
    """(open, close) offsets of every balanced (...) pair in `s`.

    An unmatched bracket contributes no span, so a stray "(" neither opens a
    group nor swallows the pairs that follow it.
    """
    spans: list[tuple[int, int]] = []
    stack: list[int] = []
    for i, ch in enumerate(s):
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            spans.append((stack.pop(), i))
    return spans


def _split_url_tail(raw: str) -> tuple[str, str]:
    """(searchable region, trailing DOI/URL). The tail is never an anchor.

    A citation may end in more than one such token ("... 557. doi:10.1/2
    https://example.org"), so the split repeats until the head no longer ends
    in one. head + tail is always the input, byte for byte.

    The cut never lands inside a balanced parenthetical. OSCOLA puts the URL
    inside an access parenthetical — "... 557 (accessed 30 August 2026,
    https://example.org/x)." — and cutting at the URL would leave the head
    holding an unmatched "(", which _paren_depths ignores; the access year then
    reads as a depth-zero anchor and the pincite lands on it ("... 2026, 568,
    https://..."). When the cut falls within a group the WHOLE outermost group
    moves to the tail instead, so it survives byte for byte and the anchor
    search sees only the citation's own apparatus in front of it. The head is
    therefore never less balanced than `raw` itself.
    """
    spans = _matched_paren_spans(raw)
    head, tail = raw, ""
    while True:
        m = _URL_TAIL_PAT.search(head)
        # a URL that only annotations follow ("..., art.\\ 8, https://doi.org/x
        # (arguing the point)") ends the citation's apparatus just as a
        # trailing one does; left in the head, its digits were the last
        # depth-zero number and the anchor fell on them (r14)
        cut = m.start() if m else _url_before_annotations(head)
        if cut is None:
            return head, tail
        # head is always a prefix of raw, so raw's offsets index it directly.
        enclosing = [a for a, b in spans if a < cut <= b]
        if enclosing:
            cut = min(enclosing)  # outermost group containing the cut
        head, tail = head[:cut], head[cut:] + tail


_URL_TOKEN_START_PAT = re.compile(
    r"(?:\s+|^)(?:\\url\{|[<(])?(?:https?://|doi:\s*10\.|www\.)\S*",
    re.IGNORECASE,
)


def _url_before_annotations(head: str) -> int | None:
    """Start of the last URL token in `head` at parenthesis depth zero that
    nothing but annotations follow — balanced groups and their punctuation —
    or None.

    Depth zero only: a URL inside a parenthetical ("557 (2025,
    https://x.test/1) (arguing)") belongs to that group, and moving the
    group to the tail took the year the ordinary Bluebook read-back anchors
    on with it — the pincite was written and then could not be read
    (r14r2B-M5). Such a URL is left to the trailing-URL rule, which cuts
    only where the citation ends in it."""
    spans = _matched_paren_spans(head)
    for m in reversed(list(_URL_TOKEN_START_PAT.finditer(head))):
        if any(a <= m.start() < b for a, b in spans):
            continue
        rest = head[m.end():]
        if rest.strip() and _only_annotations_after(rest):
            return m.start()
    return None


def _paren_depths(head: str) -> list[int]:
    """depth[i] = how many matched (...) groups enclose offset i.

    A group's own opening paren sits at the depth outside it, so a match that
    begins at (or just before) "(1932)" reads as depth zero while everything
    within the group reads deeper. Unmatched parens are ignored, so a stray
    bracket cannot drag the rest of the citation to depth one. That tolerance
    is only safe because _split_url_tail never breaks a balanced group: any
    unmatched bracket here came in with the manuscript's own citation.
    """
    delta = [0] * (len(head) + 1)
    stack: list[int] = []
    for i, ch in enumerate(head):
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            delta[stack.pop() + 1] += 1
            delta[i + 1] -= 1
    depths, cur = [], 0
    for i in range(len(head)):
        cur += delta[i]
        depths.append(cur)
    return depths


def _depth0_matches(pattern: re.Pattern, head: str,
                    depths: list[int]) -> list[re.Match]:
    """Every match that starts outside all of `head`'s parentheticals."""
    return [m for m in pattern.finditer(head) if depths[m.start()] == 0]


def _last_at_depth0(pattern: re.Pattern, head: str,
                    depths: list[int]) -> re.Match | None:
    """The last match starting outside every parenthetical, or None."""
    matches = _depth0_matches(pattern, head, depths)
    return matches[-1] if matches else None


def _strip_trailing_parens(head: str) -> str:
    """`head` with its trailing (...) and [...] groups, and their punctuation,
    peeled off.

    OSCOLA, Chicago and McGill end an unpincited citation at the start page, so
    their extraction patterns are end-anchored; an explanatory parenthetical
    ("(discussing 3 models)") pushes the inserted pincite off that end. Peeling
    the groups the insertion anchors already skipped past puts it back.

    Bracket groups peel on exactly the same terms (r2-9). Bluebook trails a
    citation with a "[hereinafter \\textit{Short Title}]" label, which is an
    annotation like any other — the insertion anchors skip past it as readily
    — and leaving it on hid the module's own end-anchored insertion from
    extraction ("..., at 1, 3 (documenting ...) [hereinafter ...]" — live
    fn91), so a rerun appended the page a second time. A paragraph pinpoint
    is a trailing bracket group too, but extract_pincite tries the untrimmed
    head first and reads it there.
    """
    s = head
    while True:
        t = s.rstrip(" \t\r\n.,;:")
        if not t:
            return s
        close = t[-1]
        opener = {")": "(", "]": "["}.get(close)
        if opener is None:
            return s
        depth, start = 0, None
        for i in range(len(t) - 1, -1, -1):
            if t[i] == close:
                depth += 1
            elif t[i] == opener:
                depth -= 1
                if depth == 0:
                    start = i
                    break
        if start is None:
            return s
        s = t[:start]


# Whatever a trailing annotation is made of: balanced "(...)" and "[...]"
# groups (an explanatory parenthetical, a "[hereinafter ...]" short-form
# label) and the whitespace and sentence punctuation that joins them.
_ANNOT_PUNCT = " \t\r\n.,;:"
_ANNOT_PAIRS = {"(": ")", "[": "]"}


def _only_annotations_after(rest: str) -> bool:
    """`rest` is nothing but trailing annotations.

    What the before_year fallback needs to know about its anchor (r2-7). The
    fallback takes the citation's LAST depth-zero number as its page
    apparatus, which is only true when the apparatus is where a citation puts
    it — at the end, ahead of the annotations. A citation with no page
    apparatus at all ("A, \\textit{T}, 12 \\textsc{J.} (2024)") offers the
    fallback the journal VOLUME instead, and splicing a page onto that writes
    "12, 5 \\textsc{J.} (2024)": corrupt, and unreadable by extract_pincite,
    so a rerun appends the page again. Anything here but annotations — a
    journal name, any other letters — means the anchor is not the apparatus.
    """
    i, n = 0, len(rest)
    while i < n:
        ch = rest[i]
        if ch in _ANNOT_PUNCT:
            i += 1
            continue
        close = _ANNOT_PAIRS.get(ch)
        if close is None:
            return False
        depth, j = 0, i
        while j < n:
            if rest[j] == ch:
                depth += 1
            elif rest[j] == close:
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= n:
            return False              # unbalanced: not a closed annotation
        i = j + 1
    return True


def _insertion_point(head: str, rule: dict) -> int | None:
    """Offset in `head` where the pincite goes, or None when there is none.

    Every number-anchored mode reads only numbers at parenthesis depth zero. A
    digit inside a parenthetical belongs to an annotation, not to the citation's
    page apparatus, and splicing a pincite after it corrupts the sentence:
    "...557 (discussing 3 models)" would become "(discussing 3, 568 models)".
    With no depth-zero anchor the citation is format-failed rather than guessed.

    An anchor _reads_as_a_page rejects is format-failed on the same terms, so
    that a number this module refuses to READ as a page is a number it refuses
    to write one after. The anchor each mode picks is still the one it always
    picked: a rejected anchor is never traded for an earlier number, because a
    mode's last depth-zero candidate is its whole definition of where the
    citation's pages are, and anything before it is a guess. Writing "42
    U.S.C. \\S\\S 1983, 568 (2018)" is the failure this refuses.
    """
    mode = rule["mode"]
    if mode == "at_end":
        # A neutral cite carries no anchor number, so the pinpoint trails the
        # whole citation — ahead of any terminal punctuation, and never on a
        # citation that is nothing but a URL.
        m = _TERMINAL_PUNCT_PAT.search(head)
        return m.start() if head[: m.start()].strip() else None
    depths = _paren_depths(head)
    if mode == "after_supra_note":
        # The anchor is the note number, not a page, and the ", at " separator
        # is what marks the inserted pages as pages — no _reads_as_a_page
        # check applies (it would rightly reject the note number).
        m = _last_at_depth0(_SUPRA_NOTE_PAT, head, depths)
        return m.end() if m else None

    def anchored(pos: int | None) -> int | None:
        """The anchor, or None when its number is not a page (see r5).

        Under the ARTICLE-NUMBER rule the anchor is the article number, not
        a page, and a journal that prints it as a designator — "2015
        \\textsc{Int'l Rev.\\ L.}, no.\\ 2, art.\\ 8" — introduces it with the
        very token _reads_as_a_page refuses (r14). The designator is then
        the slot's own, and the pincite hangs off it as ", at 28" exactly as
        off a bare "103754".
        """
        if pos is None:
            return None
        if rule.get("designator") and _ARTICLE_DESIGNATOR_PAT.search(head[:pos]):
            return pos
        return pos if _reads_as_a_page(head, pos) else None

    if mode == "before_year":
        m = _last_at_depth0(_YEAR_PAT, head, depths)
        if m:
            return anchored(m.end(1))
        if not rule.get("fallback", True):
            return None
        m = _last_at_depth0(_NUM_PAT, head, depths)  # Chicago cite ending ": 557"
        if m is None:
            return None
        # r2-7: the fallback's anchor is the citation's last number, which is
        # its page apparatus only when nothing but annotations follows it. A
        # citation carrying no apparatus at all ends "12 \textsc{J.} (2024)",
        # where the last number is the journal VOLUME; format-failed is the
        # designed outcome there, not "12, 5 \textsc{J.} (2024)".
        if not _only_annotations_after(head[m.end():]):
            return None
        return anchored(m.end())
    if mode == "before_paren_year":
        candidates = _depth0_matches(_PAREN_YEAR_PAT, head, depths)
        if rule.get("require_number_before"):
            # A chapter pincite hangs off the chapter's own start page, so the
            # anchor is the last year parenthetical that actually follows one.
            candidates = [m for m in candidates
                          if _NUM_END_PAT.search(head[: m.start(1)])]
        # insert ahead of the whitespace so "} (1932)" becomes "} 119 (1932)"
        if rule.get("first"):
            # the working-paper shape: the first year parenthetical AFTER the
            # title, not the first in the part — a preceding sibling citation
            # can carry its own "(last visited ...)" (live 2026-08-30, fn102)
            t_end = _title_region_end(head) or 0
            candidates = [m for m in candidates if m.start() >= t_end]
        if not candidates:
            return None
        pick = candidates[0] if rule.get("first") else candidates[-1]
        return anchored(pick.start(1))
    if mode == "after_range":
        m = _last_at_depth0(_RANGE_PAT, head, depths)
        # keep terminal punctuation after the range (e.g. trailing period)
        return anchored(m.end()) if m else None
    m = _last_at_depth0(_NUM_PAT, head, depths)  # after_last_number
    return anchored(m.end()) if m else None


def _format_with_rule(rule: dict, raw: str, pages_str: str,
                      printed_range: tuple[int, int] | None = None) -> str | None:
    head, tail = _split_url_tail(raw)
    pos = _insertion_point(head, rule)
    if pos is None:
        return None
    if printed_range is not None and not rule.get("article_number") \
            and rule["mode"] in (
            "before_year", "after_last_number", "after_range",
            # a chapter/case anchor is the number before the paren-year
            # ("in \textsc{Book} 101 (2010)"), and it contradicts a
            # self-numbered copy exactly as the other modes' anchors do
            # (r1-M7); the book/WP variants end in "}" and pass untouched
            "before_paren_year"):
        # These modes append to the citation's own page apparatus. When the
        # acquired copy is self-numbered (start_page None: a reprint or
        # working-paper stand-in), an anchor outside the map's printed range
        # means the citation paginates a DIFFERENT edition — appending this
        # copy's page would mix two paginations in one cite (live 2026-08-31:
        # "at 32, 6" spliced an SSRN reprint's folio onto the N.Y. Times
        # original's pagination). Letter-prefixed anchors ("e25995") are
        # article IDs, not pages, and carry no pagination to contradict.
        # Only an anchor ABOVE the mapped maximum contradicts: stand-in
        # copies self-number from 1, so a cite-start far past the map's top
        # is another edition's page. An anchor below the range is normal —
        # early pages routinely sit outside a partial folio envelope.
        m = re.search(r"([\d,]*\d)\s*$", head[:pos])
        if m and not re.search(r"[A-Za-z][\d,]*\d\s*$", head[:pos]):
            v = int(m.group(1).replace(",", ""))
            if v > printed_range[1] + 2:
                return None
    sep = rule["sep"]
    if _IS_RANGE_PAT.search(pages_str) and rule.get("sep_range"):
        sep = rule["sep_range"]
    return head[:pos] + sep + pages_str + head[pos:] + tail


def format_pincite(style_id: str, raw: str, pages_str: str,
                   work_type: str = "article", unit: str = "page",
                   printed_range: tuple[int, int] | None = None,
                   article_numbered: bool = False) -> str | None:
    head, _tail = _split_url_tail(raw)
    rule = _shape_rule(style_id, head, work_type, unit, for_insert=True,
                       article_numbered=article_numbered)
    if rule is None:
        return None
    out = _format_with_rule(rule, raw, pages_str, printed_range=printed_range)
    if out is None:
        return None
    # WRITE ONLY WHAT READS BACK. The three operations are inverses by
    # contract — the context hash canonicalizes through strip, Phase 6 reads
    # through extract — and every audit round found one more shape the
    # insertion accepted and the read-back could not see ("vol. 2, no. 3,
    # art. 8": r14r4B-M8). A pincite that would not extract as the pages
    # written, or not strip back to the input, is refused here, loudly, as
    # format-failed; the grammars stay each other's inverse by construction.
    got = extract_pincite(style_id, out, work_type=work_type,
                          article_numbered=article_numbered)
    if got != pages_str or strip_pincite(style_id, out, work_type=work_type,
                                         unit=unit,
                                         article_numbered=article_numbered) != raw:
        return None
    return out


def insertion_offset(style_id: str, raw: str, work_type: str = "article",
                     unit: str = "page", article_numbered: bool = False) -> int | None:
    """The offset in `raw` format_pincite would write at, or None where it
    would decline to write at all.

    collect needs the same answer this module gives, and needs it before it
    authorizes a target: a footnote part can hold a citation this pass cannot
    split, and the modes all anchor on the part's LAST apparatus, so knowing
    WHERE the pincite would go is what says whether it would go into the
    matched work's citation or into the one beside it (r1-M1). Asking here is
    the only way to know it without restating the modes.

    An article number does not move the MODE: _article_number_rule changes
    the separator and never the anchor's position, so for a bare number in
    the slot the offset is the style's own either way. It does move the
    ANCHOR'S ACCEPTANCE where the slot prints an article designator ("art.\\
    8"), which only the article-number rule reads as an anchor (r14); collect
    therefore passes what its own record already says — an explicit article
    number from the citation record — and asks with `article_numbered`.
    """
    head, _tail = _split_url_tail(raw)
    rule = _shape_rule(style_id, head, work_type, unit, for_insert=True,
                       article_numbered=article_numbered)
    if rule is None:
        return None
    return _insertion_point(head, rule)


# End of an end-anchored citation: whatever sentence punctuation the manuscript
# put after the pincite, including the comma that precedes a bare DOI tail.
_END = r"\s*[.,;:]*\s*$"

_EXTRACT = {
    # the year parenthetical may open with more than the year ("(June 20,
    # 2025)"), and a pincite invisible to extraction is re-inserted on rerun.
    # The second bluebook pattern reads the before_year mode's LAST-NUMBER
    # fallback insertion: a citation with no "N (year)" anchor ("..., no.\ 1
    # (May 2012), at 1") takes its pincite after the final number, and the
    # year-lookahead pattern cannot see that end-anchored "at 1, 3" (r1-M9).
    # "at" is required so a trailing date ("Jan. 15, 2020") never reads as one.
    "bluebook": (re.compile(r"\d{1,4}, (" + _PAGES + r")(?=\s*\([^()]*(?:18|19|20)\d{2})"),
                 re.compile(r"\bat (?:" + _PAGES + r"), (" + _PAGES + r")" + _END)),
    "chicago": (re.compile(r"\d{1,4}, (" + _PAGES + r")" + _END),),
    "oscola": (re.compile(r"\d{1,4}, (" + _PAGES + r")" + _END),),
    "mcgill": (re.compile(r" at (" + _PAGES + r")" + _END),),
    "apa": (re.compile(r", pp?\. (" + _PAGES + r")"),),
}

# WHERE an article number stands: the JOURNAL SLOT of a full citation — the
# volume, the journal's name, then the number. Bluebook small-caps the name
# ("146 \textsc{J.\ Fin.\ Econ.}\ 103754"), Chicago puts the number after the
# year-colon ("\textit{Journal of Financial Economics} 146 (2023): 103754"),
# and OSCOLA prints the abbreviation plain between volume and number ("(2023)
# 146 J Fin Econ 103754").
#
# Requiring the slot is what keeps the patterns below off every OTHER long
# digit run a citation can end in. A DOI suffix, a URL path segment, an SSRN
# id and an accession number all take a ", at 9" tail exactly as readily —
# "10.1234/123456, at 9" read back as page 9 — and none of them is a page
# anchor (r13 MINOR). None of the four sits in a journal slot.
#
# A journal's NAME is not a run of capitalised words. "Frontiers in
# Psychology", "Journal of Financial Economics", "Annales de Démographie
# Historique" and "Proceedings of the National Academy of Sciences" all carry
# lowercase connectives between their capitalised tokens, and a grammar that
# admitted only the capitalised ones formatted such a citation and then could
# not read its own output back: extraction and stripping both failed and
# Phase 6 emitted a bare "ibid" (r13-M7). The name still has to OPEN on a
# capitalised token, so a connective alone never starts one.
# A name token is any whitespace-delimited token that carries a letter in ANY
# script — "eLife", "npj", "Law," (a comma-bearing name), "für", "Вестник" —
# or an ampersand on its own, escaped as LaTeX writes it ("Accounting \& Finance")
# or bare. Requiring a capitalised opening token rejected the formatter's own
# eLife example, so Phase 6 emitted a bare "ibid" over a settled eLocator
# (r13r3-M2); requiring a LATIN letter per token then rejected the ampersand
# and every non-Latin name (r13r4-M1). The slot needs no stricter grammar:
# these patterns run only for a work whose slot is SETTLED as an article
# number, and the number itself is fixed by the ", at" that follows it. The
# tempered prefix admits only non-letters, so the token's first letter is
# found once, not at every position (no backtracking blow-up over ten tokens).
_NAME_TOKEN = r"(?:\\?&|(?:(?![^\W\d_])\S)*[^\W\d_]\S*)"
_ARTNUM_SLOT = (
    r"(?:"
    # bluebook: the small-caps name, then the number — or an issue and an
    # article designator in front of it ("\textsc{Int'l Rev.\ L.}, no.\ 2,
    # art.\ 8"), which is how a journal without volumes prints the slot
    # ... and whatever issue apparatus stands between the name and the
    # designator — "no.\\ 2", "no. Supp. 2", "nos. 2--3", "no. 2, supp. 1" —
    # as comma-led, brace-free runs: the insertion anchored on the
    # designator whatever preceded it, and a slot that read only "no. N"
    # back left the pincite unreadable (r14r2B-M4). Each run opens on a
    # literal comma and holds no comma, so the alternation is linear.
    # each run opens on an ISSUE token, so a near-miss ("..., article 8, at
    # 28") fails at its first run instead of backtracking across every comma
    # run of a long citation (r14r3B ledger: 15 s on a 5,000-character string)
    r"\\textsc\{[^{}]*\}\\?(?:(?:,\s*(?:[Nn]os?|[Ss]upps?|[Vv]ols?|[Ii]ss(?:ue)?s?)\.?[^,{}]*)*?,\s*"
    + _DESIGNATOR_SRC + r"|\s+)"
    r"|\)\s*:\s*"                                    # chicago: "(2023): "
    # oscola: volume, then a name of one to ten tokens, because real names
    # run that long: "Proceedings of the National Academy of Sciences" is
    # seven
    r"|\d{1,4}\s+(?:" + _NAME_TOKEN + r"\s+){1,10}"
    r")"
)

# The article number itself, as the manuscript writes it. WIDTH DECIDES
# NOTHING: the caller passing article_numbered=True has already settled that
# this work's page slot holds an article number, and the SLOT above is what
# keeps these patterns off every other long digit run a citation can end in.
# A five-digit floor was the last place width still ruled, and it cost every
# narrower article number its read-back — Scientific Reports' 770 formatted
# as "770, at 7" and extracted as None, so the citation's canonical form
# moved under the pass's own insertion and Phase 6 emitted a bare "Id."
# (r13-M5). Three shapes, any width: an eLocator, a comma-grouped run, and a
# plain run of digits.
_ARTNUM_SRC = r"(?:" + ELOCATOR_SRC + r"|\d{1,3}(?:,\d{3})+|\d+)"

# The pincite _article_number_rule writes: the article number in its slot,
# ", at ", the pages. Keyed by style and tried AHEAD of that style's ordinary
# patterns, so a work whose slot holds an article number still reads a
# hand-written pincite in the ordinary form. Only the styles whose separator
# the rule rewrites appear; McGill and APA name their own pinpoint and are
# read as they always were.
_EXTRACT_ARTICLE_NUMBER = {
    # before_year, so the pages sit ahead of the year parenthetical
    "bluebook": (re.compile(_ARTNUM_SLOT + _ARTNUM_SRC + r", at (" + _PAGES + r")"
                            r"(?=\s*\([^()]*(?:18|19|20)\d{2})"),
                 # and, on a citation with no "N (year)" anchor at all, after
                 # the last number, where the mode's fallback writes it
                 re.compile(_ARTNUM_SLOT + _ARTNUM_SRC + r", at (" + _PAGES
                            + r")" + _END)),
    "chicago": (re.compile(_ARTNUM_SLOT + _ARTNUM_SRC + r", at (" + _PAGES
                           + r")" + _END),),
    "oscola": (re.compile(_ARTNUM_SLOT + _ARTNUM_SRC + r", at (" + _PAGES
                          + r")" + _END),),
}

# Pages sitting immediately before the year parenthetical, whitespace-separated:
# "} 119 (1932)". KNOWN FALSE POSITIVE: nothing distinguishes those pages from a
# title that ends in a number, so an unpincited "Fahrenheit 451 (1953)" reads as
# page 451. The brace of a \textsc{...} title blocks the common Bluebook form,
# but the pattern is a guess either way — callers must prefer the authoritative
# pincites.json map and use this only as a fallback (see short_form.py).
_EXTRACT_BOOK = re.compile(
    r"\s(" + _PAGES + r")\s*\([^()]*(?:18|19|20)\d{2}[^()]*\)"
)

# A trailing paragraph pinpoint: "[2007] SGCA 37 at [14]", "... at [14]–[16]".
# Bracketing keeps this clear of the neutral cite's own "[2007]", which is not
# preceded by " at ".
_EXTRACT_PARA = re.compile(
    r" at (\[\d{1,4}\](?:(?:--|[-–])\[\d{1,4}\])?)\s*[.,;:]*\s*$"
)

# Pages before a year parenthetical that may carry more than the year: the US
# reporter form with the court ("506 A.2d 173, 182 (Del. 1986)") and the
# chapter form with the editor ("101, 119 (A. Editor ed., 2010)"), as well as
# the bare "410 U.S. 113, 116 (1973)". The article pattern's bare-year
# lookahead reads only the last of those.
_EXTRACT_PAGES_BEFORE_PAREN_YEAR = re.compile(
    r"\d{1,4}, (" + _PAGES + r")(?=\s*\([^()]*(?:18|19|20)\d{2})"
)

# Values are tried in order, so a case is read as a paragraph pinpoint first
# and falls back to the US reporter-page form.
_EXTRACT_TYPED = {
    ("bluebook", "case"): (_EXTRACT_PARA, _EXTRACT_PAGES_BEFORE_PAREN_YEAR),
    # a pincited chapter reads "101, 119 (2010)" or "101, 119 (Ed. ed., 2010)"
    ("bluebook", "chapter"): (_EXTRACT_PAGES_BEFORE_PAREN_YEAR,),
    ("bluebook", "book"): (_EXTRACT_BOOK,),
}

# The supra shape's own pincite: "supra note 25, at 522". Mirrors _SUPRA_RULE
# exactly, and overrides the (style, work type) patterns whenever the shape is
# present — a supra citation carries no year parenthetical for the article
# pattern and no title-page pair for the book pattern to misread.
_EXTRACT_SUPRA = re.compile(r"supra\}?\s+note\s+\d{1,4}, at (" + _PAGES + r")")


def extract_pincite(style_id: str, raw: str, work_type: str = "article",
                    article_numbered: bool = False) -> str | None:
    """The pincite this module would have written into `raw`, or None.

    `article_numbered` says the caller's work record holds an article number
    where a first folio would be, which is the form ", at 6" is written in;
    those patterns are tried first and the style's ordinary ones after, so a
    pincite written by hand in either form is still found.
    """
    if _is_supra_form(raw):
        if style_id != "bluebook":
            return None
        patterns = (_EXTRACT_SUPRA,)
    elif (style_id == "bluebook" and work_type == "article"
          and _is_unpaginated_form(_split_url_tail(raw)[0])):
        patterns = _EXTRACT_TYPED[("bluebook", "book")]  # the WP shape reads as a book
    elif work_type == "article":
        patterns = _EXTRACT[style_id]  # unknown style still raises, as in v1
        if article_numbered:
            patterns = _EXTRACT_ARTICLE_NUMBER.get(style_id, ()) + patterns
    else:
        patterns = _EXTRACT_TYPED.get((style_id, work_type))
        if patterns is None:
            return None
    # The end-anchored patterns must see the citation as format_pincite left
    # it: without the DOI/URL tail that sits behind the pincite and, on the
    # second pass, without the trailing parentheticals the insertion anchors
    # likewise skipped past. The untrimmed head is tried first so a pattern
    # that reads the year parenthetical itself keeps matching.
    head, _tail = _split_url_tail(raw)
    trimmed = _strip_trailing_parens(head)
    for candidate in (head, trimmed) if trimmed != head else (head,):
        for pattern in patterns:
            # A pattern match is a shape, not a provenance: the last match that
            # reads as the citation's own pages is the pincite, and a citation
            # whose every match is a section or a volume number carries none.
            m = _last_page_match(pattern, candidate)
            if m:
                return m.group(1)
    return None


def strip_pincite(style_id: str, raw: str, work_type: str = "article",
                  unit: str = "page", article_numbered: bool = False) -> str:
    """`raw` with the pincite region taken back out — format_pincite undone.

    An elision is accepted only when re-inserting the extracted pages into
    the shortened string reproduces `raw` byte for byte, so a number this
    module did not put there is never dropped and a citation carrying no
    pincite comes back unchanged. That round trip is what makes the result
    trustworthy as an identity: two citation strings with the same stripped
    form differ in nothing but the page this pass writes.

    Reversibility alone is not provenance, though — a section number elides
    and re-inserts as cleanly as a page — so what comes back out has also to
    have read as a page going in (_reads_as_a_page). Without that test "42
    U.S.C. \\S\\S 1983, 1985 (2018)" lost its 1985 here, which hid an edit to
    the section from the context hash and offered 1985 to the read-back as the
    work's page (r5-M1).

    Callers use it to compare a citation across the pass's own edit — the
    context hash canonicalizes every citation part through it, and apply
    recognizes a citation whose page has moved by it — so the result must
    depend on nothing but (style, work type, unit, article_numbered) and the
    string itself.

    article_numbered is a SHAPE here, exactly as work type and unit are: it
    strips the ", at 6" form and leaves the ", 6" form standing, because
    re-inserting under one rule cannot reproduce a string written under the
    other. A caller that must strip whichever form a citation happens to
    carry tries both, which is what stages._strip_pincite and
    pincite_pass.canonical_citation do for every other shape too.
    """
    rule = _shape_rule(style_id, raw, work_type, unit,
                       article_numbered=article_numbered)
    if rule is None:
        return raw
    pages = extract_pincite(style_id, raw, work_type=work_type,
                            article_numbered=article_numbered)
    if not pages:
        return raw
    seps = [rule["sep"]]
    if rule.get("sep_range"):
        seps.append(rule["sep_range"])          # APA writes "pp." for a range
    for sep in seps:
        token = sep + pages
        # right to left: format_pincite anchors on the LAST candidate, so the
        # rightmost occurrence that round-trips is the one it wrote. The
        # reinsertion runs under the SAME rule the strip read with — the
        # insert view declines mixed supra parts, and a decline here would
        # leave their year-anchored pincites unstrippable.
        at = raw.rfind(token)
        while at >= 0:
            cand = raw[:at] + raw[at + len(token):]
            if _format_with_rule(rule, cand, pages) == raw:
                return cand
            at = raw.rfind(token, 0, at)
    return raw
