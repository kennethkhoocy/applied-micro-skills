# adversarial-empirical-review

> Re-runs an empirical paper's pipeline — raw data through to LaTeX tables — in an isolated copy
> and verifies that the tables this independent run regenerates are identical to the ones in the
> manuscript.

**A reproducibility check on your own work.** The tool re-runs *your* pipeline on *your* data and
confirms that the tables in *your* manuscript are the ones that pipeline produces, so it is a
reproducibility and research-integrity check rather than a peer review. It does not evaluate
someone else's paper, and it does not judge research design, identification, novelty, or the
correctness of an interpretation. The word "adversarial" names the drafter–reviewer–judge loop
inside the tool, not the reviewing of other people's research.

Suppose you have downloaded data from WRDS or a commercial vendor and tasked an AI with cleaning
it for the analysis. You now have the raw files, a body of generated code, and a manuscript whose
tables report the resulting coefficients. How much should you trust those coefficients? An LLM can
hallucinate at any point in the pipeline: a merge that silently drops observations, a filter
applied to the wrong sample, a stale intermediate file that no longer matches the code that claims
to produce it, a coefficient transcribed into the table with one digit off. You have already run
adversarial audits with Codex and Claude Code, and they came back clean — yet the worry persists,
because an audit that *reads* the code judges plausibility, while the question that matters is
whether the exact numbers printed in the tables are the numbers this code produces from this data.
Can a tool close that gap?

`adversarial-empirical-review` closes it mechanically. In its strongest mode, the audit copies the
project, **deletes every intermediate the pipeline is supposed to produce** — cleaned datasets,
saved estimates, the machine-readable numbers artifact, the table files themselves — and re-runs
the declared pipeline from the raw inputs alone, requiring the LaTeX tables that this independent
run regenerates to be **identical** to the committed ones. A hallucinated cleaning step, a
hand-edited cell, or a result that lives only in a stale cache cannot survive this test, since
nothing hand-made or cached remains for the rerun to lean on; agreement is evidence that the data
and the code genuinely yield the published tables.

Concretely, the audit verifies three links, all mechanically:

1. **Displayed ↔ computed.** Every cell of every table fragment is parsed and compared against
   `numbers.json`, the machine-readable artifact of computed values the analysis emits
   (`builtin.table_source_agreement`).
2. **Computed ↔ re-executed.** The analysis code is re-run from the declared data snapshot in an
   isolated copy, and the regenerated `numbers.json` and table files are compared against the
   committed ones within tolerance (`builtin.reproducibility_tolerance`,
   `builtin.no_divergence`). A stale, hand-edited, or fabricated artifact therefore cannot pass:
   the committed numbers must themselves reproduce from the data and the code.
3. **Re-executed ↔ stable.** The rebuild runs twice and the two runs must agree
   (`builtin.determinism`).

When all three links hold, the table figures equal what the code computes from the data. Two
depths are available. The default re-executes from the **declared snapshot** — the cleaned data
and/or saved estimates, provenance-hashed — so certification is exactly as deep as the snapshot
and rebuild command the project declares. Setting `snapshot_from_raw: true` activates the
raw-to-tables tier described above: committed intermediates are purged from the isolated copy
first, the full pipeline (raw inputs → cleaning → analysis → tables) runs twice, and the ultimate
test is `builtin.raw_table_identity` — byte identity between the regenerated and committed table
files (modulo line endings and trailing whitespace; no numeric tolerance) — with the numbers
artifact agreeing within tolerance (`builtin.raw_numbers_agreement`) and the two runs agreeing
with each other (`builtin.raw_determinism`). Enabling the mode auto-adds the identity check to
`required_checks`, so a run cannot converge while the from-raw chain is unverified; a pipeline
that crashes because it silently read a deleted intermediate halts with the independence
requirement named.

Around that core runs an N-round adversarial loop that repairs what the checks find (`loop.N`,
default 6 rounds, stopping early on convergence): a Claude drafter proposes minimal diffs, the
deterministic check battery re-certifies every diff from a clean state under a regression gate,
and a Codex reviewer — a separate model family, so the
drafter never reviews its own work — files critiques about the numeric chain, each backed where
possible by a mechanical check. The rare dispute no check can settle (for instance, the reviewer
asserting what a cell's value should be when no computed artifact exists to consult) goes to a
**blind judge panel**: several independent judges receive the disputed claim and the evidence it
turns on, are never told which version is the incumbent or which agent wrote what, and have no
authority over the deterministic checks — their only power is to settle drafter-versus-reviewer
disputes, so no agent in the loop grades its own work. The loop is incumbent-preserving, because
the costly error in empirical work is corrupting a result that was already correct.

**Scope.** This is an empirical + code review: committed table cells versus the cells a fresh
pipeline run reproduces. The manuscript is read only as the spine that maps paper Table numbers to
fragment files; the prose is otherwise not examined (the few prose-scanning checks in the catalog
default to off). Out of scope entirely: research-design and interpretation review (identification
strategy, specification choice, causal language), first-draft generation, prose-style refinement
(use the `style-emulation` skill), and citation-only or formatting-only passes.

---

## Contents

- [The crux: auditing table numbers](#the-crux-auditing-table-numbers)
  - [Generation-based certification](#generation-based-certification-past-the-parse-and-compare-ceiling)
- [Architecture](#architecture)
  - [The round loop](#the-round-loop)
  - [Orchestration and dispatch](#orchestration-and-dispatch)
  - [Evidence-bearing blind adjudication](#evidence-bearing-blind-adjudication)
  - [The battery and the regression gate](#the-battery-and-the-regression-gate)
  - [Module layout](#module-layout)
- [What a run does (one pass)](#what-a-run-does-one-pass)
- [Install and prerequisites](#install-and-prerequisites)
- [How to invoke](#how-to-invoke)
- [Configuration reference](#configuration-reference)
- [Outputs](#outputs)
- [Limitations and deferred work](#limitations-and-deferred-work)
- [Responsible use](#responsible-use)
- [Design documents](#design-documents)
- [License](#license)

---

## The crux: auditing table numbers

The authoritative source of a table's values is a machine-readable artifact the analysis emits — a
`numbers.json` of computed values, keyed by **paper Table number**. The audit verifies a chain of
links, and the manuscript sits at its head: the order of `\estauto` / `\input` in the manuscript
*defines* the paper's table numbering, so the fragment **file** number is not the paper **Table**
number (a manuscript may `\estauto{Tables/table_04.tex}` as its first table, making `table_04` paper
Table 1). The core check walks `manuscript Table N → fragment file → displayed cell → computed
value` and compares the last two. When a project's tables are hand-transcribed estout fragments
decoupled from the regressions (the common case), re-run the regressions from the cached data and
emit a `numbers.json`, so the audit is mechanical rather than left to a reviewer's eye.

<p align="center">
  <img src="https://kennethkhoocy.github.io/files/adversarial-empirical-review/table-audit-chain.png" alt="The table-audit chain: snapshot and analysis code produce numbers.json keyed by paper Table number; the manuscript's estauto order is the spine that maps each paper Table N to a fragment file and its displayed cell; table_source_agreement compares the displayed cell against the computed value at display precision and emits pass or fail." width="720"><br>
  <em>The table-audit chain. The manuscript is the spine; the fragment file number is not the paper Table number; every displayed cell is compared to the computed value.</em>
</p>

`builtin.table_source_agreement` is the mechanical anchor. It parses every displayed estout-fragment
cell and compares it to the computed value for that paper Table, with the properties that make the
comparison sound on real manuscripts:

- **Comparison at the displayed cell's precision.** The artifact may carry full-precision values;
  a source coefficient of `1.7977785` matches a cell that displays `1.798`. Precision is read from
  the cell, not assumed.
- **Manuscript-anchored keying.** The audit iterates the manuscript's table map as the authoritative
  unit, reports by paper Table number, prefers the paper-Table key over the fragment stem, and flags
  any manuscript table that has no source spec rather than skipping it silently.
- **Wrapper unwrapping and brace-aware parsing.** `\multicolumn{1}{c}{1.18}` reads as `1.18`;
  `\specialcell{Treatment\\(lagged)}` stays one row with its label intact rather than splitting on
  the internal `\\`.
- **Coverage of every named source row.** A source row the table does not display is a failure
  (`MISSING_ROW`), not a silent pass; coefficients, parenthetical SEs, significance stars, N, and R²
  are each audited.
- **Fail-closed on coverage.** Incomplete coverage cannot read as success: a manuscript table with
  no `numbers.json` spec is a `FAIL` (`NO_SOURCE_SPEC`), not a pass-with-a-footnote, and a missing,
  empty, or unreadable `numbers.json` is a `CHECK_ERROR`, never a green. Certification requires every
  manuscript table to be backed by a computed value, and the driver will not converge unless the
  crux passes (see `required_checks` below).

The example in the diagram is a real defect this check catches: a manuscript that displays
`N = 1,209` (the pre-singleton-drop input sample) for a fixed-effects regression whose fitted N is
`743`. The coefficient and within-R² reproduce, yet the reported N and dependent-variable mean do
not match the fitted model, so the cell fails against the fitted source.

### Generation-based certification (past the parse-and-compare ceiling)

Parse-and-compare has a structural limit, confirmed by independent audit: a second numeric token
inside one cell (`10.8% of cells (7,763 cells)` — the `7,763`), a number in a spanning descriptor
row, or content behind an exotic macro is invisible to any LaTeX parser. The durable fix inverts
the direction of trust: the analysis emits a complete `numbers.json`, the fragments are **generated
from it**, and certification becomes byte identity rather than parsing.

- **`scripts/tablegen.py`** renders estout-style fragments deterministically from `layouts` entries
  that sit alongside `tables` in the same `numbers.json`, so the numeric values have one source
  shared by both certification paths. The project's pipeline calls it after the analysis writes the
  artifact: `python tablegen.py --numbers numbers.json --tables-dir outline/Tables` (and `--check`
  to verify without writing). Layout lines cover column headers, panels, coefficient/paren/star
  rows, summary rows, Yes/No indicator rows, and general spanning rows whose templates pull
  `{placeholder}` values from the shared tables — a number inside a sentence stays computed-sourced.
  A fail-closed digit lint rejects numeric glyphs in generated-row text unless explicitly waived,
  so a computed number cannot be smuggled in as a layout literal; the lint covers Unicode numeric
  classes (`²`, `½`, non-Latin digits), counts undeclared placeholder-shaped names (`{n7763}`) as
  literal text, and template filling independently refuses a digit-bearing undeclared placeholder.
  Display labels are deliberately outside the lint (real labels carry digits — `$R^2$`, `P25`,
  `BelowAvg = 1`); labels are descriptive and never certified by either path.
- **`builtin.fragment_regeneration`** re-renders every laid-out table and compares byte-for-byte
  (modulo line endings and trailing whitespace) against the on-disk fragment. Any drift is a `FAIL`
  with the first differing lines as evidence; an absent fragment, an unrenderable layout, a layout
  that contradicts the manuscript's table order, a layout key with no verbatim `tables` entry (the
  strict shared-key contract — no fuzzy fallback that could bind a layout to the wrong value set),
  or (with `require_all`) a manuscript table with no layout all fail too. Only canonical keys
  (`Table 7` / `table_7` / `7` — zero-padded forms are fragment file stems, never paper keys) earn
  manuscript-coverage credit; an appendix-style key (`Appendix Table A1`) is byte-certified for a
  genuinely non-manuscript fragment but can never satisfy `require_all` for a main table, and an
  unnumbered key may not bind a manuscript-numbered fragment at all (`UNNUMBERED_MANUSCRIPT_FRAGMENT`),
  so the order cross-check cannot be sidestepped by renaming a layout. A
  project without `layouts` gets an advisory `CHECK_ERROR`, so legacy runs are unaffected; projects
  that adopt generation should add the check to `required_checks` (deleting `layouts` after a green
  baseline is independently blocked by the green→error regression gate).
- **Defense in depth.** The parse-and-compare crux keeps running on the same artifact: rendered
  fragments stay parseable, every parser-visible row keeps a `tables` spec, and auxiliary value rows
  (keys starting with `_`, the placeholder sources for composite cells) are exempt from the crux's
  missing-row rule. Mixed mode is supported — generated and hand-written tables side by side, with
  the uncovered tables named in the PASS message and still under the crux's full fail-closed
  coverage.

---

## Architecture

The system has four interacting views: the round loop the driver executes, the dispatch split
between the two model families, the table-audit chain at the centre of the battery (above), and the
blind adjudication subsystem that settles residual disputes. A deterministic Python state machine
owns the control flow; the model supplies agent outputs at gated steps and renders no verdict of its
own.

### The round loop

The driver establishes an incumbent baseline once, then runs up to `N` rounds (`loop.N`,
**default 6**; the loop stops earlier once no open issues remain and every required check is
green). Each round drafts a minimal diff, gates it through the mechanical battery from a clean
state, reviews the promoted incumbent for table-number defects, adjudicates the residual disputes,
and fingerprints the full system state to detect oscillation. Termination is evaluated in code
each round.

<p align="center">
  <img src="https://kennethkhoocy.github.io/files/adversarial-empirical-review/pipeline-overview.png" alt="The round loop: SETUP establishes the incumbent baseline; each round runs DRAFT (Claude), BATTERY plus the failure-set regression gate, REVIEW (Codex, table numbers only), CLASSIFY critiques, ADJUDICATE residuals blind, then RESOLVE and FINGERPRINT; the TERMINATE decision either loops to the next round or finishes at DONE." width="520"><br>
  <em>The round loop. Colour marks which actor owns each phase; the dashed arrow is the per-round feedback.</em>
</p>

The loop is **incumbent-preserving** because the costly error is corrupting a correct result. Three
mechanisms enforce that bias: the **failure-set regression gate** discards any candidate that turns a
green check red, makes a green check error, or adds an untargeted failure to a red check, and it
promotes only a candidate that also resolves at least one open issue; the **append-only ratchet**
grows the battery but never shrinks it mid-run; and residual disputes are decided under "no clear
difference keeps the incumbent." A required-agent failure halts for a human rather than degrading to
a benign default, and an infrastructure error halts before promotion.

### Orchestration and dispatch

When invoked from Claude Code — the end-to-end host assumed by the current dispatch contract — the
model is the **orchestrator**, but it does not improvise the control flow. `scripts/driver.py` owns
every transition and persists state to `progress.json` after each step. The orchestrator steps the
driver and fulfils the agent dispatches it asks for. Because
Python can launch a Codex subprocess but cannot launch a Claude subagent, the two families dispatch
asymmetrically: the driver runs Codex roles inline and **pauses for the orchestrator** whenever it
needs a Claude role.

<p align="center">
  <img src="https://kennethkhoocy.github.io/files/adversarial-empirical-review/dispatch-model.png" alt="Orchestration and dispatch: the Claude Code orchestrator steps driver.py, which returns one JSON action; Claude roles (drafter, cross-family judge) are launched by the orchestrator via the Agent tool and pause the driver, while Codex roles (reviewer, classifier, all_codex judges) are launched by the driver inline as codex_exec subprocesses." width="700"><br>
  <em>Who launches whom. Claude roles pause the driver and return to the orchestrator; Codex roles run inline.</em>
</p>

Each `python driver.py step` prints exactly one JSON action:

- `{"action":"dispatch","request":{…}}` — a Claude role. The orchestrator runs it via the **Agent
  tool** (`model: "opus"`, session auth, never `claude -p`), writes the agent's JSON to
  `request.output_path`, and steps again.
- `{"action":"continue"}` — the driver advanced on its own (battery, gate, the Codex reviewer and
  judges inline, fingerprint); step again.
- `{"action":"done","stop_reason":…}` — the run terminated; read the reports.

| Role | Family / form | Dispatch |
|---|---|---|
| Drafter | Claude Opus subagent | `AgentRequest` → Agent tool; edits `candidate/`, self-checks |
| Reviewer | Codex / gpt-5.5 | `dispatch.codex_exec` subprocess, agentic, on a scanned/redacted workspace |
| Classifier | Codex, independent | re-derives each residual's category to guard the non-dismissable gate |
| Routine judge panel | 3 × Codex (`all_codex`) | subprocess judges, isolated cwd, no network, inline-blind |
| Escalation / split panel | Cross-family (2 Codex + 1 fresh Claude subagent) | same isolation; family diversity where stakes are highest |

### Evidence-bearing blind adjudication

A residual that no check can settle goes to a blind panel. Blinding withholds *which version is the
incumbent* and *the live run state*; it does not withhold *the evidence the dispute turns on*. A
judge given only a one-line claim and two bare excerpts cannot verify a factual residual such as
"Table 11's subgroup Ns cannot sum to the pooled N that Table 2 reports," because the tables it
must inspect are files and judges read no files. The adjudication payload therefore carries a curated reference-evidence
block — the non-prose material the critique cites (table fragments, code excerpts, numbers-artifact
values), drawn from the reviewer's `target_locations`, stripped of provenance, bounded in size, and
rendered once between the claim and the two versions. The packet is incumbency-neutral by
construction: it is shared ground truth that both versions describe, and prose-partition targets are
excluded because prose is version-specific and would leak incumbency.

<p align="center">
  <img src="https://kennethkhoocy.github.io/files/adversarial-empirical-review/blind-adjudication.png" alt="Blind adjudication: a residual dispute passes through an independent classifier, then blinding builds an inline payload of randomized Version 1 and Version 2 plus an evidence packet with prose excluded; a routine all_codex panel or an escalated cross_family panel votes; a supermajority changes the incumbent, no clear difference keeps it, an upheld residual gets a resolution condition, and consequential items escalate to a human queue rather than being dismissed." width="640"><br>
  <em>Evidence-bearing blind adjudication. The judge stays blind to incumbency and the answer key while receiving the evidence needed to verify.</em>
</p>

An **independent category classifier** re-derives each residual's category before the panel votes; if
the reviewer mislabels an identification critique as ordinary presentation, the classifier's
disagreement forces consequential handling. The consequential classes — `identification`,
`specification`, `causal_overclaim` — are non-dismissable: the panel may uphold or escalate them,
never dismiss. With the reviewer scoped to the numeric chain, critiques in these classes should not
arrive at all; the machinery remains as a fail-safe so that one slipping through can only be upheld
by a blind panel or escalated for human attention, never waved off by the orchestrator. The
routine panel is `all_codex` (three Codex judges, preserving strict drafter≠reviewer independence); a
consequential residual, or one that produced no supermajority, is re-adjudicated once by a
`cross_family` panel whose Claude member is always a fresh isolated subagent. An upheld residual
carries a **resolution condition** — a mechanizable check that must later go green, or a judged
closure a fresh blind panel confirms — so closure is decided by a check or a panel, never by the
orchestrator.

On Windows the Codex sandbox bypass means judge isolation is defense-in-depth (inline inputs,
isolated cwd, no pointer to run-state, no network), not OS-enforced; container or separate-user
isolation is the deferred hardening that would close the gap.

### The battery and the regression gate

A **check** is a deterministic, side-effect-free predicate over the artifact in a clean working copy.
It carries a stable `id`, a `tier`, an executable body, and returns a `status`, `evidence`,
`locations`, a `confidence` for parse-based checks, and a `message`. A non-deterministic check is
rejected at registration.

- **Status taxonomy.** `pass`; `fail` (a substantive violation); `check_error` (the check could not
  evaluate — a parse failure — flagged, never counted as a substantive red, but blocking promotion if
  it regresses a previously-green check); `infrastructure_error` (a tooling failure — missing license,
  timeout, crash — retried, then halts for a human). Only `fail` and a regressing `check_error` block
  promotion.
- **Two tiers, fail-safe trigger.** Static checks validate files every round. Re-execution rebuilds
  outputs from the snapshot and compares, and it runs unless the diff is provably confined to
  non-reproduction-relevant prose; a partition linter flags any file matching no glob so a
  misclassification surfaces instead of silently skipping re-execution.
- **Sources of checks.** The built-in catalog and the project `checks/` directory are trusted as
  ground truth. A reviewer-authored check that asserts a value is a contestable claim, so it is
  **probationary** until a blind panel upholds it; existing-check references and self-validating
  templates ratchet immediately.
- **Built-in catalog (representative).** *Consistency (static):* displayed-cell ↔ computed-source
  agreement (`table_source_agreement` — the core table audit, manuscript-anchored), manuscript ↔
  `numbers.json` agreement, cross-reference integrity, placeholder scan, significance-star agreement,
  coef/SE/t coherence, sample-size coherence, precision/format consistency. *Generation (static):*
  generated-fragment byte identity (`fragment_regeneration` — re-render each laid-out table from
  `numbers.json` and diff the bytes). *Bounds (static):* R² ∈ [0,1], p ∈ [0,1], SE > 0,
  proportions ∈ [0,1], df coherent with N. *Reproduction (reexec):* `numbers.json` ↔ regenerated to
  tolerance, committed-output ↔ regenerated, determinism across two runs. *From-raw (reexec, when
  `snapshot_from_raw`):* committed table files ↔ identical to the files an independent raw → tables
  run regenerates (`raw_table_identity`), `numbers.json` ↔ from-raw regenerated to tolerance
  (`raw_numbers_agreement`), two from-raw runs identical (`raw_determinism`).

### Module layout

```
adversarial-empirical-review/
├── SKILL.md                 # operating contract for the orchestrator
├── README.md                # this file
├── docs/                    # design spec (v2) · CONTRACTS.md · the Codex review
├── schemas/                 # JSON Schemas for the structured artifacts
├── prompts/                 # drafter · reviewer · classifier · judge
└── scripts/
    ├── contracts.py         # shared dataclasses (source of truth)
    ├── driver.py            # the state machine the orchestrator steps
    ├── config.py            # load + validate + partition linter
    ├── battery.py           # discover / freeze / run; status taxonomy; confidence
    ├── regression.py        # green-set + per-check failure-sets + the gate
    ├── workspace.py         # clean copy, promote/discard, temp/Dropbox, env scrub, secret scan
    ├── reexec.py            # partition-change proof, deterministic rebuild, provenance, tolerance
    ├── blinding.py          # inline payload, randomize, sealed mapping, atomic adjudication
    ├── classify.py          # independent category classifier
    ├── dispatch.py          # agentic prompt assembly + Codex subprocess wrapper
    ├── fingerprint.py       # full-state hash + oscillation set
    ├── cost.py              # preflight estimate, rebuild cache, budget
    ├── audit.py             # audit trail · escalation / battery / cost reports
    ├── ledger.py            # open-issue ledger + resolution tracking
    ├── tablegen.py          # fragment generator (numbers.json layouts → .tex) + CLI
    └── checks_builtin/      # consistency · generation · bounds · reproduction
```

---

## What a run does (one pass)

1. **SETUP** — load and validate config, run the partition linter, secret-scan the project, build
   scanned/redacted workspaces, establish the incumbent baseline by running the full battery from a
   clean state, and record the baseline green-set, per-check failure-sets, and the initial state
   fingerprint `S₀`.
2. **DRAFT** — a Claude subagent receives the open-issue ledger and writes the smallest correct diff
   into a fresh `candidate/`, staying within each issue's allowed partitions and the diff budget; the
   snapshot is read-only.
3. **BATTERY** — the frozen battery re-runs on the candidate from a clean, secret-scrubbed,
   deterministic state. The failure-set regression gate discards any candidate that worsens any
   check; promotion also requires resolving at least one open issue.
4. **REVIEW** — a Codex reviewer audits the table numbers (each fragment cell against the
   computed source via `builtin.table_source_agreement`, plus internal coef/SE/t, star/p, bounds, and
   N coherence); the manuscript is consulted only to resolve table numbering, and prose and design
   critique are out of scope. Check-backed critiques ratchet into the battery; value-asserting
   reviewer checks are probationary; the rest are residuals.
5. **ADJUDICATE** — an independent classifier re-derives each residual's category to guard the
   non-dismissable gate; a blind panel decides residuals on inline, randomized Version-1/Version-2
   inputs with a curated evidence packet, under "no clear difference keeps the incumbent."
6. **RESOLVE / FINGERPRINT / TERMINATE** — upheld residuals carry a resolution condition that a check
   or a fresh panel must later confirm; the full-state fingerprint `Sᵣ` detects oscillation; the
   driver evaluates termination each round.

---

## Install and prerequisites

### Install

As a Claude Code plugin (recommended):

```
/plugin marketplace add kennethkhoocy/applied-micro-skills
/plugin install applied-micro@applied-micro-skills
```

Or manually: clone the repository and copy this folder to
`~/.claude/skills/adversarial-empirical-review/` for Claude Code or
`~/.agents/skills/adversarial-empirical-review/` for Codex. The skill is self-contained — nothing
in it imports from a sibling skill at runtime.

### Prerequisites

- **Python 3.12+** (developed on 3.14). The harness is standard-library-first; `polars` is
  acceptable in `reexec` / `checks_builtin` for parquet and number handling, with guarded imports
  that degrade to `CHECK_ERROR` / `INFRASTRUCTURE_ERROR` if it is unavailable.
- **Codex CLI** on `PATH`, used for the reviewer and the `all_codex` judges. The subprocess wrapper
  invokes `codex exec` with `--skip-git-repo-check`, `--dangerously-bypass-approvals-and-sandbox`
  (required on Windows — see Limitations), `-c model_reasoning_effort=xhigh`, model `gpt-5.5`,
  `encoding="utf-8", errors="replace"`, and a scrubbed environment. The model and reasoning effort
  are defaults in `scripts/dispatch.py`; adjust them there if your Codex account runs a different
  model tier.
- **Claude Code** as the current end-to-end orchestrator. This remains required if Codex discovered
  the skill. Claude roles (the drafter and the Claude member of a cross-family panel) run via the
  **Agent tool**, never via `claude -p`.
- **No cross-skill dependencies.** The small proven helpers shared with the adversarial-refinement
  family — `safe_io`, the Codex wrapper with the Windows flags, the cloud-sync-safe temp handling,
  and the encoding guards — are vendored into `scripts/`, so the run executes standalone in a local
  temp directory off any Dropbox/OneDrive-synced path.
- **A project to review** that exposes a manuscript, a tables directory, ideally a machine-readable
  `numbers.json`, a declared snapshot (cleaned data and/or saved estimates), a rebuild command that
  regenerates outputs from the snapshot, and optionally a project `checks/` directory.

No credential reaches an agent's workspace, prompt, or the audit; subprocess environments are
scrubbed of `ANTHROPIC_API_KEY` and unrelated secrets, and judges get no network and inline-only
inputs.

---

## How to invoke

**Manual-invoke only.** Run `/adversarial-empirical-review` in Claude Code,
`$adversarial-empirical-review` in Codex, or name the skill explicitly. It does not auto-trigger on
generic "review my results", "check my tables", or manuscript-editing requests, and it is
token-intensive (multi-round, re-execution, judge panels). Codex can discover the skill and its
review protocol, but the current automated driver still requires Claude Code to fulfill Claude
subagent dispatches. Provide, or be prompted for, the path to a config JSON describing the project
under review.

```bash
cd skills/adversarial-empirical-review/scripts
python driver.py init --config <path/to/aer.config.json>   # once: preflight, baseline, progress.json
python driver.py step                                       # repeat until {"action":"done"}
```

The driver advances automatically and pauses only for a Claude dispatch, a genuine error, or a
`halted` stop reason that needs the user. Between steps, proceed immediately — there is no passive
waiting. Escalated identification / specification / causal-overclaim items land in
`artifacts/escalations.md`; record resolutions in `decisions.json` (content-hash-scoped) and re-run to
consume them and suppress re-litigation of settled matters.

---

## Configuration reference

Config is a JSON file loaded and validated by `scripts/config.py` into `contracts.Config`. The fields
below are the dataclass fields (spec §7); unknown keys are preserved in `Config.raw`.

| Field | Meaning |
|---|---|
| `project_root` | Absolute path to the project being reviewed; all other paths are relative to it. |
| `manuscript` | Path to the manuscript file (the prose that cites the tables), e.g. `paper/main.tex`. |
| `tables_dir` | Directory holding the LaTeX table fragments. |
| `numbers_artifact` | Path to the semantic source-of-truth artifact (`numbers.json` / table metadata); optional but strongly preferred, since checks trust it over raw LaTeX parsing. A `layouts` object alongside `tables` enables generated-fragment certification (`tablegen.py` + `builtin.fragment_regeneration`). |
| `partitions` | Glob lists classifying every project file into `code`, `snapshot`, `output`, and `prose`; drives re-exec triggering and the diff linter. |
| `partitions.code` | Globs for analysis code (e.g. `code/**/*.py`, `code/**/*.do`). |
| `partitions.snapshot` | Globs for the read-only snapshot (cleaned data, saved estimates); never editable by the drafter. |
| `partitions.output` | Globs for generated outputs (table `.tex`, `numbers.json`). |
| `partitions.prose` | Globs for the manuscript and its sections. |
| `partitions.raw` | Globs for the raw, pre-cleaning input data. Read-only to every agent, provenance-hashed, and the starting point of from-raw re-execution. Required when `snapshot_from_raw` is true. |
| `protected_paths` | Extra globs (beyond `snapshot`) the drafter may never edit, e.g. `cache/**`. |
| `rebuild_command` | Shell command that regenerates outputs from the snapshot (e.g. `python code/make_tables.py`); the core of re-execution. |
| `rebuild_target` | Optional structured target descriptor for the rebuild (object or null). |
| `rebuild_working_dir` | Working directory for the rebuild command (default `.`). |
| `determinism` | Determinism controls for the reexec sandbox: thread caps (single-thread BLAS/OMP), seed env (e.g. `PYTHONHASHSEED=0`), and locale (e.g. `C`). |
| `tolerance` | Numeric comparison tolerance for reproduction checks. |
| `tolerance.display_precision` | When true, a match at displayed precision counts as agreement. |
| `tolerance.relative` | Relative-difference fallback (default `1e-6`), overridable per check. |
| `checks_dir` | Directory of user-authored project checks (default `checks/`); each module exposes `get_checks(cfg)`. Trusted as ground truth. |
| `builtin` | Per-built-in enable/params map, e.g. `{ "table_source_agreement": { "enabled": true } }`; bare and `builtin.`-prefixed keys are equivalent. Most checks default to enabled; the prose-scanning checks (`manuscript_numbers_consistency`, `cross_reference_integrity`, `placeholder_scan`) default to **disabled** — the audit reads the manuscript only as the table-numbering spine — and run only with an explicit `enabled: true`. For `builtin.fragment_regeneration`: `require_all: true` demands a layout for every manuscript table (no mixed mode). |
| `N` | Round cap; the loop runs at most `N` rounds (default 6). |
| `max_drafter_retries` | How many times a discarded candidate is returned to the drafter before the issue is marked stuck (default 3). |
| `diff_budget_lines` | Maximum changed lines per candidate diff (default 200); over-budget candidates fail the linter. |
| `judge_panel.routine` | Panel kind for routine residuals (`all_codex` by default). |
| `judge_panel.escalate_to` | Panel kind for consequential residuals or routine splits (`cross_family` by default). |
| `judge_panel.size` | Number of panel members (default 3). |
| `judge_panel.supermajority` | Votes required to change the incumbent (default 2 of 3). |
| `classifier_enabled` | Whether the independent category classifier runs (default true); guards the non-dismissable gate. |
| `escalation_classes` | The consequential, non-dismissable categories (default `identification`, `specification`, `causal_overclaim`). |
| `required_checks` | Checks that must be present in the battery and `PASS` for the run to report convergence — the fail-closed certification gate (default `["builtin.table_source_agreement"]`; set to `[]` to disable). A run with the crux absent, unevaluated, or failing stops with `crux_unverified`. Projects using generated fragments should add `builtin.fragment_regeneration` so an unevaluated generation state also blocks convergence. |
| `budget.wall_clock_min` | Wall-clock budget in minutes; the run stops gracefully with a partial report when exceeded (null = no cap). |
| `budget.preflight` | Whether to emit a preflight estimate of re-executions, judge calls, and a wall-clock band (default true). |
| `snapshot_from_raw` | Whether to extend re-execution to the full pipeline from raw inputs (default false). When true, `partitions.raw` and `rebuild.from_raw_command` are required (config error otherwise), the run purges all committed intermediates from an isolated copy, re-runs the pipeline twice, and `builtin.raw_table_identity` is auto-added to `required_checks` (opt out by disabling the check under `battery.builtin`). |
| `rebuild.from_raw_command` | Shell command that runs the FULL raw → tables pipeline (cleaning + analysis + rendering), e.g. `python code/run_all.py`. Parsed with POSIX quoting — on Windows prefer `from_raw_argv`. |
| `rebuild.from_raw_argv` | The same pipeline as an exact argv list, e.g. `["python", "code/run_all.py"]`; wins over `from_raw_command` and avoids POSIX-shlex mangling of backslash paths on Windows. |
| `rebuild.from_raw_working_dir` | Working directory for the from-raw command (default `.`). |
| `rebuild.from_raw_timeout` | Per-run timeout in seconds for the from-raw pipeline (default 7200). |
| `raw` | The original parsed config dict, retained verbatim. |

A representative config and the module layout appear in design spec §7.

---

## Outputs

A run produces, with a one-level `.bak` before any overwrite: the revised artifact; `audit.json` (per
round — diffs, battery results under the status taxonomy, critiques with disposition and
probation/dispute history, verdicts with the post-hoc mapping, classifications, the ratchet);
`escalations.md`; `battery_report.md`; `cost_report.md`; `run_summary.json`; and `progress.json`
(driver state plus resume cursor). Settled decisions are recorded in `decisions.json`,
content-hash-scoped so a decision invalidates when its claim or target changes, and consumed on re-run
to prevent re-litigating decided matters.

---

## Limitations and deferred work

**v1 defers (spec §10):** OS-container or separate-user judge isolation (beyond the
inline / isolated-cwd / no-network defense-in-depth); adaptive panel down-sizing below the
`all_codex` default, and heavier cost-caching; free-form reviewer-authored check code (behind a
determinism self-test and a human-visible flag); event-study and other domain checks (these belong in
project `checks/`, drawing on a domain skill such as `event-study-cars`, not in the built-in catalog); and the Tkinter
GUI launcher. From-raw full-pipeline mode, deferred in the original v1 scope, has since shipped
(`snapshot_from_raw` — see the configuration reference); dependency manifests for the raw pipeline
remain future work, so the from-raw run trusts the project's declared command to reach every stage.

**From-raw mode notes.** The identity bar is strict by design: a committed fragment produced on a
different machine or library version can legitimately differ in trailing float digits, and that
difference is a finding (the committed tables do not match what the code produces here), not noise —
the `raw_numbers_agreement` check separates a value disagreement from a formatting one, and
`raw_determinism` separates both from an unstable pipeline. Expect cost: the full pipeline runs
twice per re-execution, so set `rebuild.from_raw_timeout` realistically and rely on the prose-only
fail-safe (re-execution is skipped when a diff is provably confined to non-reproduction-relevant
prose) plus `budget.wall_clock_min` to keep rounds affordable.

The purge is hardened against coverage gaps (independent Codex audit, 2026-06-10): it covers the
snapshot and output partitions **and `protected_paths`** (caches), a glob that matches a directory
purges every file beneath it (a directory-only pattern cannot shelter a stale intermediate), and
deletion is confined to the isolated copy — a target resolving outside it (absolute path, `..`,
symlink escape) is skipped, with escaping `numbers_artifact` paths additionally rejected at config
load. Because the purge can only target classified files, `driver init` **halts in raw mode if any
project file matches no partition glob** — an unclassified file is a purge-coverage hole, so SETUP
refuses to proceed until the partitions account for every file.

**v1 implementation notes.** The skill was assembled by parallel agents against a shared contract and
hardened across independent Codex audit rounds. The deterministic core (config, battery, the
failure-set regression gate, reexec, fingerprint, ledger, termination), the table-number audit, the
generated-fragment path, and the from-raw pipeline tier are covered by 220 passing tests and a
verified `driver init` over the acceptance fixture. The table audit is **fail-closed**: incomplete `numbers.json` coverage is a
`FAIL`, an absent artifact is a `CHECK_ERROR`, and a `required_checks` gate (default the crux) stops
a run with `crux_unverified` rather than letting it converge while the tables were never certified.
`builtin.table_source_agreement` was shaken down against a real finance manuscript and hardened after
an independent Codex audit — display-precision comparison, `\multicolumn` / `\specialcell`
unwrapping, manuscript-anchored keying, and missing-row detection all came out of that pass, and the
check caught a genuine N-mismatch defect (displayed input-sample N against fitted N). The audits also
established the parse-and-compare ceiling — a second numeric token inside one cell and numeric
spanning descriptor rows are invisible to any LaTeX parser — which is what the generated-fragment
path (`tablegen.py` + `builtin.fragment_regeneration`, byte-identity certification) exists to close;
both mutation classes were verified caught on a replica of the real manuscript's summary-statistics
table while the parse crux confirmed the same tree clean. The live agent
loop is hardened against the audited failure modes — a required-agent failure halts for a human, a
consequential critique with no comparable challenger text escalates rather than being dismissed, and
an infrastructure error halts before promotion — but the full driver loop has not yet been run
end-to-end against a real project, so a shakedown run remains advisable. Two mechanisms are
intentionally simplified: reviewer template-based check registration is not wired (template critiques
route through blind adjudication rather than auto-ratcheting), and judged closure of an upheld
residual is inferred when the next reviewer no longer raises the same claim and target rather than by
a dedicated fresh-panel re-adjudication.

**Windows judge-isolation caveat (spec §6).** Judges receive the disputed claim and both versions
inline, so no file read is needed; each judge runs with its working directory set to a fresh empty
throwaway location, environment scrubbed, network denied, and is never pointed at the run root. The
version→incumbent mapping is sealed outside any judge-reachable path, and adjudication is atomic and
re-randomizable on retry, so a crash mid-vote cannot leak or corrupt the mapping. Because Windows
requires `--dangerously-bypass-approvals-and-sandbox`, a Codex judge retains latent disk reach, so
isolation here is defense-in-depth rather than OS-enforced; container or separate-user isolation is
the deferred hardening that would close this gap.

---

## Responsible use

The skill is a verification tool: it audits whether the numbers a manuscript reports are the
numbers the analysis computes. Three points are worth knowing before a first run:

- **Scope of certification.** A green run certifies the chain from the declared data to the
  displayed tables. Research design and prose lie outside that certification and outside the
  review's scope: the reviewer is instructed not to critique identification, specification, causal
  language, or wording, and should such a critique arrive anyway it is non-dismissable by
  construction and lands in a human escalation queue (`artifacts/escalations.md`) for the author to
  decide.
- **Where project content goes.** Drafting, review, and adjudication send manuscript and code
  content to two model providers under your own accounts — Anthropic through the Claude Code
  session and OpenAI through the Codex CLI. Subprocess environments are scrubbed of credentials and
  workspaces are secret-scanned before any agent sees them; the manuscript itself is necessarily
  shared with those providers, so apply the same judgment you would apply to any other LLM use on
  unpublished work.
- **Disclosure.** Venue policies on AI assistance vary. A mechanical reproduction audit sits
  comfortably inside the permitted-use categories of most current policies, and disclosing the
  tool's use, as with any computational pipeline, is the safe default.

---

## Design documents

- `docs/2026-06-08-adversarial-empirical-review-design.md` — the full v2 specification (round loop,
  battery model, judging and threat model, harness and config, data structures, v1 scope, acceptance
  suite).
- `docs/CONTRACTS.md` — the exact module APIs.
- `SKILL.md` — the operating contract the orchestrator follows at run time.

The four diagrams above are hosted at
`https://kennethkhoocy.github.io/files/adversarial-empirical-review/`.

## License

MIT — see the `LICENSE` file at the repository root. The skill vendors no third-party code; its
only runtime dependencies are the two CLIs above and, optionally, `polars`.
