# LLM Campaign Drift Gate

A cheap safety gate to run before you resume or extend a multi-day LLM
batch-scoring campaign that calls an unpinned model alias (for example
`deepseek-chat`, a `gpt-*-latest`, or a `gemini-*-preview` — any provider alias
with no pinned version). Providers can silently repoint an alias to a new model,
or ship a new serving revision of the same model, at any time. Resuming a
half-finished campaign across such a boundary splices two different scorers into
one variable, with the version seam correlated with whatever orders your chunks
(time, firm id). This skill runs a two-part gate for roughly a dollar that
detects the seam before you commit real spend. It is one of a cluster of
LLM-pipeline methods skills for scoring research data without fooling yourself,
and works on its own.

## When to use

- You are resuming a paused or credit-exhausted scoring run more than about a
  day after its last paid chunk.
- You are topping up credits to finish a campaign.
- You are extending a cached scoring pipeline with new items.
- You see a step-change in scores at a resume boundary.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/llm-campaign-drift-gate/` for Claude
Code or `~/.agents/skills/llm-campaign-drift-gate/` for Codex. Both hosts
discover it on resume-and-finish situations — "top up credits and finish the
run," incremental scoring against an existing response cache, or a suspected
score discontinuity at a resume seam. Invoke it explicitly with
`/llm-campaign-drift-gate` in Claude Code or `$llm-campaign-drift-gate` in Codex
before authorizing the resume spend.

## The gate

Before any production spend on resume, run both checks (typically well under a
few dollars):

1. **Canary — the decisive check.** Sample roughly 100 already-cached items,
   re-send their exact stored prompts fresh, and compare fresh versus cached
   scores. Pass requires about 97%+ all-field exact match and no systematic
   directional shift. Write this as a standalone script — never route it through
   the pipeline's cache layer, which would overwrite production entries.
2. **Gold re-validation.** Re-score the gold/validation panel fresh and compare
   agreement metrics to the prior validation (for instance, median F1 or kappa
   within about 0.03, with no domain dropping more than roughly 0.10).

Capture `response.model` on every gate call — pipelines rarely store it, and it
is the only direct evidence of a repoint. Check the provider's `/models`
endpoint too: if the old model id is gone, no rollback exists.

If the canary fails, diagnose before concluding it is a model splice:

- **Date the suspected flip against the provider's changelog.** `response.model`
  on fresh calls identifies today's model only; if the alias already pointed
  there when the cache was written, there was no family splice and the mismatch
  needs another explanation.
- **Run a fresh-versus-fresh canary** to separate serving drift from
  temperature-0 nondeterminism. A drift signature is: the two fresh runs agree
  with each other and are symmetric, while both disagree with the cache in the
  same signed direction. A noise signature is: fresh-versus-fresh disagrees about
  as much as fresh-versus-cache, with no directional bias.
- As supporting forensic evidence, compare raw-response formatting fingerprints
  (JSON pretty/compact ratio, key order) between cache and fresh.

Key subtlety: a new model or revision can validate against gold as well as the
old one while still disagreeing with the old *scores* on a meaningful fraction of
items. Gold agreement does not license splicing — the gate fails on the canary
alone. Go only if both checks pass.

## Requirements

None to install. Assumes an existing batch-scoring pipeline with a response
cache and the ability to re-issue stored prompts.

## Notes and limitations

- Design campaigns for this failure: a per-response content-addressed cache plus
  an append-only checkpoint makes "re-score everything under the new model" a
  clean cache rotation rather than data loss.
- If the cache key embeds the alias string rather than the resolved model,
  record the actual `response.model` in run reports so you can tell later which
  model produced an entry.
- Treat one campaign as one model: budget and schedule so the universe finishes
  within days, or accept that a provider release can force a full re-score.
- See also `llm-gold-bound-failure-check` for the companion pre-campaign check.
