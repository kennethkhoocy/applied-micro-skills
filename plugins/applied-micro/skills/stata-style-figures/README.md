# stata-style-figures

A Stata-look (stcolor) style for matplotlib publication figures. It supplies a
single `rcParams` block, a small named palette, and a set of per-axes styling
rules that make matplotlib output resemble the default scheme of Stata 18/19
(`stcolor`): Arial embedded as TrueType, a white background, a recessive
light-gray value-axis grid drawn below the data, no top or right spines,
unframed legends, and a validated blue/red/gray palette. Reach for it when you
want figures for a paper, report, or slide deck to share one clean, consistent
look without hand-tuning matplotlib defaults on every script.

## When to use

- Generating or restyling matplotlib charts, plots, or figures for papers,
  reports, or slides — even when the request never mentions Stata.
- Making existing matplotlib output "look like Stata" or match the `stcolor`
  scheme.
- Restyling a figure while keeping its underlying data and encodings untouched.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/stata-style-figures/` for Claude Code or
`~/.agents/skills/stata-style-figures/` for Codex. Both hosts discover this
knowledge skill when a task involves producing or restyling matplotlib figures,
or when you explicitly ask for a Stata / `stcolor` look. Invoke it explicitly
with `/stata-style-figures` in Claude Code or `$stata-style-figures` in Codex;
there is no separate command to run.

## What the skill provides

- **An `rcParams` block** to paste at the top of a figure script: sans-serif
  with Arial preferred, TrueType font embedding (`pdf.fonttype`/`ps.fonttype`
  = 42), thin dark-gray axes, top/right spines off, and grid drawn below the
  data (`axes.axisbelow`). A base `font.size` of 9 (8.5 for dense panels) and a
  6.5 in figure width (a text column at 1-inch margins) are suggested so fonts
  render at their stated size.
- **A named palette** — protagonist blue, accent red, de-emphasised gray, a
  light shaded-band blue, and a gridline gray — plus conventions for
  baseline-vs-corrected comparisons and context shading.
- **Per-axes styling rules**, most importantly the grid rule: draw gridlines on
  the value axis only (`axis="y"` for vertical charts, `axis="x"` for
  horizontal bar/dot charts, never both), with unframed legends and short
  light ticks.
- **A PNG-by-default output convention** (`dpi=300`), with the font-embedding
  settings kept in place so a later PDF export works unchanged.
- **A semantics rule**: a restyle changes color and font only. Meaningful
  encodings (filled vs open markers, dashed vs solid lines, shading, meaningful
  marker sizes) stay as they were, and the underlying data artifacts should
  hash identically before and after a restyle.

## Requirements

- **matplotlib** (the only hard dependency).
- **Arial** for exact visual parity. The `rcParams` block falls back to
  Helvetica and then DejaVu Sans when Arial is not installed, so figures still
  render on machines without Arial — only the exact typeface differs.

## Folder contents

- `SKILL.md` — the full style guidance (this README summarizes it).

This is a knowledge-only skill; it ships no scripts. The `SKILL.md` also points
to a set of validated example generators (one per chart type) that live outside
this folder in the author's own project tree; those files are not distributed
with the skill.
