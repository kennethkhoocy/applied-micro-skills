# Adversarial Empirical Review — Design Specification (v2)

**Skill name:** `adversarial-empirical-review`
**Invocation:** `/adversarial-empirical-review` (manual-invoke only)
**Date:** 2026-06-08
**Status:** v2 — revised after an independent Codex (gpt-5.5) review of v1; ready for the user's review, then `writing-plans`.

## 0. Revision history

- **v1 (2026-06-08):** initial design from the brainstorming dialogue.
- **v2 (2026-06-08):** incorporates an independent Codex review (`docs/codex_review.md`).
  Adds: the upheld-residual **resolution contract**; reviewer-check **probation and dispute
  path**; a **failure-set** regression gate; **full-ledger** termination with a `battery_dirty`
  flag; a four-way check **status taxonomy**; a **complete oscillation fingerprint**; an
  **independent category classifier**; a **deterministic state-machine driver**; **enforced-
  where-possible judge isolation** with inline blinding; a **fail-safe partition** rule plus a
  linter; **determinism controls** for econometrics tooling; **semantic-artifact-first** checks;
  **snapshot protection and provenance**; **cost controls**; and the **hybrid judge panel**.
  Adds an explicit **v1 implements / defers** split (§10).

---

## 1. Purpose and scope

`adversarial-empirical-review` runs an N-round adversarial review over the empirical output of a
research project — the chain from data to LaTeX tables to the manuscript that cites those
tables. A drafter from one model family proposes minimal diffs; a deterministic battery of
checks gates every diff from a clean state; a reviewer from a second family files critiques
backed by checks where it can; and a blind judge panel decides the residual disputes no check
can settle. The loop terminates when the open-issue ledger is empty and the battery is green,
when the full system state recurs, or at a round cap.

**The crux is whether the tables are correct.** Auditing an empirical manuscript means verifying
that the numbers in its tables are what the analysis code actually computes — every coefficient,
standard error, p-value, N, and R² reproduces from the data and the code and is internally
consistent. Whether the prose reads well is a distant second: a clumsy sentence is cheap to fix,
while a wrong number in a table (a buggy script, a mis-transcribed estout cell, a stale or
hardcoded table) silently corrupts the result and every conclusion that cites it. The battery, the
reviewer, and the drafter are therefore oriented to **table-number correctness first** — anchored by
`builtin.table_source_agreement` (every estout-fragment cell audited against a `numbers.json` of
computed values), the reproduction tier, and the coef/SE/t, star/p, bounds, and sample-size checks
— with prose-vs-table and interpretation issues handled only after, and weighted below, the
numbers. The common real case is a manuscript whose tables are hand-transcribed estout fragments
decoupled from the regressions (a `generate_tables`-style emitter of hardcoded literals); there the
audit recomputes the regressions from the cached data and diffs the cells, so a `numbers.json` of
computed values is the key input that makes the audit mechanical rather than reliant on the
reviewer's eye.

The skill is tuned for **empirical correctness**, where the costly error is corrupting a result
that was already correct. That asymmetry drives the design: an incumbent-preserving bias, a hard
regression gate, and deliberate minimization of LLM judgment in favour of mechanical checks.

**Scope boundary (made explicit in v2).** Re-execution starts from a declared **snapshot**
(cleaned data and/or saved estimates), so the review's reach is the chain *from the snapshot
forward*. Defects upstream of the snapshot — bad cleaning, changed raw inputs — are out of scope
unless the optional from-raw mode is enabled (deferred; §10). The snapshot's provenance is
hashed so a stale or altered snapshot is detected rather than silently trusted.

**Out of scope:** first-draft generation; prose-style refinement (the separate
`adversarial-refinement` skill); citation-only or formatting-only passes.

**Relationship to `adversarial-refinement`.** This skill reuses that skill's operational
substrate (a Claude Code skill, a Python harness, agentic dispatch, structured JSON artifacts,
checkpoint/resume, the Windows/Dropbox/Codex constraints, NO PASSIVE WAITING) but differs in two
ways: a mechanical battery sits at the centre, and a deterministic state-machine driver owns the
control flow rather than conversational discipline.

---

## 2. Core principles (invariants)

1. **The orchestrator renders no semantic verdict.** Running the battery, detecting regressions
   and oscillation, classifying issues, and evaluating termination are deterministic. Every
   judgment about whether a result is correct is delegated to an isolated agent of the
   appropriate family. This is the response to the orchestrator-as-judge failure mode.
2. **A deterministic driver owns the control flow.** Phase ordering, retries, resume, mapping
   disposal, the regression gate, the ratchet, and termination are enforced in code and
   checkpointed, not maintained by model discretion. The model supplies agent outputs at gated
   steps; it does not decide transitions.
3. **The battery is the primary arbiter, but only the user's checks are ground truth.** Built-in
   and project checks are trusted. A *reviewer-authored* check that asserts a value is a
   contestable claim, not ground truth, and is probationary until adjudicated (§5, §6).
4. **Incumbent-preserving bias.** Any change carries the burden of proof — enforced mechanically
   by the failure-set regression gate and, for residuals, by "no clear difference keeps the
   incumbent."
5. **Append-only ratchet.** The battery only grows; checks are never removed mid-run. Stable ids
   track each check's status across rounds.
6. **Cross-family independence.** The drafter is family X; the reviewer is family Y; judges are
   family Y by default and cross-family for the highest-stakes residuals.
7. **Secrets-and-blinding invariant, enforced where the platform allows.** No credential reaches
   an agent's workspace, prompt, or the audit; blinding is delivered inline and survives a
   tool-using judge as far as Windows permits, with OS-hard isolation a documented deferral.
8. **No passive waiting.** The driver advances automatically; it pauses only for a genuine error
   or a decision needing the user.

---

## 3. Roles, families, and the driver

| Element | Family / form | Mechanism |
|---|---|---|
| Driver | Python state machine | Owns transitions, persists state, enforces invariants |
| Orchestrator | Claude Code main loop | Steps the driver; dispatches agents; renders no verdict |
| Drafter (X) | Claude Opus 4.8 | Agent-tool **subagent**, session auth — edits the artifact, self-checks |
| Reviewer (Y) | Codex / gpt-5.5 | Codex CLI subprocess, agentic, on a scanned/redacted workspace |
| Category classifier | Fresh agent, independent | Re-derives each residual's category to guard the non-dismissable gate |
| Routine residual panel | 3 × Codex (`all_codex`) | Independent, isolated, inline-blind |
| Consequential / split panel | Cross-family (2 Codex + 1 fresh Claude subagent) | Same isolation; added family diversity where stakes are highest |

**Hybrid panel (the §11 decision).** `all_codex` (3) is the default for routine residuals,
preserving strict X≠Y independence and the auth/isolation benefit for the common case. A residual
that is **consequential** (identification / specification / causal-overclaim) or that produced
**no supermajority** on the routine panel is re-adjudicated once by a **cross-family** panel, so
a same-family blind spot does not decide the highest-stakes calls. The Claude member is always a
fresh isolated subagent, never the orchestrator.

---

## 4. The round loop (control flow)

The driver executes this graph; each agent step returns a structured artifact the driver
validates and checkpoints before advancing.

```
SETUP (once)
  load + validate config; run the partition linter (warn on unclassified files)
  secret-scan the project; build scanned/redacted workspaces
  establish incumbent baseline: full battery from clean state
  record baseline green-set + per-check failure-sets
  record state fingerprint S0 = hash(artifact ⊕ snapshot-provenance ⊕ frozen-battery ⊕ ledger)

for r in 1..N:
  1. DRAFTER (Claude subagent, X)
       receives the open-issue ledger; each issue names its allowed partitions
       edits a MINIMAL DIFF; snapshot partition is READ-ONLY; diff scoped per issue; diff budget enforced
       self-checks; submits → candidate/
  2. HARNESS: re-run frozen battery on candidate/ from clean, secret-scrubbed, deterministic state
       tiered: static always; reexec unless the diff is PROVABLY prose-only (fail-safe to reexec)
       status ∈ {pass, fail, check_error, infrastructure_error}; infra errors retried then halt-for-human
       FAILURE-SET REGRESSION GATE: discard candidate if any green check went red,
            OR any red check gained a failure instance not tied to the targeted issue,
            OR a previously-green check now errors
       promotion also requires the diff to resolve >= 1 open issue (no scope-creep no-ops)
       CLEAN PASS: promote candidate→incumbent; update green-set + failure-sets
       on discard: return the offending check/instance to the drafter; retry <= max_drafter_retries; else mark stuck
  3. REVIEWER (Codex, Y): review incumbent; file structured critiques (category-tagged)
       backing = existing_check ref OR self-validating template  → trusted check, ratchets, re-enters step 2 next round
       backing = value-asserting template                        → PROBATIONARY: handled as a residual (see Contracts)
       no mechanizable backing                                   → RESIDUAL
       classifier independently re-derives each residual's category; disagreement ⇒ treat as consequential
  4. RESIDUAL ADJUDICATION (blind; routine all_codex, escalate consequential/split to cross-family)
       inline disputed claim + version_1/version_2 (randomized, sealed mapping, atomic + re-randomizable)
       consequential ⇒ NOT dismissable: uphold or escalate only
       else: uphold | dismiss | escalate; supermajority to change; split keeps incumbent (and triggers cross-family re-adjudication)
       UPHELD ⇒ emit a RESOLUTION condition (see Contracts); becomes a ledger issue; one drafter rebuttal, panel rules once
       ESCALATED ⇒ human queue (loop continues)
  5. RESOLUTION CHECK (for upheld residuals carried from a prior round)
       mechanizable closure ⇒ the promoted check must be green
       judged closure ⇒ a fresh blind panel confirms the edit addresses the critique
       only then is the issue marked resolved
  6. STATE FINGERPRINT Sr; if Sr ∈ {S0..S(r-1)}, stop (oscillation over the full system state)

TERMINATION (driver-evaluated each round): stop when
  (a) battery all-green (no fail, no check_error on a previously-green check) AND
      the open-issue ledger is empty except recorded human escalations AND battery_dirty = false, OR
  (b) the full state fingerprint recurred, OR
  (c) r == N
```

### Contracts (the v2 closures)

**Upheld-residual resolution.** An uphold is not closed by the orchestrator. At uphold time the
panel emits one of two closure conditions: a **mechanizable closure** (the critique implies a
checkable property, promoted to a check that must go green) or a **judged closure** (a fresh
blind panel later confirms, on the edited version, that the critique is addressed — the same
incumbent-preserving, blind rules). Closure is decided by a check or a fresh panel, never by the
orchestrator.

**Reviewer-check probation and dispute.** A value-asserting reviewer template encodes the
reviewer's claim about what a quantity *should* be and can be wrong. It is therefore probationary:
it is presented to the drafter as a residual that the drafter may satisfy **or dispute**. A
disputed probationary check is adjudicated by a blind panel deciding whether the asserted
property is correct; only an upheld probationary check joins the permanent battery, and a
dismissed one is discarded. Existing-check references and self-validating templates (internal
invariants with no external value claim) are trusted and ratchet immediately.

**Diff discipline.** The snapshot is read-only to the drafter; each issue declares allowed
partitions and the diff is scoped to them; a configurable diff budget caps size; promotion
requires resolving at least one open issue.

---

## 5. The battery model

**What a check is.** A deterministic, side-effect-free predicate run against the artifact in the
clean working copy. It carries a stable `id`, a `tier` (`static` | `reexec`), and an executable
body (a Python callable for catalog/project checks; a declared command otherwise). It returns a
`status`, `evidence`, `locations`, a `confidence` (for parse-based checks), and a `message`.
Determinism is mandatory; a non-deterministic check is rejected at registration.

**Status taxonomy.** `pass`; `fail` (a substantive violation — a real red); `check_error` (the
check could not evaluate, e.g. a parse failure — flagged, never counted as a substantive red, and
blocking promotion if it regresses a previously-green check); `infrastructure_error`
(environment/tooling failure — missing license, timeout, crash — retried, then halts for human,
never substantive). Only `fail` and a regressing `check_error` block promotion.

**Two tiers, fail-safe trigger.** Static checks validate files every round. Re-execution rebuilds
outputs from the snapshot and compares. Re-execution runs **unless the diff is provably confined
to non-reproduction-relevant prose**; anything touching code, snapshot, output, an unclassified
file, or a prose file that contains generated numeric macros triggers it. A partition linter
flags files matching no glob so misclassification surfaces instead of silently skipping
re-execution.

**Determinism controls.** The reexec sandbox pins thread counts (single-thread BLAS/OMP), fixes
seeds and locale, and captures tool and package versions. A beyond-tolerance difference that is
stable across two runs is a substantive `fail`; one that varies between runs is flagged as
reproducibility drift, not a correctness verdict. Tolerance defaults to a match at displayed
precision with a `1e-6` relative fallback, overridable per check.

**Snapshot boundary and provenance.** The snapshot is the declared re-execution starting point.
Its content is hashed (provenance), so a changed or stale snapshot is detected. An optional
from-raw mode (deferred; §10) extends the review to the full pipeline for audit-grade runs.

**Sources of checks (hybrid).** Built-in catalog (trusted); project `checks/` (user-authored,
trusted; the home for domain methodology once `event-study-cars` is repaired); reviewer-registered
(trusted only for existing-check references and self-validating templates; probationary for
value assertions, per §4).

**Built-in catalog, semantic-artifact-first.** The trustworthy source of table values is a
machine-readable artifact the analysis emits (a `numbers.json` of computed values, keyed by **paper
Table number** — resolved from the manuscript's `\estauto`/`\input` order, since the fragment file
number is not the table number). The audit chain is **computed source → displayed table cell →
manuscript Table N → prose number**, and the checks verify each link. The core table audit is
`table_source_agreement`: it reads every displayed estout-fragment cell and compares it to the
artifact, because a hand-transcribed or hardcoded table (the common case) is exactly where a wrong
number hides; display precision is taken from the displayed cell, so the artifact may carry
full-precision values, every named source row must appear in the table, and `\multicolumn` /
`\specialcell` wrappers are unwrapped. The audit is **fail-closed**: a manuscript table with no
source spec is a `FAIL` (not a pass-with-a-note), an absent/empty artifact is a `CHECK_ERROR`, and a
driver-level `required_checks` gate (default this check) refuses to converge unless the crux is
present and `PASS`, stopping otherwise with `crux_unverified`. The manuscript↔artifact and prose↔cell comparisons cover the
prose. Raw LaTeX parsing (across `esttab`, `booktabs`, `siunitx`, custom macros) is a best-effort
fallback that reports `confidence`; a low-confidence parse is advisory (`check_error`), never a hard
red. Catalog (representative v1):

*Consistency (static):* **displayed-table-cell ↔ computed-source agreement (`table_source_agreement` —
the core table audit, manuscript-anchored by paper Table number);** manuscript↔`numbers.json` numeric
agreement; cross-reference integrity;
placeholder scan; significance-star agreement; coef/SE/t internal consistency; sample-size
coherence; precision/format consistency. *Generation (static):* **generated-fragment byte identity
(`fragment_regeneration`)** — for tables whose `numbers.json` carries a `layouts` entry, the fragment
is GENERATED from the computed source (`scripts/tablegen.py`) and certified by re-rendering and
byte comparison, which closes the parse-and-compare ceiling (a second numeric token inside one
cell, numeric spanning descriptor rows, exotic macros) that no LaTeX parser can reach; the parse
crux keeps running on the same artifact as defense in depth, and `_`-prefixed `tables` keys are
auxiliary placeholder-source rows exempt from its missing-row rule. *Bounds (static):* R²∈[0,1],
p∈[0,1], SE>0, proportions∈[0,1], df coherent with N. *Reproduction (reexec):*
`numbers.json`↔regenerated to tolerance; committed-output↔regenerated (no hand-edit divergence);
determinism (two runs identical). Note the division of labor: `fragment_regeneration` certifies
fragment == render(`numbers.json`); that `numbers.json` == what the code computes is the
reproduction tier's link.

Event-study and other domain checks are **not** shipped in v1; they belong in project `checks/`
once `event-study-cars` is repaired.

---

## 6. Judging, error control, and the threat model

**The two errors.** A **false positive** rewrites a correct result into a wrong one and
propagates the corruption into every sentence citing the table — the expensive direction. A
**false negative** dismisses a real defect.

**Controls against false positives.** The failure-set regression gate reverts any diff that
worsens any check before a judge sees it; "no clear difference keeps the incumbent" puts the
burden of proof on the challenger; inline randomized Version-1/Version-2 presentation removes
incumbent-identity bias; the drafter's single rebuttal is recourse against an upheld degradation;
and probation prevents a hallucinated reviewer check from forcing corruption.

**Controls against false negatives.** Maximize mechanical coverage so real errors are checks, not
judgments; the consequential classes are non-dismissable; and the independent **category
classifier** guards the gate — if the reviewer mislabels an identification critique as ordinary
prose, the classifier's disagreement forces consequential handling. Consequential residuals the
panel will not uphold are escalated to the human, never dismissed.

**Judge isolation threat model.** Judges receive the disputed claim and both versions **inline**,
so no file read is needed. Each judge runs with its working directory set to a fresh empty
throwaway location, environment scrubbed, network denied, and is never pointed at the run root
(`incumbent/`, `candidate/`, audit, mapping). The version→incumbent mapping is sealed outside any
judge-reachable path, and adjudication is atomic and re-randomizable on retry, so a crash mid-vote
cannot leak or corrupt the mapping. **Documented limitation:** because Windows requires
`--dangerously-bypass-approvals-and-sandbox`, a Codex judge retains latent disk reach; isolation
here is defense-in-depth (inline inputs, isolated cwd, no pointer to run-state, no network), not
OS-enforced. Container or separate-user isolation is deferred hardening (§10).

**Evidence-bearing blinding (judge context).** Blinding withholds *which version is the
incumbent* and *the live run state / answer key*; it does not withhold *the evidence the dispute
turns on*. A judge given only a one-line claim and two prose snippets cannot verify a factual
residual — e.g. "the prose cites a Table 11 row that the table does not display" — because the
table it must inspect is a file, and judges read no files. The adjudication payload therefore
carries a **curated reference-evidence block**: the non-prose material the critique cites (table
fragments, code excerpts, numbers-artifact values), drawn from the reviewer's `target_locations`,
stripped of provenance, bounded in size, and rendered once between the claim and the two versions.
The packet is incumbency-neutral by construction — it is shared ground truth that both versions
describe, not version-specific text, and prose-partition targets are excluded precisely because
prose is version-specific and would leak incumbency. The driver assembles it (`_evidence_for`),
`blinding` strips and renders it, and every judge (Codex and the cross-family Claude member)
receives it via `inline_payload`. This keeps the judge blind to incumbency and the answer key while
giving it the context to actually verify, and it does not weaken isolation: the evidence is inline,
so no file read is introduced. (The deepest context-hungry classes — identification, specification,
causal-overclaim — remain non-dismissable and route to the human, not the judge, so a curated cell
or value is sufficient for the residuals the judge actually decides.)

---

## 7. Harness, driver, configuration, and secrets

**Deterministic state-machine driver.** `driver.py` owns the phase graph, persists state to
`progress.json` atomically, validates each transition against the invariants, and is the single
authority on what happens next. At each phase it hands the orchestrator a typed request ("dispatch
drafter with this ledger"); the orchestrator dispatches the agent (Agent tool for Claude, Codex
subprocess for Codex — Claude work never via `claude -p`) and returns the structured output; the
driver validates, checkpoints, and advances. The regression gate, ratchet, mapping disposal, and
termination live in the driver, not in model discretion.

**Workspace and revert.** The canonical best artifact lives in `incumbent/`. Each round the
drafter edits a fresh `candidate/`; the battery runs on it in an isolated, secret-scrubbed,
deterministic sandbox; a clean pass promotes, a regression discards (the revert is "don't
promote"). The run executes in a local temp directory off any Dropbox-synced path. Git is
optional (a worktree can accelerate the clean copy).

**Secrets, broadened.** Before any agent is dispatched into a workspace, a secret scan runs;
flagged files (`.env`, logs, cached credentials, secrets embedded in project files) are redacted
or excluded from that agent's workspace; audit material is redacted; judges get no network and
inline-only inputs; the reviewer operates on the scanned/redacted copy. Subprocess environments
are scrubbed of `ANTHROPIC_API_KEY` and unrelated secrets.

**Cost controls.** A preflight estimate reports expected re-executions, judge calls, and a
wall-clock band. Re-execution results are cached by a `(code ⊕ snapshot)` dependency hash so an
identical input state is not rebuilt twice. Independent residuals are batched into a single judge
call. A configurable wall-clock and token budget stops the run gracefully with a partial report.
Adaptive panel down-sizing below the `all_codex` default is available but off by default, to
respect the chosen default.

**Config schema (representative additions in bold-equivalent comments).**

```json
{
  "project_root": "C:/path/to/project",
  "artifact": {
    "manuscript": "paper/main.tex",
    "tables_dir": "paper/tables",
    "numbers_artifact": "paper/numbers.json",
    "partitions": {
      "code": ["code/**/*.py", "code/**/*.do"],
      "snapshot": ["cache/cleaned.parquet", "cache/estimates/*.pkl"],
      "output": ["paper/tables/**/*.tex", "paper/numbers.json"],
      "prose": ["paper/main.tex", "paper/sections/**/*.tex"]
    },
    "protected_paths": ["cache/**"]
  },
  "rebuild": { "command": "python code/make_tables.py", "target": null, "working_dir": "." },
  "determinism": { "omp_num_threads": 1, "seed_env": { "PYTHONHASHSEED": "0" }, "locale": "C" },
  "tolerance": { "display_precision": true, "relative": 1e-6 },
  "battery": { "builtin": { "manuscript_numbers_consistency": { "enabled": true } }, "checks_dir": "checks/" },
  "loop": {
    "N": 6, "max_drafter_retries": 3, "diff_budget_lines": 200,
    "judge_panel": { "routine": "all_codex", "escalate_to": "cross_family", "size": 3, "supermajority": 2 }
  },
  "classifier": { "enabled": true },
  "escalation_classes": ["identification", "specification", "causal_overclaim"],
  "budget": { "wall_clock_min": 120, "preflight": true },
  "snapshot_from_raw": false
}
```

**Module layout.**

```
adversarial-empirical-review/
├── SKILL.md · README.md · docs/
├── schemas/            check_result.json · critique.json · verdict.json · classification.json · open_issue.json · audit.json
├── prompts/            drafter.md · reviewer.md · classifier.md · judge.md
├── checks_builtin/     consistency.py · bounds.py · reproduction.py
└── scripts/
    ├── driver.py        state machine: phases, transitions, checkpoint, termination
    ├── config.py        load + validate + partition linter
    ├── battery.py       discover/freeze/run; status taxonomy; confidence
    ├── regression.py    green-set + per-check failure-sets + gate
    ├── workspace.py     clean copy, promote/discard, temp/Dropbox, env scrub, secret scan/redact
    ├── reexec.py        partition-change proof, deterministic rebuild, provenance, tolerance
    ├── blinding.py      inline payload build, randomize, sealed mapping, atomic adjudication
    ├── classify.py      independent category classifier
    ├── dispatch.py      agentic prompt assembly + Codex subprocess wrapper (no-network for judges)
    ├── fingerprint.py   full-state hash (artifact ⊕ snapshot ⊕ battery ⊕ ledger) + oscillation set
    ├── cost.py          preflight estimate, rebuild cache, budget
    ├── audit.py         audit trail · escalation report · battery report · cost report
    └── ledger.py        open-issue ledger + resolution tracking
```

---

## 8. Data structures

`check_result` adds `status ∈ {pass,fail,check_error,infrastructure_error}` and `confidence`.
`critique` adds `backing.kind ∈ {existing_check, template_selfvalidating, template_value, none}`,
`probationary`, and `dispute`. `verdict` adds `panel.kind ∈ {all_codex, cross_family}` and, for
upheld residuals, a `resolution` object (`{mode: mechanizable|judged, check_id|readjudication_id}`).
`open_issue.source ∈ {baseline_red, regression, reviewer_check, probationary_check,
upheld_residual}`, `status ∈ {open, resolved, stuck, disputed}`. A new `classification` record
holds the reviewer tag, the classifier tag, and the effective (escalated-on-disagreement)
category. `decisions.json` keys each resolution by `{claim_hash, target_content_hash}` so it
invalidates when the underlying content changes.

---

## 9. Deliverables, packaging, invocation

A run produces (one-level `.bak` before any overwrite): the revised artifact; `audit.json` (per
round — diffs, battery results with status taxonomy, critiques with disposition and
probation/dispute history, verdicts with post-hoc mapping, classifications, the ratchet);
`escalations.md`; `battery_report.md`; `cost_report.md`; `run_summary.json`; `progress.json`
(driver state + resume cursor). Resolutions are recorded in `decisions.json` and consumed on
re-run, content-hash-scoped so a settled decision invalidates when its claim or target changes;
the settled ledger prevents re-litigation of decided matters.

Invocation is manual-only (`/adversarial-empirical-review` or by-name). Packaging is a
self-contained skill directory; the small proven utilities from `adversarial-refinement`
(`safe_io`, the Codex wrapper with Windows flags, Dropbox-temp handling, encoding guards) are
copied in. An optional Tkinter launcher sits past the v1 core.

---

## 10. v1 scope

**v1 implements:** the deterministic driver; the full round loop with the resolution contract,
probation/dispute, the failure-set regression gate, full-ledger termination, and the complete
oscillation fingerprint; the status taxonomy; the fail-safe partition rule plus linter; the
determinism controls; semantic-artifact-first checks with confidence-flagged LaTeX parsing;
snapshot read-only protection and provenance hashing; the independent category classifier; the
hybrid panel; inline-blind judges with isolated cwd, scrubbed env, no network, and sealed atomic
adjudication; the broadened secret scan/redaction; basic cost controls (preflight, rebuild cache,
budget, residual batching); audit/escalation/battery/cost reports; `decisions.json` re-run;
checkpoint/resume.

**v1 defines but defers:** from-raw full-pipeline mode; OS-container or separate-user judge
isolation (beyond the inline/isolated-cwd/no-network defense-in-depth); adaptive panel down-sizing
and heavier cost-caching; free-form reviewer-authored code; event-study and other domain checks;
the GUI launcher.

---

## 11. Success criteria (adversarial acceptance suite)

A fixture project exercises each failure mode, not just the happy path. A run must:

1. drive a **prose/table numeric mismatch** and a **non-reproducible table** green through checks;
2. route an **over-claimed causal sentence** to the panel and, as consequential, to escalation —
   and still do so when the reviewer **mislabels** its category (the classifier must catch it);
3. **reject a hallucinated value-asserting reviewer check** via probation/dispute rather than
   corrupting the correct result it targets;
4. trigger re-execution on a **numeric macro placed in a prose file** (partition fail-safe);
5. treat an injected **broken check** as `check_error`/`infrastructure_error`, not a substantive red;
6. catch a **red-check worsening** diff at the regression gate;
7. **resume** correctly after a crash mid-adjudication without leaking or losing the blind mapping;
8. **not stop** on artifact recurrence when the battery has grown (oscillation over full state);
9. leave a **correct baseline untouched** and terminate with the right reason.

---

## 12. Open questions and future work

From-raw full-pipeline mode with dependency manifests; OS-enforced judge isolation
(container/separate user) to close the Windows sandbox-bypass gap; heavier cost-caching, residual
batching, and adaptive panel sizing; free-form reviewer-authored checks behind a determinism
self-test and human-visible flag; domain check packs once `event-study-cars` is repaired; the
Tkinter launcher.
