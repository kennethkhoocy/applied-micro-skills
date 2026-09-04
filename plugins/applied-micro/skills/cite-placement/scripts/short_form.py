#!/usr/bin/env python3
"""
Phase 6: Bluebook short-form post-processing.

Converts repeated full citations to Id., supra note N, and inserts
hereinafter for same-author disambiguation.

Usage:
    python scripts/short_form.py --input Manuscript_cited.tex --output Manuscript_cited.tex
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pincite.formatter import (extract_pincite,  # noqa: E402
                               settled_article_number)
from pincite.stages import open_pincite_dir  # noqa: E402


# ── Data structures ──────────────────────────────────────────────────


@dataclass
class Citation:
    """A single citation within a footnote."""

    raw: str  # Original text of this citation
    signal: str  # Introductory signal (e.g., "See", "See also", "")
    author_raw: str  # Full author string as written
    author_key: str  # Normalized: last name(s) for identity
    title: str  # Title text (without \textit{} or \textsc{})
    title_cmd: str  # "textit" or "textsc"
    identity_key: str  # author_key + "|" + normalized title
    is_short_form: bool = False  # Already a supra/Id. reference
    year: str = ""  # Publication year (extracted for APA short form)
    footnote: int | None = None  # Footnote this citation sits in (pincite lookup)
    instance: int = 1  # Which citation of this work in that footnote (1-based)
    comment_prefix: str = ""  # Comment lines above it (%CITE-PLACED marker)


@dataclass
class Footnote:
    """A single footnote in the document."""

    number: int  # Sequential footnote number (1-based)
    start: int  # Character offset of \footnote{ in the file
    end: int  # Character offset after closing }
    content: str  # Text inside \footnote{...} (marker stripped)
    has_marker: bool = False  # True if a leading %CITE-PLACED marker was stripped
    citations: list[Citation] = field(default_factory=list)
    skip: bool = False  # True if footnote should not be processed
    tail_comments: str = ""  # Comment lines after the last citation


@dataclass
class WorkInfo:
    """Tracks a unique work across the document."""

    identity_key: str
    author_key: str
    title: str
    title_cmd: str
    first_fn: int  # Footnote number of first full occurrence
    short_title: str = ""  # Set if hereinafter needed
    needs_hereinafter: bool = False
    year: str = ""  # Publication year (for APA short form)


# ── Style configuration ─────────────────────────────────────────────

_DEFAULT_SIGNALS = [
    "See generally", "See also", "But see", "But cf.",
    "Compare", "Cf.", "See", "E.g.,",
]

_DEFAULT_SHORT_FORMS = {
    "ibid_term": "\\textit{Id.}",
    "ibid_require_sole_citation": True,
    "ibid_require_immediately_preceding": True,
    "supra_template": "{signal}{author}, \\textit{{supra}} note {n}",
    "supra_with_short_title_template": (
        "{signal}{author}, \\textit{{{short_title}}}, "
        "\\textit{{supra}} note {n}"
    ),
    "hereinafter_template": "[hereinafter \\textit{{{short_title}}}]",
    "use_hereinafter": True,
    "et_al_threshold": 3,
    "et_al_format": "{first_author} et al.",
    "two_author_format": "{first_author} \\& {second_author}",
}

_DEFAULT_MERGE = {
    "separator": "; ",
    "lowercase_signals_after_first": True,
    "end_punctuation": ".",
}

# How a pincite carried over from a full citation attaches to a short form.
# A style whose multi-page form differs (APA's "pp." against "p.") adds
# "{kind}_suffix_range" to its JSON pincite block; without one the plain
# suffix serves both.
_DEFAULT_PINCITE = {"id_suffix": " at {pages}", "supra_suffix": ", at {pages}"}

_RANGE_PAGES = re.compile(r"\d\s*(?:--|[-\u2013])\s*\d")


@dataclass
class StyleConfig:
    """Loaded style configuration."""
    style_id: str = "bluebook"
    signals: list[str] = field(default_factory=lambda: list(_DEFAULT_SIGNALS))
    short_forms: dict = field(default_factory=lambda: dict(_DEFAULT_SHORT_FORMS))
    merge: dict = field(default_factory=lambda: dict(_DEFAULT_MERGE))
    pincite: dict = field(default_factory=lambda: dict(_DEFAULT_PINCITE))
    signal_pattern: re.Pattern = field(default=None)
    signal_literals: list[str] = field(default_factory=list)
    signal_lowercase_re: re.Pattern = field(default=None)

    def __post_init__(self):
        self._rebuild_patterns()

    def _rebuild_patterns(self):
        self.signal_literals = list(self.signals)
        if self.signals:
            escaped = [re.escape(s) for s in self.signals]
            self.signal_pattern = re.compile(
                r"^(" + "|".join(escaped) + r")\s+", re.IGNORECASE
            )
            self.signal_lowercase_re = re.compile(
                r"^(" + "|".join(re.escape(s) for s in self.signals) + r")(\s)",
                re.IGNORECASE,
            )
        else:
            self.signal_pattern = re.compile(r"(?!)")
            self.signal_lowercase_re = re.compile(r"(?!)")


def load_style(style_id: str, skill_dir: str | None = None) -> StyleConfig:
    """Load a style JSON config and return a StyleConfig."""
    if skill_dir is None:
        skill_dir = str(Path(__file__).parent.parent)

    style_path = Path(skill_dir) / "references" / "styles" / f"{style_id}.json"
    if not style_path.is_file():
        print(f"  Warning: style config not found: {style_path}, using Bluebook defaults")
        return StyleConfig()

    raw = json.loads(style_path.read_text(encoding="utf-8"))
    cfg = StyleConfig(
        style_id=raw.get("style_id", style_id),
        signals=raw.get("signals", list(_DEFAULT_SIGNALS)),
        short_forms={**_DEFAULT_SHORT_FORMS, **raw.get("short_forms", {})},
        merge={**_DEFAULT_MERGE, **raw.get("merge", {})},
        pincite={**_DEFAULT_PINCITE, **raw.get("pincite", {})},
    )
    return cfg


# ── Pincite carry-through ────────────────────────────────────────────


def _norm_title(s: str) -> str:
    """Same normalization the pincite pass matches titles with."""
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _load_json_dict(path: Path) -> tuple[dict, bool]:
    """(contents, file was there). A malformed file reads as empty-but-there."""
    if not path.is_file():
        return {}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}, True
    return (data if isinstance(data, dict) else {}), True


class PinciteIndex:
    """What the pincite pass (Phase 5.5) recorded about this manuscript.

    Three tiers: placement/pincite/pincites.json is authoritative (the apply
    stage writes {occurrence_id: pages} for every pincite it inserted);
    works.json supplies work types for a type-aware pattern extraction; with
    neither file present nothing is loaded and extraction runs exactly as it
    did before the pass existed.

    works.json also supplies each work's SETTLED article number, which is the
    other half of reading a pincite back. An article-numbered journal's page
    hangs off ", at 6" rather than ", 6", and a Phase 6 that did not know it
    read no page at all: the second consecutive cite to such a work rendered
    a bare "\\textit{Id.}" and silently carried the first one's page forward
    (r13-M1).
    """

    def __init__(self, pincite_dir: Path | None = None):
        self.pages: dict[str, str] = {}
        self.has_pages_file = False
        self.types: dict[str, str] = {}
        self.article_numbers: dict[str, int | str] = {}
        self.titles: list[tuple[str, str]] = []  # (normalized title, cite key)
        if pincite_dir is None or not pincite_dir.is_dir():
            return
        # the same door the stages enter by: a repin commit a crash tore is
        # closed before pincites.json is read, so this index never publishes
        # a page the recovery is about to roll back (r3-M2)
        pincite_dir = open_pincite_dir(pincite_dir)
        pages, self.has_pages_file = _load_json_dict(pincite_dir / "pincites.json")
        self.pages = {k: str(v).strip() for k, v in pages.items()
                      if isinstance(v, (str, int)) and str(v).strip()}
        works, _ = _load_json_dict(pincite_dir / "works.json")
        for key, w in works.items():
            if not isinstance(w, dict):
                continue
            self.types[key] = w.get("type") or "article"  # old runs lack "type"
            # presence answers, never width: the fact was settled upstream by
            # explicit metadata or by the page map. What counts as a witness
            # is the pass's own reader and not a second opinion — Phase 6
            # reading the field more narrowly than the stage that wrote it is
            # how a pincited citation came back with no page (r13-M1/M5)
            art = settled_article_number(w.get("article_number"))
            if art is not None:
                self.article_numbers[key] = art
            norm = _norm_title(w.get("title", ""))
            if len(norm) >= 15:  # collect's floor: shorter titles match unsafely
                self.titles.append((norm, key))
        self.titles.sort(key=lambda t: -len(t[0]))  # longest title wins

    def cite_key(self, raw: str) -> str | None:
        """The work this citation string is, by title containment."""
        norm = _norm_title(raw)
        for title, key in self.titles:
            if title in norm:
                return key
        return None

    @staticmethod
    def occurrence_id(key: str, fn_number: int, instance: int = 1) -> str:
        """collect's id scheme: the first citation of a work in a footnote is
        plain, later ones carry their 1-based instance."""
        return f"{key}#fn{fn_number}" + ("" if instance <= 1 else f".{instance}")

    def pages_for(self, style_id: str, raw: str, fn_number: int | None,
                  instance: int = 1) -> str | None:
        key = self.cite_key(raw)
        if self.has_pages_file:
            if key is not None and fn_number is not None:
                # one footnote can cite one work twice at two different pages,
                # and the second occurrence's id is suffixed. Only this
                # instance's entry may be read: falling back to the first
                # instance's page would hand the second citation a page the
                # locator found for a different proposition.
                hit = self.pages.get(self.occurrence_id(key, fn_number, instance))
                if hit:
                    return hit
            # No entry means the pass placed no pincite here. For a book or a
            # chapter that settles it: extraction would read a title ending in
            # a number as pages (formatter._EXTRACT_BOOK documents the case).
            if key is not None and self.types.get(key) in ("book", "chapter"):
                return None
        work_type = self.types.get(key, "article") if key is not None else "article"
        artnum = key is not None and key in self.article_numbers
        return extract_pincite(style_id, raw, work_type=work_type,
                               article_numbered=artnum) or None


# Module-level defaults (overridden by process())
_style = StyleConfig()
_pincites = PinciteIndex()


def pincite_pages(style: StyleConfig, raw: str, fn_number: int | None = None,
                  instance: int = 1) -> str | None:
    """Pages a full citation carries, or None. Unknown styles carry nothing."""
    try:
        return _pincites.pages_for(style.style_id, raw, fn_number, instance)
    except KeyError:
        return None


def pincite_suffix(style: StyleConfig, raw: str, kind: str,
                   fn_number: int | None = None, instance: int = 1) -> str:
    """kind: 'id' or 'supra'. Returns '' when the raw has no pincite."""
    pages = pincite_pages(style, raw, fn_number, instance)
    if not pages:
        return ""
    block = getattr(style, "pincite", _DEFAULT_PINCITE)
    tmpl = None
    if _RANGE_PAGES.search(pages):
        tmpl = block.get(f"{kind}_suffix_range")
    if not tmpl:
        tmpl = block.get(f"{kind}_suffix", _DEFAULT_PINCITE[f"{kind}_suffix"])
    return tmpl.format(pages=pages)


def lowercase_signal_after_first(parts: list[str], style: StyleConfig) -> list[str]:
    """Lowercase the leading signal in all parts after the first."""
    if not style.merge.get("lowercase_signals_after_first", True):
        return parts
    result = []
    for i, part in enumerate(parts):
        if i == 0:
            result.append(part)
        else:
            m = style.signal_lowercase_re.match(part)
            if m:
                lowered = m.group(1)[0].lower() + m.group(1)[1:]
                result.append(lowered + m.group(2) + part[m.end():])
            else:
                result.append(part)
    return result


MARKER = "%CITE-PLACED"

STOP_WORDS = {
    "a", "an", "the", "of", "in", "on", "for", "and", "or",
    "to", "from", "with", "by", "at", "is", "are", "was", "were",
}


# ── Line endings ─────────────────────────────────────────────────────


def detect_newline(path: str | Path) -> str:
    r"""The terminator a file already uses: ``\r\n``, ``\n``, or ``\r``.

    ``read_text`` translates every terminator to ``\n`` on the way in and
    ``write_text`` translates it back to ``os.linesep`` on the way out, so on
    Windows a single pass over an LF manuscript rewrites every line in the
    file — a whole-file diff for a two-footnote edit. Reading the bytes is the
    only way to learn what the input actually had.

    A file whose terminators disagree has no convention to preserve, and
    picking one silently normalises every line that used the other: ``b"A\r\nB\n"``
    came back as ``b"A\r\nB\r\n"``, a rewrite of a line the run never touched.
    Such a file is refused — ``ValueError``, naming it — rather than guessed
    at, because only the operator can say which ending the file was meant to
    have. An unreadable path still falls back to ``\n``: that is a missing
    input for the caller to report, not a format to adjudicate.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return "\n"
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf          # bare LF, CRLF's own excluded
    cr = data.count(b"\r") - crlf          # bare CR, likewise
    found = [name for name, count in
             (("CRLF", crlf), ("LF", lf), ("CR", cr)) if count]
    if len(found) > 1:
        raise ValueError(
            f"{path}: mixed line endings ({', '.join(found)}). "
            f"Normalize the file to one convention before running this "
            f"pipeline — rewriting it under a guessed convention would "
            f"silently reformat every line that used the other."
        )
    if crlf:
        return "\r\n"
    if cr:
        return "\r"
    return "\n"


def write_tex(path: str | Path, text: str, newline: str = "\n") -> None:
    """Write `text`, terminating every line with `newline` rather than
    whatever the platform would have chosen."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    Path(path).write_text(text, encoding="utf-8", newline=newline)


# ── LaTeX comment lines ──────────────────────────────────────────────


def iter_comments(text: str):
    r"""(start, end) of every LaTeX comment, from its ``%`` to the end of its
    line, the newline excluded.

    An escaped ``\%`` is not a comment, and neither is the second character of
    a ``\\`` line break.
    """
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2                    # \% and \\ alike: the next char is consumed
            continue
        if ch == "%":
            j = text.find("\n", i)
            j = n if j < 0 else j
            yield i, j
            i = j + 1
            continue
        i += 1


def marker_block(text: str) -> str:
    """The %CITE-PLACED marker lines in `text`, as a newline-terminated block.

    A marker owns its whole line, so it can be lifted out of the gap above a
    citation — or out of a citation a short form is about to replace — and
    re-emitted ahead of whatever ends up in that position.

    Only the marker travels. An ordinary comment is not footnote furniture,
    and a citation the author commented out must stay out: the rebuild drops
    it along with the part it sat in, which is what the r4-F7 cases in
    tests/test_short_form_pincites.py pin down.
    """
    return "".join(
        text[a:b].rstrip("\r") + "\n"
        for a, b in iter_comments(text)
        if text[a:b].startswith(MARKER)
    )


def ends_in_comment(text: str) -> bool:
    """True when `text` stops inside a comment, so whatever is appended to it
    would be commented out — a closing brace included."""
    last = None
    for span in iter_comments(text):
        last = span
    return last is not None and last[1] >= len(text)


def strip_marker_comments(text: str) -> str:
    """`text` with every %CITE-PLACED comment removed, the line it owned too.

    The complement of `marker_block`: what that lifts out, this takes away, so
    a caller that re-emits the block is neither duplicating markers nor moving
    them. Two things need the marker-free text rather than the raw:

    * a pattern that has to read across where a marker sits — ``\\textit{supra}``
      on the line after ``Kaplow,`` is still a supra reference, and ``.``
      matches no newline;
    * the citation text stored in the footnote registry, which the reversal
      copies into every occurrence it restores. A marker stored there is a
      marker minted on each copy.

    An ordinary comment is left exactly where it is; only exact marker lines go.
    """
    out: list[str] = []
    prev = 0
    for a, b in iter_comments(text):
        if not text[a:b].startswith(MARKER):
            continue
        out.append(text[prev:a])
        prev = b + 1 if text[b:b + 1] == "\n" else b
    out.append(text[prev:])
    return "".join(out)


def split_leading_markers(text: str) -> tuple[str, str, str]:
    """(the %CITE-PLACED lines `text` opens with, the ordinary comment lines it
    opens with, the text after its head comments).

    Every leading comment line comes off the body — a pattern anchored on the
    whole body cannot see past one — and every one of them is handed back.
    The markers are footnote furniture a caller re-emits at the head, on the
    rule `marker_block` documents; an ordinary comment is the author's own text
    and comes back separately, to be re-emitted where it was. Returning only
    the markers deleted those notes outright, on marker-free manuscripts
    included. Only the head is taken: a comment further in belongs to the
    citation it sits in.
    """
    lines: list[str] = []
    pos, n = 0, len(text)
    while True:
        i = pos
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n or text[i] != "%":
            break
        j = text.find("\n", i)
        j = n if j < 0 else j
        lines.append(text[i:j].rstrip("\r"))
        pos = min(j + 1, n)
    def block(kept: list[str]) -> str:
        return "".join(ln + "\n" for ln in kept)

    return (block([ln for ln in lines if ln.startswith(MARKER)]),
            block([ln for ln in lines if not ln.startswith(MARKER)]),
            text[pos:])


def join_citation_parts(parts: list[str], sep: str) -> str:
    """Join citation parts, keeping any leading comment line at column 0.

    A marker joined behind ``"; "`` would trail the previous citation on its
    line, where it comments out everything after it — which is how a rebuild
    turned a restored citation into a comment. A part that opens with a comment
    therefore takes a newline in place of the separator's trailing space.
    """
    out: list[str] = []
    for i, part in enumerate(parts):
        if i:
            out.append(sep.rstrip() + "\n" if part.startswith("%") else sep)
        if i < len(parts) - 1 and ends_in_comment(part):
            part += "\n"
        out.append(part)
    return "".join(out)


# ── Footnote extraction ─────────────────────────────────────────────


def mask_tex_comments(tex: str) -> str:
    """Blank every LaTeX comment span, character for character.

    An unescaped ``%`` comments out the rest of its line — the %CITE-PLACED
    marker included — so a citation sitting in one is not in the manuscript
    at all and must yield no target, no works.json entry, and no edit.
    Blanking to spaces rather than deleting keeps every offset identical to
    the live tex, so a span located in the masked copy can be edited in the
    real one.
    """
    out = list(tex)
    for a, b in iter_comments(tex):
        out[a:b] = " " * (b - a)      # the newline itself stays
    return "".join(out)


def extract_footnotes(tex: str) -> list[Footnote]:
    """Find all \\footnote{...} in document order, handling nested braces.

    Both the search and the brace matching run on a comment-masked copy: a
    ``%`` comment is not part of the document, so a commented-out footnote is
    not one, and a stray brace inside a comment (``% }``) must not close a live
    footnote early — a truncated span put the pincite insertion in the wrong
    place. Masking blanks comment spans character for character, so every
    offset still indexes the raw tex and `content` is sliced out of it
    unchanged; a document with no comments parses byte for byte as before.
    """
    footnotes = []
    scan = mask_tex_comments(tex)
    pattern = re.compile(r"\\footnote\{")
    fn_num = 0

    for m in pattern.finditer(scan):
        start = m.start()
        depth = 1
        pos = m.end()
        while pos < len(scan) and depth > 0:
            if scan[pos] == "{":
                depth += 1
            elif scan[pos] == "}":
                depth -= 1
            pos += 1

        if depth != 0:
            continue  # Malformed footnote, skip

        fn_num += 1
        content = tex[m.end() : pos - 1]
        # Strip %CITE-PLACED marker if present, record its presence
        has_marker = False
        if content.startswith(MARKER + "\n"):
            has_marker = True
            content = content[len(MARKER) + 1:]
        elif content.startswith(MARKER):
            has_marker = True
            content = content[len(MARKER):]
        footnotes.append(
            Footnote(number=fn_num, start=start, end=pos, content=content,
                     has_marker=has_marker)
        )

    return footnotes


# ── Citation parsing ─────────────────────────────────────────────────


def split_citations(content: str) -> list[str]:
    """Split footnote content into individual citations at top-level semicolons."""
    parts = []
    depth = 0
    current: list[str] = []

    for ch in content:
        if ch == "{":
            depth += 1
            current.append(ch)
        elif ch == "}":
            depth -= 1
            current.append(ch)
        elif ch == ";" and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)

    remainder = "".join(current).strip()
    if remainder:
        parts.append(remainder)

    return parts


# What the text before an own-line comment must end in for the comment to be
# a citation boundary: SENTENCE-FINAL punctuation, which is what ends a prose
# sentence or a citation in every style (".", ";", the rare "?" and "!").
# Anything else leaves the citation unfinished and the comment inside it —
# and an unfinished front half is dangerous exactly when it carries a title
# and a number the formatter reads as page apparatus: a brace closing an
# OSCOLA reporter group ("42 \\textit{Duke LJ}\n% note\n557", r14r2A-N4), a
# closing quote after a numeric title ("'Catch 22'"), a ")" closing an
# edition parenthetical ("\\textit{Title} (2d ed. 2020)\n%m\n42 J. 1"), a "]"
# closing a hereinafter label after the volume, a ":" after a numeric title
# ("Rule 42:") — every one pincited the fragment (r14r3A-M2). Whole, such a
# part spans a comment and is refused. The price is loud: a citation ending
# in ")" or "]" or \\url{...} without its sentence punctuation before a
# marker keeps no boundary and is declined together with the next one. The
# manuscript convention ends every citation before a marker with "." or ";".
_PART_CLOSERS = ".;?!"

# What the text AFTER an own-line comment must open with for the comment to
# be a boundary: a new citation or a new sentence — an uppercase letter, a
# LaTeX command ("\\textsc{", "\\textit{"), or a signal word, lowercase as the
# manuscript writes it after a marker ("see also", "cf.", "but see"). A
# continuation that opens with a digit, a lowercase word or a parenthesis
# ("557 (1992).", "2020).", "at 12", "supra note 3") is the rest of an
# unfinished citation the front half only began — and a front half that ends
# in a period can still carry a title and a number the formatter pincites
# ("42 Duke L. Rev.\n% note\n557 (1992)", r14r4A-M3). Both sides have to
# agree before a comment line cuts.
_PART_OPENER_PAT = re.compile(
    r"(?i)(?:see|cf\.|but\s+see|but\s+cf\.|e\.g\.|accord|contra|compare|id\.|ibid\.?)"
    r"(?![A-Za-z])")


def _opens_part(after: str) -> bool:
    """Whether `after` (the masked text following a comment, left-stripped)
    opens a citation or a sentence; empty means the comment ends the body."""
    if not after:
        return True
    c = after[0]
    return c.isupper() or c == "\\" or c in "`\"'" or _PART_OPENER_PAT.match(after) is not None


def part_spans(body: str, raw: str | None = None) -> list[tuple[int, int]]:
    """Spans of the citation parts of a footnote body, trimmed of surrounding
    whitespace — the parts split_citations returns, with their offsets kept so
    callers can rebuild the body around them or edit the live tex at them.
    collect, apply and Phase 6's instance numbering all take "one citation" to
    mean one of these.

    `body` is the COMMENT-MASKED body (a comment inside it is blanks) and
    `raw`, when given, the live body at the same offsets. A part ends at a
    top-level `;`, and — with `raw` to read them from — at every comment that
    OWNS ITS LINE at brace depth zero: nothing but whitespace between the line
    start and its `%`. The manuscript convention writes a `%CITE-PLACED`
    marker line above each placed citation, and a discursive footnote puts
    prose, a marker and a citation in one `;`-part; read as one part, the
    citation could only be refused (an insertion anchor computed over a span a
    comment opens inside can land behind the `%`), and eleven live targets
    were (r14). The marker is the pipeline's own boundary, and an author's
    own-line note is one too: neither is text of the citation on either side.

    A comment that trails live text on its line ("557 % why", or "42 % }" on
    the way to the next line) is NOT a boundary: the citation continues past
    it, the span still holds it, and the callers still refuse the span. Nor is
    a comment at brace depth above zero. Nor — and this is what keeps the
    rule from manufacturing citations — is an own-line comment inside an
    UNFINISHED citation: the text before it in the part has to close a
    sentence or a citation (end in one of `_PART_CLOSERS`) or be empty.
    "\\textit{Title}, 42\n%CITE-PLACED\n\\textsc{Duke L.J.}\\ 557 (1992)"
    cut at the marker would leave a front half that carries the title and a
    number the formatter reads as its page apparatus, and the pincite would
    be spliced after the volume; whole, the part spans a comment and is
    refused as it always was. Without `raw` the split is the `;`-only one —
    which is what the context hash canonicalizes over, so the boundary rule
    moves no stored hash.
    """
    cut_at: dict[int, int] = {}
    if raw is not None:
        if len(raw) != len(body):
            raise ValueError("part_spans: raw and body must be the same text "
                             "at the same offsets")
        for a, b in iter_comments(raw):
            if not raw[raw.rfind("\n", 0, a) + 1:a].strip():
                cut_at[a] = b
    cuts, depth, seg = [], 0, 0
    for i, ch in enumerate(body):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ";" and depth == 0:
            cuts.append((seg, i))
            seg = i + 1
        elif depth == 0 and i in cut_at:
            before = body[seg:i].rstrip()
            if before and before[-1] not in _PART_CLOSERS:
                continue              # a comment inside an unfinished citation
            if not _opens_part(body[cut_at[i]:].lstrip()):
                continue              # the rest of that citation follows it
            cuts.append((seg, i))
            seg = cut_at[i]
    cuts.append((seg, len(body)))
    spans = []
    for a, b in cuts:
        while a < b and body[a].isspace():
            a += 1
        while b > a and body[b - 1].isspace():
            b -= 1
        if b > a:
            spans.append((a, b))
    return spans


def find_brace_content(text: str, start: int) -> tuple[str, int] | None:
    """From position after opening {, find matching } and return (content, end_pos)."""
    depth = 1
    pos = start
    while pos < len(text) and depth > 0:
        if text[pos] == "{":
            depth += 1
        elif text[pos] == "}":
            depth -= 1
        pos += 1
    if depth == 0:
        return (text[start : pos - 1], pos)
    return None


def extract_title(text: str) -> tuple[str, str, int, int] | None:
    """Extract first \\textit{...} or \\textsc{...} title from text.

    Returns (title_text, command_name, match_start, match_end) or None.
    """
    for cmd in ("textit", "textsc"):
        pat = re.compile(r"\\%s\{" % cmd)
        m = pat.search(text)
        if m:
            result = find_brace_content(text, m.end())
            if result:
                title_text, end_pos = result
                return (title_text, cmd, m.start(), end_pos)
    return None


def normalize_author(author_raw: str, style: StyleConfig | None = None) -> str:
    """Extract last name(s) for short-form references.

    Respects style config for et al. threshold and two-author format.
    """
    cleaned = author_raw.replace("\\&", "&").replace("\\", "").strip()

    parts = re.split(r"\s*[,&]\s*|\s+and\s+", cleaned)
    parts = [p.strip() for p in parts if p.strip()]

    if not parts:
        return cleaned

    sf = (style.short_forms if style else _DEFAULT_SHORT_FORMS)
    et_al_threshold = sf.get("et_al_threshold", 3)
    et_al_fmt = sf.get("et_al_format", "{first_author} et al.")
    two_fmt = sf.get("two_author_format", "{first_author} \\& {second_author}")

    def last_name(full_name: str) -> str:
        words = full_name.split()
        return words[-1].rstrip(".,;:") if words else full_name

    if len(parts) >= et_al_threshold:
        return et_al_fmt.format(first_author=last_name(parts[0]))
    elif len(parts) == 2:
        return two_fmt.format(
            first_author=last_name(parts[0]),
            second_author=last_name(parts[1]),
        )
    else:
        return last_name(parts[0])


def parse_citation(text: str, style: StyleConfig | None = None) -> Citation | None:
    """Parse a single citation string into a Citation object."""
    text = text.strip()
    if not text:
        return None

    if style is None:
        style = _style

    # Check if already short form (covers all styles)
    short_form_markers = [
        r"\textit{Id.}", r"\textit{supra}", "ibid", r"\textit{Ibid}",
        "Ibid.", "(n ",  # OSCOLA cross-ref
    ]
    if any(marker in text for marker in short_form_markers):
        return Citation(
            raw=text, signal="", author_raw="", author_key="",
            title="", title_cmd="", identity_key="", is_short_form=True,
        )

    # Check for infra — skip
    if re.search(r"\\textit\s*\{[Ii]nfra\}", text) or re.search(
        r"\binfra\b", text, re.IGNORECASE
    ):
        return None

    # Extract signal
    signal = ""
    remaining = text
    sm = style.signal_pattern.match(text)
    if sm:
        matched = sm.group(1)
        for lit in style.signal_literals:
            if re.fullmatch(re.escape(lit).replace(r"\.", r"\."), matched, re.IGNORECASE):
                signal = lit
                break
        else:
            signal = matched
        remaining = text[sm.end() :]

    # Extract title
    title_result = extract_title(remaining)
    if title_result is None:
        return None

    title, title_cmd, title_start, _title_end = title_result

    # Extract author: text before the title command, up to trailing comma
    author_region = remaining[:title_start].strip()
    author_raw = author_region.rstrip(", \t\n")

    if not author_raw and title_cmd == "textsc":
        comma_pos = title.find(",")
        if comma_pos > 0:
            author_raw = title[:comma_pos].strip()
            title = title[comma_pos + 1 :].strip()

    if not author_raw:
        return None

    author_key = normalize_author(author_raw, style)

    # Extract year (for APA short form)
    year_match = re.search(r"\((\d{4})\)", text)
    year = year_match.group(1) if year_match else ""

    # Normalize title for identity key
    norm_title = re.sub(r"\s+", " ", title).strip().lower()
    norm_title = re.sub(r"\\[a-zA-Z]+\{([^}]*)\}", r"\1", norm_title)
    norm_title = re.sub(r"[{}\\]", "", norm_title)
    identity_key = f"{author_key.lower()}|{norm_title}"

    return Citation(
        raw=text, signal=signal, author_raw=author_raw,
        author_key=author_key, title=title, title_cmd=title_cmd,
        identity_key=identity_key, year=year,
    )


# The lower-case words an author slot may hold. Everything else in it has to
# be capitalised, the way a name is; a note's ordinary prose is not.
_AUTHOR_PARTICLES = frozenset("""
    and et al de del della der den des di da dos du la le van von y e
    of for the on in bin ibn mc mac st
""".split())

# What may follow a short form inside a citation: a locator, and nothing else.
_LOCATOR_WORDS = frozenset("""
    at n nn note notes p pp pt pts para paras paragraph ff et seq id ibid
    supra ch chs art arts s ss sec secs sub tbl tbls fig figs cl cls r reg
    regs vol vols no nos ed edn eds app apps
""".split())

# The rest of the apparatus a full citation may be written with after its
# title: an edition, a translator, a court, a repository. A capitalised word
# there is a reporter, a publisher or a month, so only the lower-case ones
# have to be named.
_TAIL_WORDS = _LOCATOR_WORDS | frozenset("""
    trans transl repr rev cert denied aff vacated remanded nom en banc
    in press forthcoming manuscript working paper available online accessed
    visited last doi http https www
""".split())

# What an editorial directive opens with. A directive is capitalised exactly
# the way a surname is and carries no prose punctuation, so nothing but a list
# of them keeps ``TODO Ibid.`` out of the author slot (r4-F3).
_DIRECTIVE_WORDS = frozenset("""
    todo fixme fix xxx hack wip tbd tk bug note notes nb check checkme
    query question ask verify confirm recheck revisit review revise rewrite
    reword draft delete remove drop keep warning caution important reminder
    ref refs cite cites source sources
""".split())

# The short forms parse_citation recognises, as patterns rather than
# substrings, so that a word inside a longer word is not one of them.
_SHORT_FORM_ANCHOR = re.compile(
    r"\\textit\s*\{\s*(?:Id\.?|Ibid\.?|supra)\s*\}"
    r"|\bIbid\."
    r"|\bibid\b"
    r"|\(n\s"
)

# Prose punctuation: a name is written without it.
_NOT_IN_A_CITATION_SLOT = re.compile(r"[\d:;?!\"=<>\[\]@#$%*+_|~`(){}]")

# A run of letters, accented ones included, so that an author or a reporter
# written in one is read as a word rather than skipped over.
_WORD_RUN = re.compile(r"[^\W\d_]+", re.UNICODE)

# The same, with the apostrophe a citation abbreviates across: ``Int'l``,
# ``Nat'l``, ``Dep't``, ``Ass'n``. Reading it as two words left a lower-case
# fragment behind and lost the reporter it belongs to.
_ABBREVIATED_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)

# A number as a citation writes one: a page, a page range, an ordinal series.
_TAIL_NUMBER = re.compile(r"\d+(?:[a-z]{1,2})?")

# A locator written in Roman: "pt II", "ch IV". Upper case only — the
# lower-case letters spell too many ordinary words to be read as numerals.
_ROMAN_NUMERAL = re.compile(r"[IVXLCDM]+\Z")

# The punctuation a locator is written with, and the wider set a full
# citation's apparatus may hold. Both are whitelists: a character with no rule
# for it — a symbol, an emoji, a mark the author left — means what is being
# read is not a citation (r4-F4).
_LOCATOR_PUNCT = frozenset(".,()[]&/-–—'’§¶ \t\r\n")
_CITATION_TAIL_PUNCT = frozenset(
    ".,;:()[]&/-–—'’\"§¶% \t\r\n")

# A citation a LaTeX command carries rather than spells out. The command and
# its argument are apparatus whatever the argument says, so they come out
# before the tail is read as words.
_CITE_COMMAND = re.compile(
    r"\\(?:(?:no|foot|text|paren|auto|super|smart|full)?cite[a-zA-Z*]*"
    r"|url|href|doi|ref|eqref|autoref|pageref|label|hyperref)"
    r"(?:\s*\[[^\[\]]*\])*(?:\s*\{[^{}]*\})+"
)

# What makes a parenthetical a date rather than a remark. A parenthetical
# that is apparatus without being a date ("(forthcoming)", "(2d ed.)") is
# read as apparatus instead, so nothing here has to cover it.
_DATE_IN_GROUP = re.compile(r"\d{4}|n\.\s?d\.", re.IGNORECASE)

_MONTHS = (r"Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec"
           r"|January|February|March|April|June|July|August|September"
           r"|October|November|December|Spring|Summer|Fall|Autumn|Winter")

# The date an author-date style closes its author slot with: "Kaplow, L.
# (1992)." is a name and a year, not prose, and the year has to come off
# before the name can be read as one. Only a date may come off that way: the
# suffix is a month and a day, never the remark an author writes into the
# parentheses ("(1992, wrong cite)"), which is prose and keeps the comment
# (r4-F5).
_DATE_PARENTHETICAL = re.compile(
    r"\(\s*(?:n\.\s?d\."
    r"|\d{4}[a-z]?(?:\s*[/–-]\s*\d{2,4}[a-z]?)?"
    r"(?:\s*,\s*(?:" + _MONTHS + r")\.?"
    r"(?:\s+\d{1,2}(?:\s*[/–-]\s*\d{1,2})?)?)?"
    r")\s*\)[.,]?\s*$",
    re.IGNORECASE,
)

# The styles that have an author-date slot at all. A footnote style does not,
# so a parenthesised year in one of its author slots is the author writing
# something, not a citation closing its name (r4-F5). A style JSON declares
# itself by building its short form out of the year.
_AUTHOR_DATE_STYLES = frozenset({"apa"})


def _strip_latex(text: str) -> str:
    """The text a LaTeX fragment writes, near enough to read words off."""
    return re.sub(r"[{}\\]", " ", re.sub(r"\\[a-zA-Z]+", " ", text))


def _is_directive(word: str) -> bool:
    """True for the words a note is marked up with rather than named by."""
    if word.lower() in _DIRECTIVE_WORDS:
        return True
    return any(p.lower() in _DIRECTIVE_WORDS
               for p in re.split(r"[-\u2013/]", word) if p)


def _is_author_slot(region: str) -> bool:
    """True when `region` reads as the author slot of a citation.

    A name is capitalised, carries no digits and no prose punctuation, is
    short, and holds a surname \u2014 a capitalised word that is not one of the
    particles a name is joined with. ``TODO: verify pincite for`` is none of
    those things, and a bare ``TODO`` is every one of them, which is why
    capitalisation cannot decide this alone and the directive words are named
    (r4-F3).
    """
    r = _strip_latex(region).strip().rstrip(",").strip()
    if not r or _NOT_IN_A_CITATION_SLOT.search(r):
        return False
    tokens = [t for t in r.split() if t.strip(".,&'\u2019-")]
    if not tokens or len(tokens) > 12:
        return False
    named = False
    for token in tokens:
        word = token.strip(".,&'\u2019-")
        if _is_directive(word):
            return False
        if word[0].isupper():
            if word.lower() not in _AUTHOR_PARTICLES:
                named = True
            continue
        if word.lower() in _AUTHOR_PARTICLES:
            continue
        return False
    return named


def _is_short_form_head(head: str, anchor: str) -> bool:
    """True when what stands in front of a short form is the author it points
    back at.

    ``Kaplow, \\textit{supra} note 1`` closes its author slot with a comma;
    OSCOLA's ``Kaplow (n 1)`` closes it with the cross-reference itself, and
    those two are the whole of the syntax. A bare word in front of a short
    form (``TODO Ibid.``) is neither, and reading it as a name deleted the
    note it opened (r4-F3).
    """
    h = head.strip()
    if not h:
        return True
    if h.endswith(","):
        return _is_author_slot(h[:-1])
    return anchor.lstrip().startswith("(n") and _is_author_slot(h)


def _is_locator_tail(tail: str) -> bool:
    """True when what follows a short form is a locator and nothing else.

    ``\\textit{Id.} at 570`` is a citation; ``ibid is wrong here`` is a
    sentence about one, and ``Ibid. \u274c`` is a note with a mark on it. The
    tail is therefore read WHOLE against the locator grammar \u2014 locator words,
    numbers, Roman numerals and the punctuation a pincite is written with \u2014
    and the first character the grammar has no rule for, a non-ASCII one
    included, ends the reading (r4-F4). An empty tail is a locator tail: a
    bare ``Ibid.`` is a citation.
    """
    t = _strip_latex(tail)
    pos, n = 0, len(t)
    while pos < n:
        if t[pos] in _LOCATOR_PUNCT:
            pos += 1
            continue
        m = _TAIL_NUMBER.match(t, pos)
        if m:
            pos = m.end()
            continue
        m = _WORD_RUN.match(t, pos)
        if m:
            word = m.group(0)
            if (word.lower() not in _LOCATOR_WORDS
                    and not _ROMAN_NUMERAL.match(word)):
                return False
            pos = m.end()
            continue
        return False
    return True


def _is_apparatus_run(text: str) -> bool:
    """True when `text` holds citation apparatus and no prose.

    Numbers, the punctuation a citation is written with, a capitalised word
    (a reporter, a court, a publisher, a month) and the lower-case words a
    citation is allowed to use. ``is the wrong cite here`` is none of them.
    """
    pos, n = 0, len(text)
    while pos < n:
        m = _TAIL_NUMBER.match(text, pos)
        if m:
            pos = m.end()
            continue
        if text[pos] in _CITATION_TAIL_PUNCT:
            pos += 1
            continue
        m = _ABBREVIATED_WORD.match(text, pos)
        if m:
            word = m.group(0)
            if not (word[0].isupper() or word.lower() in _TAIL_WORDS):
                return False
            pos = m.end()
            continue
        return False
    return True


def _is_citation_tail(tail: str) -> bool:
    """True when what follows a citation's title is its apparatus, not prose.

    ``, 42 \\textsc{Duke L.J.}\\ 557 (1992).`` is the rest of a citation;
    ``, is the wrong cite here`` is the rest of a sentence about one. A head
    and a title cannot tell the two apart \u2014 both open on a name and a work \u2014
    so the whole of what follows the title is read here (r4-F1): the volume,
    reporter and page apparatus, a date, a locator, a citation a LaTeX command
    carries, and, once a date parenthetical has been seen, the explanatory
    parenthetical or bracketed short title a citation may close on. A
    parenthetical that comes before any date must be apparatus itself
    ("(2d ed.)"), so that a remark in parentheses does not pass as one.
    """
    t = _strip_latex(_CITE_COMMAND.sub(" ", tail))
    seen_date = False
    outside: list[str] = []
    pos, n = 0, len(t)
    while pos < n:
        ch = t[pos]
        if ch in "([":
            depth, j = 1, pos + 1
            while j < n and depth:
                if t[j] in "([":
                    depth += 1
                elif t[j] in ")]":
                    depth -= 1
                j += 1
            if depth:
                return False  # an unclosed group is not apparatus
            inner = t[pos + 1:j - 1]
            if _DATE_IN_GROUP.search(inner):
                seen_date = True
            elif not seen_date and not _is_apparatus_run(inner):
                return False
            pos = j
            continue
        if ch in ")]":
            return False
        outside.append(ch)
        pos += 1
    return _is_apparatus_run("".join(outside))


def _is_author_date_style(style: StyleConfig | None) -> bool:
    """True for a style whose author slot closes on a year.

    APA does; a footnote style does not, and reading a parenthesised year in
    one of its author slots as a date rather than as the author's own words
    is what deleted a note (r4-F5).
    """
    if style is None:
        style = _style
    if style.style_id in _AUTHOR_DATE_STYLES:
        return True
    return "{year}" in (style.short_forms.get("supra_template") or "")


def _citation_anchored(text: str, style: StyleConfig | None = None) -> bool:
    """True when `text` IS a citation, start to end, rather than holding one.

    Containment is not recognition: a note that names a work
    (``% TODO: verify pincite for Rules Versus Standards``) contains its title,
    and a note about a short form (``% TODO; ibid is wrong here``) contains the
    word, but neither is a citation and deleting either loses what the author
    wrote. A citation opens with its signal, then its author, and runs to a
    locator; that shape, anchored at the first character, is what this asks
    for. A commented-out citation with no LaTeX title command in it — a
    plain-text one, say — cannot be anchored and is kept as a note, which is
    the harmless way to be wrong.
    """
    if style is None:
        style = _style
    s = text.strip()
    m = style.signal_pattern.match(s)
    if m:
        s = s[m.end():].strip()
    if not s:
        return False

    # A short form, alone or introduced by the author it points at.
    for hit in _SHORT_FORM_ANCHOR.finditer(s):
        if not _is_short_form_head(s[:hit.start()], hit.group(0)):
            continue
        if _is_locator_tail(s[hit.end():]):
            return True

    # A full citation: the author slot, its comma, the title, and then the
    # apparatus. The tail is read too (r4-F1): a note can borrow a citation's
    # head and title and still be a sentence from the title on.
    title = extract_title(s)
    if title is None:
        return False
    _title, title_cmd, title_start, title_end = title
    if not _is_citation_tail(s[title_end:]):
        return False
    head = s[:title_start].rstrip()
    if not head:
        # \textsc{Author, Title}: parse_citation reads the author out of the
        # title itself, so there is nothing in front of it to check.
        return title_cmd == "textsc"
    if _is_author_date_style(style):
        dated = _DATE_PARENTHETICAL.sub("", head)
        if dated != head:
            # An author-date slot ("Kaplow, L. (1992).") closes on its year,
            # and the period after it is the citation's own punctuation.
            return _is_author_slot(dated.rstrip(". "))
    # Everywhere else the comma between the author and the title is what says
    # the name has ended. Without it a sentence that opens on a capitalised
    # word ("Check \textit{Rules Versus Standards} again") would read as one.
    return head.endswith(",") and _is_author_slot(head)


def comment_hides_citation(body: str, style: StyleConfig | None = None) -> bool:
    """True when a comment's text is a citation rather than a note about one.

    A citation the author commented out is not in the manuscript, and the
    rebuild drops it along with the part it duplicated — the r4-F7 cases in
    tests/test_short_form_pincites.py pin that down. A note about a citation is
    the author's own words and stays, so the two have to be told apart on more
    than a substring: the segment must be shaped like a citation from its first
    character (`_citation_anchored`) AND be one on the pipeline's own reading,
    the work index or the parser that decides the question everywhere else in
    this module. Requiring both is what keeps an ordinary author note out of
    the rebuild's way; either alone deleted notes that merely mentioned a title
    or a citation word.

    EVERY segment has to pass, not any (r4-F2). A comment is one line of the
    author's writing: ``% TODO; Ibid.`` is a note that ends in a short form,
    and deleting the line for the sake of that one segment takes the TODO with
    it. Only a comment that is a citation the whole way through — one part or
    several, all of them citations — is a citation the author commented out.
    """
    if not body.strip():
        return False
    parts = [part for part in split_citations(body) if part.strip()]
    if not parts:
        return False
    return all(
        _citation_anchored(part, style)
        and (_pincites.cite_key(part) is not None
             or parse_citation(part, style) is not None)
        for part in parts
    )


def gap_comment_block(content: str, start: int, end: int,
                      style: StyleConfig | None = None) -> str:
    """The comment lines of the gap ``content[start:end]``, as a
    newline-terminated block, in source order.

    The gap above a citation is exactly what a rebuild throws away, so
    whatever in it belongs to the citation below has to ride out on it. Two
    kinds do: every %CITE-PLACED marker, on the rule `marker_block` documents,
    and every ordinary comment that owns its whole line — the author's own
    note, which carrying the markers alone deleted outright the moment the
    citation under it turned into an Id. or a supra.

    Three kinds do not. An empty ``%`` is a line continuation with nothing in
    it to keep. A comment that trails live text on its line is no line of its
    own, and re-emitting it as a prefix would move it somewhere it never was.
    A commented-out citation is not a note about a citation but one, so it
    goes with the part it stood for. `start` and `end` index `content` rather
    than a slice of it: whether a comment opens its line is a fact about the
    line, and an escaped ``\\%`` before the gap must not shift the scan.
    """
    out: list[str] = []
    for a, b in iter_comments(content):
        if not start <= a < end:
            continue
        line = content[a:b].rstrip("\r")
        if line.startswith(MARKER):
            out.append(line + "\n")
            continue
        if not line[1:].strip():
            continue
        if content[content.rfind("\n", 0, a) + 1:a].strip():
            continue
        if comment_hides_citation(line[1:], style):
            continue
        out.append(line + "\n")
    return "".join(out)


def parse_footnote_citations(fn: Footnote, style: StyleConfig | None = None) -> None:
    """Parse citations within a footnote and populate fn.citations.

    Everything is read off a comment-masked copy of the content, which is the
    view the pincite pass numbers instances over: a %-commented citation is not
    in the manuscript, so it is no citation at all — it takes no instance
    number, no pincite and no short form, and a commented-out duplicate no
    longer pushes the live citations behind it onto the wrong map entries.
    The footnote opens in live text (extract_footnotes finds it in the masked
    tex), so masking the content on its own is the same masking, and it blanks
    comment spans character for character: every part's offsets still index the
    real content, out of which its `raw` is sliced so untouched bytes round-trip.
    A comment-free footnote masks to itself and parses byte for byte as before.
    """
    content = fn.content
    masked = mask_tex_comments(content)

    if re.search(r"\\textit\s*\{[Ii]nfra\}", masked):
        fn.skip = True
        return

    # collect numbers a work's repeats inside one footnote by document order
    # over the COMMENT-AWARE split — one part per top-level `;` and per
    # own-line comment, a part a comment opens inside refused — so the count
    # runs over that same walk, and over every part of it, not only the ones
    # that parse into a Citation, or the second citation of a work would read
    # the first one's map entry. The `;`-parts below are what the rebuild
    # re-emits; a `;`-part that a marker line cuts in two holds its citation
    # in one of the halves, and that half's number is the citation's (r14).
    numbered: list[tuple[int, int, str, int]] = []
    counts: dict[str, int] = {}
    for a, b in part_spans(masked, raw=content):
        if content[a:b] != masked[a:b]:
            continue                      # a comment opens inside: no id in the map
        k = _pincites.cite_key(masked[a:b])
        if k is None:
            continue
        counts[k] = counts.get(k, 0) + 1
        numbered.append((a, b, k, counts[k]))
    cursor = 0
    pending = ""  # comment lines waiting for the citation they head
    for part in split_citations(masked):
        # the parts come out of `masked` in document order, so a moving cursor
        # gives each its own span even when two are identical
        if not part:
            continue
        rel = masked.find(part, cursor)
        if rel < 0:
            continue
        # A %CITE-PLACED marker sits in the gap above the citation it marks,
        # and so does the author's own note about it; the gap is exactly what a
        # rebuild throws away. Carrying the gap's comment lines on the citation
        # is what keeps them: whatever that citation turns into, they are
        # re-emitted in front of it, in the order they were written.
        pending += gap_comment_block(content, cursor, rel, style)
        cursor = rel + len(part)
        raw = content[rel:rel + len(part)]
        # a comment inside this `;`-part: an own-line one is a boundary of
        # the comment-aware split and the citation sits whole in one of the
        # halves; any other means collect refused the span (an insertion
        # anchor could land behind the %), so the occurrence has no id in the
        # map and must not consume one — it takes its pages from its own text.
        spans_comment = raw != part
        key = _pincites.cite_key(part)
        cite = parse_citation(part, style)
        # the numbered sub-parts inside this `;`-part: exactly ONE, of the
        # work cite_key names, holding the title the parser read, is this
        # citation. Two sub-parts (two citations across a marker, of one work
        # or of two) is a part this parser cannot split — parse_citation reads
        # the FIRST title, cite_key whichever screened title it finds — so it
        # takes no number and its pages come from its own text (r14r1A-M1: a
        # longer-titled second work was handing its map entry to the first
        # citation's Id.).
        inside = [(a, b, k, n) for a, b, k, n in numbered
                  if rel <= a and b <= rel + len(part)]
        counted, instance = False, 1
        if cite is not None and key is not None and len(inside) == 1:
            a, b, k, n = inside[0]
            # the parsed title must SIT inside the numbered sub-part — by
            # position, not by containment: an unscreened first citation
            # whose title is a substring of the screened second work's
            # ("The Limits of Antitrust" inside "The Limits of Antitrust and
            # Competition Policy") passed the containment test and its Id.
            # took the second work's page (r14r2A-N1). parse_citation reads
            # the FIRST title group, so the first occurrence of its text is
            # that group or earlier prose — never a later citation's.
            pos = part.find(cite.title) if cite.title else -1
            if k == key and (not cite.title or (pos >= 0 and a <= rel + pos < b)):
                counted, instance = True, n
        if cite is not None:
            cite.raw = raw
            cite.comment_prefix = pending
            pending = ""
            cite.footnote = None if (spans_comment and not counted) else fn.number
            cite.instance = instance
            fn.citations.append(cite)
        else:
            # a part that parses into no citation is dropped by the rebuild;
            # its comment lines move on to the next citation rather than going
            # down with it.
            pending += marker_block(raw)

    fn.tail_comments = pending + marker_block(content[cursor:])

    if not fn.citations:
        fn.skip = True


# ── Short title generation ───────────────────────────────────────────


def generate_short_title_deterministic(title: str) -> str:
    """Fallback: generate a short title from a full title via truncation.

    Take first substantive word/phrase, excluding articles and prepositions.
    """
    cleaned = re.sub(r"\\[a-zA-Z]+\{([^}]*)\}", r"\1", title)
    cleaned = re.sub(r"\\[a-zA-Z]+", "", cleaned)
    cleaned = re.sub(r"[{}]", "", cleaned)

    main = re.split(r"\s*[:\u2014\u2013]{1,2}\s*|---+|--+", cleaned)[0].strip()

    words = main.split()
    start = 0
    while start < len(words) and words[start].lower().rstrip(".,;:") in STOP_WORDS:
        start += 1

    if start >= len(words):
        start = 0

    substantive = words[start : start + 3]
    return " ".join(substantive).rstrip(".,;:")


def generate_short_titles_llm(
    conflicts: dict[str, list[str]],
    style: StyleConfig | None = None,
) -> dict[str, str] | None:
    """Use Claude API to generate distinctive short titles for same-author works.

    Args:
        conflicts: {author_key: [full_title_1, full_title_2, ...]}
        style: Style configuration (affects prompt framing).

    Returns:
        {full_title: short_title} mapping, or None on failure.
    """
    try:
        from anthropic import Anthropic
    except ImportError:
        print("    Warning: anthropic package not installed, using deterministic fallback")
        return None

    style_name = (style.style_id if style else "bluebook").replace("_", " ").title()

    prompt_parts: list[str] = []
    for author, titles in conflicts.items():
        prompt_parts.append(f"Author: {author}")
        for i, title in enumerate(titles, 1):
            prompt_parts.append(f"  {i}. {title}")
        prompt_parts.append("")

    try:
        client = Anthropic()
        message = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=1024,
            messages=[{
                "role": "user",
                "content": (
                    f"You are a {style_name} citation expert. For each author below "
                    "who has multiple works, generate a SHORT TITLE for each work that "
                    "will be used for disambiguation in short-form references.\n\n"
                    "Rules for short titles:\n"
                    "- The short title must UNIQUELY IDENTIFY this work among the "
                    "same author's other works.\n"
                    "- Prefer the most SPECIFIC and RECOGNISABLE noun phrase -- "
                    "typically the methodology (e.g., 'Meta-Empirical Study', "
                    "'Regression Discontinuity'), dataset (e.g., 'Shanghai-Shenzhen "
                    "Data'), institutional setting (e.g., 'Mandatory Board Reforms', "
                    "'Anti-Corruption Campaign'), or distinctive concept.\n"
                    "- Do NOT pick generic outcome variables or common "
                    "dependent-variable phrases like 'Firm Value', 'Corporate "
                    "Performance', 'Market Returns', 'Stock Prices', 'Financial "
                    "Performance'. These could describe dozens of papers and are "
                    "useless as identifiers.\n"
                    "- Do NOT just take the first few words of the title. Skip "
                    "shared prefixes.\n"
                    "- If the title has a colon or subtitle, the distinctive part is "
                    "often AFTER the colon (e.g., 'Evidence from Mandatory Board "
                    "Reforms' -> 'Mandatory Board Reforms').\n"
                    "- Keep short titles to 2-4 words maximum.\n"
                    "- The short title must be a substring or close paraphrase of "
                    "the original title -- do not invent new phrases.\n\n"
                    + "\n".join(prompt_parts) + "\n"
                    "Respond in EXACTLY this format, one line per title, no extra text:\n"
                    "FULL TITLE ||| SHORT TITLE"
                ),
            }],
        )

        result: dict[str, str] = {}
        response_text = message.content[0].text.strip()
        for line in response_text.split("\n"):
            line = line.strip()
            if "|||" in line:
                full, short = line.split("|||", 1)
                result[full.strip()] = short.strip()

        # Validate: every conflict title should have a mapping
        all_titles = [t for titles in conflicts.values() for t in titles]
        missing = [t for t in all_titles if t not in result]
        if missing:
            print(f"    Warning: LLM response missing {len(missing)} titles, "
                  "attempting fuzzy match")
            # Try matching by containment for minor whitespace/formatting differences
            for m_title in missing:
                m_norm = re.sub(r"\s+", " ", m_title).strip().lower()
                for resp_title, short in list(result.items()):
                    r_norm = re.sub(r"\s+", " ", resp_title).strip().lower()
                    if m_norm in r_norm or r_norm in m_norm:
                        result[m_title] = short
                        break

        return result if result else None

    except Exception as e:
        print(f"    Warning: LLM short-title generation failed: {e}")
        print("    Falling back to deterministic short titles")
        return None


def load_short_titles_cache(plan_dir: Path) -> dict | None:
    """Load cached short titles from placement/short_titles.json."""
    cache_path = plan_dir / "short_titles.json"
    if not cache_path.is_file():
        return None
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def save_short_titles_cache(plan_dir: Path, cache: dict) -> None:
    """Save short titles cache to placement/short_titles.json."""
    cache_path = plan_dir / "short_titles.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False),
                          encoding="utf-8")
    print(f"    Short titles cached to: {cache_path}")


def resolve_short_titles(
    conflicts: dict[str, list[str]], plan_dir: Path | None,
    style: StyleConfig | None = None,
) -> dict[str, str]:
    """Resolve short titles via cache, LLM, or deterministic fallback.

    Args:
        conflicts: {author_key: [full_title_1, full_title_2, ...]}
        plan_dir: Path to placement/ directory for caching, or None.
        style: Style configuration.

    Returns:
        {full_title: short_title} mapping for all conflict titles.
    """
    if not conflicts:
        return {}

    # 1. Check cache
    if plan_dir is not None:
        cache = load_short_titles_cache(plan_dir)
        if cache is not None:
            cache_valid = True
            for author, titles in conflicts.items():
                if author not in cache:
                    cache_valid = False
                    break
                cached_titles = set(cache[author].keys())
                if set(titles) != cached_titles:
                    cache_valid = False
                    break

            if cache_valid:
                print("    Using cached short titles from short_titles.json")
                result: dict[str, str] = {}
                for author, mapping in cache.items():
                    result.update(mapping)
                return result
            else:
                print("    Cache stale (conflicts changed), regenerating")

    # 2. Try LLM
    llm_result = generate_short_titles_llm(conflicts, style)
    if llm_result is not None:
        print(f"    LLM generated {len(llm_result)} short titles")

        # Save to cache
        if plan_dir is not None:
            cache_data: dict[str, dict[str, str]] = {}
            for author, titles in conflicts.items():
                cache_data[author] = {}
                for title in titles:
                    if title in llm_result:
                        cache_data[author][title] = llm_result[title]
            save_short_titles_cache(plan_dir, cache_data)

        return llm_result

    # 3. Deterministic fallback
    print("    Using deterministic short-title generation (fallback)")
    result = {}
    for author, titles in conflicts.items():
        for title in titles:
            result[title] = generate_short_title_deterministic(title)

    # Disambiguate collisions within each author
    for author, titles in conflicts.items():
        short_titles = [result[t] for t in titles]
        if len(short_titles) != len(set(short_titles)):
            # Collision -- extend to 5 words
            for title in titles:
                cleaned = re.sub(r"\\[a-zA-Z]+\{([^}]*)\}", r"\1", title)
                cleaned = re.sub(r"[{}]", "", cleaned)
                main = re.split(
                    r"\s*[:\u2014\u2013]{1,2}\s*|---+|--+", cleaned
                )[0].strip()
                words = main.split()
                start = 0
                while start < len(words) and words[start].lower() in STOP_WORDS:
                    start += 1
                result[title] = " ".join(words[start : start + 5]).rstrip(".,;:")

    return result


# ── Footnote registry ────────────────────────────────────────────────


def _save_footnote_registry(
    plan_dir: Path,
    works: dict[str, "WorkInfo"],
    full_citation_texts: dict[str, str],
) -> None:
    """Save footnote_registry.json for standalone cross-reference reordering.

    The registry stores each unique work's full citation text and metadata so
    that reorder_crossrefs.py can reverse supra/Id. substitutions, re-parse
    footnotes with updated numbering, and re-apply short forms correctly.
    """
    registry: dict[str, object] = {"works": {}}
    for key, w in works.items():
        registry["works"][key] = {
            "author_key": w.author_key,
            "title": w.title,
            "title_cmd": w.title_cmd,
            "short_title": w.short_title or None,
            "needs_hereinafter": w.needs_hereinafter,
            "full_citation_text": full_citation_texts.get(key, ""),
        }

    plan_dir.mkdir(parents=True, exist_ok=True)
    reg_path = plan_dir / "footnote_registry.json"
    reg_path.write_text(
        json.dumps(registry, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"  Footnote registry saved to: {reg_path}")


# ── Main processing ──────────────────────────────────────────────────


def process(input_path: str, output_path: str, plan_dir: str | None = None,
            style_id: str = "bluebook", skill_dir: str | None = None) -> None:
    global _style, _pincites
    _style = load_style(style_id, skill_dir)

    newline = detect_newline(input_path)
    tex = Path(input_path).read_text(encoding="utf-8")

    # Resolve plan directory for caching
    plan_dir_path: Path | None = None
    if plan_dir:
        plan_dir_path = Path(plan_dir)
    else:
        candidate = Path(output_path).parent / "placement"
        if candidate.is_dir():
            plan_dir_path = candidate

    # Pincite pass artefacts, when it ran (pincite/ sits under placement/)
    _pincites = PinciteIndex(
        plan_dir_path / "pincite" if plan_dir_path is not None else None
    )

    sf = _style.short_forms
    ibid_term = sf.get("ibid_term")
    use_hereinafter = sf.get("use_hereinafter", True)

    print(f"Phase 6: Short-form substitution (style: {_style.style_id})")

    # ── Pass 1: Parse and index ──
    footnotes = extract_footnotes(tex)
    print(f"  Total footnotes: {len(footnotes)}")

    for fn in footnotes:
        parse_footnote_citations(fn, _style)

    # Build work registry
    works: dict[str, WorkInfo] = {}
    full_citation_texts: dict[str, str] = {}
    total_citations = 0

    for fn in footnotes:
        if fn.skip:
            continue
        for cite in fn.citations:
            if cite.is_short_form:
                continue
            total_citations += 1
            key = cite.identity_key
            if key not in works:
                works[key] = WorkInfo(
                    identity_key=key,
                    author_key=cite.author_key,
                    title=cite.title,
                    title_cmd=cite.title_cmd,
                    first_fn=fn.number,
                    year=cite.year,
                )
                # The registry text is copied into every occurrence a later
                # reversal restores, so it must hold the citation and nothing
                # else. A marker that happened to sit inside this occurrence is
                # furniture of this occurrence: stored, it would be minted onto
                # each restored copy — and mid-line, where it comments the
                # citation out. Markers travel as prefixes, never in the text.
                full_citation_texts[key] = strip_marker_comments(cite.raw).strip()

    print(f"  Citations processed: {total_citations}")

    # ── Pass 2: Detect same-author conflicts ──
    by_author: dict[str, list[str]] = {}
    for key, w in works.items():
        by_author.setdefault(w.author_key, []).append(key)

    hereinafter_count = 0
    authors_with_multiple = 0

    conflicts: dict[str, list[str]] = {}
    conflict_works: list[WorkInfo] = []

    # For Chicago/APA: always generate short titles (used in lieu of supra)
    # For Bluebook/McGill: only when same author has multiple works
    always_short_title = not use_hereinafter and ibid_term != "\\textit{Id.}"

    for author, keys in by_author.items():
        if len(keys) > 1 or always_short_title:
            if len(keys) > 1:
                authors_with_multiple += 1
            author_titles: list[str] = []
            for key in keys:
                w = works[key]
                if use_hereinafter and len(keys) > 1:
                    w.needs_hereinafter = True
                    hereinafter_count += 1
                elif always_short_title:
                    w.short_title = generate_short_title_deterministic(w.title)
                conflict_works.append(w)
                author_titles.append(w.title)
            if len(keys) > 1:
                conflicts[author] = author_titles

    short_title_map = resolve_short_titles(conflicts, plan_dir_path, _style)

    # Apply resolved short titles to WorkInfo objects
    flagged: list[str] = []
    for w in conflict_works:
        if w.title in short_title_map:
            w.short_title = short_title_map[w.title]
        else:
            w.short_title = generate_short_title_deterministic(w.title)
            flagged.append(
                f"  Warning: no LLM short title for '{w.title[:60]}...', "
                f"using fallback: '{w.short_title}'"
            )

    # Check for collisions within each author
    for author, keys in by_author.items():
        if len(keys) <= 1:
            continue
        author_works = [works[k] for k in keys]
        titles = [w.short_title for w in author_works]
        if len(titles) != len(set(titles)):
            flagged.append(
                f"  {author}: SHORT TITLE COLLISION: "
                + " vs ".join(f'"{t}"' for t in titles)
            )

    # ── Pass 2b: Insert hereinafter into first occurrences ──
    modifications: list[tuple[int, int, str]] = []
    hereinafter_tmpl = sf.get("hereinafter_template")

    if use_hereinafter and hereinafter_tmpl:
        for w in works.values():
            if not w.needs_hereinafter:
                continue

            fn = next((f for f in footnotes if f.number == w.first_fn), None)
            if fn is None:
                continue

            fn_content = tex[fn.start : fn.end]

            search_str = w.title[:40]
            escaped = re.escape(search_str)
            escaped = re.sub(r"\\ ", r"\\s+", escaped)
            title_match = re.search(escaped, fn_content)
            if title_match is None:
                continue

            after_title = fn_content[title_match.end() :]

            depth = 0
            cite_end = len(after_title)
            for i, ch in enumerate(after_title):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                elif ch == ";" and depth == 0:
                    cite_end = i
                    break

            cite_region = after_title[:cite_end]

            hereinafter_text = " " + hereinafter_tmpl.format(
                short_title=w.short_title, author=w.author_key,
            )

            last_paren_period = cite_region.rfind(").")
            if last_paren_period >= 0:
                insert_pos = fn.start + title_match.end() + last_paren_period + 1
                modifications.append((insert_pos, insert_pos, hereinafter_text))
            else:
                last_period = cite_region.rfind(".")
                if last_period >= 0:
                    insert_pos = fn.start + title_match.end() + last_period
                    modifications.append((insert_pos, insert_pos, hereinafter_text))

    modifications.sort(key=lambda x: x[0], reverse=True)
    for start, end, replacement in modifications:
        tex = tex[:start] + replacement + tex[end:]

    # ── Re-parse footnotes after hereinafter insertions ──
    footnotes = extract_footnotes(tex)
    for fn in footnotes:
        parse_footnote_citations(fn, _style)

    # ── Pass 3: Substitute short forms ──
    ibid_require_sole = sf.get("ibid_require_sole_citation", True)
    ibid_require_prev = sf.get("ibid_require_immediately_preceding", True)
    supra_tmpl = sf.get("supra_template", "{signal}{author}, \\textit{{supra}} note {n}")
    supra_short_tmpl = sf.get(
        "supra_with_short_title_template",
        "{signal}{author}, \\textit{{{short_title}}}, \\textit{{supra}} note {n}",
    )
    end_punct = _style.merge.get("end_punctuation", ".")
    sep = _style.merge.get("separator", "; ")

    id_count = 0
    supra_count = 0
    already_short = 0
    full_retained = 0

    seen: dict[str, int] = {}
    prev_fn_citations: list[Citation] = []

    subs: list[tuple[int, int, str]] = []

    for fn in footnotes:
        if fn.skip or not fn.citations:
            prev_fn_citations = []
            continue

        new_parts: list[str] = []
        prefixes: list[str] = []  # comment lines that head each part
        any_change = False

        for cite in fn.citations:
            prefixes.append(cite.comment_prefix)
            if cite.is_short_form:
                already_short += 1
                new_parts.append(cite.raw)
                continue

            key = cite.identity_key

            if key not in seen:
                seen[key] = fn.number
                full_retained += 1
                new_parts.append(cite.raw)
                continue

            first_fn = seen[key]
            w = works.get(key)

            # Ibid conditions (style-configurable)
            use_ibid = ibid_term is not None and ibid_require_prev and (
                len(prev_fn_citations) == 1
                and not prev_fn_citations[0].is_short_form
                and prev_fn_citations[0].identity_key == key
                and (not ibid_require_sole or len(fn.citations) == 1)
            )

            cur_pages = prev_pages = None
            if use_ibid:
                prev_cite = prev_fn_citations[0]
                cur_pages = pincite_pages(_style, cite.raw, cite.footnote,
                                          cite.instance)
                prev_pages = pincite_pages(
                    _style, prev_cite.raw, prev_cite.footnote, prev_cite.instance
                )
                # A general repeat right after a pinpointed one: a bare ibid
                # would silently import the preceding pincite onto a placement
                # meant to stay general, so it takes the supra form instead.
                if prev_pages and not cur_pages:
                    use_ibid = False

            if use_ibid:
                # Carry this occurrence's pages unless they repeat the
                # immediately preceding citation's (then a bare ibid is right).
                if cur_pages == prev_pages:
                    new_parts.append(ibid_term)
                else:
                    new_parts.append(
                        ibid_term
                        + pincite_suffix(_style, cite.raw, "id", cite.footnote,
                                         cite.instance)
                    )
                id_count += 1
                any_change = True
            else:
                author_for_supra = cite.author_key
                signal_prefix = f"{cite.signal} " if cite.signal else ""

                if w and (w.needs_hereinafter or w.short_title):
                    supra_text = supra_short_tmpl.format(
                        signal=signal_prefix,
                        author=author_for_supra,
                        short_title=w.short_title,
                        n=first_fn,
                        year=w.year,
                    )
                else:
                    supra_text = supra_tmpl.format(
                        signal=signal_prefix,
                        author=author_for_supra,
                        n=first_fn,
                        year=w.year if w else "",
                    )

                new_parts.append(
                    supra_text
                    + pincite_suffix(_style, cite.raw, "supra", cite.footnote,
                                     cite.instance)
                )
                supra_count += 1
                any_change = True

            # the part this citation occupied is gone; its own comment lines
            # are not — they head whatever replaced it.
            prefixes[-1] += marker_block(cite.raw)

        if any_change:
            # the comment prefixes go on after the signal-lowercasing, which
            # only recognises a signal at the very start of a part.
            bodies = lowercase_signal_after_first(new_parts, _style)
            new_content = join_citation_parts(
                [p + b for p, b in zip(prefixes, bodies)], sep
            )
            if end_punct and not ends_in_comment(new_content.rstrip()):
                stripped_for_check = new_content.rstrip().rstrip("}").rstrip()
                if not stripped_for_check.endswith(end_punct):
                    new_content = new_content.rstrip() + end_punct
                else:
                    new_content = new_content.rstrip()
            else:
                new_content = new_content.rstrip()
            if fn.tail_comments:
                new_content += "\n" + fn.tail_comments
            if ends_in_comment(new_content):
                new_content += "\n"  # or the comment eats the closing brace
            marker_prefix = f"{MARKER}\n" if fn.has_marker else ""
            new_fn = f"\\footnote{{{marker_prefix}{new_content}}}"
            subs.append((fn.start, fn.end, new_fn))
        else:
            full_retained += sum(
                1 for c in fn.citations if not c.is_short_form and c.identity_key in seen
            ) - sum(1 for c in fn.citations if not c.is_short_form and c.identity_key not in seen)

        prev_fn_citations = fn.citations

    # Apply substitutions in reverse order
    subs.sort(key=lambda x: x[0], reverse=True)
    for start, end, replacement in subs:
        tex = tex[:start] + replacement + tex[end:]

    # Write output, in the line endings the input arrived with
    write_tex(output_path, tex, newline)

    # Save footnote registry for standalone cross-reference reordering
    _save_footnote_registry(
        plan_dir_path or Path(output_path).parent / "placement",
        works, full_citation_texts,
    )

    # Report
    print(f"  Id. substitutions: {id_count}")
    print(f"  Supra substitutions: {supra_count}")
    print(
        f"  Hereinafter insertions: {hereinafter_count}"
        f" ({authors_with_multiple} authors with multiple works)"
    )
    print(f"  Already short-form: {already_short}")
    print(f"  Full citations retained: {full_retained}")

    if flagged:
        print("  [!] Review suggested:")
        for f in flagged:
            print(f"    - {f}")


def main():
    parser = argparse.ArgumentParser(
        description="Short-form post-processing (Id./ibid/supra/hereinafter)"
    )
    parser.add_argument("--input", required=True, help="Input .tex file")
    parser.add_argument(
        "--output",
        required=True,
        help="Output .tex file (can be same as input for in-place)",
    )
    parser.add_argument(
        "--plan-dir",
        default=None,
        help="Path to placement/ directory for caching short titles "
        "(default: placement/ alongside output .tex)",
    )
    parser.add_argument(
        "--style",
        default="bluebook",
        choices=["bluebook", "oscola", "chicago", "apa", "mcgill"],
        help="Citation style (default: bluebook)",
    )
    parser.add_argument(
        "--skill-dir",
        default=None,
        help="Path to cite-placement skill directory",
    )
    args = parser.parse_args()

    if not Path(args.input).is_file():
        print(f"Error: Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    process(args.input, args.output, args.plan_dir, args.style, args.skill_dir)


if __name__ == "__main__":
    main()
