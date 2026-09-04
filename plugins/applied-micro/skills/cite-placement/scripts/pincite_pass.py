#!/usr/bin/env python3
"""Phase 5.5 pincite pass driver.

Subcommands (each resume-safe, all driven off placement/run_config.json):
  collect  -> works.json + targets.jsonl   (deterministic, no network)
  acquire  -> acquisition.json + cached PDFs  (Task 8)
  adopt    -> one hand-acquired PDF into the cache + acquisition.json
  extract  -> per-work pages.json in the cache (Task 8)
  apply    -> pincited .tex + pincite_report.md (Task 5)
The LLM locator step between extract and apply is orchestrator-driven;
see references/phase-details-footnotes.md Phase 5.5.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pincite.formatter import (STYLE_RULES, article_number_from_metadata,
                               citation_heads,  # noqa: E402
                               insertion_offset, is_article_number,
                               settled_article_number, strip_pincite)
from short_form import (extract_footnotes, find_brace_content,  # noqa: E402
                        iter_comments, mask_tex_comments, part_spans)

CACHE_ROOT = Path(os.environ.get("CITE_PLACEMENT_CACHE_ROOT",
                                 r"~/.claude-local\cite-placement")) / "fulltext"

_FOOTNOTE_OPEN = "\\footnote{"


def load_cfg(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pincite_dir(cfg: dict) -> Path:
    d = Path(cfg["output_tex"]).resolve().parent / "placement" / "pincite"
    d.mkdir(parents=True, exist_ok=True)
    return d


def norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def context_hash(citation_raw: str, context: str) -> str:
    """Fingerprint of what the locator was asked about.

    occurrence_id is cite_key#fn_number, which a later revision silently
    reuses for a different proposition once footnotes renumber; apply
    refuses a quotes.jsonl row whose hash no longer matches its target.
    """
    return hashlib.sha256(
        (citation_raw + "\x00" + context).encode("utf-8")).hexdigest()[:12]


def strip_footnote_bodies(tex: str) -> str:
    """Drop every \\footnote{...} body, keeping the surrounding prose."""
    out, i = [], 0
    while True:
        j = tex.find(_FOOTNOTE_OPEN, i)
        if j < 0:
            out.append(tex[i:])
            break
        out.append(tex[i:j])
        # find_brace_content wants the offset AFTER the opening brace and
        # returns (content, offset after the matching close).
        r = find_brace_content(tex, j + len(_FOOTNOTE_OPEN))
        i = r[1] if r else j + len(_FOOTNOTE_OPEN)
    return "".join(out)


# mask_tex_comments lives in short_form (extract_footnotes brace-matches on a
# masked copy) and is re-exported here, where the pass's other callers expect it.

# Every shape a citation part can take, in the order canonicalization tries
# them: (work type, unit, article-numbered). A paragraph pinpoint is tried
# before the page form of the same pair because extract_pincite reads a case
# both ways, and the ordinary article form before the article-numbered one
# so a part that is neither is answered exactly as it always was.
#
# The article-numbered form has to be here for the same reason every other
# shape is: a part's work is not knowable from the string, so an
# article-numbered work's ", at 6" would otherwise survive canonicalization
# and make the citation's identity move under this pass's own insertion.
_CANON_SHAPES = (("article", "page", False), ("article", "page", True),
                 ("case", "para", False), ("case", "page", False),
                 ("chapter", "page", False), ("book", "page", False))


def canonical_citation(style_id: str, part: str) -> str:
    """One footnote part with the page apparatus this pass writes into elided.

    A pincite is the sole thing the pass puts in a citation, so eliding it —
    and nothing else — leaves a form invariant under the pass's own insertion
    while every other edit to the part still changes it: an explanation
    attached to the citation by a comma, a corrected court, a different
    section. Masking the whole part instead hid all of those (r4-M1).

    A part's work type is not knowable here (a footnote may cite a work
    nobody screened, and a discursive part is not a citation at all), so
    every supported shape is tried against the string itself. Stripping ONE
    shape is not enough: a bare article's start page sits exactly where a
    book's pincite does ("Duke L.J.}\\ 557 (1992)" against "Title} 119
    (1932)"), so the bare form loses its 557 to the book rule while the
    pincited form loses only ", 568" to the article rule — two different
    answers for one citation, which is precisely the instability the hash
    must not have. Stripping to a FIXED POINT settles it: every number the
    insertion machinery could have written before the year parenthetical
    comes off, whichever form the citation arrives in.

    What that elides is the citation's page apparatus — its pincite, and the
    start page in front of it. What it keeps is everything the locator was
    reasoning about: authors, title, volume, journal, court, year, and any
    prose the part carries.
    """
    if style_id not in STYLE_RULES:
        return part
    canon = part
    for _ in range(8):          # each accepted strip shortens the string
        for work_type, unit, artnum in _CANON_SHAPES:
            shorter = strip_pincite(style_id, canon, work_type=work_type,
                                    unit=unit, article_numbered=artnum)
            if shorter != canon:
                canon = shorter
                break
        else:
            break
    return canon


# part_spans lives in short_form (Phase 6 numbers instances over the same
# split) and is re-exported here, where collect, apply and the tests import it.


def canonicalize_citations(style_id: str, body: str) -> str:
    """A footnote body with every citation part canonicalized where it sits.

    Everything between the parts — the semicolons and the whitespace around
    them — is reproduced verbatim, so the only text this drops is a pincite.

    The split is the `;`-only one, deliberately: this is what the context
    hash is computed over, and the comment-aware split collect and apply use
    (part_spans with `raw`) must move no stored hash. Canonicalization does
    not need the finer split — it strips page apparatus wherever it sits in a
    part, prose before it or not.
    """
    out, prev = [], 0
    for a, b in part_spans(body):
        out.append(body[prev:a])
        out.append(canonical_citation(style_id, body[a:b]))
        prev = b
    out.append(body[prev:])
    return "".join(out)


def footnote_context(tex: str, fn_start: int, fn_end: int,
                     style_id: str) -> str:
    """What the locator was shown about a target: the last two paragraphs of
    prose before the footnote (footnote bodies removed), plus the footnote's
    whole body with each citation part canonicalized.

    collect stores the hash of this; apply recomputes it from the manuscript
    as it now stands, so neither an edited proposition in the text nor an
    edited one inside the footnote can inherit the page the locator found for
    the old one — a proposition attached to a citation included.

    Nothing here is truncated. A claim 2,000 characters into a discursive
    footnote is still the claim the locator was asked about, and a byte cap
    made every edit past it invisible (r4-M2); the prose window is bounded by
    paragraphs, which is a statement about relevance, not by bytes.

    An earlier footnote in the same paragraph contributes no body of its own:
    strip_footnote_bodies removes every footnote from the prose, so a pincite
    inserted next door cannot invalidate this target on a rerun.

    Both callers pass the comment-masked tex.
    """
    pre = strip_footnote_bodies(tex[:fn_start])
    paras = [p for p in pre.split("\n\n") if p.strip()]
    prose = "\n\n".join(paras[-2:])
    body = tex[fn_start + len(_FOOTNOTE_OPEN):max(fn_start, fn_end - 1)]
    return prose + "\n\n" + canonicalize_citations(style_id, body)


# The page slot is read WHOLE, not to a four-digit cap: a run the cap cut
# short came back as a plausible page nobody could tell apart from a real one
# ("146 \textsc{J.\ Fin.\ Econ.}\ 103754" yielded 1037, and the pass then
# anchored a page map on it). The trailing digit veto is what makes the
# capture maximal; the width still bounds it, so a run of runaway digits
# yields no cite at all rather than a number invented from part of one.
_LEGAL_CITE = re.compile(
    r"(\d{1,4})\s+\\textsc\{([^}]+)\}\\?\s+(\d{1,7})(?![0-9])")


def legal_cite_page(legal_cite: str | None) -> int | None:
    """The number in a legal cite's page slot — "103754" of "146 J. Fin.
    Econ. 103754" — or None where there is none to read.

    An article-numbered journal prints its article number in that slot; WHAT
    the number is takes evidence to settle (note_article_number, and the page
    map extract settles a candidate against), and this one only reads it.
    """
    tail = (legal_cite or "").rsplit(" ", 1)[-1]
    return int(tail) if tail.isdigit() else None


# The same journal slot with an ELOCATOR in it, where _LEGAL_CITE requires a
# number: "15 \textsc{PLOS One}\ e0239254". Read by a pattern of its own so
# the legal cite's grammar — whose page slot IS a page, and which feeds
# start_page — is left exactly as it was.
#
# FOUR DIGITS, not one. Explicit metadata settles an eLocator of any shape
# because the publisher named it; the citation string ALONE has to rule out
# the other letter-and-digit token a page slot really can hold, which is a
# supplement folio ("23 \textsc{J. Med.}\ S15 (2020)" is page S15, and
# emptying its page slot would map the work positionally instead). No
# supplement runs to four digits and every real eLocator does.
_LEGAL_CITE_ELOCATOR = re.compile(
    r"\d{1,4}\s+\\textsc\{[^}]+\}\\?\s+([A-Za-z]{1,3}\d{4,}[A-Za-z0-9]*)"
    r"(?![\w-])")


def legal_cite_elocator(raw: str | None) -> str | None:
    """The eLocator this citation prints where a first folio would go, or None.

    A printed folio is a number, so a page slot that is not one is no folio
    at any width: this is EVIDENCE, unlike a merely wide number, and it
    settles the slot exactly as a publisher's own metadata does (r13-M6).
    """
    m = _LEGAL_CITE_ELOCATOR.search(raw or "")
    return settled_article_number(m.group(1)) if m else None


def extract_legal_cite(raw: str) -> str | None:
    m = _LEGAL_CITE.search(raw)
    if not m:
        return None
    abbrev = re.sub(r"\\.\s*", " ", m.group(2))          # "Duke L.J." from "Duke L.J."/"Stan.\ L.\ Rev."
    abbrev = re.sub(r"\s+", " ", abbrev.replace("\\", "")).strip()
    return f"{m.group(1)} {abbrev} {m.group(3)}"


# --- v2: work typing (article / book / chapter / case) ---------------------

# ingest_citations.py writes exactly these five entry types
_ENTRY_TYPE_MAP = {"article": "article", "techreport": "article",
                   "unpublished": "article", "book": "book",
                   "incollection": "chapter"}
_VERSUS = re.compile(r"\sv\.?\s")                        # "Roe v. Wade" / "Roe v Wade"


def work_type(rec: dict) -> str:
    """article | book | chapter | case for one citations.json record."""
    title = str(rec.get("title", "") or "")
    journal = str(rec.get("journal", "") or "").strip()
    # ingest_citations has no case vocabulary (a case lands as unpublished or,
    # with stray publisher/booktitle fields, as book/incollection), so the
    # versus test runs ahead of entry_type; a work with a journal is never a case
    if not journal and _VERSUS.search(title):
        return "case"
    entry = str(rec.get("entry_type", "") or "").strip().lower()
    if entry:
        return _ENTRY_TYPE_MAP.get(entry, "article")
    if journal:
        return "article"
    if str(rec.get("booktitle", "") or "").strip():
        return "chapter"
    if str(rec.get("publisher", "") or "").strip():
        return "book"
    return "article"


# A placed Bluebook case cite is "\textit{Roe v.\ Wade}, 410 U.S. 113 (1973)":
# volume, reporter and first page follow the italicized name.  Reporter tokens
# carry digits and periods ("F.3d", "S. Ct.", "F. Supp. 2d") but never stand as
# bare digits, so the page can never be swallowed into the reporter; requiring a
# separator before the page keeps the "(1973)" year out of it.
_CASE_NAME_OPEN = re.compile(r"\\(?:textit|emph)\s*\{")
_RPT_TOKEN = r"(?:[A-Za-z][A-Za-z0-9.'\u2019]*|\d+[a-z]+)"
_RPT_SEP = r"(?:[\s~]|\\[ ,;])+"
_CASE_CITE = re.compile(
    rf"(\d{{1,4}}){_RPT_SEP}({_RPT_TOKEN}(?:{_RPT_SEP}{_RPT_TOKEN})*)"
    rf"{_RPT_SEP}(\d{{1,5}})(?![0-9A-Za-z])")


def _clean_tex(s: str) -> str:
    """Plain text from a tex fragment: escapes to spaces, whitespace collapsed."""
    s = re.sub(r"\\[ ,;]|~", " ", s)
    return re.sub(r"\s+", " ", s.replace("\\", "")).strip()


def extract_case_cite(raw: str) -> str | None:
    """"410 U.S. 113" from a placed case citation (case-typed works only)."""
    body = raw
    m = _CASE_NAME_OPEN.search(raw)
    if m:
        r = find_brace_content(raw, m.end())
        if r:
            body = raw[r[1]:]                            # everything after the case name
    m = _CASE_CITE.search(body)
    if not m:
        return None
    return f"{m.group(1)} {_clean_tex(m.group(2))} {m.group(3)}"


# --- equal titles: two works, one citation --------------------------------

_NAME_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’]{2,}")
_NAME_STOP = {"and", "eds", "ed", "jr", "sr", "et", "al", "trans", "with"}


def _name_tokens(s: str) -> set[str]:
    return {t.lower() for t in _NAME_TOKEN.findall(s or "")} - _NAME_STOP


# how a citations.json record separates one author from the next, and the
# generational suffixes that are nobody's name
_AUTHOR_SPLIT = re.compile(r"\s*(?:;|\\&|&|\band\b)\s*")
_NAME_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "phd", "esq"}


def author_components(authors: str) -> set[str]:
    """Each listed author's independently IDENTIFYING component.

    A shared given name identifies nobody: "John Smith" and "John Roe"
    intersect on "john", and matching on any one shared token admitted a
    small-caps book field naming a different author entirely (r2-m1). What
    identifies a person in a citation is the surname, and what identifies an
    institution is the name it ends on — "Adolf A. Berle", "U.S. Dep't of the
    Treasury" — so the last token of each listed author is the component.

    A record that writes the surname first ("Berle, Adolf A.") is read from
    the other end, and where the comma leaves the order genuinely in doubt
    both ends are kept: the rule exists to refuse a DIFFERENT author, not a
    differently formatted record of this one.
    """
    out: set[str] = set()
    for unit in _AUTHOR_SPLIT.split(_clean_tex(authors or "")):
        toks = [t for t in (x.lower() for x in _NAME_TOKEN.findall(unit))
                if t not in _NAME_STOP and t not in _NAME_SUFFIX]
        if not toks:
            continue
        out.add(toks[-1])
        if "," in unit:
            out.add(toks[0])
    return out


def _year_in_raw(year: str, raw: str) -> bool:
    y = str(year or "").strip()
    if not re.fullmatch(r"\d{4}", y):
        return False
    return re.search(rf"(?<!\d){y}(?!\d)", raw) is not None


def resolve_ambiguous(tied: list[str], works: dict, raw: str) -> str | None:
    """The one tied work this citation actually names, or None.

    Title containment cannot separate two works published under the same
    title, and citation-record order is not evidence, so the raw has to
    identify one of them by author name and, where a year is on record, by
    year as well. A citation that fits neither or both is declined.
    """
    toks = _name_tokens(_clean_tex(raw))
    scored = [(k, bool(_name_tokens(works[k].get("authors", "")) & toks),
               _year_in_raw(works[k].get("year", ""), raw)) for k in tied]
    both = [k for k, author, year in scored if author and year]
    if len(both) == 1:
        return both[0]
    # a year alone is never identification — an unrelated citation to a third
    # work can share a candidate's year, so the author must be named
    authored = [k for k, author, year in scored if author]
    if len(authored) == 1:
        return authored[0]
    return None


# --- one citation's own text: where a title sits, and what follows it ------

_NORM_KEEP = re.compile(r"[a-z0-9]")


def norm_offsets(s: str) -> tuple[str, list[int]]:
    """norm_title(s), together with the index in `s` of each kept character.

    Containment says only THAT a work's title is somewhere in a footnote
    part; every rule below needs to know WHERE, and the normalized form is
    the only one in which the screened title and the typeset citation are
    comparable at all.
    """
    chars, idx = [], []
    for i, ch in enumerate(s):
        for c in ch.lower():                 # lower() can widen a character
            if _NORM_KEEP.fullmatch(c):
                chars.append(c)
                idx.append(i)
    return "".join(chars), idx


def title_spans(raw: str, nrm: str, idx: list[int],
                nt: str) -> list[tuple[int, int]]:
    """Spans in `raw` of every occurrence of the normalized title `nt`."""
    out, p = [], nrm.find(nt)
    while p >= 0:
        out.append((idx[p], idx[p + len(nt) - 1] + 1))
        p = nrm.find(nt, p + 1)
    return out


_TITLE_CMD = re.compile(r"\\(?:textit|emph|textsc)\s*\{")
# what may separate a screened record's title from the rest of the title the
# manuscript prints: a subtitle, never another clause
_SUBTITLE_OPEN = ":?!\u2013\u2014"
_TEX_SPACE = r"(?:\s|\\[ ,;]|~)+"


def _opens_subtitle(after: str) -> bool:
    """Whether the text right after a title occurrence opens ITS subtitle.

    A colon, a question or an exclamation mark and an en- or em-dash all do.
    So do the LaTeX ligatures a manuscript types for those dashes: "---" is
    how \\textit{Main Title---Subtitle} prints one, and reading it as a
    different work's title refused a citation the rule was written to admit
    (r1-m3).
    """
    return bool(after) and (after.startswith("--") or after[0] in _SUBTITLE_OPEN)


def paren_depths(s: str) -> list[int]:
    """Parenthesis depth at each offset of `s`; braces and brackets ignored.

    Every insertion mode reads its anchor at parenthesis depth zero
    (formatter._insertion_point), so depth is what says whether a title, a
    number or a sentence break belongs to the citation's own apparatus or to
    an annotation hanging off it.
    """
    out, depth = [], 0
    for ch in s:
        if ch == "(":
            out.append(depth)
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
            out.append(depth)
        else:
            out.append(depth)
    return out


# Bluebook's introductory signals (Rule 1.2) as a manuscript writes them:
# bare, or inside the italic command the style calls for. Two-word signals are
# spelled out so a sentence merely beginning "But the author argues" is not one.
_SIGNAL = re.compile(
    r"(?:\\(?:textit|emph)\s*\{\s*)?"
    r"(?:See\s+also|See\s+generally|But\s+see|But\s+cf\.|E\.\s?g\.|"
    r"See|Cf\.|Compare|Contra|Accord|Id\.)"
    r"(?=[\s,.;:}\\]|$)")
_SENTENCE_END = ".!?"
_CLOSERS = ")]\"'\u2019\u201d"

# A citation head as a manuscript writes one where NO signal introduces it:
# an author run \u2014 capitalized names joined by "&", "and" or "et al." \u2014 closed
# by the comma that separates the authors from the title, and then the title,
# set in a title command or printed plain.
_NAME_WORD = r"(?:[A-Z][A-Za-z'\u2019.\-]*)"
_AUTHOR_RUN = (rf"{_NAME_WORD}(?:{_TEX_SPACE}(?:\\?&|and|et{_TEX_SPACE}al\.?|"
               rf"{_NAME_WORD}))*")
_HEAD_SHAPE = re.compile(
    rf"{_AUTHOR_RUN},{_TEX_SPACE}"
    rf"(?:\\(?:textit|emph|textsc)\s*\{{|[A-Z\u201c\u2018`])")
# and the apparatus that proves the run is a CITATION rather than a sentence
# that happens to open with a name: a volume-and-reporter pair, a year
# parenthetical, or a short-form reference back to one
_HEAD_APPARATUS = re.compile(
    r"\d[\d,]*\s*\\textsc\{|\([^()]*(?:1[5-9]\d\d|20\d\d)[^()]*\)|\bsupra\b")
# capitalized words that open a sentence rather than name an author. A name
# run has to start with a name for the shape above to mean anything.
_NOT_A_NAME = {
    "the", "this", "that", "these", "those", "there", "here", "it", "its",
    "in", "on", "of", "for", "at", "by", "to", "as", "and", "but", "or",
    "nor", "so", "yet", "if", "when", "while", "although", "though",
    "because", "since", "thus", "therefore", "hence", "however", "moreover",
    "indeed", "similarly", "likewise", "also", "even", "only", "both",
    "each", "every", "some", "most", "many", "few", "such", "one", "two",
    "three", "we", "they", "he", "she", "you", "a", "an", "no", "not",
    "see", "cf", "compare", "contra", "accord", "id", "supra", "infra",
    "under", "after", "before", "during", "between", "among", "with",
    "without", "from", "into", "over", "about", "against", "per", "his",
    "her", "their", "our", "was", "were", "is", "are", "be", "been", "has",
    "have", "had", "did", "does", "do", "will", "would", "can", "could",
    "may", "might", "must", "should", "shall", "first", "second", "third",
    "finally", "nevertheless", "nonetheless", "accordingly", "conversely",
}


def _closes_a_citation(raw: str, i: int) -> bool:
    """Whether the sentence punctuation at `i` can END a citation.

    Every form this pass supports closes on its own apparatus \u2014 a year
    parenthetical, a page, a bracketed neutral cite, a quoted title \u2014 so the
    stop that ends one stands after a digit or a closing bracket. Demanding
    that is what keeps an author's middle initial ("Merritt B. Fox,
    \\textit{...}") and an institutional abbreviation ("Cong.\\ Rsch.\\
    Serv., RL34314, ...") from reading as the end of a citation and the start
    of the next: live, 90 of 205 targets carry such a period inside a single
    citation, and every one of them would have been declined.
    """
    return bool(i) and (raw[i - 1].isdigit() or raw[i - 1] in ")]}\"'\u2019\u201d")


def _opens_a_citation(raw: str, k: int) -> bool:
    """Whether an independently evidenced citation head begins at `k`.

    The evidence is the shape a citation head has and a sentence does not:
    an author run closed by a comma, the title apparatus that follows it, and
    the volume/year/short-form apparatus that follows THAT. A capitalized
    word that merely opens a sentence is excluded by name.
    """
    m = _HEAD_SHAPE.match(raw, k)
    if not m:
        return False
    lead = re.match(r"[A-Za-z][A-Za-z'\u2019]*", raw[k:])
    if lead and lead.group(0).lower() in _NOT_A_NAME:
        return False
    return _HEAD_APPARATUS.search(raw, m.end()) is not None


def citation_boundaries(raw: str) -> list[int]:
    """Offsets in `raw` where a citation this pass cannot split BEGINS.

    part_spans splits a footnote body on the top-level semicolon, but
    Bluebook separates co-cited authorities with sentence punctuation and an
    introductory signal just as readily ("... (2011).\\nCf. Curtis J.
    Milhaupt, ..."), and an authority nobody screened is invisible to the
    title matching that finds the co-cited SCREENED ones.

    The full stop alone is not the evidence: a citation is followed by a
    remark about it as often as by another citation, and a period followed by
    a space is also how "410 U.S. 113" prints its reporter. So a boundary is
    recognized on one of two independent grounds \u2014 an introductory signal, or
    the head shape of a citation standing on its own apparatus. Reading only
    the enumerated signals left an unsignalled neighbour invisible: live, a
    yearless report cited "(annual)." beside "Jane Roe, Completely Unscreened
    Study, 75 \\textsc{J.\\ Fin.}\\ 1191 (2020)" took that article's cite as
    its own and would have had its pincite written after the article's 1191
    (r2-M1).
    """
    depths = paren_depths(raw)
    out, brace = [], 0
    for i, ch in enumerate(raw):
        if ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch in _SENTENCE_END and brace == 0 and depths[i] == 0:
            j = i + 1
            while j < len(raw) and raw[j] in _CLOSERS:
                j += 1
            k = j
            while k < len(raw) and raw[k].isspace():
                k += 1
            if k == j:
                continue
            if _SIGNAL.match(raw, k):
                out.append(k)
            elif _closes_a_citation(raw, i) and _opens_a_citation(raw, k):
                out.append(k)
    return out


def _title_field(raw: str, a: int, b: int) -> tuple[int, int] | None:
    """Content span of the innermost title command wholly containing [a, b)."""
    best = None
    for m in _TITLE_CMD.finditer(raw):
        r = find_brace_content(raw, m.end())
        if not r:
            continue
        gs, ge = m.end(), r[1] - 1           # r[1] is one past the close brace
        if gs <= a and b <= ge and (best is None or gs > best[0]):
            best = (gs, ge)
    return best


R_MID_WORD = "title matched only inside a longer word"
R_LONGER = "title matched only inside another work's title"
# outside a title command the run it opens may be another title or may be the
# footnote's own prose, and the operator is told which was seen, not guessed
R_RUNS_ON = "title matched only as the opening of a longer run of text"
R_PARENTHETICAL = "title matched inside an explanatory parenthetical"
R_OTHER_AUTHORS = "title matched behind an author run that is not this work's"
R_NO_HEAD = "title matched with nothing naming the citation as this work's"

# words a citation head carries that are nobody's name: the signal, the
# command it is set in, and the connectives a Bluebook head strings together
_HEAD_NOISE = {"textit", "emph", "textsc", "see", "also", "generally", "cf",
               "compare", "contra", "accord", "but", "eg", "id", "supra",
               "infra", "note", "hereinafter", "the", "in", "of", "on",
               "reprinted", "available", "quoting", "citing", "comparing",
               "describing", "discussing", "reviewing", "surveying"}


def title_is_this_citation(raw: str, a: int, b: int,
                           work: dict | None = None) -> str | None:
    """Why the title found at [a, b) is NOT this citation's title — None when
    it is.

    Plain containment cannot tell a work's title from the opening of a
    LONGER title belonging to somebody else: live, the working paper
    "Shareholder Voting Power" matched three Dennis Leech articles whose
    titles begin with those words, took their footnotes as its own, and
    published one of their journal cites as its own start page. A pincite
    written there would have been this work's page inside another work's
    citation.

    Four things have to hold, and each of them is evidence the manuscript
    itself supplies rather than a guess:

    * The occurrence is a WORD RUN of its own. The normalized forms the match
      is made in drop every space and every mark, so "Corporate Governance"
      is inside "Noncorporate Governance" exactly as it is inside a citation
      of its own; only the raw text says where the words begin and end, and
      it has to say so at BOTH edges (r2-M3).

    * The occurrence sits at parenthesis depth zero. An insertion anchor is
      only ever read at depth zero, so a title named inside an explanatory
      parenthetical — "(comparing Shareholder Voting Power)" — is a mention
      this pass could not pincite even if it wanted to, and reading it as a
      second citation declined the citation that really was there (r1-m1).

    * The title ENDS where the occurrence ends. Inside a title command the
      field is the title, so any word left in it continues the title into
      somebody else's; in plain text, where an institutional report is
      cited and no command states a boundary, a following WORD does the
      same ("Foreign Portfolio Holdings of U.S. Securities" against the
      longer "... by Country", r1-M2). Either way a subtitle is not a
      continuation: it is how a screened record that kept only the main
      title still matches the fuller one the manuscript prints.

    * What precedes the occurrence names THIS work. A Bluebook book cite
      puts the authors in the same small-caps run as the title ("Frank H.
      Easterbrook \\& Daniel R. Fischel, The Economic Structure of Corporate
      Law"), so a comma-ended prefix is admitted — but only when it names
      this work's authors, and by a component that IDENTIFIES one of them.
      "Any prefix ending in a comma" admitted the first half of a different
      work's title ("\\textit{Institutions, Corporate Governance}", r1-M2),
      and any one shared token admitted a different author whose given name
      happened to match ("John Roe" against John Smith, r2-m1). In plain text
      the head is read back to the previous citation boundary and must name
      an author of this work; a head naming nobody at all is the head of the
      citation itself, and is admitted. A head naming SOMEBODY ELSE is not
      rescued by the work's year — an unrelated citation shares a year as
      readily as any two publications do, and the year says nothing about
      whose citation this is (r2-M3).
    """
    work = work or {}
    if (a and raw[a - 1].isalnum()) or (b < len(raw) and raw[b].isalnum()):
        return R_MID_WORD
    if paren_depths(raw)[a]:
        return R_PARENTHETICAL
    fld = _title_field(raw, a, b)
    after = re.sub("^" + _TEX_SPACE, "", raw[b:fld[1]] if fld else raw[b:])
    authors = _name_tokens(work.get("authors", ""))
    if fld is not None:
        if norm_title(after) and not _opens_subtitle(after):
            return R_LONGER
        head = re.sub(_TEX_SPACE + "$", "", raw[fld[0]:a])
        if not norm_title(head):
            return None                  # the field holds the title alone
        named = author_components(work.get("authors", ""))
        if not head.endswith(",") or not (named & _name_tokens(_clean_tex(head))):
            return R_OTHER_AUTHORS
        return None
    if after[:1].isalpha() and not _opens_subtitle(after):
        return R_RUNS_ON
    lo = max((x for x in citation_boundaries(raw) if x <= a), default=0)
    head_tokens = _name_tokens(_clean_tex(raw[lo:a])) - _HEAD_NOISE
    if not head_tokens or (authors & head_tokens):
        return None
    return R_NO_HEAD


_YEAR = re.compile(r"(?<!\d)(?:1[5-9]\d\d|20\d\d)(?!\d)")


_ITALIC_OPEN = re.compile(r"\\(?:textit|emph)\s*\{\s*")
# what a citation's OWN apparatus sets in italics: its short forms and its
# signals. An italicized Title Case run is the next authority's title.
_ITALIC_SHORT_FORM = re.compile(
    r"(?:supra|infra|id\b|ibid|hereinafter|see|cf|compare|contra|accord|but|"
    r"e\.?\s?g|passim|quoting|citing|reprinted)", re.IGNORECASE)


def citation_region_span(raw: str, title_end: int,
                         stop: int | None = None) -> tuple[int, bool]:
    """Where the matched work's own citation ends, and whether the text
    PROVED that end.

    In every form this pass supports the page apparatus follows the title and
    precedes the citation's closing year parenthetical, so the region runs
    from the end of the title occurrence to the end of the first parenthetical
    carrying a year. A working paper's "(Working Paper, 2026)" closes it
    exactly as a published cite's "(2024)" does. That parenthetical is the
    proof; without one, where the citation ends is only where the search ran
    out of text.

    Two other things bound the search, because the year parenthetical the
    scan would otherwise reach can belong to the NEXT citation. `stop` is
    where the next screened work's title begins, when there is one; a
    citation boundary is where an unscreened authority begins, which is what
    the Treasury row needed — its own cite is absent, and its neighbour's
    year parenthetical closes only after the cite that bled (r1-M1).
    """
    end = len(raw) if stop is None else stop
    nxt = next((b for b in citation_boundaries(raw) if b > title_end), None)
    if nxt is not None:
        end = min(end, nxt)
    depth, open_at = 0, None
    for i in range(title_end, end):
        ch = raw[i]
        if ch == "(":
            if depth == 0:
                open_at = i
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0 and _YEAR.search(raw[open_at:i + 1]):
                return i + 1, True
    return end, False


def own_citation_region(raw: str, title_end: int,
                        stop: int | None = None) -> str | None:
    """The matched work's OWN citation, read from the end of its title, or
    None when the text does not prove where that citation ends.

    A footnote part is one citation only by convention: part_spans splits on
    the top-level semicolon, and Bluebook separates co-cited authorities with
    sentence punctuation and a signal just as readily ("... (2011).\\nCf.
    Curtis J. Milhaupt, ..."). Metadata read over the whole part therefore
    takes the FIRST volume-journal-page it finds, which is the neighbour's
    whenever the neighbour is cited first — live, milhaupt--fn157 stored
    Kotter & Lel's "101 J. Fin. Econ. 360" and the Treasury report stored
    Aminadav & Papaioannou's "75 J. Fin. 1191", each of which becomes the
    work's start_page and so the offset its whole page map is built from.

    Nothing is read out of an unproven region. A yearless report cited
    beside an article has no closing year of its own, and the apparatus the
    scan then reaches is the article's (r1-M1) — the reason a work with no
    cite ends with none rather than its neighbour's. An italicized title
    inside the region says the same thing where no signal separated the two,
    since a citation's own apparatus italicizes only short forms and signals.
    """
    end, proven = citation_region_span(raw, title_end, stop)
    if not proven:
        return None
    depths = paren_depths(raw)
    for m in _ITALIC_OPEN.finditer(raw[title_end:end]):
        rest = raw[title_end + m.end():end]
        if depths[title_end + m.start()] == 0 and rest[:1].isupper() \
                and not _ITALIC_SHORT_FORM.match(rest):
            return None
    return raw[title_end:end]


def _next_title_start(hits: dict, key: str) -> int | None:
    """Where the next screened work's title begins after this one's, if any —
    the right-hand bound of the region this work's own citation can occupy."""
    b = hits[key][1]
    later = sorted(sp[0] for sp in hits.values() if sp[0] >= b)
    return later[0] if later else None


def own_citation_bounds(raw: str, a: int, b: int) -> tuple[int, int]:
    """The span of `raw` the work whose title sits at [a, b) may write in.

    Bounded by citation heads on both sides: the last one at or before the
    title opens this work's own citation, the first one after it opens the
    next. Absent either, the part's own edge is the bound.
    """
    bounds = citation_boundaries(raw)
    return (max((x for x in bounds if x <= a), default=0),
            min((x for x in bounds if x > b), default=len(raw)))


def part_holds_another_citation(raw: str, a: int, b: int) -> bool:
    """Whether a citation OTHER than the one at [a, b) shares this part.

    Two independent witnesses, because each sees what the other cannot. A
    citation head anywhere but at the head of this work's own citation is
    one — that is how an authority nobody screened announces itself, and the
    only way to see one cited AFTER this work. The formatter's own count is
    the other: the citation a part OPENS with is announced by nothing, the
    part's start being no boundary, so a work cited second would otherwise
    look alone in its part.
    """
    lo, _ = own_citation_bounds(raw, a, b)
    return (any(x != lo for x in citation_boundaries(raw))
            or citation_heads(raw) > 1)


R_NOT_PROVABLY_OWN = ("its pincite is not provably inside its own citation: "
                      "another citation shares this footnote part, and "
                      "collect splits citations on ';' only")
R_NO_INSERTION_POINT = ("the formatter names no insertion point in this "
                        "citation, so nothing could be written into it")
R_PART_DECLINED = ("another work cited in this footnote part was declined, "
                   "and collect abandons the part whole")


def pincite_placement_refusal(raw: str, a: int, b: int, style: str,
                              wtype: str, article_numbered: bool = False) -> str | None:
    """Why a pincite for this work would not PROVABLY be written into this
    work's own citation — or None, when it provably would.

    Where the formatter names an offset, that offset has to fall between the
    head of this work's citation and the head of the next. Live, a Treasury
    report with no year of its own was followed by an unscreened article: the
    part counted ONE citation to the formatter, the insertion anchored on the
    article's page apparatus because every mode anchors on the last at depth
    zero, and the report's pincite was written into the article (r1-M1). The
    same failure runs the other way — a work cited SECOND whose own citation
    carries no apparatus takes the anchor of the citation in front of it —
    and it needs no signal or boundary in sight to happen at all (r2-M1).

    Where the formatter names NO offset it is refusing to write, and EVERY
    such refusal is one, whatever else the part holds. A target authorized on
    one is a target apply could never write — collect and apply left
    inconsistent by construction (r2-M2). The part only chooses what the
    operator is told: with two citations in it the formatter is declining to
    choose between them, and alone the refusal is about this citation's own
    shape, which is the message a lone "10 J. L. (2020)" needs — a volume
    with no page has no page apparatus to anchor on, and nothing in the
    footnote is to blame for it (r3-M1).

    A case may be pincited by page or by paragraph and the unit is not known
    until its page map exists, so both are asked and both must land inside.
    """
    lo, hi = own_citation_bounds(raw, a, b)
    for unit in (("page", "para") if wtype == "case" else ("page",)):
        pos = insertion_offset(style, raw, work_type=wtype, unit=unit,
                               article_numbered=article_numbered)
        if pos is None:
            return (R_NOT_PROVABLY_OWN if part_holds_another_citation(raw, a, b)
                    else R_NO_INSERTION_POINT)
        if not (lo <= pos <= hi):
            return R_NOT_PROVABLY_OWN
    return None


def _harvest_metadata(w: dict, raw: str, hits: dict, key: str) -> None:
    """Fill this work's legal/case cite from ITS citation in `raw`, if empty.

    The region is bounded by the work's own title occurrence and by the next
    screened work's, so a part carrying two citations can still tell each
    work its own apparatus. First citation wins, as before: a later footnote
    cites the same work in short form, where there is nothing to read.
    """
    own = own_citation_region(raw, hits[key][1], _next_title_start(hits, key))
    if own is None:                      # ambiguity yields no metadata, ever
        return
    if w["type"] == "case":
        if w["case_cite"] is None:
            w["case_cite"] = extract_case_cite(own)
            if w["case_cite"]:
                w["start_page"] = int(w["case_cite"].split()[-1])
    elif w["legal_cite"] is None:
        w["legal_cite"] = extract_legal_cite(own)
        note_article_number(w, legal_cite_page(w["legal_cite"]))
        if w["legal_cite"] is None:
            # the slot holds no NUMBER, so _LEGAL_CITE read nothing there; an
            # eLocator sitting in it is still this work's page slot, and a
            # settled one is what makes the pincite read "e0241292, at 6"
            note_article_number(w, legal_cite_elocator(own))


def note_article_number(w: dict, page_slot: int | None,
                        explicit: bool = False) -> bool:
    """Record what this work's journal cite puts where a first folio goes, and
    say whether that is SETTLED to be an article number.

    An article-numbered journal (Elsevier, PLOS, eLife, Nature's online-only
    titles) prints an article ID in that slot — "146 \\textsc{J.\\ Fin.\\
    Econ.}\\ 103754 (2023)", whose real folios are 1-20. Read as a start page
    it is doubly wrong: the page map opens an anchor window around 103754 and
    finds nothing, and a pincite written after it says "103754, 6", which
    reads as page 6 of volume 146.

    Two kinds of witness, and only one of them settles anything here.

    EXPLICIT metadata — a citation record's `article_number`, or CrossRef's
    own article-number field — is the publisher saying the slot holds an ID.
    It settles the question at ANY width, five-digit article numbers
    (Scientific Reports 16724) included, and the page slot is emptied: with no
    start page the work is mapped from its own folios, which is how every
    other self-numbered PDF is mapped. An eLocator ("e0241292", PLOS's page
    slot for 10.1371/journal.pone.0241292) is the same fact in a different
    type and is stored as the string it is; whatever the type, the value
    stored is normalized, so nothing downstream has to re-read a spreadsheet
    cell's formatting (r13-M6).

    An ELOCATOR IN THE CITATION settles it too, and on evidence rather than
    suspicion: a printed first folio is a number, so a page slot that is not
    one cannot be a folio at any width. That is why `explicit` is not the
    only route to a settled answer, while a wide NUMBER stays a candidate.

    WIDTH is a suspicion and is recorded as one. A number past the widest real
    folio becomes an `article_number_candidate` and changes nothing else: the
    start page, the CrossRef page range and the map anchor all stay exactly
    what they would have been, because a wide number is as likely to be a
    genuine first folio ("8 \\textsc{IEEE Access}\\ 126951 (2020)", running
    126951-126964) as an ID, and only the artifact can tell the two apart.
    cmd_extract settles the candidate against the page map (r13-M2).

    The legal cite itself is untouched either way: it is the citation as the
    manuscript prints it, and the article number belongs in it.
    """
    if explicit:
        value = article_number_from_metadata(page_slot)
        if value is None:
            return False
        w["article_number"] = value
        w["article_number_candidate"] = None
        w["start_page"] = w["end_page"] = None
        return True
    if settled_article_number(w.get("article_number")) is not None:
        return True                      # already settled; nothing to revisit
    if isinstance(page_slot, str):
        # an eLocator read off the citation itself: letters are evidence, not
        # width, so this settles exactly as explicit metadata does
        value = settled_article_number(page_slot)
        if value is not None:
            w["article_number"] = value
            w["article_number_candidate"] = None
            w["start_page"] = w["end_page"] = None
            return True
        return False
    if is_article_number(page_slot):
        w["article_number_candidate"] = page_slot
    return False


# What a work record is DERIVED FROM. Two records agreeing on all of these
# describe the same citation of the same work, so what an earlier run settled
# about its pages still holds. Author, year and journal are deliberately not
# here: correcting a misspelt author in the screening spreadsheet changes no
# page range, and treating it as a different citation would throw away the
# very metadata this carry exists to keep.
_CITATION_IDENTITY = ("type", "title", "doi", "legal_cite", "case_cite")


def _read_prior_jsonl(path: Path) -> list[dict]:
    """Rows of a placement file a PREVIOUS run wrote, or [] where there is
    none or it cannot be read — this run starts from clean, as prior_works
    does; nothing here is allowed to stop a collect."""
    try:
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()
                if l.strip()]
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)]


# whitespace after text at the end of a line: what a blanked trailing comment
# leaves behind, and what a literal trailing space looks like
_TRAILING_BLANK_PAT = re.compile(r"\S[ \t]+\n")


def _fold_context(s: str) -> str:
    """`s` with its whitespace-only LINES removed and nothing else touched.

    A comment that owns its line — the marker the placement stage writes —
    masks to a line of blanks, which is the one difference the narrowing
    leaves in a context; a comment that trailed live text ("now%\\nhere")
    masks to blanks at the END of a text line, and that line stays as it is
    on both sides, so an old context that held one ("now \\nhere") never
    folds equal to a new one that does not ("now\\nhere"). Folding every run
    to one character lost exactly that evidence (r14r1A-M3, r14r2A-N2)."""
    return "\n".join(line for line in s.split("\n") if line.strip())


def comments_own_their_lines(region: str) -> bool:
    """Whether every LaTeX comment in `region` (live text) owns its line —
    nothing but whitespace between the line start and its `%`. Such a
    comment renders as nothing and leaves the surrounding line break a
    space; a `%` trailing live text eats the newline instead and joins the
    two lines ("now%\\nhere" renders "nowhere"), which the masked context —
    blanks where the comment was — cannot tell from the text it replaced
    (r14r1A-M3). Only a region that carries no such comment licenses the
    whitespace tolerance the quote carry rests on.

    One trailing comment is harmless and everywhere: the `%` right after an
    opening brace ("\\footnote{%", "\\footnote{% jg-c10", "\\footnote{%CITE-
    PLACED") suppresses a newline that no text depends on — TeX drops a
    leading space in the group either way — so it is exempt."""
    for a, _b in iter_comments(region):
        before = region[region.rfind("\n", 0, a) + 1:a].rstrip()
        if before and not before.endswith("{"):
            return False
    return True


def carry_narrowed_quotes(prior_targets: list[dict], targets: list[dict],
                          quotes: list[dict],
                          licensed: set[int] | None = None
                          ) -> tuple[list[str], list[str]]:
    """Re-key the quotes.jsonl rows of every target whose citation NARROWED
    since the previous collect. Returns (occurrence ids re-keyed, occurrence
    ids whose stale row was dropped); `quotes` is edited in place and must
    be written back when either list is non-empty.

    The context hash covers the citation string, so a target whose stored
    string was a whole `;`-part — prose, a marker line, the citation — and
    is now the citation alone hashes differently, and its located quote,
    keyed to the old hash, would read as stale: eleven live quotes, each a
    body passage the locator found for exactly this proposition, and the
    fix that made their targets placeable would have discarded them (r14).

    The carry is licensed on every one of these, all checked:
    - the same occurrence id (same work, same footnote, same instance in
      document order), AND the (footnote, work) family the same SIZE as
      before: a wide target that held two citations of one work and is now
      two targets cannot say which of them its quote was located for, and
      the substring test alone hands it to the first (r14r1A-M2);
    - the SAME context up to the fold _fold_context describes — token for
      token what the locator saw, with a blanked comment LINE folded away
      but a space-to-newline change kept — so a proposition edited at the
      same time still stales the quote;
    - the footnote's live region carrying no comment that trails live text
      (`licensed`, computed by collect with comments_own_their_lines): such a
      comment changes what renders while the masked context cannot see it
      (r14r1A-M3). `licensed` None means every footnote is (the tests' bare
      call), which callers with the tex never pass;
    - the new citation a verbatim substring of the old one, so it is that
      citation with less around it and never a different one.
    A row already keyed to the new hash supersedes the stale one, which is
    dropped rather than left in front of it (apply uses the first row).
    """
    prior = {p.get("occurrence_id"): p for p in prior_targets}

    def fam(rows):
        out: dict[tuple, int] = {}
        for r in rows:
            k = (r.get("footnote_number"), r.get("cite_key"))
            out[k] = out.get(k, 0) + 1
        return out

    fam_old, fam_new = fam(prior_targets), fam(targets)
    rekey: dict[tuple[str, str], str] = {}
    for t in targets:
        p = prior.get(t["occurrence_id"])
        if not p or p.get("context_hash") == t["context_hash"]:
            continue
        old, new = p.get("citation_raw") or "", t["citation_raw"]
        if not old or new == old or new not in old:
            continue                  # not a narrowing (a pincited citation WIDENS)
        k = (t.get("footnote_number"), t.get("cite_key"))
        if fam_old.get(k) != fam_new.get(k):
            print(f"collect: {t['occurrence_id']}: the citation narrowed but the "
                  "work's citations in this footnote changed in number — its "
                  "located quote is not carried (which citation it was found "
                  "for cannot be told); locate again", flush=True)
            continue
        if licensed is not None and t.get("footnote_number") not in licensed:
            print(f"collect: {t['occurrence_id']}: the citation narrowed but a "
                  "comment in the footnote's region trails live text, which "
                  "the context cannot see through — its located quote is not "
                  "carried; locate again", flush=True)
            continue
        if _TRAILING_BLANK_PAT.search(p.get("context") or ""):
            # the OLD context is all this run has of the old manuscript, and
            # a blank at the end of a text line in it is either a literal
            # space or a comment that trailed live text ("now%\nhere",
            # rendering "nowhere") — the two mask alike, and the licence
            # above can only inspect the NEW tex (r14r3A-M1). Refused, loudly.
            print(f"collect: {t['occurrence_id']}: the citation narrowed but the "
                  "previous context has whitespace at the end of a text line, "
                  "which may have been a comment trailing live text — its "
                  "located quote is not carried; locate again", flush=True)
            continue
        if _fold_context(p.get("context") or "") != _fold_context(t["context"]):
            continue
        rekey[(t["occurrence_id"], p["context_hash"])] = t["context_hash"]
    taken = {(q.get("occurrence_id"), q.get("context_hash")) for q in quotes}
    moved, drop = [], []
    for i, q in enumerate(quotes):
        nh = rekey.get((q.get("occurrence_id"), q.get("context_hash")))
        if nh is None:
            continue
        if (q.get("occurrence_id"), nh) in taken:
            drop.append(i)               # a fresh row under the new hash wins
            continue
        q["context_hash"] = nh
        moved.append(q["occurrence_id"])
    dropped = []
    for i in reversed(drop):
        print(f"collect: {quotes[i].get('occurrence_id')}: stale quote row "
              "dropped — a fresh row already carries the narrowed target's "
              "hash", flush=True)
        dropped.append(quotes[i].get("occurrence_id"))
        del quotes[i]
    return moved, dropped


def carry_settled_pages(works: dict, prior: dict) -> list[str]:
    """Restore into `works` what an earlier run SETTLED about each work's
    pages, for every citation that has not changed. Returns the keys carried.

    collect regenerates works.json from the citation records and the
    manuscript, and neither of those holds a page range: CrossRef's is
    fetched once, by acquire, for rows it actually acquires. So a re-collect
    reset every acquired work's range to None and acquire — resume-safe, and
    right to be — skipped the rows that already had an artifact, which left
    extract deriving a start page from the legal cite with no end page at
    all. A correct 126951-126964 map became a positional 1-14 one and the
    cite's own folios were reported as an article number (r13-M4).

    What is restored is only what this run has no answer of its own for: a
    citation record naming an article number, or a case cite naming a start
    page, still wins outright. Nothing is restored across a CHANGED citation
    — an edited title, a corrected DOI, a different legal cite — because the
    range was derived from the old one.
    """
    carried = []
    for key, w in works.items():
        old = prior.get(key)
        if not isinstance(old, dict):
            continue
        if any(w.get(f) != old.get(f) for f in _CITATION_IDENTITY):
            continue
        if w.get("article_number") is not None or w.get("start_page") is not None:
            continue                      # this run settled it for itself
        art = settled_article_number(old.get("article_number"))
        if art is not None:
            w["article_number"] = art
            w["article_number_candidate"] = None
            w["start_page"] = w["end_page"] = None
            carried.append(key)
            continue
        start, end = old.get("start_page"), old.get("end_page")
        if isinstance(start, int) and not isinstance(start, bool) and start > 0:
            w["start_page"] = start
            if isinstance(end, int) and not isinstance(end, bool) and end > 0:
                w["end_page"] = end
            carried.append(key)
    return carried


def cmd_collect(cfg: dict) -> int:
    # collect REGENERATES targets.jsonl, so a rekey a crash left half-applied
    # has to be closed before it: rolled back afterwards, the recovery would
    # put a stale targets body over the fresh one (r2-M7). open_pincite_dir is
    # the one boundary every reader of these files passes (r3-M2)
    from pincite.stages import open_pincite_dir
    pdir = open_pincite_dir(pincite_dir(cfg))
    placement = pdir.parent
    # what a PREVIOUS run of this pass settled, read before the regeneration
    # overwrites it: the page range acquire fetched and the article number
    # extract adopted are in no citation record and in no manuscript, so a
    # re-collect that did not carry them forward simply lost them (r13-M4)
    prior_works = {}
    if (pdir / "works.json").exists():
        try:
            prior_works = json.loads(
                (pdir / "works.json").read_text(encoding="utf-8"))
        except (ValueError, OSError):
            prior_works = {}          # unreadable: this run starts from clean
        if not isinstance(prior_works, dict):
            prior_works = {}
    citations = json.loads((placement / "citations.json").read_text(encoding="utf-8"))
    tex = Path(cfg["output_tex"]).read_text(encoding="utf-8")
    footnotes = extract_footnotes(tex)

    works, targets, dropped = {}, [], {}
    for rec in citations:
        key, title = rec["cite_key"], rec.get("title", "")
        wtype = work_type(rec)
        # case names are short ("Roe v. Wade" normalizes to 8 chars); every
        # other type needs enough title to match safely inside a footnote
        if len(norm_title(title)) < (8 if wtype == "case" else 15):
            dropped[key] = "title too short to match safely"
            continue
        works[key] = {"type": wtype, "title": title, "authors": rec.get("authors", ""),
                      "year": rec.get("year", ""), "journal": rec.get("journal", ""),
                      "doi": (rec.get("doi") or "").strip() or None,
                      "legal_cite": None, "case_cite": None,
                      "start_page": None, "end_page": None,
                      # the article ID an article-numbered journal prints
                      # where a first folio would go, SETTLED (the citation
                      # record named one) or merely SUSPECTED (the cite's page
                      # slot is too wide to be a folio) — see
                      # note_article_number for why the two are not one field
                      "article_number": None, "article_number_candidate": None}
        # the screening record is explicit metadata and outranks every later
        # reading: a publisher's article number is one whatever its width,
        # where the width test would have called 16724 an ordinary folio
        explicit_art = rec.get("article_number")
        if not note_article_number(works[key], explicit_art, explicit=True) \
                and explicit_art is not None and str(explicit_art).strip():
            # a value the record names and nothing here can read is an
            # operator-facing mistake, not a work to pincite as ordinary
            raise ValueError(
                f"citations.json[{key!r}]: article_number "
                f"{explicit_art!r} is not an article number — a positive "
                "integer (103754) or an eLocator string (\"e0241292\"). "
                "Leave the column empty where a work has none")
    # citations are matched in a comment-masked copy of the manuscript, whose
    # offsets are identical to the live one: the raw is sliced back out of the
    # real tex so it stays a verbatim substring apply can find and edit
    masked = mask_tex_comments(tex)
    style = cfg["citation_style"]
    ambiguous: dict[str, set[str]] = {}
    commented: set[str] = set()
    cocited: dict[str, set[str]] = {}
    declined: list[dict] = []
    # what declined each work, so a one-line summary is written only where it
    # explains EVERY one of that work's occurrences. "Every citation shares a
    # footnote part with X" is false of a work also declined somewhere the
    # formatter simply named no insertion point, and a false summary sends
    # the operator to the wrong footnote for the wrong reason (r3-M1)
    causes: dict[str, set[str]] = {}
    for fn in footnotes:
        cstart = fn.start + len(_FOOTNOTE_OPEN)
        content = masked[cstart:fn.end - 1]
        context = None
        instances: dict[str, int] = {}
        # part_spans gives each part its own span even when two are identical,
        # and is the same splitter apply locates the live citations with. The
        # live body rides along so a comment that owns its line — the
        # %CITE-PLACED marker the convention writes above a placed citation,
        # an author's own-line note — ends a part exactly as a `;` does
        for rel, rel_end in part_spans(content, raw=tex[cstart:fn.end - 1]):
            part = content[rel:rel_end]
            start = cstart + rel
            raw = tex[start:start + len(part)]
            part_norm, part_idx = norm_offsets(part)
            # WHERE each work's title sits, not merely THAT it is in there:
            # the rules below all turn on the occurrence's position
            hits: dict[str, tuple[int, int]] = {}
            for k, w in works.items():
                nt = norm_title(w["title"])
                if not nt:
                    continue
                spans = title_spans(part, part_norm, part_idx, nt)
                own, why = [], None
                for sp in spans:
                    reason = title_is_this_citation(part, *sp, work=w)
                    if reason is None:
                        own.append(sp)
                    elif why is None:
                        why = reason
                if own:
                    hits[k] = own[0]
                elif spans:
                    # the title is in the part, but not as this work's own
                    # citation: report the near miss with the reason it was
                    # refused, since a work whose citations all look like
                    # this has a real citation here that belongs to nobody
                    # screened
                    causes.setdefault(k, set()).add("title")
                    declined.append({"cite_key": k, "footnote": fn.number,
                                     "reason": why})
            if not hits:
                continue
            # DISJOINT occurrences are two citations in one part — Bluebook
            # separates co-cited authorities with sentence punctuation as
            # readily as with the semicolon part_spans splits on. collect
            # cannot split them and apply edits a whole part, so a pincite
            # for either would land in whichever citation the formatter
            # reaches first; neither work claims the part.
            order = sorted(hits, key=lambda k: hits[k])
            pairs = [(x, y) for i, x in enumerate(order) for y in order[i + 1:]]
            if any(hits[x][1] <= hits[y][0] for x, y in pairs):
                reason = (f"footnote part cites {len(order)} works ("
                          + ", ".join(order)
                          + "); collect splits citations on ';' only")
                for k in order:
                    cocited.setdefault(k, set()).update(order)
                    causes.setdefault(k, set()).add("cocited")
                    declined.append({"cite_key": k, "footnote": fn.number,
                                     "reason": reason})
                # the METADATA is still each work's own — bounded by its
                # title on the left and the next citation's on the right, it
                # never was the part read whole — and dropping it with the
                # target would cost a work its start page over a citation it
                # really is cited in (live: kahan-rock's "48 J. Corp. L.
                # 497"). Only where every occurrence is disjoint, though: a
                # part mixing a co-cited work with a nested title has no
                # unambiguous region for either, and a guess is what this
                # whole fix exists to refuse.
                if raw == part and all(hits[x][1] <= hits[y][0]
                                       for x, y in pairs):
                    for k in order:
                        _harvest_metadata(works[k], raw, hits, k)
                continue
            # The citation the part does not split may also be one NOBODY
            # screened, and so invisible to the title matching above. A target
            # is authorized only on PROOF that the pincite lands between the
            # head of this work's citation and the head of the next, and a
            # formatter that names no offset at all proves nothing anywhere
            # (r1-M1, r2-M1, r2-M2, r3-M1). Each work keeps its OWN reason:
            # blaming a neighbour for a refusal the citation's own shape
            # caused sends the operator looking for a citation that is not
            # there.
            # an explicit article number from the citation record is known
            # here, and the formatter's answer for a slot printing an
            # article designator depends on it (r14-B)
            refusals = {k: pincite_placement_refusal(
                part, *hits[k], style, works[k]["type"],
                article_numbered=works[k].get("article_number") is not None)
                for k in sorted(hits)}
            if any(refusals.values()):
                for k in sorted(hits):
                    causes.setdefault(k, set()).add("refusal")
                    declined.append({"cite_key": k, "footnote": fn.number,
                                     "reason": refusals[k] or R_PART_DECLINED})
                # the metadata is still each work's own — own_citation_region
                # stops at the boundary, and yields nothing where the boundary
                # is all that closed the region
                if raw == part:
                    for k in hits:
                        _harvest_metadata(works[k], raw, hits, k)
                continue
            # OVERLAPPING occurrences are one citation whose title contains a
            # shorter work's: with "Corporate Governance" and "Corporate
            # Governance in China" both cited, the shorter title also sits
            # inside the longer work's citation, and two targets over one span
            # collide when apply edits the tex
            longest = max(len(norm_title(works[k]["title"])) for k in hits)
            tied = sorted(k for k in hits
                          if len(norm_title(works[k]["title"])) == longest)
            key = tied[0] if len(tied) == 1 else resolve_ambiguous(tied, works, part)
            if key is None:
                reason = "ambiguous title match (" + ", ".join(tied) + ")"
                for k in tied:
                    ambiguous.setdefault(k, set()).update(tied)
                    causes.setdefault(k, set()).add("ambiguous")
                    declined.append({"cite_key": k, "footnote": fn.number,
                                     "reason": reason})
                continue
            if raw != part:
                # a comment opens inside the span — trailing live text on its
                # line, or inside a brace group, since an own-line one at
                # depth zero ended the part above: an insertion anchor could
                # land behind the %, where the pincite would never render
                commented.add(key)
                causes.setdefault(key, set()).add("comment")
                declined.append({"cite_key": key, "footnote": fn.number,
                                 "reason": "citation spans a LaTeX comment"})
                continue
            _harvest_metadata(works[key], raw, hits, key)
            if context is None:
                context = footnote_context(masked, fn.start, fn.end, style)
            # one footnote can cite one work twice, at two different pages;
            # the first keeps the plain id, later ones are suffixed so their
            # locator rows and edits never collapse into the first one's
            n = instances.get(key, 0) + 1
            instances[key] = n
            targets.append({"occurrence_id": f"{key}#fn{fn.number}"
                            + ("" if n == 1 else f".{n}"), "cite_key": key,
                            "footnote_number": fn.number, "citation_raw": raw,
                            "context": context,
                            "context_hash": context_hash(raw, context)})

    # acquire downloads whatever works.json lists, so a record the placer never
    # used must not appear there (cited-works-only, per the AUP posture)
    placed = {t["cite_key"] for t in targets}
    declined_keys = {d["cite_key"] for d in declined}
    for key in [k for k in works if k not in placed]:
        del works[key]
        # each summary speaks for EVERY occurrence of the work ("every
        # citation ..."), so it is written only where one cause declined them
        # all; a mixed record falls through to the per-footnote rows below
        only = causes.get(key) or set()
        if key in ambiguous and only == {"ambiguous"}:
            dropped[key] = "ambiguous title match (" + ", ".join(sorted(ambiguous[key])) + ")"
        elif key in commented and only == {"comment"}:
            dropped[key] = "every citation spans a LaTeX comment"
        elif key in cocited and only == {"cocited"}:
            # its citation IS in the manuscript; collect just cannot separate
            # it from the one beside it, which is a different fact from never
            # having been cited and a different fix for the operator
            dropped[key] = ("every citation shares a footnote part with "
                            + ", ".join(sorted(cocited[key] - {key})))
        elif key in declined_keys:
            # None: the per-footnote rows below say it, and say it better. A
            # work declined in every footnote it appears in has a footnote
            # number and a reason on record, and the summary "no footnote
            # match" is neither — it is what the operator would otherwise
            # have to re-derive by hand (r1-m2)
            dropped[key] = None
        else:
            dropped[key] = "no footnote match"
    unmatched = [{"cite_key": rec["cite_key"], "reason": dropped[rec["cite_key"]]}
                 for rec in citations
                 if dropped.get(rec["cite_key"], "") is not None
                 and rec["cite_key"] in dropped]
    # occurrences declined on their own (the work itself may be placed
    # elsewhere, or dropped with its detail kept above) are reported too:
    # a dropped citation is a missing pincite
    unmatched += [d for d in declined
                  if dropped.get(d["cite_key"], "") is None
                  or d["cite_key"] not in dropped]

    carried = carry_settled_pages(works, prior_works)
    (pdir / "works.json").write_text(json.dumps(works, indent=2, ensure_ascii=False),
                                     encoding="utf-8")
    # what a previous run LOCATED is carried too, across a citation that only
    # narrowed: the rows are re-keyed before the regeneration overwrites the
    # targets they were keyed against, and both files go down as one commit,
    # so a crash between them cannot leave the quotes keyed to hashes nothing
    # on disk carries any more
    from pincite.stages import _commit_all
    quotes = _read_prior_jsonl(pdir / "quotes.jsonl")
    # the region the context is built from — the prose window and the
    # footnote — read LIVE, so a `%` that trails text and joins two lines
    # withholds the carry's whitespace tolerance (r14r1A-M3)
    licensed: set[int] = set()
    for fn in footnotes:
        pre = tex[:fn.start]
        cut = pre.rfind("\n\n", 0, max(0, pre.rfind("\n\n")))
        if comments_own_their_lines(tex[max(0, cut):fn.end]):
            licensed.add(fn.number)
    narrowed, dropped = carry_narrowed_quotes(
        _read_prior_jsonl(pdir / "targets.jsonl"), targets, quotes, licensed=licensed)
    writes = [(pdir / "targets.jsonl",
               "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in targets))]
    if narrowed or dropped:
        writes.append((pdir / "quotes.jsonl",
                       "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in quotes)))
    _commit_all(writes)
    if narrowed:
        print("collect: re-keyed the located quote(s) of "
              + ", ".join(sorted(set(narrowed)))
              + " — the citation narrowed to the part a comment line bounds; "
              "the context is unchanged", flush=True)
    # a located quote whose occurrence is gone — its citation removed, its
    # work dropped from the screening records — is data the operator paid
    # for, and nothing else reports it: apply joins quotes to targets and
    # never sees a quote with none (r14r2A-N3)
    live_ids = {t["occurrence_id"] for t in targets}
    orphans = sorted({q.get("occurrence_id") for q in quotes
                      if q.get("occurrence_id") not in live_ids and q.get("quote")})
    if orphans:
        print("collect: located quote(s) with NO target any more (citation "
              "removed, footnote renumbered, or work dropped from "
              "citations.json): " + ", ".join(map(str, orphans))
              + " — re-collect changed nothing of them; repin or delete by hand",
              flush=True)
    (pdir / "unmatched.json").write_text(json.dumps(unmatched, indent=2, ensure_ascii=False),
                                         encoding="utf-8")
    # an article-numbered work is pincited and mapped differently from every
    # other article, and nothing downstream says so out loud: the operator
    # reads "no start-page metadata" on the map and has no way to tell a
    # working paper from a journal article whose folios simply are not in its
    # citation. Named here, where the fact is established — and named for what
    # it IS, because a candidate is still an ordinary article until extract
    # checks the number against the artifact's own folios.
    article_numbered = sorted(k for k, w in works.items()
                              if w.get("article_number") is not None)
    candidates = sorted(k for k, w in works.items()
                        if w.get("article_number") is None
                        and w.get("article_number_candidate") is not None)
    for k in article_numbered:
        # a carried number was settled by an earlier run, not by this one's
        # metadata, and saying "explicit" of it would send the operator
        # looking for a column that does not name it
        witness = "carried forward" if k in carried else "explicit"
        print(f"collect {k}: article-numbered ({witness}) "
              f"({works[k]['article_number']}) — mapped from the article's "
              "own folios and pincited \"<article no.>, at <page>\"",
              flush=True)
    for k in candidates:
        print(f"collect {k}: article-number candidate "
              f"({works[k]['article_number_candidate']}) — too wide for a "
              "folio, but a wide first folio is real too; extract settles it "
              "against the PDF's own page numbers", flush=True)
    if carried:
        # said out loud because the values came from no file the operator
        # just edited: they are what an earlier acquire and extract settled
        print("collect: kept the settled page range or article number of "
              + ", ".join(sorted(carried))
              + " (citation unchanged since the last run)", flush=True)
    extra = "".join([
        f", {len(article_numbered)} article-numbered" if article_numbered else "",
        f", {len(candidates)} article-number candidates" if candidates else "",
    ])
    print(f"collect: {len(works)} works, {len(targets)} targets, "
          f"{len(unmatched)} unmatched{extra} -> {pdir}")
    return 0


# Which options each subcommand consumes: exactly the ones main()'s dispatch
# forwards to that stage. One flat parser drives every stage, so before this
# every subcommand accepted every option and silently dropped the ones it does
# not read — `apply --retire --occurrence <id>` parsed clean and ran the whole
# manuscript-wide apply path with the retirement thrown away (r2-13). The
# options stay on the one parser (subparsers would move --config behind the
# subcommand and break the documented `pincite_pass.py <cmd> --config ...`
# ordering); a misplaced one is refused here instead, before load_cfg, so a
# rejected invocation cannot have touched the placement directory.
_COMMAND_OPTIONS = {
    "collect": (),
    "acquire": ("headed",),
    "extract": ("headed",),
    "apply": ("headed",),
    "adopt": ("key", "pdf"),
    "repin": ("occurrence", "citation", "key", "retire"),
}
_ALL_OPTIONS = {name for names in _COMMAND_OPTIONS.values() for name in names}


def _reject_foreign_options(ap: argparse.ArgumentParser,
                            args: argparse.Namespace) -> None:
    """Exit nonzero when an option belongs to another subcommand.

    Presence is read as "differs from the parser's default" rather than by
    scanning argv, so `--retire`, `--occurrence=X`, `--citation ""` and any
    unambiguous argparse abbreviation of them are all caught alike.
    """
    allowed = set(_COMMAND_OPTIONS[args.command])
    stray = [name for name in sorted(_ALL_OPTIONS)
             if name not in allowed
             and getattr(args, name) != ap.get_default(name)]
    if stray:
        ap.error(args.command + " does not take "
                 + ", ".join("--" + name for name in stray))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["collect", "acquire", "adopt", "extract",
                                        "apply", "repin"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--headed", action="store_true", help="acquire: open a visible browser for login/MFA")
    ap.add_argument("--occurrence", help="repin: occurrence_id of the single target to re-pin")
    ap.add_argument("--citation", help="repin: replacement citation_raw (default: keep the stored one)")
    ap.add_argument("--retire", action="store_true",
                    help="repin: un-place the occurrence (drop its pincite "
                         "map entry and quote rows; the pincite must already "
                         "be edited out of the footnote)")
    ap.add_argument("--key", help="adopt: cite_key the PDF belongs to; "
                                 "repin: re-bind the target to this cite_key")
    ap.add_argument("--pdf", help="adopt: the hand-acquired PDF to integrate")
    args = ap.parse_args()
    _reject_foreign_options(ap, args)
    cfg = load_cfg(args.config)
    if args.command == "collect":
        return cmd_collect(cfg)
    from pincite import stages  # Tasks 5 and 8 fill these in
    if args.command == "repin":
        if not args.occurrence:
            ap.error("repin requires --occurrence")
        return stages.cmd_repin(cfg, args.occurrence, args.citation, key=args.key,
                                retire=args.retire)
    if args.command == "adopt":
        if not args.key or not args.pdf:
            ap.error("adopt requires --key and --pdf")
        return stages.cmd_adopt(cfg, args.key, args.pdf)
    return {"acquire": stages.cmd_acquire, "extract": stages.cmd_extract,
            "apply": stages.cmd_apply}[args.command](cfg, headed=args.headed)


if __name__ == "__main__":
    sys.exit(main())
