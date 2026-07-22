"""Deterministic table-fragment generation for adversarial-empirical-review.

This module implements the durable answer to the parse-and-compare ceiling that
the table-number crux (``builtin.table_source_agreement``) cannot get past: have
the ANALYSIS emit a complete ``numbers.json`` and GENERATE the estout-style
LaTeX fragments from it, so that displayed == computed BY CONSTRUCTION. The
companion check (``builtin.fragment_regeneration`` in
``checks_builtin/generation.py``) then certifies each generated table by
re-rendering it and comparing byte-for-byte against the on-disk fragment —
no LaTeX parsing, hence no parser gaps (multi-token cells, numeric spanning
descriptor rows, exotic macros are all covered by byte identity).

Artifact shape
--------------
The ``numbers.json`` artifact gains a top-level ``"layouts"`` object alongside
the existing ``"tables"`` object the crux already audits. Both are keyed by the
paper Table number, so the numeric values have ONE source shared by both
certification paths::

    {
      "tables": {
        "Table 1": {
          "Exposure$_{j,k,t}$": {"coef":  ["0.460", "0.480", "0.547"],
                                  "paren": ["0.010", "0.007", "0.003"],
                                  "stars": ["**", "***", "***"]},
          "Observations": ["4,000", "4,000", "4,000"]
        }
      },
      "layouts": {
        "Table 1": {
          "fragment": "table_01",
          "ncols": 3,
          "lines": [
            {"kind": "colnums"},
            {"kind": "midrule"},
            {"kind": "coef",      "label": "Exposure$_{j,k,t}$"},
            {"kind": "midrule"},
            {"kind": "indicator", "label": "Controls", "cells": ["Yes","Yes","Yes"]},
            {"kind": "addlinespace"},
            {"kind": "stat",      "label": "Observations"}
          ]
        }
      }
    }

Values in ``tables`` are display-formatted strings written by the analysis code
(the single formatting authority); the renderer inserts them verbatim.

Line kinds
----------
``colnums``                  ``(1) (2) ... (ncols)`` centered column numbers.
``header``                   ``cells``: one entry per data column, each wrapped
                             ``\\multicolumn{1}{c}{...}``; ``""`` leaves a blank.
``cmidrule``                 ``ranges``: ``[[2,4],[5,7]]`` -> ``\\cmidrule(lr){2-4}...``;
                             optional ``trim`` (default ``"lr"``).
``midrule`` / ``addlinespace``  the corresponding booktabs rule.
``panel``                    spanning italic panel header across all columns.
``coef``                     a coefficient row (+ its parenthesised row when the
                             table row has ``paren``): ``label`` names the display
                             label; ``row`` (default = label) names the
                             ``tables[...]`` row supplying ``coef``/``paren``/``stars``.
``stat``                     a summary row from a bare-list ``tables[...]`` row
                             (``Observations``, ``$R^2$``, ``DV mean``, ...);
                             ``center: true`` wraps each value
                             ``\\multicolumn{1}{c}{...}``.
``indicator``                non-numeric literal cells (``Yes``/``No``/``---``),
                             centered. Digit-linted (see below).
``spanrow``                  the general spanning row: ``groups`` is a list of
                             ``{span, align, template, values?, italic?, bare?}``;
                             each group renders ``\\multicolumn{span}{align}{text}``
                             (or bare text when ``bare`` and ``span == 1``). The
                             ``template`` may carry ``{name}`` placeholders that
                             ``values`` maps to ``[row_label, col_index]`` lookups
                             in the table's rows — this is how a number INSIDE a
                             sentence ("10.8\\% of cells (7,763 cells)") stays
                             computed-sourced.
``raw``                      a verbatim line (escape hatch). Digit-linted.

Digit lint (fail-closed): literal digits in ``spanrow``/``panel`` templates
(after removing placeholders), ``raw`` lines, and ``header``/``indicator``
cells raise :class:`TableGenError` unless the line sets ``"allow_digits": true``.
This stops a computed number from being smuggled in as a layout literal where
neither certification path would tie it to the analysis. Display LABELS
(``coef``/``stat`` ``label`` fields) are descriptive, never certified, and are
not linted.

CLI
---
The project's pipeline calls this right after the analysis writes
``numbers.json``::

    python tablegen.py --numbers numbers.json --tables-dir outline/Tables
    python tablegen.py --numbers numbers.json --tables-dir outline/Tables --check

``--check`` compares instead of writing (exit 1 on any mismatch, 2 on a
config/render error) — the same comparison the battery check performs.

Determinism: no wall-clock, no randomness, no dict-order dependence beyond the
JSON document itself; rendering the same artifact twice yields identical bytes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, FrozenSet

__all__ = [
    "TableGenError",
    "render_fragment",
    "render_all",
    "normalize_text",
    "main",
]


class TableGenError(ValueError):
    """A layout/value defect that makes a fragment unrenderable (fail-closed)."""


_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_DEFAULT_LABEL_WIDTH = 20
_DEFAULT_CELL_WIDTH = 21

_KINDS = frozenset({
    "colnums", "header", "cmidrule", "midrule", "addlinespace",
    "panel", "coef", "stat", "indicator", "spanrow", "raw",
})


# --------------------------------------------------------------------------- #
# Value resolution
# --------------------------------------------------------------------------- #

def _row_lists(row_spec: Any) -> tuple[list, list | None, list | None]:
    """(coef, paren, stars) lists of a tables[...] row (bare list or dict)."""
    if isinstance(row_spec, dict):
        coef = row_spec.get("coef") or row_spec.get("coefs") or []
        paren = row_spec.get("paren") or row_spec.get("se") or row_spec.get("p")
        stars = row_spec.get("stars")
        return (list(coef),
                list(paren) if isinstance(paren, list) else None,
                list(stars) if isinstance(stars, list) else None)
    if isinstance(row_spec, list):
        return (list(row_spec), None, None)
    return ([], None, None)


def _resolve_value(rows: dict, row_label: str, idx: Any, ctx: str) -> str:
    """Look up tables[...][row_label][idx] for a spanrow placeholder."""
    if row_label not in rows:
        raise TableGenError(f"{ctx}: references missing row {row_label!r}")
    coef, _paren, _stars = _row_lists(rows[row_label])
    try:
        i = int(idx)
    except (TypeError, ValueError):
        raise TableGenError(f"{ctx}: column index {idx!r} is not an integer")
    if i < 0 or i >= len(coef):
        raise TableGenError(
            f"{ctx}: row {row_label!r} has {len(coef)} value(s); index {i} is out of range")
    v = coef[i]
    if v is None or str(v) == "":
        raise TableGenError(f"{ctx}: row {row_label!r}[{i}] is empty")
    return str(v)


def _fill_template(template: str, values: Any, rows: dict, ctx: str) -> str:
    """Substitute ``{name}`` placeholders from ``values`` lookups; leave every
    other brace (LaTeX) untouched. An UNDECLARED placeholder-shaped token whose
    name carries a numeric glyph (``{n7763}``) is almost certainly a typo'd
    placeholder and fails closed rather than rendering literally."""
    vmap = values if isinstance(values, dict) else {}

    def _sub(m: "re.Match[str]") -> str:
        name = m.group(1)
        if name not in vmap:
            if _has_numeric_glyph(name):
                raise TableGenError(
                    f"{ctx}: undeclared placeholder {{{name}}} contains digits; "
                    f"declare it under 'values' or rename it")
            return m.group(0)          # not a declared placeholder: LaTeX braces
        ref = vmap[name]
        if not isinstance(ref, (list, tuple)) or len(ref) != 2:
            raise TableGenError(
                f"{ctx}: value {name!r} must be [row_label, col_index], got {ref!r}")
        return _resolve_value(rows, str(ref[0]), ref[1], f"{ctx} value {name!r}")

    return _PLACEHOLDER_RE.sub(_sub, template)


def _has_numeric_glyph(s: str) -> bool:
    """True if ``s`` carries ANY numeric glyph — ASCII digits and the Unicode
    numeric classes (superscripts, fractions, Roman numerals, non-Latin digits),
    so ``²`` or ``٧`` cannot slip past a ``\\d``-only scan."""
    return any(ch.isnumeric() for ch in s)


def _declared_names(values: Any) -> FrozenSet[str]:
    return frozenset(values) if isinstance(values, dict) else frozenset()


def _lint_digits(text: str, allow: bool, ctx: str,
                 declared: FrozenSet[str] = frozenset()) -> None:
    """Fail-closed: a numeric glyph in generated-row text must be waived.

    Only DECLARED placeholders are excised before the scan, so an undeclared
    placeholder-shaped token (``{n7763}``) counts as literal text and trips the
    lint instead of slipping through.
    """
    if allow:
        return
    residual = _PLACEHOLDER_RE.sub(
        lambda m: "" if m.group(1) in declared else m.group(0), text)
    if _has_numeric_glyph(residual):
        raise TableGenError(
            f"{ctx}: literal digit(s) in {residual!r}; computed numbers must come "
            f"from tables[...] values (undeclared placeholder names count as "
            f"literal text; set allow_digits=true only for non-computed text)")


# --------------------------------------------------------------------------- #
# Cell / line assembly
# --------------------------------------------------------------------------- #

def _pad_label(label: str, width: int) -> str:
    return label.ljust(width)


def _data_cell(core: str, width: int) -> str:
    """A right-aligned data cell; an empty core is a blank cell of equal width."""
    return "&" + (core.rjust(width) if core else " " * width)


def _centered(core: str) -> str:
    return "&\\multicolumn{1}{c}{" + core + "}"


def _multicol(span: int, align: str, content: str) -> str:
    return "\\multicolumn{" + str(span) + "}{" + align + "}{" + content + "}"


class _Renderer:
    def __init__(self, layout: dict, rows: dict, table_name: str) -> None:
        self.layout = layout
        self.rows = rows
        self.name = table_name or layout.get("fragment", "?")
        ncols = layout.get("ncols")
        if not isinstance(ncols, int) or ncols < 1:
            raise TableGenError(f"{self.name}: layout needs integer ncols >= 1")
        self.ncols = ncols
        self.label_w = int(layout.get("label_width", _DEFAULT_LABEL_WIDTH))
        self.cell_w = int(layout.get("cell_width", _DEFAULT_CELL_WIDTH))

    # -- per-kind handlers -------------------------------------------------- #

    def _line_colnums(self, line: dict) -> list[str]:
        cells = "".join(_centered(f"({i})") for i in range(1, self.ncols + 1))
        return [_pad_label("", self.label_w) + cells + "\\\\"]

    def _line_header(self, line: dict) -> list[str]:
        cells = line.get("cells")
        if not isinstance(cells, list):
            raise TableGenError(f"{self.name}: header line needs a cells list")
        if len(cells) != self.ncols:
            raise TableGenError(
                f"{self.name}: header has {len(cells)} cell(s), expected {self.ncols}")
        allow = bool(line.get("allow_digits", False))
        out = _pad_label("", self.label_w)
        for c in cells:
            c = "" if c is None else str(c)
            _lint_digits(c, allow, f"{self.name}: header cell")
            out += _centered(c) if c else "&" + " " * self.cell_w
        return [out + "\\\\"]

    def _line_cmidrule(self, line: dict) -> list[str]:
        ranges = line.get("ranges")
        if not isinstance(ranges, list) or not ranges:
            raise TableGenError(f"{self.name}: cmidrule line needs a ranges list")
        trim = str(line.get("trim", "lr"))
        parts = []
        for r in ranges:
            if not isinstance(r, (list, tuple)) or len(r) != 2:
                raise TableGenError(f"{self.name}: cmidrule range must be [start, end]")
            parts.append(f"\\cmidrule({trim}){{{int(r[0])}-{int(r[1])}}}")
        return [_pad_label("", self.label_w) + "".join(parts)]

    def _line_midrule(self, line: dict) -> list[str]:
        return ["\\midrule"]

    def _line_addlinespace(self, line: dict) -> list[str]:
        return ["\\addlinespace"]

    def _line_panel(self, line: dict) -> list[str]:
        text = str(line.get("text", ""))
        if not text:
            raise TableGenError(f"{self.name}: panel line needs text")
        ctx = f"{self.name}: panel"
        values = line.get("values")
        _lint_digits(text, bool(line.get("allow_digits", False)), ctx,
                     declared=_declared_names(values))
        filled = _fill_template(text, values, self.rows, ctx)
        return [_multicol(self.ncols + 1, "l", "\\textit{" + filled + "}") + " \\\\"]

    def _line_coef(self, line: dict) -> list[str]:
        label = str(line.get("label", ""))
        row_key = str(line.get("row", label))
        if not row_key:
            raise TableGenError(f"{self.name}: coef line needs label or row")
        if row_key not in self.rows:
            raise TableGenError(
                f"{self.name}: coef row {row_key!r} not found in tables[...] values")
        coef, paren, stars = _row_lists(self.rows[row_key])
        if not coef:
            raise TableGenError(f"{self.name}: coef row {row_key!r} has no values")

        out = _pad_label(label, self.label_w)
        for i in range(self.ncols):
            v = str(coef[i]) if i < len(coef) and coef[i] is not None else ""
            star = ""
            if stars and i < len(stars) and stars[i]:
                star = "\\sym{" + str(stars[i]) + "}"
            core = (v + star) if v else ""
            out += _data_cell(core, self.cell_w)
        lines = [out + "\\\\"]

        if paren:
            out2 = _pad_label("", self.label_w)
            for i in range(self.ncols):
                p = str(paren[i]) if i < len(paren) and paren[i] is not None else ""
                out2 += _data_cell(f"({p})" if p else "", self.cell_w)
            lines.append(out2 + "\\\\")
        return lines

    def _line_stat(self, line: dict) -> list[str]:
        label = str(line.get("label", ""))
        row_key = str(line.get("row", label))
        if not row_key:
            raise TableGenError(f"{self.name}: stat line needs label or row")
        if row_key not in self.rows:
            raise TableGenError(
                f"{self.name}: stat row {row_key!r} not found in tables[...] values")
        values, _p, _s = _row_lists(self.rows[row_key])
        if not values:
            raise TableGenError(f"{self.name}: stat row {row_key!r} has no values")
        center = bool(line.get("center", False))
        out = _pad_label(label, self.label_w)
        for i in range(self.ncols):
            v = str(values[i]) if i < len(values) and values[i] is not None else ""
            if not v:
                out += "&" + " " * self.cell_w
            elif center:
                out += _centered(v)
            else:
                out += _data_cell(v, self.cell_w)
        return [out + "\\\\"]

    def _line_indicator(self, line: dict) -> list[str]:
        label = str(line.get("label", ""))
        cells = line.get("cells")
        if not isinstance(cells, list):
            raise TableGenError(f"{self.name}: indicator line needs a cells list")
        if len(cells) != self.ncols:
            raise TableGenError(
                f"{self.name}: indicator has {len(cells)} cell(s), expected {self.ncols}")
        allow = bool(line.get("allow_digits", False))
        out = _pad_label(label, self.label_w)
        for c in cells:
            c = "" if c is None else str(c)
            _lint_digits(c, allow, f"{self.name}: indicator cell")
            out += _centered(c) if c else "&" + " " * self.cell_w
        return [out + "\\\\"]

    def _line_spanrow(self, line: dict) -> list[str]:
        groups = line.get("groups")
        if not isinstance(groups, list) or not groups:
            raise TableGenError(f"{self.name}: spanrow line needs a groups list")
        total = self.ncols + 1                 # physical columns incl. label column
        allow_line = bool(line.get("allow_digits", False))
        parts: list[str] = []
        consumed = 0
        for gi, g in enumerate(groups):
            if not isinstance(g, dict):
                raise TableGenError(f"{self.name}: spanrow group {gi} must be an object")
            span = g.get("span", 1)
            if not isinstance(span, int) or span < 1:
                raise TableGenError(f"{self.name}: spanrow group {gi} needs integer span >= 1")
            align = str(g.get("align", "c"))
            if align not in ("l", "c", "r"):
                raise TableGenError(f"{self.name}: spanrow group {gi} align must be l|c|r")
            template = str(g.get("template", ""))
            ctx = f"{self.name}: spanrow group {gi}"
            values = g.get("values")
            _lint_digits(template, allow_line or bool(g.get("allow_digits", False)),
                         ctx, declared=_declared_names(values))
            content = _fill_template(template, values, self.rows, ctx)
            if g.get("italic"):
                content = "\\textit{" + content + "}"
            bare = bool(g.get("bare", False)) and span == 1
            if bare:
                # bare text in its physical column (no \multicolumn wrapper)
                txt = content.ljust(self.label_w) if consumed == 0 else content
            else:
                txt = _multicol(span, align, content)
            parts.append(txt)
            consumed += span
        if consumed > total:
            raise TableGenError(
                f"{self.name}: spanrow spans {consumed} column(s), table has {total}")
        out = parts[0] + "".join("&" + p for p in parts[1:])
        for _ in range(total - consumed):
            out += "&" + " " * self.cell_w
        return [out + " \\\\"]

    def _line_raw(self, line: dict) -> list[str]:
        text = str(line.get("text", ""))
        _lint_digits(text, bool(line.get("allow_digits", False)), f"{self.name}: raw line")
        return [text]

    # -- driver -------------------------------------------------------------- #

    def render(self) -> str:
        lines_spec = self.layout.get("lines")
        if not isinstance(lines_spec, list) or not lines_spec:
            raise TableGenError(f"{self.name}: layout needs a non-empty lines list")
        out: list[str] = []
        for li, line in enumerate(lines_spec):
            if not isinstance(line, dict):
                raise TableGenError(f"{self.name}: line {li} must be an object")
            kind = line.get("kind")
            if kind not in _KINDS:
                raise TableGenError(
                    f"{self.name}: line {li} has unknown kind {kind!r} "
                    f"(known: {', '.join(sorted(_KINDS))})")
            handler = getattr(self, f"_line_{kind}")
            out.extend(handler(line))
        if self.layout.get("strip_final_backslash") and out:
            out[-1] = re.sub(r"\s*\\\\\s*$", "", out[-1])
        return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def render_fragment(layout: dict, rows: dict, table_name: str = "") -> str:
    """Render ONE table fragment from its layout + its ``tables[...]`` rows.

    Raises :class:`TableGenError` on any layout/value defect (fail-closed: a
    fragment that cannot be rendered cannot be certified).
    """
    if not isinstance(layout, dict):
        raise TableGenError(f"{table_name or '?'}: layout must be an object")
    if not isinstance(rows, dict):
        raise TableGenError(f"{table_name or '?'}: tables[...] rows must be an object")
    return _Renderer(layout, rows, table_name).render()


def render_all(numbers: dict) -> dict[str, str]:
    """Render every layout in a ``numbers.json`` document.

    Returns ``{fragment_stem: fragment_text}``. Each layout MUST declare its
    ``fragment`` stem, and its key MUST also exist under ``tables`` (the shared
    numeric source). Raises :class:`TableGenError` with table context.
    """
    if not isinstance(numbers, dict):
        raise TableGenError("numbers artifact must be a JSON object")
    layouts = numbers.get("layouts")
    if not isinstance(layouts, dict) or not layouts:
        raise TableGenError("numbers artifact has no 'layouts' object to render")
    tables = numbers.get("tables")
    if not isinstance(tables, dict):
        raise TableGenError("numbers artifact has no 'tables' object (the shared "
                            "numeric source layouts render from)")
    out: dict[str, str] = {}
    for tkey in sorted(layouts):
        layout = layouts[tkey]
        if not isinstance(layout, dict):
            raise TableGenError(f"{tkey}: layout must be an object")
        stem = layout.get("fragment")
        if not stem or not isinstance(stem, str):
            raise TableGenError(f"{tkey}: layout must declare its 'fragment' stem")
        rows = tables.get(tkey)
        if not isinstance(rows, dict):
            raise TableGenError(
                f"{tkey}: no matching entry under 'tables' (layouts and tables "
                f"must share keys so values have one source)")
        if stem in out:
            raise TableGenError(f"{tkey}: fragment stem {stem!r} used by two layouts")
        out[stem] = render_fragment(layout, rows, table_name=tkey)
    return out


def normalize_text(s: str) -> str:
    """Comparison normalization: CRLF/CR -> LF, strip per-line trailing
    whitespace, drop trailing blank lines. Anything beyond this is a mismatch."""
    lines = [ln.rstrip() for ln in s.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Generate (or verify) LaTeX table fragments from numbers.json layouts.")
    ap.add_argument("--numbers", required=True, help="path to numbers.json")
    ap.add_argument("--tables-dir", required=True, help="fragment output directory")
    ap.add_argument("--check", action="store_true",
                    help="compare against existing fragments instead of writing "
                         "(exit 1 on mismatch)")
    ap.add_argument("--ext", default=".tex", help="fragment extension (default .tex)")
    args = ap.parse_args(argv)

    try:
        numbers = json.loads(Path(args.numbers).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"error: cannot load {args.numbers}: {exc}", file=sys.stderr)
        return 2
    try:
        rendered = render_all(numbers)
    except TableGenError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    tdir = Path(args.tables_dir)
    mismatched = 0
    for stem in sorted(rendered):
        path = tdir / (stem + args.ext)
        if args.check:
            try:
                disk = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                print(f"MISMATCH {path}: fragment file absent")
                mismatched += 1
                continue
            if normalize_text(disk) != normalize_text(rendered[stem]):
                got = normalize_text(disk).split("\n")
                want = normalize_text(rendered[stem]).split("\n")
                line_no = next((i + 1 for i, (a, b) in enumerate(zip(want, got)) if a != b),
                               min(len(want), len(got)) + 1)
                print(f"MISMATCH {path}: first difference at line {line_no}")
                mismatched += 1
            else:
                print(f"OK       {path}")
        else:
            tdir.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered[stem], encoding="utf-8", newline="\n")
            print(f"written  {path}")
    if args.check and mismatched:
        print(f"{mismatched} fragment(s) do not match their layouts", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
