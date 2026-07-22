# latex-empirical-tables

A [Claude Code](https://claude.com/claude-code) skill for setting up, formatting, fixing, and cleaning up LaTeX regression and estimation tables in empirical economics and finance papers.

Empirical papers export regression output from pyfixest, Stata, or R as estout/esttab "body fragments" — rows of `\multicolumn` headers, coefficients with `\sym` stars, and parenthesised SEs/p-values, with no `\toprule`/`\bottomrule` — pulled into the manuscript through a wrapper macro (`\estauto`/`\estwide`/`\estautoLT`). Done well this reads like a top-journal table; done naively it looks broken. This skill builds the results document from scratch, converts ugly estout tables to the gold-standard pattern, and diagnoses the classic `Misplaced \omit` error.

## When it triggers

- Creating a `results.tex`/`main.tex`/preamble to display regression or estimation output (any mention of estout, esttab, estauto, estwide, or table fragments).
- Fixing estout tables that overflow the right margin, have cramped or boxed notes, misaligned columns, or poor significance stars — or matching a reference paper's house style.
- Diagnosing `! Misplaced \omit` from an `\input`-ed table fragment inside a `tabular`.

It does **not** trigger for general LaTeX documents (beamer slides, problem sets, letters, CVs).

## What's inside

| Path | Purpose |
|------|---------|
| `SKILL.md` | The skill itself — routing plus four sections: the three primary entry points build-from-scratch (A), fix/reformat existing tables (B), and diagnose `Misplaced \omit` (C), plus an assembly section (D) that merges self-compiling block folders into one master document. |
| `references/preamble.tex` | Drop-in empirical-economics preamble with the `\estauto`, `\estwide`, `\estautoLT`, `\specialcell`, and `\sym` macros defined in full. |
| `references/conversion-example.md` | A real before/after: one 4-column DiD table taken through the conversion. |
| `evals/evals.json` | Trigger/behaviour eval prompts. |

## The core idea

The wrapper macros expand the TeX primitive `\@@input` rather than LaTeX's `\input`. estout fragments often start with `\multicolumn`, whose internal `\omit` must be the first token in the cell; `\input`'s non-expandable file-existence checks execute *in that first cell* and throw `Misplaced \omit`. `\@@input` injects no tokens, so the fragment renders. Wide tables fill `\textwidth` via `\estwide` (a `tabular*` with `\extracolsep\fill`), and notes live in a `\minipage` below the tabular rather than as a boxed cell inside it.

## Install

Install via the applied-micro-skills plugin (recommended):

```
/plugin marketplace add kennethkhoocy/applied-micro-skills
/plugin install applied-micro@applied-micro-skills
```

Or manually — clone the repo and copy `plugins/applied-micro/skills/latex-empirical-tables/` into your Claude Code skills directory (`~/.claude/skills/`):

```bash
git clone https://github.com/kennethkhoocy/applied-micro-skills
```

The skill self-attaches when a task matches its description; no further setup.
