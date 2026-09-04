#!/usr/bin/env python3
"""
Phase 5 post-processing: Merge adjacent \\footnote{} commands into single footnotes.

Scans the output .tex for adjacent \\footnote{...}\\footnote{...} patterns
(possibly separated by whitespace) and merges them into a single \\footnote{}
with semicolon-delimited citations. This is a safety net — Phase 3c should
handle merging at planning time, but this catches any adjacent footnotes that
slip through from cached plans, incremental additions, or audit-fix insertions.

Must run AFTER all Phase 5 insertions and audit fixes, and BEFORE Phase 6
(short_form.py), since short-form processing depends on final footnote numbering.

Usage:
    python scripts/merge_adjacent_footnotes.py --input Manuscript_cited.tex --output Manuscript_cited.tex
"""

import argparse
import json
import re
import sys
from pathlib import Path


# Default (Bluebook) signals, used when no style config is loaded
_DEFAULT_SIGNALS = [
    "See generally",
    "See also",
    "But see",
    "But cf.",
    "Compare",
    "Cf.",
    "See",
    "E.g.,",
    "Accord",
]

_DEFAULT_MERGE_CONFIG = {
    "separator": "; ",
    "lowercase_signals_after_first": True,
    "end_punctuation": ".",
}

MARKER = "%CITE-PLACED"


# ── Line endings and LaTeX comment lines ─────────────────────────────
#
# Kept local rather than imported from short_form.py, which pulls in the whole
# pincite package; the definitions are the same ones and short_form.py is the
# reference copy.


def detect_newline(path: str | Path) -> str:
    r"""The terminator a file already uses: ``\r\n``, ``\n``, or ``\r``.

    ``read_text`` translates every terminator to ``\n`` and ``write_text``
    translates it back to ``os.linesep``, so on Windows a single merge over an
    LF manuscript rewrites every line in the file.

    A file whose terminators disagree has no convention to preserve, and
    picking one silently normalises every line that used the other:
    ``b"A\r\nB\n"`` came back as ``b"A\r\nB\r\n"``. Such a file is refused —
    ``ValueError``, naming it — for the operator to normalise first.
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


def iter_comments(text: str):
    r"""(start, end) of every LaTeX comment, from its ``%`` to the end of its
    line, the newline excluded. An escaped ``\%`` is not a comment."""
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


def ends_in_comment(text: str) -> bool:
    """True when `text` stops inside a comment, so whatever is appended to it
    would be commented out."""
    last = None
    for span in iter_comments(text):
        last = span
    return last is not None and last[1] >= len(text)


def marker_block(text: str) -> str:
    """The %CITE-PLACED marker lines in `text`, as a newline-terminated block.

    A marker owns its whole line, so it can be lifted out of a footnote body
    wherever it sits — above the citation, or trailing it after a previous
    merge — and re-emitted ahead of the citation it heads. Only the marker
    travels; an ordinary comment stays where the author put it.
    """
    return "".join(
        text[a:b].rstrip("\r") + "\n"
        for a, b in iter_comments(text)
        if text[a:b].startswith(MARKER)
    )


def strip_marker_comments(text: str) -> str:
    """`text` with every %CITE-PLACED comment removed, the line it owned too.

    The complement of `marker_block`: a body the markers have been lifted out
    of takes its end punctuation on the citation itself rather than on a line
    below the marker, and re-emitting the block neither duplicates a marker nor
    strands one where `strip_citations.py` cannot see it.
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

    Every leading comment line comes off the body and every one comes back: the
    markers as furniture the merge re-emits at the head, an ordinary comment as
    the author's own text, re-emitted where it was. Handing back only the
    markers deleted those notes — text the pre-marker merge carried through
    untouched, on marker-free manuscripts included.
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
    line, where it comments out everything after it.
    """
    out: list[str] = []
    for i, part in enumerate(parts):
        if i:
            out.append(sep.rstrip() + "\n" if part.startswith("%") else sep)
        if i < len(parts) - 1 and ends_in_comment(part):
            part += "\n"
        out.append(part)
    return "".join(out)


# Module-level state set by load_style_config()
_signals: list[str] = list(_DEFAULT_SIGNALS)
_signal_pattern: re.Pattern = re.compile(
    r"^(" + "|".join(re.escape(s) for s in _DEFAULT_SIGNALS) + r")\s",
    re.IGNORECASE,
)
_merge_config: dict = dict(_DEFAULT_MERGE_CONFIG)


def load_style_config(style_id: str, skill_dir: str | None = None) -> None:
    """Load style JSON config, updating module-level signal list and merge rules."""
    global _signals, _signal_pattern, _merge_config

    if skill_dir is None:
        skill_dir = str(Path(__file__).parent.parent)

    style_path = Path(skill_dir) / "references" / "styles" / f"{style_id}.json"
    if not style_path.is_file():
        print(f"  Warning: style config not found: {style_path}, using defaults")
        return

    config = json.loads(style_path.read_text(encoding="utf-8"))
    _signals = config.get("signals", _DEFAULT_SIGNALS)
    _merge_config = {**_DEFAULT_MERGE_CONFIG, **config.get("merge", {})}

    if _signals:
        _signal_pattern = re.compile(
            r"^(" + "|".join(re.escape(s) for s in _signals) + r")\s",
            re.IGNORECASE,
        )
    else:
        _signal_pattern = re.compile(r"(?!)")  # never matches


def find_footnote_end(tex: str, start_after_brace: int) -> int | None:
    """From position after the opening { of \\footnote{, find the matching }.

    Uses brace-depth counting to handle nested braces.
    Returns the index of the character AFTER the closing }, or None if malformed.
    """
    depth = 1
    pos = start_after_brace
    while pos < len(tex) and depth > 0:
        if tex[pos] == "{":
            depth += 1
        elif tex[pos] == "}":
            depth -= 1
        pos += 1
    return pos if depth == 0 else None


def extract_footnote_content(tex: str, fn_start: int) -> tuple[str, int] | None:
    """Extract the content of a \\footnote{...} starting at fn_start.

    fn_start points to the \\ of \\footnote{.
    Returns (content_inside_braces, end_pos_after_closing_brace) or None.
    """
    prefix = "\\footnote{"
    if tex[fn_start : fn_start + len(prefix)] != prefix:
        return None
    content_start = fn_start + len(prefix)
    end = find_footnote_end(tex, content_start)
    if end is None:
        return None
    content = tex[content_start : end - 1]  # exclude the closing }
    return (content, end)


def lowercase_signal(text: str) -> str:
    """Lowercase the leading signal word in a citation string.

    E.g., "See also Author..." -> "see also Author..."
    """
    m = _signal_pattern.match(text)
    if m:
        signal = m.group(1)
        lowered = signal[0].lower() + signal[1:]
        return lowered + text[len(signal) :]
    return text


def strip_trailing_period(content: str) -> str:
    """Strip the trailing period from footnote content if present."""
    stripped = content.rstrip()
    if stripped.endswith("."):
        return stripped[:-1]
    return stripped


def find_adjacent_footnotes(tex: str) -> list[list[tuple[int, int, str]]]:
    """Find groups of adjacent \\footnote{} commands.

    Returns a list of groups, where each group is a list of
    (start, end, content) tuples for consecutive footnotes
    separated only by whitespace/newlines.
    """
    # Find all \footnote{ positions
    footnote_positions: list[tuple[int, int, str]] = []
    pattern = re.compile(r"\\footnote\{")

    for m in pattern.finditer(tex):
        fn_start = m.start()
        result = extract_footnote_content(tex, fn_start)
        if result is None:
            continue
        content, end = result
        footnote_positions.append((fn_start, end, content))

    if len(footnote_positions) < 2:
        return []

    # Group consecutive footnotes that are adjacent (only whitespace between them)
    groups: list[list[tuple[int, int, str]]] = []
    current_group: list[tuple[int, int, str]] = [footnote_positions[0]]

    for i in range(1, len(footnote_positions)):
        prev_start, prev_end, prev_content = current_group[-1]
        curr_start, curr_end, curr_content = footnote_positions[i]

        # Check if only whitespace/newlines between the end of previous and start of current
        between = tex[prev_end:curr_start]
        if between.strip() == "":
            # Adjacent — add to current group
            current_group.append(footnote_positions[i])
        else:
            # Not adjacent — finalize current group if it has 2+
            if len(current_group) >= 2:
                groups.append(current_group)
            current_group = [footnote_positions[i]]

    # Don't forget the last group
    if len(current_group) >= 2:
        groups.append(current_group)

    return groups


def find_line_number(tex: str, pos: int) -> int:
    """Find the 1-based line number for a character position."""
    return tex[:pos].count("\n") + 1


def merge_group(footnotes: list[tuple[int, int, str]]) -> str:
    """Merge a group of adjacent footnote contents into a single footnote body.

    Rules (configurable via style JSON):
    - Citations separated by separator (default "; ")
    - First citation keeps its capitalized signal word
    - Subsequent citations' signal words become lowercase (if style uses signals)
    - End punctuation applied per style config
    - Every constituent footnote's %CITE-PLACED marker survives, heading the
      citation it headed before the merge — so N marked footnotes merge to one
      footnote carrying N markers, not one. The merged footnote still opens
      with a marker whenever any constituent had one, because that is the only
      position `strip_citations.py` looks in; when the first constituent was
      unmarked the marker is moved there rather than duplicated.
    - Markers come off wherever they sit, not only off the head. A constituent
      whose marker trailed its citation — the shape a previous merge leaves —
      kept it in the body, where it headed nothing, hid from
      `strip_citations.py`, and pushed the merged footnote's end punctuation
      onto a line of its own below it. Punctuation is therefore settled on the
      marker-free citation bodies, and the markers reattached around them.
    - An ordinary comment is not furniture: it is the author's, and it stays at
      the head of the citation it was written above.
    """
    sep = _merge_config.get("separator", "; ")
    lowercase_after_first = _merge_config.get("lowercase_signals_after_first", True)
    end_punct = _merge_config.get("end_punctuation", ".")

    leads: list[str] = []
    notes: list[str] = []
    parts: list[str] = []

    for i, (start, end, content) in enumerate(footnotes):
        lead = marker_block(content)
        _, note, body = split_leading_markers(strip_marker_comments(content))
        cleaned = strip_trailing_period(body.strip())
        if i and lowercase_after_first:
            cleaned = lowercase_signal(cleaned)
        leads.append(lead)
        notes.append(note)
        parts.append(cleaned)

    if leads and not leads[0].startswith(MARKER):
        for i, lead in enumerate(leads):
            j = lead.find(MARKER)
            if j < 0:
                continue
            k = lead.find("\n", j)
            leads[i] = lead[:j] + lead[k + 1:]
            leads[0] = lead[j:k + 1] + leads[0]
            break

    merged = join_citation_parts(
        [l + n + p for l, n, p in zip(leads, notes, parts)], sep
    )
    if ends_in_comment(merged):
        merged += "\n"  # or the comment eats the end punctuation
    if end_punct and not merged.endswith(end_punct):
        merged += end_punct

    return f"\\footnote{{{merged}}}"


def process(input_path: str, output_path: str, style: str = "bluebook",
            skill_dir: str | None = None) -> int:
    """Process a .tex file, merging adjacent footnotes.

    Returns the number of merge operations performed.
    """
    load_style_config(style, skill_dir)
    newline = detect_newline(input_path)
    tex = Path(input_path).read_text(encoding="utf-8")

    print(f"Phase 5 post-processing: Merging adjacent footnotes (style: {style})")

    groups = find_adjacent_footnotes(tex)

    if not groups:
        print("  No adjacent footnotes found. Nothing to merge.")
        if str(Path(output_path)) != str(Path(input_path)):
            write_tex(output_path, tex, newline)
        return 0

    total_merged = 0

    # Process groups in reverse order to preserve character positions
    for group in reversed(groups):
        group_start = group[0][0]
        group_end = group[-1][1]
        line_num = find_line_number(tex, group_start)

        # Log the merge
        fn_count = len(group)
        total_merged += 1
        print(
            f"  Merging {fn_count} adjacent footnotes at line {line_num}:"
        )
        for i, (start, end, content) in enumerate(group):
            preview = content[:80].replace("\n", " ")
            if len(content) > 80:
                preview += "..."
            print(f"    [{i + 1}] {preview}")

        # Build the merged footnote
        merged = merge_group(group)

        # Replace the entire group (from first \footnote{ to last }) with the merged version
        tex = tex[:group_start] + merged + tex[group_end:]

    write_tex(output_path, tex, newline)

    print(f"  Total merge operations: {total_merged}")
    total_footnotes_consumed = sum(len(g) for g in groups)
    print(
        f"  Footnotes consumed: {total_footnotes_consumed} -> {total_merged} merged footnotes"
    )

    return total_merged


def main():
    parser = argparse.ArgumentParser(
        description="Merge adjacent \\footnote{} commands into single footnotes"
    )
    parser.add_argument("--input", required=True, help="Input .tex file")
    parser.add_argument(
        "--output",
        required=True,
        help="Output .tex file (can be same as input for in-place)",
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

    merge_count = process(args.input, args.output, args.style, args.skill_dir)
    sys.exit(0 if merge_count >= 0 else 1)


if __name__ == "__main__":
    main()
