"""Build {printed_page -> text} for a court opinion from its star pagination.

A case has no PDF and no folios to anchor: the reporter's star pagination IS
the page map. A marker labelled 116 records the point where printed page 116
BEGINS, so the text FOLLOWING a marker sits on the page it names and the text
before the first marker sits on the opinion's own first page (`start_page`,
from the citation). Getting that direction backwards would shift every
pincite by one page, which is why the split runs after each marker rather
than before it.

Output matches page_map.build_page_map's shape, so quotes.find_quote and the
apply stage cannot tell a case from an article.

build_para_map is the same map for a judgment outside the US reporter system:
those pinpoint by PARAGRAPH, so the numbering carries the map and the entries
are keyed by paragraph number. Maps say which they are in "unit".
"""
import html
import re

# an opinion running past this many pages is a parsing failure, not an
# opinion; the window also disqualifies footnote asterisks ("*3") from being
# read as page breaks
MAX_OPINION_PAGES = 400
FORMATS = ("xml_harvard", "html", "plain")

# Harvard XML: <page-number label="116" citation-index="1">*116</page-number>.
# Attribute order varies and the payload is not always well-formed, so the
# inner text and the closing tag are both optional and the label is read
# positionally-independently. (?<![-\w]) keeps "data-label" from matching.
_XML_MARKER = re.compile(
    r"<page-number\b[^>]*?(?<![-\w])label\s*=\s*[\"'](\d{1,4})[\"'][^>]*?>"
    r"(?:\s*\*?\s*\d{1,4}\s*)?"
    r"(?:</page-number\s*>)?",
    re.IGNORECASE,
)
# HTML opinion body: a star-pagination span, else a bare star token.
_HTML_MARKER = re.compile(
    r"<span\b[^>]*?(?<![-\w])class\s*=\s*[\"'][^\"']*star-pagination[^\"']*[\"'][^>]*?>"
    r"\s*\*?\s*(\d{1,4})\s*(?:</span\s*>)?"
    r"|"
    r"\*\s?(\d{1,4})(?!\d)",
    re.IGNORECASE,
)
_PLAIN_MARKER = re.compile(r"\*\s?(\d{1,4})(?!\d)")


def resolve_format(fmt: str) -> str:
    """Map an opinion fmt name onto one of FORMATS.

    Legacy caches may carry `xml_harvard` / `html_with_citations` /
    `plain_text` (the removed CourtListener route's field names), so those
    are accepted verbatim; the generic search route caches fmt `text`,
    which resolves to the plain star scan.
    """
    f = (fmt or "").lower()
    if "xml" in f:
        return "xml_harvard"
    if "html" in f:
        return "html"
    return "plain"


def _markers(content: str, fmt: str, start_page: int) -> list[tuple[int, int, int]]:
    """(span_start, span_end, label) for every star marker, in document order.

    A bare "*116" is believed only inside the plausible page window: an
    opinion's footnote asterisks would otherwise be read as page breaks, and
    dropping an out-of-window bare star is safer than unverifying the whole
    map over it. A tagged marker is believed on sight and checked later, so a
    genuinely wrong <page-number label> unverifies the opinion instead of
    being silently discarded.
    """
    lo, hi = start_page, start_page + MAX_OPINION_PAGES
    out: list[tuple[int, int, int]] = []
    if fmt == "xml_harvard":
        for m in _XML_MARKER.finditer(content):
            out.append((m.start(), m.end(), int(m.group(1))))
        return out
    pattern = _HTML_MARKER if fmt == "html" else _PLAIN_MARKER
    for m in pattern.finditer(content):
        tagged = fmt == "html" and m.group(1) is not None  # the span form
        n = int(next(g for g in m.groups() if g is not None))
        if tagged or lo <= n <= hi:
            out.append((m.start(), m.end(), n))
    return out


def _clean(text: str, fmt: str) -> str:
    """Tags out, then entities in — never the reverse.

    Unescaping first would turn a literal "&lt;p&gt;" in the opinion into a
    tag the stripper then eats. Tags become spaces so words either side of
    one never fuse; quotes.normalize collapses whitespace runs, so the extra
    spaces cost nothing. Plain text is left alone: its "<" and "&" are
    literal characters, not markup.
    """
    text = text.replace("\r\n", "\n")
    if fmt in ("xml_harvard", "html"):
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text)
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\n[ \n]*\n[ \n]*", "\n\n", text).strip()


def _pages(content: str, markers: list[tuple[int, int, int]], fmt: str,
           start_page: int) -> list[dict]:
    """Split at the markers, cleaning each segment and dropping the empties.

    Adjacent segments naming the same printed page are merged, which is what
    absorbs a leading marker for the opinion's own first page: the text
    before it and after it are both on start_page, so the marker is a no-op
    rather than a duplicate entry. An empty segment (two markers in a row)
    can hold no quote and would only add a boundary for find_quote to
    straddle, so it is dropped.
    """
    pieces, pos, page = [], 0, start_page
    for s, e, label in markers:
        pieces.append((page, content[pos:s]))
        page, pos = label, e
    pieces.append((page, content[pos:]))
    merged: list[dict] = []
    for printed, raw in pieces:
        text = _clean(raw, fmt)
        if merged and merged[-1]["printed_page"] == printed:
            merged[-1]["text"] = (merged[-1]["text"] + "\n" + text).strip()
        else:
            merged.append({"printed_page": printed, "text": text})
    kept = [p for p in merged if p["text"]]
    return [{"pdf_page": i, **p} for i, p in enumerate(kept)]


def _verify(labels: list[int], start_page: int) -> tuple[bool, str]:
    hi = start_page + MAX_OPINION_PAGES
    if not labels:
        return False, "no star pagination"
    if labels[0] <= start_page:
        return False, f"first star label {labels[0]} does not follow start page {start_page}"
    outside = [n for n in labels if not (start_page <= n <= hi)]
    if outside:
        return False, f"star label {outside[0]} outside page window [{start_page}, {hi}]"
    back = next(((a, b) for a, b in zip(labels, labels[1:]) if b <= a), None)
    if back:
        return False, f"star labels not strictly increasing ({back[0]} then {back[1]})"
    return True, "ok"


def build_case_pages(content: str, fmt: str, start_page: int) -> dict:
    """Page-map an opinion body from its star pagination.

    fmt is one of FORMATS or a cached field name (see resolve_format). An unverified opinion still returns its pages so the
    locator can quote it; unverified only means no pincites.
    """
    content = content or ""
    fmt = resolve_format(fmt)
    if start_page is None:
        # the citation's first page is the only fixed point a star map has, so
        # without it every page is unknown — reported, never raised, since one
        # unparsed case citation must not abort the extract stage
        return {"verified": False, "reason": "no start page for case", "cover_pages": 0,
                "start_page": None, "pages": _pages(content, [], fmt, None),
                "no_text_pages": [], "unit": "page"}
    markers = _markers(content, fmt, start_page)
    labels = [label for _, _, label in markers]
    if labels and labels[0] == start_page:
        # a marker for the opinion's own first page carries no boundary
        labels = labels[1:]
    verified, reason = _verify(labels, start_page)
    return {"verified": verified, "reason": reason, "cover_pages": 0,
            "start_page": start_page, "pages": _pages(content, markers, fmt, start_page),
            "no_text_pages": [], "unit": "page"}


# --- paragraph-numbered judgments --------------------------------------------
# Commonwealth (and most other non-US) judgments carry no reporter pagination
# at all: counsel pinpoint "at [14]", and the paragraph numbers are the only
# structure a scraped copy preserves.
MAX_PARAS = 2000
MIN_PARA_MARKERS = 10
FIRST_PARA_MAX = 5
# a label this far above the previous one is a year or a foreign paragraph
# number, not the next paragraph of this judgment
MAX_PARA_JUMP = 50
_PARA_BRACKET = re.compile(r"^[ \t]*\[(\d{1,4})\][ \t]*", re.M)
# bare "14." / "14 " opening a paragraph; the letter lookahead (an opening
# quote may precede it) keeps table rows and "(2)" sub-paragraphs out
_PARA_BARE = re.compile(r"^[ \t]*(\d{1,4})[.)]?[ \t]+(?=[\"'“‘]?[^\W\d_])", re.M)


def _para_markers(text: str, pattern: re.Pattern) -> list[tuple[int, int, int]]:
    return [(m.start(), m.end(), int(m.group(1))) for m in pattern.finditer(text)]


def _para_run(markers: list[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    """The markers that could be this judgment's own numbering.

    A scraped judgment opens with its neutral citation ("[1897] AC 22"),
    which starts a line exactly as a marker does, so the run begins at the
    first plausible paragraph number and a later year-sized jump (a citation
    quoted at a line start) is dropped the same way. Nothing else is
    filtered: a genuinely broken sequence must fail _para_run_ok rather than
    be papered over into wrong pinpoints.
    """
    run: list[tuple[int, int, int]] = []
    for m in markers:
        if not run:
            if m[2] <= FIRST_PARA_MAX:
                run.append(m)
        elif m[2] <= run[-1][2] + MAX_PARA_JUMP:
            run.append(m)
    return run


def _para_run_ok(run: list[tuple[int, int, int]], n_chars: int) -> bool:
    """Whether a run is a judgment's numbering rather than a list.

    A numbered list inside the text passes "strictly increasing from 1" just
    as a judgment does, so the run must also be long and must still be running
    in the second half of the document.
    """
    labels = [n for _, _, n in run]
    return (len(labels) >= MIN_PARA_MARKERS
            and all(b > a for a, b in zip(labels, labels[1:]))
            and run[-1][0] * 2 > n_chars)


def _para_pages(text: str, markers: list[tuple[int, int, int]]) -> list[dict]:
    """Segment after each marker: the text following marker N is paragraph N.

    Whatever precedes the first marker is the headnote and counsel block,
    which belongs to no paragraph; it is kept (the locator may quote from it)
    with printed_page None, which apply refuses to pincite.
    """
    pieces, pos, label = [], 0, None
    for s, e, n in markers:
        pieces.append((label, text[pos:s]))
        label, pos = n, e
    pieces.append((label, text[pos:]))
    kept = [{"printed_page": lb, "text": _clean(raw, "plain")} for lb, raw in pieces]
    return [{"pdf_page": i, **p} for i, p in enumerate(p for p in kept if p["text"])]


def build_para_map(text: str) -> dict:
    """Page-map shape for a judgment numbered by paragraph.

    Both marker styles are tried and the longer valid run wins, since a
    bracketed judgment often also carries a numbered list and vice versa. An
    unnumbered judgment still returns its text so the locator can quote it;
    unverified only means no pincites.
    """
    text = text or ""
    found = 0
    runs = []
    for pattern in (_PARA_BRACKET, _PARA_BARE):
        markers = _para_markers(text, pattern)
        found = max(found, len(markers))  # the raw count is what the reason reports
        runs.append(_para_run(markers))
    valid = [r for r in runs if _para_run_ok(r, len(text))]
    if not valid:
        return {"verified": False,
                "reason": f"no paragraph numbering (found {found} markers)",
                "cover_pages": 0, "start_page": None,
                "pages": _para_pages(text, []), "no_text_pages": [], "unit": "para"}
    # the run is verified whole, then capped: a document with more paragraphs
    # than the cap is a parsing failure, and the tail falls into the last one
    markers = max(valid, key=len)[:MAX_PARAS]
    return {"verified": True, "reason": "ok", "cover_pages": 0, "start_page": None,
            "pages": _para_pages(text, markers), "no_text_pages": [], "unit": "para"}
