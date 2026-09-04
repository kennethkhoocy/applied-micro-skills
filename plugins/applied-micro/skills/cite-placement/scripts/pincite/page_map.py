"""Build and verify {pdf_page -> printed_page} for an acquired PDF.

Articles (build_page_map) have start/end-page metadata, so the offset is
known and the job is to falsify it. Verification signals (spec:
spike-validated on 42 Duke L.J. 557):
  1. cover detection (HeinOnline/SSRN slip sheets) adjusts the offset;
  2. span length must equal end-start+1 when the end page is known;
  3. every detectable header/footer page number must match the offset
     model — one mismatch kills verification (an off-by-one pincite is
     worse than none). Sparse anchors are normal (Hein OCR drops most);
  4. anchors are sought inside the metadata window, so folios OUTSIDE it
     are checked separately for a coherent run contradicting that window
     (r2-1: repository counters matched metadata a folio run refuted), and
     when they form the artifact's OWN coherent series and the artifact
     self-identifies as a preprint, the failure is named as one: a wrong
     version acquired, not a detector that needs fixing (`version_mismatch`);
  5. a start page past the five-digit folio ceiling MAY be an Elsevier
     ARTICLE NUMBER rather than a page, but the number's size does not settle
     it: IEEE Access is consecutively paginated with six-digit folios
     (8 IEEE Access 126951-126964 (2020)), and treating every such start page
     as an article number silently suppressed those real folios. The question
     is decided on EVIDENCE, in this order — (a) the ordinary anchored map is
     attempted first with that start page, the folio-candidate ceiling widened
     for that attempt alone to the cited number's own width (seven digits at
     most) and every gate above still in force; (b) only when that attempt
     fails verification AND the artifact showed no wide folios at all is the
     work mapped from its folios instead and the cited number recorded as an
     ARTICLE NUMBER (`article_number`, start_page None). A failed attempt is
     not itself evidence of an article number: an artifact carrying a coherent
     run of wide folios IS paginated at that width, whatever went wrong with
     the map, so the failure is returned as it stands (r13r2-M1).
     `article_number_evidence` names what decided it either way.

Both builders return the same keys, so quotes.find_quote and the apply stage
need no branch: verified, reason, cover_pages, start_page, pages,
no_text_pages, version_mismatch, article_number, article_number_evidence.
`article_number` is the cited number when the work turned out to be
article-numbered and None otherwise; `article_number_evidence` is the sentence
explaining that decision ("anchored map verified with six-digit folios",
"anchored map failed: <its reason>; folio map verified 1-20") and is None for
every work whose cited start page is an ordinary folio.

Two invariants bind BOTH builders, checked after assignment and never
negotiable, because each names a way a map can be wrong while looking right
(audit r13):
  * MONOTONICITY — printed pages never decrease along PDF order (None gaps are
    fine). A descent means the pages were assigned to the wrong component of a
    compound artifact, which is an off-by-N pincite dressed as a verified map.
  * COMPONENT OWNERSHIP — an artifact is paginated on ONE series, and a second
    series in it belongs to somebody else's document. Where the two series'
    VALUE RANGES overlap nothing in the artifact says which is which: a
    reproduced booklet can sit in front of the body as easily as behind it, so
    "the first page to claim a number keeps it" is an assumption rather than
    evidence. Ownership has to come from outside the folios (the operator's
    cover_pages/trailing_pages, or a cited last page that one series ends on);
    absent that, the map is refused. Disjoint ranges need no such refusal, but
    they do not make the foreign series the work's pagination either: an
    unfoliated table booklet bound in front of a work folio'd 101-108 offered
    "Table 1".."Table 8" and was mapped 1-8 beside it (r13r2-M3). So ownership
    binds WITHOUT overlap too — the anchored builder numbers only the pages
    consistent with the cited window, and the folio builder only the work's own
    dominant series and whatever contiguously continues it. Every other
    component maps to None.

Books and unpaginated works (build_book_page_map) have no such metadata, so
the offset has to be inferred from the folios themselves and only the
regions the folios agree about get printed numbers. A work with no folios
at all can fall back to POSITIONAL numbering (printed = 1-based position
after the cover sheets) when the caller allows it — the rule for SSRN
working papers, agency reports, and court orders cited without a page
range: a paper whose pages ARE 1..14 is cited by exactly those numbers
(live 2026-08-31, the author's directive).
"""
import re
from collections import Counter
from functools import lru_cache
from itertools import groupby

import fitz

_COVER_MARKERS = ("heinonline.com", "electronic copy available at", "ssrn.com/abstract")
# bump when ANY map-producing logic changes: cmd_extract rebuilds cached maps
# whose stored map_version differs, so a cache built by older logic can never
# bypass a fix (r1-M6: a pre-rework map survived the folio-detector rework
# verified, with printed numbers the reworked detector contradicts)
PAGE_MAP_VERSION = 19
MIN_TEXT_CHARS = 50
# a folio run shorter than this proposes an offset nothing corroborates
# (capped at the scannable page count: a 2-page order can only offer 2)
MIN_BOOK_SEGMENT_ANCHORS = 3
# and a whole map carried by fewer corroborated folios than this is not
# worth pinciting from — scaled down for short documents, which cannot
# physically supply 8 (a 6-page essay with 5 unanimous folios is verified)
MIN_BOOK_ANCHORS = 8
# a band block longer than this is body text or a dense footnote, never a
# running head or folio line — its numbers are noise, not candidates
_MAX_HEAD_CHARS = 70
# the largest number that can be a printed page in the ordinary case. Five
# digits are real folios in the Federal Register (90 Fed. Reg. 26,185), and on
# a work cited to an ordinary folio anything past that is a DOI fragment, an
# accession number, a statute section or junk, never a page a reader can turn
# to — which is what keeps a seven-digit number in a running head from
# anchoring anything.
_MAX_FOLIO = 99999
# Six-digit folios ARE real on a consecutively paginated online journal
# (8 IEEE Access 126951-126964 (2020)), so build_page_map's article-number
# probe raises the ceiling for ONE attempt, to the cited number's own width
# and never past this. The widening is never in force for a work cited to an
# ordinary folio.
_MAX_WIDE_FOLIO = 9999999
_DIGIT_WORDS = {4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
# a folio value the repeat filter suppressed is restored on a page where it
# sits inside its own linear run: at least _RUN_SUPPORT other pages within
# +-_RUN_WINDOW carrying the value that run would put there
_RUN_WINDOW = 2
_RUN_SUPPORT = 2
# how many pages have to agree on one offset before a set of numbers is a
# SERIES rather than scatter — the same threshold the segment rule and the
# out-of-window conflict rule already use, reused for the two ownership
# questions added in r13r2 (which pages belong to a foreign component, and
# whether an artifact is foliated at a wide width at all)
_MIN_SERIES_PAGES = 3
# a wide-folio RUN needs only two pages agreeing on one offset: a constant
# identifier (an article number or DOI tail stamped on every page) proposes
# a different offset on every page and so never reaches two, while a real
# wide-foliated artifact may expose only two machine-readable headers
# (r13r2-M4's fixture; r13r3-M1 caught the three-page floor letting that
# common sparse shape through to a positional article-number map)
_MIN_WIDE_RUN = 2


@lru_cache(maxsize=None)
def _edge_pats(max_folio: int) -> tuple:
    """(num_start, num_end, dash_folio, pure_folio) at one folio ceiling.

    The four generic patterns below all cap their digit count, which is how a
    number too long to be a page is refused rather than truncated: the
    lookarounds mean a seven-digit accession number matches NOTHING at the
    five-digit width instead of yielding its first or last five digits. The
    cap therefore has to move with the ceiling, so the patterns are built per
    ceiling and cached rather than compiled once.

      num_start   a number is a page candidate only when it is not glued to
                  more digits, times, decimals, ranges (:.), hyphenated codes
                  (-), or a letter prefix ("A61" Fed. Res. Bull. folios are
                  ALPHANUMERIC pages: reading the 61 would emit "at 61" for a
                  page whose real cite is "at A61")
      num_end     the same at the far edge. Its dash class carries the typeset
                  dashes too: "S–101" is the same alphanumeric folio as
                  "S-101", and reading its 101 emits a wrong printed number
                  rather than none (r2-3b)
      dash_folio  centered folios come decorated: "- 101 -" (also en/em
                  dashed). The trailing dash defeats num_end and the leading
                  one num_start, so a numbered document offered no candidate
                  at all and fell through to positional numbering (r2-3c)
      pure_folio  a deep-margin LAST block is admitted as an anchor source
                  only when it is a BARE folio — the number alone, at most
                  dash-decorated. Merely "looking like a folio line" (one
                  short line) let a trailing footnote fragment ("17 See
                  Authority, at 75") or a stray table cell supply the sole
                  anchor that verified a wrong-version map (audit r1-M2);
                  every live deep-margin folio observed (bajuri) is a bare
                  number.
    """
    d = len(str(max_folio))
    return (re.compile(rf"(?<![\d:.])(\d{{1,{d}}})(?![\d:.])"),
            re.compile(rf"(?<![\d:.\-–—])(?<![A-Za-z])(\d{{1,{d}}})(?![\d:.])$"),
            re.compile(rf"^[-–—]\s*(\d{{1,{d}}})\s*[-–—]$"),
            re.compile(rf"[-–—]?\s*\d{{1,{d}}}\s*[-–—]?"))


_NUM_START, _NUM_END, _DASH_FOLIO_PAT, _PURE_FOLIO_PAT = _edge_pats(_MAX_FOLIO)
# decorated folios seen live 2026-08-31: "Page 9 of 33" (repository/CM-ECF
# headers), "... 2020 1 / 19" (PLOS footers), "VOL. 113 115 TITLE" and
# "MAY 2023 118 AEA PAPERS" (journal running heads with embedded folios)
_PAGE_OF_PAT = re.compile(r"\bpage\s+(\d{1,4})\s+of\s+\d{1,4}\b", re.IGNORECASE)
# Federal Register running heads wrap to two long lines and START with the
# folio: "26186  Federal Register / Vol. 90, No. 117 / Friday, ..."
_FED_REG_PAT = re.compile(r"^(\d{1,5})\s+Federal\s+Register\b")
# an edge number preceded by "June 20," is a date's year, and one preceded
# by "No." is an issue number ("Vol. 90, No. 117") — never folios. Nor is one
# closing a law review verso running foot: "[Vol. 87" ends with the VOLUME
# number and "[Vol. 161: 2003" with the article's own START page. Both land
# inside the metadata window, where they read as a folio on every verso — 21
# such mismatches unverified a correct rose map and 3 a correct stout map,
# each contradicted by nothing and confirmed by every recto folio (2026-08-31).
_DATE_TAIL_PAT = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},\s*$"
    r"|\bno\.\s*$"
    r"|\bvol(?:ume)?\.?\s*(?:\d{1,4}\s*[:,]\s*)?$",
    re.IGNORECASE)
_SLASH_END_PAT = re.compile(r"(?<![\d:.\-–—])(\d{1,4})\s*/\s*\d{1,4}$")
# A number a LABEL WORD introduces numbers something other than the page: the
# table, the figure, the appendix, the statutory section it names. Nothing in
# such a number's shape distinguishes it from a folio, which is how an
# unfoliated eight-page table booklet headed "Table 1".."Table 8", bound in
# front of a work folio'd 101-108, supplied a second pagination that ran
# linearly, survived the repeat filter as a restored run, claimed a disjoint
# value range and was mapped 1-8 (r13r2-M3). The label is the evidence the
# numbers are not folios, and it is available on the same line, so the
# candidate is refused at the source rather than argued with downstream.
# The list is the running-head and margin vocabulary of academic and legal
# documents, abbreviations and plurals included; "Page" is deliberately absent
# (a repository counter IS about the artifact's pages, and _PAGE_OF_PAT's
# callers already weigh it as a counter rather than a folio).
_LABEL_WORDS = (r"tables?|tbls?|figures?|figs?|charts?|exhibits?|panels?|"
                r"appendix|appendices|apps?|chapters?|chs?|parts?|sections?|"
                r"nos?|notes?|columns?|cols?|boxe?s?|items?|schedules?|forms?")
_LABEL_LEAD_PAT = re.compile(
    rf"(?:\b(?:{_LABEL_WORDS})\b\.?|§)\s*[:.,;\-–—]?\s*$", re.IGNORECASE)


def _label_introduced(txt: str, at: int) -> bool:
    """Is the number starting at `at` introduced by a label word?

    Only what stands immediately in front of the number counts: "Table 1" is a
    table number, while "Table 1: Summary Statistics 45" ends on a folio the
    label does not reach.
    """
    return _LABEL_LEAD_PAT.search(txt[:at]) is not None
# an Elsevier wrapped running head is "Authors / Journal vol (year)
# <start>–<end>" with the folio at the head's outer edge — trailing on
# rectos ("…499–533 500"), LEADING on versos ("414 M. Dahlquist, …
# 413 } 440", where "}" is how older Elsevier PDFs encode the en-dash).
# The folio is accepted only inside that signature (a slash AND the
# article's own range in the block): a first cut that took any trailing
# number from a wrapped top block broke three maps and stripped numbers
# from ten book maps (v10->v11 acceptance diff).
_RANGE_SIG = re.compile(r"(\d{1,5})\s*[–—\-}]\s*(\d{1,5})")
_WRAPPED_HEAD_TAIL = re.compile(r"\d{1,5}\s*[–—\-}]\s*\d{1,5}\s+(\d{1,5})$")
_WRAPPED_HEAD_LEAD = re.compile(r"^(\d{1,5})\s+\S")
_VOL_HEAD_PAT = re.compile(r"\bvol(?:ume)?\.?\s*\d{1,4}\s+(\d{1,4})(?![\d:.])", re.I)
_YEAR_HEAD_PAT = re.compile(r"\b(?:1[89]|20)\d{2}\s+(\d{1,4})(?=\s)")
# an alphanumeric folio at a head line's edge marks the whole DOCUMENT as
# letter-paginated — no numeric map (and no positional fallback) can cite it.
# The optional dash covers supplement pagination ("S-101", r1-M3) in its
# typeset forms as well ("S–101", "S—101", r2-3b).
_LETTER_FOLIO_PAT = re.compile(r"^[A-Z]{1,2}[-–—]?\d{1,4}\b|\b[A-Z]{1,2}[-–—]?\d{1,4}$")

# Operator-owned per-work hints, read by extract from
# `placement/pincite/map_hints.json` and never regenerated by any stage. A hint
# supplies evidence the detectors cannot read off the artifact — how many cover
# sheets a repository bolted on, how many pages of somebody else's document a
# reproduced appendix adds at the end, where the work really ends — and never a
# licence to skip a check: every gate below runs against the hinted model, so a
# hinted map its own folios contradict still fails. Unknown keys are REFUSED
# rather than ignored, because a silently dropped hint leaves the wrong printed
# number in force, which is the failure this pass exists to prevent.
#   cover_pages                 int  leading PDF pages that are not the work
#   trailing_pages              int  trailing PDF pages that are not the work —
#                                    cover_pages' symmetric twin, for a report
#                                    whose appendix reproduces a separately
#                                    paginated document (live: a Treasury report
#                                    folio'd 1-42 whose Appendix C reprints a
#                                    form booklet folio'd 4-37). Dropped from
#                                    the END before any anchor is extracted.
#   drop_trailing_marker_pages  bool widen/narrow the end-sheet rule
#   end_page                    int  the work's last printed page. It supplies
#                                    the anchored builder's span check, and in
#                                    the folio builder it names which of two
#                                    overlapping folio series is the work: the
#                                    one that ENDS on it (see
#                                    _resolve_components)
HINT_KEYS = ("cover_pages", "drop_trailing_marker_pages", "end_page",
             "trailing_pages")


def check_hints(hints: dict | None, where: str = "map hints") -> dict:
    """The hints dict, or a loud refusal naming what is wrong with it."""
    h = dict(hints or {})
    unknown = sorted(set(h) - set(HINT_KEYS))
    if unknown:
        raise ValueError(f"{where}: unknown hint key(s) {unknown}; "
                         f"supported keys are {list(HINT_KEYS)}")
    for k in ("cover_pages", "end_page", "trailing_pages"):
        # bool is an int in Python, and `"cover_pages": true` is a typo that
        # would silently read as one cover page
        if k in h and (isinstance(h[k], bool) or not isinstance(h[k], int)
                       or h[k] < 0):
            raise ValueError(f"{where}: {k} must be a non-negative integer, "
                             f"got {h[k]!r}")
    k = "drop_trailing_marker_pages"
    if k in h and not isinstance(h[k], bool):
        raise ValueError(f"{where}: {k} must be true or false, got {h[k]!r}")
    return h


def _scan_range(doc, texts: list[str], h: dict) -> tuple[int, int]:
    """(first, last) PDF page indices of the work itself, hints applied.

    `cover_pages` and `trailing_pages` are symmetric: each names pages the
    artifact carries that the WORK does not have, and each is refused when the
    two together would leave nothing to map. The trailing hint is applied
    BEFORE the automatic end-sheet rule, so a hinted appendix and a printer's
    marker sheet in front of it are both dropped.
    """
    cover_hint = h.get("cover_pages")
    cover = _leading_covers(texts, doc) if cover_hint is None else cover_hint
    if cover >= doc.page_count:
        raise ValueError(f"cover_pages hint {cover} leaves no pages in a "
                         f"{doc.page_count}-page document")
    trailing = h.get("trailing_pages") or 0
    limit = doc.page_count - trailing
    if cover >= limit:
        raise ValueError(f"trailing_pages hint {trailing} with cover_pages "
                         f"{cover} leaves no pages in a {doc.page_count}-page "
                         "document")
    last = limit - _trailing_end_sheets(
        texts[:limit], cover, h.get("drop_trailing_marker_pages"))
    return cover, last


# A scanned article closes with an end-of-article sheet carrying nothing but
# printer's asterisks ("* * * * * *", HeinOnline). Mapped, it invents a printed
# page the work does not have — stout's map ran to 2024 for an article ending
# at 2023, hu-black's to 740 for one ending at 739. Only a TAIL of them is
# dropped: the same page mid-document is a page whose text the scan lost.
_MARKER_ONLY = re.compile(r"[\s*·•∗＊.\-–—_~]+")


def _marker_page(text: str) -> bool:
    t = text.strip()
    return bool(t) and _MARKER_ONLY.fullmatch(t) is not None


def _trailing_end_sheets(texts: list[str], cover: int, drop: bool | None) -> int:
    """How many pages at the END are end sheets rather than pages of the work.

    `drop` is the operator's `drop_trailing_marker_pages`: None leaves the
    automatic rule (decoration-only sheets), True extends it to a textless
    trailing leaf — which the automatic rule deliberately keeps, since a page
    with no extractable text can be a real page whose OCR failed — and False
    keeps every trailing page, for a work whose closing decoration IS a
    numbered page.
    """
    if drop is False:
        return 0
    j = len(texts)
    while j > cover and (_marker_page(texts[j - 1])
                         or (drop is True and not texts[j - 1].strip())):
        j -= 1
    return len(texts) - j


def _one_line(block) -> bool:
    """Does this block hold exactly one line of actual text?

    A folio line is ONE line — often padded above by an empty line, which is
    why the count is of non-empty ones. The last row of a table sitting in a
    deep bottom margin is not (live: bortolotti's "3 years 126 0.85% ..." row
    read as a folio 3 and cost the page carrying the real folio 3 its anchor).
    """
    n = 0
    for l in block["lines"]:
        if " ".join(s["text"] for s in l["spans"]).strip():
            n += 1
            if n > 1:
                return False
    return n == 1


def _is_cover(text: str) -> bool:
    """Does this page carry a repository/download MARKER anywhere on it?

    A marker is not a slip sheet — a page of the work routinely cites an SSRN
    abstract URL in a footnote — so this answers only "was this artifact
    deposited somewhere", which is what the positional fallback's stamp
    distrust asks. `_is_cover_sheet` is the question of whether the whole page
    is boilerplate.
    """
    t = text.lower()
    return any(m in t for m in _COVER_MARKERS)


# A slip sheet is recognisable by boilerplate ABOUT the work rather than by any
# of the work's own matter: how to cite it, where it was downloaded from, what
# the depositing repository permits. Two strengths, because a bare marker
# proved not to be enough: bebchuk-tallarita's page 1 cites an SSRN abstract
# URL in its author note, and reading that page as a second cover sheet cost a
# one-cover HeinOnline scan its first printed page (folio 91). A STRONG phrase
# is boilerplate no page of a work carries; a WEAK one needs a page that is
# nothing but boilerplate to go with it.
_COVER_STRONG = (
    "content downloaded",                          # HeinOnline slip sheet
    "terms, conditions & use of pdf document",     # HeinOnline slip sheet
    "to cite this article",                        # Taylor & Francis
    "full terms & conditions of access and use",   # Taylor & Francis
    "recommended citation",                        # bepress / Digital Commons
    "brought to you for free and open access",     # bepress / Digital Commons
    "users may download and/or print one copy",    # publisher deposit sheets
    "this version is available in the",            # LBS Research Online et al.
    "preliminary materials circulated",            # Fed IFDP / NBER series cover
    "can be downloaded without charge",            # ECGI / IFDP / SSRN deposit
)
_COVER_WEAK = _COVER_MARKERS + (
    "reprinted from",                              # publisher reprint slug
)
# a series cover names its series; on a page that is nothing but boilerplate
# that is what it is (live: ECGI "Finance Working Paper N° 521/2017", the Fed's
# "International Finance Discussion Papers")
_SERIES_COVER_PAT = re.compile(
    r"\b(?:working|discussion|staff|occasional|research)\s+papers?\b", re.I)
# a slip sheet is a page of metadata, never of prose. Most live cover sheets
# run well under this (343-1084 chars) and every opening page of a work over it
# (2100-4600), so length carries the ordinary case — but it does not settle
# either direction. A HeinOnline sheet reciting eight citation formats runs
# 3,030 chars (live: bebchuk-tallarita), and a genuine opening page can quote a
# cover phrase in an editorial footnote (audit r13-M1), so a page past the cap
# is judged on how much of it is boilerplate instead.
_COVER_MAX_CHARS = 1500
# past the cap, one marker is a quotation and several are a sheet: a long page
# is a cover only when a STRONG phrase is joined by another marker
_COVER_MIN_MARKERS = 2
# an unnumbered title-or-abstract leaf can sit between a series cover and the
# work's own first folio; more than a few leading pages is a document we have
# misread rather than front matter
_MAX_FRONT_MATTER = 3
# how many pages BEHIND the licensing page must continue its series before the
# skip is believed. One candidate is a coincidence ("Footnote 1" in a margin);
# a series is what says where the work starts (r13-M3)
_FRONT_MATTER_CORROBORATION = 2


def _is_cover_sheet(text: str, stamps: tuple = (),
                    series_stamped: bool = False,
                    carries_folio: bool = False) -> bool:
    """Is this whole page a repository/download/reprint slip sheet?

    `stamps` are the weak markers this document prints on every page, and
    `series_stamped` says the same of its series name; both therefore say
    nothing about any particular page (see _leading_covers). `carries_folio`
    says the page prints a number that the pages behind it CONTINUE (see
    _carries_work_folio).

    Two gates decide it, and a page has to clear both (audit r13-M1, r13-M2).

    A slip sheet is not a page of the work, so it carries none of the work's
    pagination: a page sitting inside the work's own folio series is a PAGE of
    it, whatever boilerplate it also carries. An editorial footnote reading
    "To cite this article ..." on a genuine opening page used to consume that
    page, and the shifted map behind it then verified through the tolerated
    one-page end discrepancy — a silent off-by-one on every pincite in the
    work (r13-M1). A short genuine series title page carrying folio 1 was
    eaten the same way by the series-name rule (r13-M2).

    And the boilerplate has to DOMINATE the page rather than merely occur in
    it, which is the other half of r13-M1: a strong phrase used to make a page
    a cover sheet whatever else the page held, so an editorial footnote could
    consume 2,000 characters of the work's own prose. Density is read off the
    page in two steps. Short pages are slip sheets by construction — a page of
    metadata is all there is on them — and one marker is enough there. Past the
    cap the page is prose, and prose that mentions a cover phrase once is
    quoting it; only a page carrying a strong phrase AND a second marker is
    boilerplate all the way down (live: the HeinOnline sheet reciting eight
    citation formats over 3,030 characters, which is both a genuine cover and
    far past the cap).
    """
    if carries_folio:
        return False
    t = text.lower()
    strong = [m for m in _COVER_STRONG if m in t]
    weak = [m for m in _COVER_WEAK if m in t and m not in stamps]
    if len(text.strip()) > _COVER_MAX_CHARS:
        return bool(strong) and len(strong) + len(weak) >= _COVER_MIN_MARKERS
    return bool(strong or weak
                or (not series_stamped and _SERIES_COVER_PAT.search(text)))


def _in_band_candidates(page, max_folio: int = _MAX_FOLIO) -> set[int]:
    """The page-number candidates a page prints in its margin BANDS.

    Deep-margin relief values are excluded: that block is admitted on weaker
    provenance (see _band_candidates), and the front-matter probe this serves
    is deciding whether to SKIP a page of the artifact, which is exactly the
    move that must not rest on the weaker evidence. The gate that asks the
    opposite question — is this page inside the work's own pagination — reads
    the whole extractor instead (see _work_folio_candidates).
    """
    cands, _letter, _page_of, deep = _band_candidates(page, max_folio=max_folio)
    return cands - deep


def _work_folio_candidates(page, max_folio: int = _MAX_FOLIO) -> set[int]:
    """Every number a page prints that could be its own folio.

    The whole extractor is asked, deep-margin relief block included, because
    a deep margin is where an expressly supported real layout puts the folio
    (live: bajuri, whose folio sits at 0.79 of the page height, above the band
    cut). Only repository counters are dropped: a counter numbers the artifact,
    cover sheets and all, so it says nothing about whether this page belongs to
    the WORK.

    The deep block's weaker provenance is why _band_candidates reports it
    separately and why an anchored map will not be VERIFIED on such a value
    alone. That caution does not transfer here. This function answers a
    different question — is this page inside the work's pagination — and the
    answer is corroborated by a series rather than taken on the one value's
    word, so admitting deep candidates cannot verify anything by itself. With
    the in-band set alone, a genuine short series-title page whose folios were
    bare deep-margin numbers was classified as a cover sheet and its folio 1
    silently discarded (r13r2-M2).
    """
    cands, _letter, page_of, _deep = _band_candidates(page, max_folio=max_folio)
    return cands - page_of


def _carries_work_folio(doc, i: int, n: int, memo: dict) -> bool:
    """Does page `i` print a folio the pages behind it CONTINUE?

    "Carries a page number" alone is not the question, because slip sheets
    print numbers too: a HeinOnline sheet's foot carries the download year, a
    Hein permalink id and the company's postal code, all in the bottom band
    (live: bebchuk-tallarita). What a page of the work carries is a folio
    SERIES — a value whose successors appear on the next pages — and that is
    the evidence a cover sheet cannot fabricate. Two successors are demanded,
    the same corroboration _run_supported and _front_matter_after_covers ask
    for; a document with fewer pages behind this one supplies what it has, and
    a last page supplies nothing.

    A page inside the work's folio series is a page of the work, so every
    candidate the extractor supports counts here — deep-margin folios included
    (see _work_folio_candidates).
    """
    if i not in memo:
        memo[i] = _work_folio_candidates(doc[i])
    cands = memo[i]
    if not cands:
        return False
    want = min(_FRONT_MATTER_CORROBORATION, n - i - 1)
    if want < 1:
        return False
    for k in range(1, want + 1):
        if i + k not in memo:
            memo[i + k] = _work_folio_candidates(doc[i + k])
    return any(all(v + k in memo[i + k] for k in range(1, want + 1))
               for v in cands)


def _leading_covers(texts: list[str], doc=None) -> int:
    # pre-2013 SSRN stamps "Electronic copy available at ..." on EVERY page,
    # and a working-paper series puts its name in every running head. A phrase
    # carried by most of a document is such a STAMP: it says where the artifact
    # came from, on every page, and cannot tell a front sheet from a page of
    # the work, so it may not make a short leading page a cover sheet (live:
    # heemskerk-veldman, a stamped preprint whose brief title and abstract
    # pages are its own folios 1 and 2; okafor, whose every page names its
    # research-paper series). Strong phrases are exempt — no document stamps
    # "Recommended Citation" onto its every page.
    # AT LEAST half the pages makes a phrase a stamp: the strict majority form
    # let a marker on exactly four of eight pages stay a cover marker, and the
    # first four short pages of a genuine document were then eaten (r13 minor).
    n = len(texts)
    stamps = tuple(m for m in _COVER_WEAK
                   if sum(1 for t in texts if m in t.lower()) * 2 >= n)
    series_stamped = sum(1 for t in texts
                         if _SERIES_COVER_PAT.search(t)) * 2 >= n
    cover = 0
    memo: dict = {}
    while cover < n and _is_cover_sheet(
            texts[cover], stamps, series_stamped,
            doc is not None and _carries_work_folio(doc, cover, n, memo)):
        cover += 1
    # and when the whole document still reads as "cover" the markers are a
    # stamp too (live 2026-08-31: 12 stamped docs mapped zero pages)
    return 0 if texts and cover == n else cover


def _front_matter_after_covers(doc, cover: int, last: int, start_page: int,
                               max_folio: int = _MAX_FOLIO) -> int:
    """Unnumbered front matter sitting between a cover sheet and folio 1.

    A discussion-paper deposit bolts a series cover onto a paper that then
    opens with its own unnumbered title-and-abstract leaf, so the work's folios
    start two pages in (live: the Fed IFDP whose "Page 1 of 51" folios begin on
    PDF page 2). The leaf carries the paper's own abstract, which is why no
    text rule can recognise it — the FOLIO SERIES is what says where the work
    starts, and only under three conditions does it say so here: a cover sheet
    was detected first (an artifact nobody deposited has no such front matter),
    every page skipped offers no page-number candidate whatsoever, and the
    first page that does offers the cited START page IN BAND, as part of its
    own SERIES. An ordinary article whose opening page prints no folio fails
    the third condition — its next page carries start_page + 1, not
    start_page — so nothing is skipped there. Nothing here is a relaxation:
    the shifted model then faces every gate, and a shift its own folios
    contradict still fails.

    The series requirement is what that third condition grew into (r13-M3). A
    LONE candidate equal to the cited start page cannot license the skip,
    because the same candidate then becomes the shifted map's verification
    anchor: a marginal "Footnote 1" on the work's second page consumed its
    first page and then verified the one-page shift by itself. Evidence that
    licenses skipping a page may not also be the evidence that the shifted map
    is right, so the licensing page's neighbours have to carry start_page + 1
    and start_page + 2 in band — a pagination rather than a coincidence. Short
    of that nothing is skipped, and the unshifted map faces the gates, which
    is the safe failure.
    """
    if cover < 1:
        return cover
    for j in range(cover, min(cover + _MAX_FRONT_MATTER + 1, last)):
        cands, _letter, _page_of, deep = _band_candidates(
            doc[j], max_folio=max_folio)
        if not cands:
            continue
        if j == cover or start_page not in (cands - deep):
            return cover
        want = min(_FRONT_MATTER_CORROBORATION, last - j - 1)
        if want < 1:
            return cover
        corroborated = sum(
            1 for k in range(j + 1, j + 1 + want)
            if start_page + (k - j) in _in_band_candidates(doc[k], max_folio))
        return j if corroborated >= want else cover
    return cover


# How an artifact SELF-IDENTIFIES as a version other than the one cited. A
# preprint or series working paper self-numbers from 1 while the cite runs to
# the published printing's folios, and the mechanical verdict for that is a
# span length or a pile of header mismatches — true, and useless to the
# operator, who needs to be told to acquire the published printing rather than
# to go hunting for a detector bug (live: steuer 1-47 against a cite of 91-141,
# hart-zingales 1-33 against 247-275, dasgupta 1-105 against 279-394).
_SSRN_STAMP = re.compile(r"electronic copy available at|ssrn\.com/abstract", re.I)
_FRONT_MARKERS = (
    ("ecgi", "ECGI working paper",
     re.compile(r"\becgi\b|european corporate governance institute", re.I)),
    ("nber", "NBER working paper", re.compile(r"nber working paper", re.I)),
    ("discussion paper", "discussion paper",
     re.compile(r"\bdiscussion papers?\b", re.I)),
    ("working paper", "working paper", re.compile(r"\bworking papers?\b", re.I)),
    ("preprint", "preprint", re.compile(r"\bpreprint\b", re.I)),
)


def _preprint_marker(texts: list[str], cover: int) -> "tuple[str, str] | None":
    """(token, label) for how the artifact says it is a preprint, or None.

    The SSRN stamp is counted over the WHOLE document, because that is what a
    stamp is — a footnote citing one abstract URL is not. Every other marker is
    read off the front matter only (the cover sheets plus the first leaf
    behind them), since an article's body cites working papers routinely.
    """
    if texts and sum(1 for t in texts if _SSRN_STAMP.search(t)) * 2 >= len(texts):
        return ("ssrn", "SSRN preprint")
    front = "\n".join(texts[:cover + 2])
    for token, label, pat in _FRONT_MARKERS:
        if pat.search(front):
            return (token, label)
    return None


def _band_candidates(page, head_range: "tuple[int, int] | None" = None,
                     max_folio: int = _MAX_FOLIO
                     ) -> tuple[set[int], set[str], set[int], set[int]]:
    """Every plausible printed-page number in the top/bottom margin bands.

    A block must lie ENTIRELY inside a band — testing the near edge only
    would catch blocks that merely start in the band and run down the page
    (on 42 Duke L.J. 557 that reads TOC leader-dot numbers as running
    heads). One exception, guarded at bot_i below, admits a page's last text
    block when it is a lone short line in the bottom third, since a deep
    margin can put a folio above the band cut. Short blocks yield their edge
    numbers; the decorated-folio patterns apply at any length (their shape is
    specific enough). Junk candidates are expected — the caller's
    repeated-value filter, one-candidate-per-page rule, and segment rule
    absorb them; a stray can only shrink the mapped region, never shift a
    printed number.

    Also reports the alphanumeric folio tokens ("A61") its head lines carry.
    The caller decides whether they mark a letter-paginated document: content
    labels take the same shape ("H5:" hypotheses, "G15" JEL codes, "Q2"
    quarter columns), so a token is only folio evidence as part of a run.

    The third element is the subset of the candidates that came from a
    repository counter ("Page 3 of 19"). A counter numbers the PDF, not the
    printed work, so callers weighing folio evidence have to tell the two
    apart (r2-1, r2-2a).

    The fourth element is the subset contributed ONLY by a deep-margin relief
    block (the page's LAST text block, below the ordinary band): weaker
    provenance the caller must corroborate before believing (audit r2-M2). A
    value an ordinary band also supplies is excluded whatever the block order
    (audit r3-M1).

    `max_folio` is the ceiling a number must fall under to be a page at all,
    and it sizes the edge patterns as well as the final filter (see
    _edge_pats). Every caller leaves it at _MAX_FOLIO except build_page_map's
    article-number probe, which raises it for that one attempt.
    """
    num_start, num_end, dash_folio, pure_folio = _edge_pats(max_folio)
    h = page.rect.height
    cands: set[int] = set()
    letter: set[str] = set()
    page_of_vals: set[int] = set()
    deep: set[int] = set()
    band: set[int] = set()
    blocks = []
    for b in page.get_text("dict")["blocks"]:
        if "lines" not in b:
            continue
        t = " ".join(s["text"] for l in b["lines"] for s in l["spans"]).strip()
        if t:
            blocks.append((b, t))
    # A page's LAST text block is its folio line wherever the margin puts it:
    # an A4 journal with a deep bottom margin prints the folio at 0.79 of the
    # page height, above the 0.82 cut, which left a correct 20-page map with
    # zero anchors (live: bajuri, 2026-08-31). Three conditions keep body
    # matter out. The block has to BE a bare folio — one line that is nothing
    # but the number, at most dash-decorated — because a footnote or a table
    # row reaching the foot of the text block ends in a note number, a
    # citation year or a column value rather than a folio (live: bortolotti's
    # "3 years 126 0.85% ..." row; audit r1-M2's "17 See Authority, at 75"
    # footnote line, which a looks-like-a-folio test admitted as the sole
    # anchor of a wrong-version map). It has to sit in the bottom third. And the
    # page has to hold another text block for it to be below, since a page
    # whose one block is its body would otherwise offer that body's trailing
    # number as an anchor, which is what the positional fallback for
    # unnumbered papers rests on not happening. Nothing is widened at the TOP,
    # where no live running head has sat below the 0.16 cut.
    bot_i = (max(range(len(blocks)), key=lambda j: blocks[j][0]["bbox"][3])
             if len(blocks) > 1 else None)
    for j, (b, txt) in enumerate(blocks):
        y0, y1 = b["bbox"][1], b["bbox"][3]
        # top widened 0.13 -> 0.16 and bottom 0.85 -> 0.82 for running
        # heads that sit just under/over the old cut (live: Ky. L.J. heads
        # at 0.15, Nw. U. L. Rev. folios at 0.849)
        dst: set[int] = set()
        is_deep = False
        if not (y1 < 0.16 * h or y0 > 0.82 * h):
            if not (j == bot_i and y0 > 0.70 * h
                    and len(txt) <= _MAX_HEAD_CHARS and _one_line(b)
                    and pure_folio.fullmatch(txt)):
                continue
            is_deep = True
        page_of = False
        for m in _PAGE_OF_PAT.finditer(txt):
            dst.add(int(m.group(1)))
            page_of_vals.add(int(m.group(1)))
            page_of = True
        m = _SLASH_END_PAT.search(txt)
        if m and not _label_introduced(txt, m.start(1)):
            dst.add(int(m.group(1)))
        m = _FED_REG_PAT.match(txt)
        if m:
            dst.add(int(m.group(1)))
        m = dash_folio.match(txt)
        if m:
            dst.add(int(m.group(1)))
        # the letter scan runs BEFORE the length skip: a running head that
        # WRAPS is both multi-line and over the cut, so skipping it first hid
        # the folio token of every supplement whose head wraps and read the
        # work as unpaginated (r2-3a). A token costs nothing here — the caller
        # still demands folio behaviour of it before vetoing anything.
        for m in _LETTER_FOLIO_PAT.finditer(txt):
            letter.add(m.group(0))
        # a multi-line block longer than a head line is body text or a dense
        # footnote — its numbers are noise; a SINGLE-line block of any length
        # is still a running head (live: Osgoode heads NBSP-padded to 161).
        # GUARDED rather than `continue`d: the candidates collected ABOVE
        # (page-of counters, wrapped Fed. Reg. heads, decorated folios) must
        # still reach the provenance join below — as a continue it bypassed
        # the join and silently dropped them, moving three live maps
        # (caught by the v8->v9 acceptance diff, 2026-08-31).
        if not (len(b["lines"]) > 1 and len(txt) > _MAX_HEAD_CHARS):
            for pat in (_VOL_HEAD_PAT, _YEAR_HEAD_PAT):
                m = pat.search(txt)
                if m:
                    dst.add(int(m.group(1)))
            m = num_start.match(txt)
            if m:
                dst.add(int(m.group(1)))
            m = num_end.search(txt)
            # a "Page N of M" line ENDS with M: taking it as an edge
            # candidate makes M repeat across every page and drags real
            # anchors down with it on short documents ("Page 2 of 2"
            # collides with its own M). A number preceded by "June 13," is a
            # date's year, not a folio — a lone dated line otherwise makes
            # its page ambiguous. Nor is one a LABEL introduces ("Table 3",
            # "§ 12"): it numbers the table or the section (r13r2-M3).
            if (m and not page_of
                    and not _DATE_TAIL_PAT.search(txt[:m.start(1)])
                    and not _label_introduced(txt, m.start(1))):
                dst.add(int(m.group(1)))
        elif (head_range is not None and y1 < 0.16 * h and " / " in txt
              and any(int(a) == head_range[0] and int(b) == head_range[1]
                      for a, b in _RANGE_SIG.findall(txt))):
            # the slash must have the running-head SEPARATOR form — spaced
            # " / " as in "P. Matos / Journal of Financial Economics" — not
            # any slash: "and/or" beside a range that happens to equal the
            # metadata range satisfied the bare-slash gate and a leading
            # bibliography number verified silently (audit jfehead r2-M1)
            # a TOP-band running head that WRAPS is both multi-line and over
            # the length cut — the r2-3a letter-folio precedent. Only a
            # block carrying the Elsevier head signature is scanned: a
            # slash AND the article's own metadata range — EQUALITY, not
            # any range, because "J. Smith and/or A. Jones, Corporate Law
            # 1990–2000" satisfied the looser gate and its leading
            # bibliography number read as a folio (audit jfehead r1-M1);
            # book maps pass no head_range, which disables the branch
            # entirely. The folio is taken at its two possible positions:
            # the END of the last line directly after the range (rectos),
            # a bare-number last line (the wrap isolates the folio), or
            # the START of the first line (versos). The bortolotti table
            # gate below the top band is untouched.
            last = " ".join(s["text"] for s in b["lines"][-1]["spans"]).strip()
            if re.fullmatch(r"\d{1,5}", last):
                prev = (" ".join(s["text"] for s in b["lines"][-2]["spans"]).rstrip()
                        if len(b["lines"]) >= 2 else "")
                if not re.search(r"[–—\-}]$", prev):
                    # a bare number completing a range begun on the line
                    # above ("…499–" / "533") is the range's END, not a
                    # folio (audit jfehead r1-m1)
                    dst.add(int(last))
            m = _WRAPPED_HEAD_TAIL.search(last)
            if m:
                dst.add(int(m.group(1)))
            first = " ".join(s["text"] for s in b["lines"][0]["spans"]).strip()
            m = _WRAPPED_HEAD_LEAD.match(first)
            if m:
                dst.add(int(m.group(1)))
        # provenance is judged over the WHOLE page, never per block: a value
        # both an ordinary band and the deep block supply must not read as
        # deep-only whatever the block order (audit r3-M1) — each block
        # collects into its OWN set, so a duplicate value reaches both
        # provenance sets and `deep - band` drops it
        cands |= dst
        (deep if is_deep else band).update(dst)
    # 5-digit edge numbers are real folios in Federal Register documents
    # (90 Fed. Reg. 26,185); the run/repeat rules absorb 5-digit junk
    return ({c for c in cands if 1 <= c <= max_folio}, letter,
            {v for v in page_of_vals if 1 <= v <= max_folio},
            {c for c in deep - band if 1 <= c <= max_folio})


def _folio_map_note(m: dict) -> str:
    """How the folio-driven fallback map turned out, for the evidence line."""
    if not m["verified"]:
        return f"folio map unverified: {m['reason']}"
    nums = [p["printed_page"] for p in m["pages"] if p["printed_page"] is not None]
    if not nums:
        return "folio map verified but numbered no page"
    return f"folio map verified {min(nums)}-{max(nums)}"


def build_page_map(pdf_path: str, start_page: int | None, end_page: int | None,
                   hints: dict | None = None) -> dict:
    """The anchored map for a work whose start page is known, or — when that
    start page is too large to be an ordinary folio — whichever of the anchored
    and folio-driven maps the artifact's own evidence supports.

    Elsevier and its imitators number an online-only article rather than
    paginating it into a volume, and CrossRef reports that ARTICLE NUMBER in
    the start-page slot (live: fonseca et al., "103754", for a paper whose
    folios run 1-20). Size alone does not identify one: IEEE Access is
    consecutively paginated and its folios reach six digits (8 IEEE Access
    126951-126964 (2020)), so a threshold on the start page misfiled such an
    article and suppressed its real folios (Codex audit, 2026-09-02).

    The decision is therefore taken on evidence, in this order.
      (a) The ORDINARY anchored map is attempted first with the cited start and
          end pages, the folio-candidate ceiling widened for that attempt alone
          to the cited number's own width (_MAX_WIDE_FOLIO at most) so that
          six-digit folios can be read at all. Nothing else is relaxed: the
          repeat filter, the header anchors, the span check, the out-of-window
          run check and the deep-margin rule all run exactly as they do for any
          article, so a map the artifact's folios contradict still fails.
      (b) Only when that attempt fails verification AND the artifact showed no
          wide folios at all is the work mapped from its own folios instead,
          exactly as a work with no page metadata is, and the cited number
          recorded as `article_number` with start_page None.
    `article_number_evidence` records which branch ran and why. The
    wrong-version diagnosis is suppressed during the probe: an
    article-numbered paper self-numbering from 1 is the expected shape of the
    artifact, not a preprint acquired in place of a published printing.

    A FAILED probe is not evidence of an article number, which is the whole of
    r13r2-M1. The fallback replaces the cited pagination with a different one,
    so it needs positive evidence that the artifact is not paginated at the
    cited width — and a coherent run of wide folios is the opposite of that
    evidence, whatever else went wrong. Two ordinary defects reached the
    fallback through this gap: a metadata end page two short of the artifact,
    and one OCR-mangled running head. Each failed the anchored map for its own
    reason, and the fallback then read the six-digit folios' own document as
    unnumbered, verified positional pages 1-14 over genuine folios
    126951-126964 and settled 126951 as an article number, so a quote on PDF
    page 5 cited "126951, at 5" instead of 126955. With wide folios present the
    anchored failure is returned as it stands: an operator who fixes the
    metadata or the hint gets the real folios, and nobody gets a wrong pincite
    meanwhile.
    """
    check_hints(hints)
    if start_page is None or start_page <= _MAX_FOLIO:
        return _anchored_page_map(pdf_path, start_page, end_page, hints)
    ceiling = min(10 ** len(str(start_page)) - 1, _MAX_WIDE_FOLIO)
    evidence: dict = {}
    probe = _anchored_page_map(pdf_path, start_page, end_page, hints,
                               max_folio=ceiling, diagnose_version=False,
                               evidence=evidence)
    if probe["verified"]:
        d = len(str(start_page))
        probe["article_number_evidence"] = (
            f"anchored map verified with {_DIGIT_WORDS.get(d, d)}-digit folios")
        return probe
    wide = evidence.get("wide_folio_run")
    if wide is not None:
        anchors, offset = wide
        probe["article_number_evidence"] = (
            f"wide folios present ({anchors} anchors, offset {offset}): not an "
            f"article number; anchored map failed: {probe['reason']}")
        return probe
    m = build_book_page_map(pdf_path, positional_ok=True, hints=hints)
    m["article_number"] = start_page
    m["article_number_evidence"] = (
        f"anchored map failed: {probe['reason']}; {_folio_map_note(m)}")
    return m


def _anchored_page_map(pdf_path: str, start_page: int | None,
                       end_page: int | None, hints: dict | None = None,
                       max_folio: int = _MAX_FOLIO,
                       diagnose_version: bool = True,
                       evidence: dict | None = None) -> dict:
    """The single-offset map, with what the scan saw reported out of band.

    `evidence` is an optional dict the caller owns; the map's own return shape
    is fixed (both builders return the same nine keys, and a tenth would reach
    the cached-map schema), so anything a caller needs ABOUT the scan rather
    than from the map is written there instead. build_page_map's article-number
    probe reads one key, `wide_folio_run` — (pages, offset) for the widest
    coherent run of folios past the ordinary ceiling — which is what says the
    artifact is really paginated at the cited width.
    """
    h = check_hints(hints)
    doc = fitz.open(pdf_path)
    texts = [doc[i].get_text() for i in range(doc.page_count)]
    cover_hint = h.get("cover_pages")
    cover, last = _scan_range(doc, texts, h)
    if h.get("end_page") is not None:
        end_page = h["end_page"]
    if cover_hint is None and start_page is not None:
        cover = _front_matter_after_covers(doc, cover, last, start_page,
                                           max_folio)
    n = last - cover
    pages = []
    no_text = [i for i in range(cover, last) if len(texts[i].strip()) < MIN_TEXT_CHARS]
    if start_page is None:
        return {"verified": False, "reason": "no start-page metadata", "cover_pages": cover,
                "start_page": None, "pages": [], "no_text_pages": no_text,
                "version_mismatch": None, "article_number": None,
                "article_number_evidence": None}
    ok = 0
    ok_deep = 0
    mismatch_pages: list[int] = []
    hi = start_page + n + 5
    # anchors are only sought INSIDE the metadata window, so a document
    # paginated on a wholly different scheme has its real folios ignored and
    # can be "verified" by whatever happens to fall in-window — a repository
    # counter, typically, which numbers the PDF rather than the printed work.
    # Out-of-window folios are therefore collected by the offset they propose:
    # junk scatters (a constant boilerplate number proposes a different offset
    # on every page), while a real folio run agrees on one. Counter values are
    # exempt because counters legitimately coexist with matching folios (r2-1).
    folio_offsets: Counter = Counter()
    folio_vals: dict[int, list[int]] = {}
    folio_pages: dict[int, set[int]] = {}
    in_window_pages: set[int] = set()
    wide_offsets: Counter = Counter()
    for i in range(cover, last):
        expected = start_page + (i - cover)
        cands, _letter, page_of_vals, deep_cands = _band_candidates(
            doc[i],
            head_range=(start_page, end_page) if end_page is not None else None,
            max_folio=max_folio)
        # what the artifact prints past the ORDINARY folio ceiling, which only
        # a widened probe can see at all. A coherent run of these says the work
        # is consecutively paginated at that width and its start page is a
        # folio; scattered ones are accession numbers and DOI fragments, which
        # propose a different offset on every page (r13r2-M1)
        if max_folio > _MAX_FOLIO:
            wide_offsets.update({c - i for c in cands if c > _MAX_FOLIO})
        in_window = [c for c in cands if start_page <= c <= hi]
        out_window = {c for c in cands
                      if c not in page_of_vals and not (start_page <= c <= hi)}
        folio_offsets.update({c - i for c in out_window})
        for c in out_window:
            folio_vals.setdefault(c - i, []).append(c)
            folio_pages.setdefault(c - i, set()).add(i)
        if not in_window:
            continue
        in_window_pages.add(i)
        if expected in in_window:
            ok += 1
            if expected in deep_cands:   # deep-ONLY provenance (r3-M1)
                ok_deep += 1
        else:
            mismatch_pages.append(i)
    if evidence is not None and wide_offsets:
        off, pages_ = wide_offsets.most_common(1)[0]
        if pages_ >= _MIN_WIDE_RUN:
            evidence["wide_folio_run"] = (pages_, off)
    # COMPONENT OWNERSHIP, without waiting for an overlap. A page whose only
    # folio evidence is a coherent run OUTSIDE the cited window is a page of
    # somebody else's document — a reproduced booklet, a bound-in form — and
    # the window's offset does not describe it. The single-offset model would
    # otherwise hand it a printed number on the strength of its position alone,
    # which is the assumption r13r2-M3 refuses in both builders. Pages that do
    # carry an in-window folio are the work's whatever else they print, and a
    # scattered out-of-window number (a volume number, a year) proposes a
    # different offset on every page and so forms no run.
    foreign: set[int] = set()
    for off, pages_ in folio_offsets.items():
        if pages_ >= _MIN_SERIES_PAGES:
            foreign |= folio_pages[off] - in_window_pages
    conflicting = sorted(off for off, pages_ in folio_offsets.items() if pages_ >= 3)
    # A conflicting run is DECISIVE only when the metadata window itself is
    # counter-like (start <= 2): every repository counter runs 1..N, so
    # matching a 1-based window proves nothing and a coherent second
    # pagination makes the match undecidable. A MID-VOLUME window (start
    # 641) matched mismatch-free by folios is corroboration no counter can
    # fake, and the out-of-window run is then the decoration — three live
    # maps (coffee, gilson-milhaupt fn194, megginson) lost correct
    # folio-verified maps to bare counter sequences before this gate
    # (r2-1 boundary, 2026-08-31).
    #
    # LEDGERED RESIDUAL (r13r2): an out-of-window run of the SAME length as
    # the window's own corroboration cannot be told from the decoration this
    # clears. An artifact whose folios read 1-8 and whose page-specific
    # accession numbers run 103754-103761 in the opposite band, cited to
    # 103754, verifies the accessions as printed pages — and the live counter
    # shape above is that artifact page for page with the roles reversed, so
    # a weight comparison closes the first only by re-breaking the second.
    # A cover count that exactly offsets a small non-1 start is open the same
    # way. Both stay ledgered as crafted conjunctions.
    if start_page > 2:
        conflicting = []
    meta_span = None if end_page is None else end_page - start_page + 1
    span_diff = None if meta_span is None else abs(n - meta_span)
    span_ok = span_diff in (None, 0)
    # metadata end pages are routinely one short of the physical PDF (a filler
    # last page CrossRef doesn't count): >=5 unanimous anchors outvote a +-1
    # span discrepancy, never more.
    # A hinted cover count explains a discrepancy of exactly its own size too,
    # but only in ONE direction: the metadata counted the very cover sheets
    # the operator has just declared, so the metadata span exceeds the content
    # by the cover count (live: CrossRef gives the Fed IFDP "1-45" for a paper
    # whose own folios run 1-43 behind two unnumbered front pages). The check
    # is SIGNED — the absolute form also forgave a PDF that was LONGER than
    # the metadata span, verifying printed numbers past end_page that the work
    # does not have (audit r1-M1).
    # The generic +-1 filler-page relief must not resurrect the refused
    # direction when the cover count is exactly one (audit r2-M1): a
    # discrepancy of n - meta_span == cover_hint is the inverted cover
    # relationship, never a filler page.
    span_tolerated = ok >= 5 and (
        (span_diff == 1
         and not (bool(cover_hint) and n - meta_span == cover_hint))
        or (bool(cover_hint) and meta_span is not None
            and meta_span - n == cover_hint))
    # The article's OPENING page carries the masthead, which prints the work's
    # own citation ("298-326"); those numbers describe the article, not the
    # page. One mismatch there, against folios that agree everywhere else, is
    # bibliography rather than a broken offset (live: fichtner, 1 mismatch
    # against 28 agreeing folios). The relief is that one page and no other,
    # and only at the anchors-alone strength: a mismatch on any later page
    # still kills the map, which is the invariant an off-by-one pincite breaks.
    opening_only = mismatch_pages == [cover] and ok >= 3
    mismatch = 0 if opening_only else len(mismatch_pages)
    reasons = []
    if mismatch:
        reasons.append(f"{mismatch} header anchor mismatch(es)")
    if not span_ok and not span_tolerated:
        reasons.append(f"span length {n} != {end_page - start_page + 1} from metadata")
    if conflicting:
        worst = max(conflicting, key=lambda off: folio_offsets[off])
        reasons.append("conflicting folio run outside the metadata window "
                       f"(offset {worst:+d} on {folio_offsets[worst]} pages)")
    # a deep-margin relief block is weaker evidence than an in-band folio:
    # any standalone number down there (a bare year, a stray figure) can
    # coincide with the expected opening page and, with an exact metadata
    # span, verify a wrong-version PDF on that single anchor (audit r2-M2).
    # Deep anchors carry a map alone only as a run of three or more; one
    # in-band anchor corroborating the model lets them count normally.
    deep_uncorroborated = 0 < ok == ok_deep < 3
    if deep_uncorroborated:
        reasons.append(f"only {ok_deep} deep-margin anchor(s), "
                       "no in-band corroboration")
    # verified: zero mismatches, no folio run contradicting the window, span
    # never contradicted (or tolerably off by one with strong anchors), AND
    # either the span confirms the length with >=1 anchor or >=3 anchors carry
    # it alone (the no-end-page case).
    verified = mismatch == 0 and not conflicting and (span_ok or span_tolerated) \
        and not deep_uncorroborated \
        and ((end_page is not None and ok >= 1) or ok >= 3)
    if not verified and not reasons:
        reasons.append(f"insufficient anchors (found {ok}, end page {'known' if end_page else 'unknown'})")
    # WHY the map failed, when the artifact itself answers it: a preprint or
    # series working paper that self-numbers from 1 against a cite to the
    # published printing is a wrong-version acquisition, not a detector miss.
    # The verdict is unchanged (unverified either way); only the reason becomes
    # something the operator can act on.
    version_mismatch = None
    own = None if verified or not diagnose_version else _version_mismatch(
        texts, cover, folio_offsets, folio_vals, last - cover)
    if own is not None:
        lo, hi_own, token, label = own
        version_mismatch = {"artifact_folios": [lo, hi_own], "marker": token}
        cite = (f"{start_page}-{end_page}" if end_page is not None
                else f"from {start_page}")
        reasons.insert(0, f"artifact self-numbers {lo}-{hi_own} ({label}) but "
                          f"the cite runs {cite}: wrong version — acquire the "
                          "cited printing or re-cite the version held")
    for i in range(cover, last):
        printed = None if i in foreign else start_page + (i - cover)
        pages.append({"pdf_page": i, "printed_page": printed, "text": texts[i]})
    # the anchored model is a single offset punched through with None where a
    # foreign component sits, so it cannot descend or collide — the gate runs
    # here anyway, so that the invariant belongs to the MAP rather than to
    # whichever builder happened to produce it (audit r13-M4)
    faults = _map_faults(pages)
    if faults:
        verified = False
        reasons.extend(faults)
    return {"verified": verified, "reason": "; ".join(reasons) or "ok", "cover_pages": cover,
            "start_page": start_page, "pages": pages, "no_text_pages": no_text,
            "version_mismatch": version_mismatch, "article_number": None,
            "article_number_evidence": None}


def _version_mismatch(texts: list[str], cover: int, folio_offsets: Counter,
                      folio_vals: dict, scanned: int
                      ) -> "tuple[int, int, str, str] | None":
    """(lo, hi, token, label) for the artifact's OWN folio series, when that
    series is a preprint's rather than the cited printing's.

    Three things have to hold together before a failure is called a wrong
    version rather than a bad map: the artifact self-identifies as a preprint
    or a series working paper, the folios it carries OUTSIDE the cited window
    agree on one offset (a real pagination, not scattered junk), and that
    series covers at least half the pages scanned. A HeinOnline scan of the
    right article whose OCR dropped most folios satisfies none of them.
    """
    if not folio_offsets or scanned <= 0:
        return None
    off, pages_ = folio_offsets.most_common(1)[0]
    if pages_ < 3 or pages_ * 2 < scanned:
        return None
    marker = _preprint_marker(texts, cover)
    if marker is None:
        return None
    vals = sorted(folio_vals[off])
    return (vals[0], vals[-1], marker[0], marker[1])


def _run_supported(per_page: dict, i: int, v: int) -> bool:
    """Does `v` on page `i` sit inside a linear folio run of its own?

    The repeat filter deletes any value seen on two pages, because a folio is
    unique and a year, a volume number or a chart label is not. A document that
    reprints a separately paginated document inside itself breaks that: every
    folio in the overlap is then seen twice and the report loses its own
    pagination (live: a Treasury report folio'd 1-42 whose Appendix C reprints
    a form booklet folio'd 4-37 kept five pages).

    What distinguishes the two is not the repetition but its SHAPE. A second
    pagination puts its values in a straight line — page i-1 carries v-1 and
    page i+1 carries v+1 — while boilerplate repeats the SAME value, so its
    occurrences propose a different offset on every page. Two corroborating
    neighbours are demanded rather than one, because a pair of adjacent
    year-like labels ("2024 2025" in a table head, one per page) supplies
    exactly one by coincidence.

    Restoring a value can only add anchors that AGREE with a run already
    there; a page left with two surviving candidates is still ambiguous and
    still anchors nothing, so the shrink-never-shift property holds.
    """
    off = v - i
    n = 0
    for j in range(i - _RUN_WINDOW, i + _RUN_WINDOW + 1):
        if j != i and any(w - j == off for w in per_page.get(j, ())):
            n += 1
    return n >= _RUN_SUPPORT


def _anchor_value(per_page: dict, counts: Counter, i: int) -> "int | None":
    """The one number page `i` offers as its folio, or None if it offers none.

    Two kinds of evidence, in the order of their strength. A value UNIQUE in
    the document and corroborated by its neighbours' run is a folio and
    nothing else. Failing that, a value the surrounding run corroborates is
    preferred to a merely unique one, since a page in a reprinted appendix
    carries a folio that is no longer unique beside a table number that is
    (live: a Treasury page whose "500" was unique and whose real folio 24 was
    the value its neighbours agreed on). Only when nothing is corroborated at
    all does bare uniqueness anchor, which is the rule this one grew out of
    and the reason a stray "OFFPRINT 77" still breaks a run rather than
    joining it. Any tie leaves the page ambiguous and anchoring nothing.
    """
    runs = [v for v in per_page[i] if _run_supported(per_page, i, v)]
    uniq = [v for v in per_page[i] if counts[v] == 1]
    both = [v for v in uniq if v in runs]
    for vals in (both, runs, uniq if not runs else []):
        if len(vals) == 1:
            return vals[0]
    return None


def _map_faults(pages: list[dict]) -> list[str]:
    """Every way the assembled assignment contradicts what a page map is.

    MONOTONICITY. A printed page that DECREASES as the PDF advances says the
    pages were handed to the wrong component of a compound artifact — a
    reproduced booklet given the work's folios while the work took what was
    left (audit r13-M4 produced [5..12, 1..4, None x8] and called it verified).
    None gaps are ordinary: they are the pages we decline to number.

    INJECTIVITY. Two pages carrying one printed number send a quote found on
    the second to the first. Ownership resolution makes it unreachable — the
    believed components have disjoint value ranges by then — so this is a
    backstop against a future path that forgets, not a live filter.
    """
    faults = []
    prev_val = prev_page = None
    seen: dict[int, int] = {}
    for p in pages:
        v = p["printed_page"]
        if v is None:
            continue
        if prev_val is not None and v < prev_val and not faults:
            faults.append(f"printed pages descend at PDF page {p['pdf_page']} "
                          f"({prev_val} on PDF page {prev_page} then {v})")
        if v in seen:
            faults.append(f"printed page {v} claimed by PDF pages "
                          f"{seen[v]} and {p['pdf_page']}")
            break
        seen[v] = p["pdf_page"]
        prev_val, prev_page = v, p["pdf_page"]
    return faults


def _segment_range(s: dict) -> tuple:
    """The printed-page values a believed segment claims, (lowest, highest)."""
    return (s["first"] + s["offset"], s["last"] + s["offset"])


def _overlapping(kept: list[dict]) -> list[tuple]:
    """Index pairs of believed segments whose claimed value ranges intersect."""
    out = []
    for a in range(len(kept)):
        lo_a, hi_a = _segment_range(kept[a])
        for b in range(a + 1, len(kept)):
            lo_b, hi_b = _segment_range(kept[b])
            if lo_a <= hi_b and lo_b <= hi_a:
                out.append((a, b))
    return out


def _resolve_components(kept: list[dict], end_page: "int | None"
                        ) -> "tuple[list[dict], str | None]":
    """The segments that may be believed, and why the rest may not.

    An artifact that reproduces a separately paginated document inside itself
    carries two folio series at once. While their VALUE RANGES are disjoint,
    document order settles nothing and nothing needs settling: each page keeps
    the number its own run supports. Where the ranges OVERLAP, one of the two
    series is the work's and the other is somebody else's, and the folios
    cannot say which — a reproduced booklet sits in front of the body as
    readily as behind it (audit r13-M4: a booklet folio'd 5-12 bound before a
    work folio'd 1-12 took the work's own numbers, and "the first page to
    claim a number keeps it" called the result verified).

    Ownership therefore has to come from outside the folios. Two sources
    exist. The operator's `cover_pages` / `trailing_pages` remove the foreign
    component before any anchor is read, so an overlap never arises. A cited
    last page names the work directly: the series that ENDS on it is the work,
    and every series overlapping that one is the reproduction. Absent both,
    the overlapping components are dropped and the map is refused — an
    unverified map costs a pincite, a confidently wrong one costs the cite.

    Disjoint value ranges settle the collision question and nothing else, so
    ownership still has to be decided (r13r2-M3, and _own_single_series):
    "these numbers cannot collide with the work's" is not "these numbers are
    the work's pages".
    """
    pairs = _overlapping(kept)
    if not pairs:
        return _own_single_series(kept, end_page)
    if end_page is not None:
        owners = [k for k, s in enumerate(kept)
                  if _segment_range(s)[1] == end_page]
        if len(owners) == 1:
            lo, hi = _segment_range(kept[owners[0]])
            trimmed = [s for k, s in enumerate(kept)
                       if k == owners[0]
                       or not (_segment_range(s)[0] <= hi
                               and lo <= _segment_range(s)[1])]
            if not _overlapping(trimmed):
                return _own_single_series(trimmed, end_page)
    ambiguous = sorted({k for pair in pairs for k in pair})
    shown = ", ".join(f"{_segment_range(kept[k])[0]}-{_segment_range(kept[k])[1]}"
                      for k in ambiguous[:3])
    return ([s for k, s in enumerate(kept) if k not in set(ambiguous)],
            f"overlapping folio series ({shown}) with nothing to say which is "
            "the work — set trailing_pages or cover_pages to the pages the "
            "work does not have, or end_page to its last printed page")


_OWNERSHIP_ADVICE = ("set trailing_pages or cover_pages to the pages the work "
                     "does not have, or end_page to its last printed page")


def _continues(prev: dict, nxt: dict) -> bool:
    """Do these two believed segments carry ONE pagination between them?

    A document's printed numbers advance no faster than its physical pages, so
    every number the map skips between two segments has to be a page the
    artifact actually holds: an unnumbered plate, a folio the OCR dropped, a
    stray running head that cost its page an anchor. That is the whole test,
    and it separates the two shapes cleanly. A book whose offset drifts across
    two unnumbered plates runs ...104, 105 | [plate, plate] | 106... — one
    skipped number is available for each of the pages between. A booklet
    folio'd 1-8 bound against a work folio'd 101-108 asks for 92 numbers with
    no pages to put them on, and is therefore somebody else's pagination
    (r13r2-M3).
    """
    prev_hi = _segment_range(prev)[1]
    nxt_lo = _segment_range(nxt)[0]
    return prev_hi < nxt_lo <= prev_hi + (nxt["first"] - prev["last"])


def _own_single_series(kept: list[dict], end_page: "int | None"
                       ) -> "tuple[list[dict], str | None]":
    """The one pagination the document is the work's; the rest number nothing.

    A document is ONE series unless the operator says otherwise. Where two
    believed series claim disjoint value ranges nothing can collide, and the
    older rule stopped there and numbered both — which let an unfoliated table
    booklet bound in FRONT of a work folio'd 101-108 contribute its "Table
    1".."Table 8" as pages 1-8 of a verified map, so a quotation in the booklet
    took a pincite the work does not have (r13r2-M3). Disjointness answers the
    collision question and no other.

    Segments are therefore chained into the paginations they belong to first
    (see _continues) — an offset drift over unnumbered plates and a run broken
    by a stray head are both ONE series in two segments, and neither is an
    ownership question at all. A segment joins the most recent chain it
    continues rather than only the previous segment, so a foreign run bound
    into the middle of the work does not sever the work's own pagination
    across it (live: gilson-milhaupt, whose folios 1348-1370 are interrupted
    by three pages an OCR miss numbered 363-365).

    What survives is the work's chain: the one the cited last page ends on
    when the operator supplied it, otherwise the chain that DOMINATES — one
    carrying more anchors than every other chain together. Everything else
    maps to None, because an unnumbered region costs the pincites found there
    while a foreign region numbered as the work spends them on the wrong
    pages.

    Absent a dominant chain the artifact is a compound nothing identifies the
    work in, and picking the longest run would be the same guess "the first
    page to claim a number keeps it" was. An acquired edited volume carrying
    six chapters' paginations at once offered its longest chapter, 91 anchors
    against 207 in the rest, and the cited chapter was not that one (live:
    also-ringe). So it takes the same refusal an overlap does, and the same
    operator route out of it.
    """
    if len(kept) < 2:
        return kept, None
    order = sorted(range(len(kept)), key=lambda k: kept[k]["first"])
    chains: list[list[int]] = []
    for k in order:
        joined = next((c for c in reversed(chains)
                       if _continues(kept[c[-1]], kept[k])), None)
        if joined is None:
            chains.append([k])
        else:
            joined.append(k)
    if len(chains) < 2:
        return kept, None
    weight = [sum(kept[k]["count"] for k in c) for c in chains]
    owners = [n for n, c in enumerate(chains)
              if end_page is not None
              and any(_segment_range(kept[k])[1] == end_page for k in c)]
    if len(owners) == 1:
        work = owners[0]
    else:
        best = max(weight)
        if weight.count(best) > 1 or best <= sum(weight) - best:
            rank = sorted(range(len(chains)), key=lambda n: -weight[n])
            shown = ", ".join(
                f"{_segment_range(kept[chains[n][0]])[0]}-"
                f"{_segment_range(kept[chains[n][-1]])[1]}" for n in rank[:3])
            return [], (f"rival folio series ({shown}) with nothing to say "
                        f"which is the work — {_OWNERSHIP_ADVICE}")
        work = weight.index(best)
    return [kept[k] for k in sorted(chains[work])], None


def build_book_page_map(pdf_path: str, positional_ok: bool = False,
                        hints: dict | None = None) -> dict:
    """Infer {pdf_page -> printed_page} for a work with no page metadata.

    There is no offset to falsify — the folios have to supply it. Each
    page's margin bands yield CANDIDATE numbers; a value seen on two or
    more pages is boilerplate (a year, a volume number, a chart label),
    never a folio, UNLESS the occurrence sits inside its own linear run —
    a report whose appendix reproduces a separately paginated document
    carries every folio in the overlap twice, and deleting them as
    boilerplate deletes most of the report (live: a Treasury report folio'd
    1-42 whose Appendix C reprints a form booklet folio'd 4-37 mapped five
    pages). A page left with more than one distinct surviving candidate is
    ambiguous and contributes nothing. So is a page carrying a repository
    counter ("Page 3 of 19") next to a folio, whichever survives the repeat
    filter: the two number different things (r2-2a). Each surviving anchor proposes
    `offset = folio - pdf_page`; maximal runs of consecutive anchors
    agreeing on one offset are segments, and only segments of at least
    min(MIN_BOOK_SEGMENT_ANCHORS, scannable) anchors are believed. Pages
    inside a believed segment's envelope get `pdf_page + offset`; every
    other page gets None, meaning "we do not know this page's printed
    number" — apply refuses to pincite a quote that lands there.

    The segment rule is what makes a stray number safe. An "OFFPRINT 77"
    running head proposes a wild offset, but as a run of one it is dropped
    rather than believed, and because it also breaks the surrounding run in
    two, the pages around it fall outside every believed envelope and go
    None. A stray can therefore only shrink the mapped region, never shift
    a printed number — the failure mode that matters, since an off-by-N
    pincite is worse than no pincite at all. The same rule absorbs real
    drift (unnumbered plates, a re-started section): each side keeps its
    own offset and the pages between them stay unmapped. A stray a LABEL
    introduces ("Chapter 7", "Table 3") is not a candidate in the first
    place and costs its page nothing (see _LABEL_LEAD_PAT).

    A compound artifact can leave TWO believed series in one document — a
    restored repeated folio, or a bound-in booklet numbering its own leaves —
    and the map is then only as good as the answer to which of them is the
    work. Where their value ranges OVERLAP the folios cannot answer it at all,
    so _resolve_components looks for evidence outside them (an end_page that
    one series finishes on) and, finding none, drops both and refuses the map.
    Where the ranges are disjoint the answer is the dominant series and
    whatever contiguously continues it; the rest number nothing
    (_own_single_series). The operator's cover_pages / trailing_pages answer
    the question directly by removing the reproduction before any anchor is
    read (audit r13-M4, r13r2-M3).

    POSITIONAL FALLBACK (`positional_ok=True`, for works that are neither
    books nor chapters): when no folio segment is believed anywhere, the
    document is taken to be self-unnumbered and printed_page = 1-based
    position after the cover sheets — an SSRN paper running pages 1-14 is
    cited by exactly those numbers. Refused whenever the evidence says the
    document IS numbered and we merely failed to read it: any believed
    segment, any alphanumeric folio ("A61"), or SSRN stamps beyond the
    leading covers (stamped-era papers always self-number, and a stamp
    makes the cover count itself untrustworthy).

    Both builders accept the operator `hints` described at HINT_KEYS, which
    supply what no detector can read off the artifact (a repository's cover
    count, an appendix that reprints somebody else's document, a missing end
    page) without relaxing any gate.

    Returns build_page_map's shape (start_page None, printed_page nullable)
    so quotes.find_quote and the apply stage need no book-specific branch.
    """
    h = check_hints(hints)
    doc = fitz.open(pdf_path)
    texts = [doc[i].get_text() for i in range(doc.page_count)]
    cover_hint = h.get("cover_pages")
    cover, last = _scan_range(doc, texts, h)
    no_text = [i for i in range(cover, last) if len(texts[i].strip()) < MIN_TEXT_CHARS]
    # The stamp distrust exists because a per-page SSRN stamp makes the
    # DETECTED cover count untrustworthy; an operator who has counted the front
    # matter has answered that question directly, and an incidental footnote
    # citing an SSRN URL was never a stamp at all (live: bainbridge's note 2
    # blocked the fallback for a 2025 eScholarship deposit carrying no folios).
    # The fallback still demands no folio evidence anywhere, so a stamped paper
    # whose folios survive is refused exactly as before.
    stamped_off_cover = (cover_hint is None
                         and any(_is_cover(t) for t in texts[cover:last]))
    per_page: dict[int, set[int]] = {}
    page_of_by_page: dict[int, set[int]] = {}
    letter_by_page: dict[int, set[str]] = {}
    for i in range(cover, last):
        cands, letter, page_of_vals, _deep = _band_candidates(doc[i])
        per_page[i] = cands
        page_of_by_page[i] = page_of_vals
        letter_by_page[i] = letter
    counts = Counter(v for cands in per_page.values() for v in cands)
    # a page carrying a repository counter AND a folio at once cannot say which
    # series its printed number belongs to. Where the two series overlap the
    # repeat filter deletes exactly the overlapping values, leaving every page
    # one unique value from whichever series survives there — so the map gets
    # SPLICED out of both (r2-2a: counters 1..8 over folios 5..12 yielded a
    # verified 1,2,3,4,9,10,11,12). Such a page anchors nothing and counts as
    # ambiguous; counter-only pages (CM/ECF orders) still anchor.
    mixed = {i for i in per_page if page_of_by_page[i] and per_page[i] - page_of_by_page[i]}
    anchors = []
    for i in sorted(per_page):
        if i in mixed:
            continue
        v = _anchor_value(per_page, counts, i)
        if v is not None:
            anchors.append((i, v - i))
    segments = []
    for offset, grp in groupby(anchors, key=lambda a: a[1]):
        run = [i for i, _ in grp]
        segments.append({"offset": offset, "first": run[0], "last": run[-1], "count": len(run)})
    scannable = last - cover
    kept = [s for s in segments if s["count"] >= min(MIN_BOOK_SEGMENT_ANCHORS, scannable)]
    kept, ownership_reason = _resolve_components(kept, h.get("end_page"))
    in_segments = sum(s["count"] for s in kept)
    # COHERENT evidence that the document is numbered blocks the positional
    # fallback, however few anchors carry it. Coherence, not count, is the
    # test: genuinely unnumbered papers scatter unique junk through their
    # margin bands (footnote lines — live: bainbridge, blair-stout), but that
    # junk proposes wild, non-repeating offsets, while even two OCR-surviving
    # real folios agree on one offset (r1-M2) and a repository counter
    # stamped over real folios leaves most pages carrying two unique
    # candidates at once (r1-M1).
    offset_counts = Counter(off for _, off in anchors)
    coherent = any(n >= 2 for n in offset_counts.values())
    ambiguous_pages = sum(
        1 for i, cands in per_page.items()
        if i in mixed or sum(1 for v in cands if counts[v] == 1) >= 2)
    # short documents cannot physically supply MIN_BOOK_ANCHORS: a believed
    # segment covering all but three scannable pages carries a short map
    # (live: a 6-page AEA P&P note with folios on 3 of its pages)
    # A letter-paginated document ("A61") carries a RUN of letter tokens —
    # one per page, never repeating — and its numeric margin numbers are
    # repository counters or junk, which may neither verify a map nor number
    # one (r1-M5). Content labels share the token shape ("H5:" hypotheses,
    # "OA-2" appendix heads, "Q2" quarter columns — live: five docs lost
    # their maps to them), so the veto asks for folio BEHAVIOR: tokens seen
    # on 2+ pages are boilerplate, and the surviving unique-token pages must
    # number at least min(3, scannable) and at least HALF the scannable pages.
    # The second prong counts pages, not rival anchors: pitting the tokens
    # against the numeric anchor count let a single OCR-dropped head (7 letter
    # pages, 8 counter anchors) lift the veto and number a letter-paginated
    # supplement 1..8 (r2-4). Content labels do not reach half a document.
    lcounts = Counter(t for toks in letter_by_page.values() for t in toks)
    letter_pages = sum(1 for toks in letter_by_page.values()
                       if any(lcounts[t] == 1 for t in toks))
    letter_folio = (letter_pages >= min(3, max(scannable, 1))
                    and letter_pages * 2 >= scannable)
    if letter_folio:
        kept, in_segments = [], 0
    verified = (ownership_reason is None
                and in_segments >= min(MIN_BOOK_ANCHORS, max(2, scannable - 3)))
    positional = (not verified and positional_ok and not kept and not letter_folio
                  and not coherent and ownership_reason is None
                  and ambiguous_pages <= max(1, scannable // 3)
                  and not stamped_off_cover and scannable > 0)
    pages = []
    # Every believed segment survived ownership resolution, so their claimed
    # value ranges are disjoint and no two pages can claim one printed number.
    # The rule this replaces — the first page to claim a number keeps it —
    # read document order as evidence of ownership, which is the assumption
    # audit r13-M4 broke: a reproduced booklet bound in FRONT of the work took
    # the work's own folios and the map verified anyway.
    for i in range(cover, last):
        if positional:
            printed = i - cover + 1
        else:
            printed = next((i + s["offset"] for s in kept if s["first"] <= i <= s["last"]), None)
        pages.append({"pdf_page": i, "printed_page": printed, "text": texts[i]})
    faults = _map_faults(pages)
    if faults:
        verified, positional = False, False
        for p in pages:
            p["printed_page"] = None
    if verified:
        reason = "ok"
    elif positional:
        verified = True
        reason = "positional (unpaginated work, no folios)"
    elif faults:
        reason = "; ".join(faults)
    elif ownership_reason:
        reason = ownership_reason
    elif letter_folio:
        reason = "letter-paginated document ('A61' folios) — no numeric map can cite it"
    else:
        reason = f"insufficient book anchors (found {in_segments} in {len(kept)} segments)"
    return {"verified": verified, "reason": reason, "cover_pages": cover,
            "start_page": None, "pages": pages, "no_text_pages": no_text,
            "version_mismatch": None, "article_number": None,
            "article_number_evidence": None}
