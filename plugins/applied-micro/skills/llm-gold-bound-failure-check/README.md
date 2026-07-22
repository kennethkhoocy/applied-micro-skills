# LLM Gold-Bound Failure Check

A near-zero-cost diagnostic to run before you spend money "fixing" an LLM
classifier that over-predicts a label. When a scoring pipeline flags too many
positives (high recall, low precision), the reflex is to clarify the prompt so
it excludes the offending text. This skill catches the case where that fix
cannot work: if the gold-standard positives share the exact feature the revision
would exclude, no prompt can pass a gold-scored gate — the edit drops true and
false positives together, recall craters, and the spend is wasted. It also
documents a verified surgical-pilot design for the cases where a prompt revision
*is* plausible. It belongs to a cluster of LLM-pipeline methods skills for
running classifiers and rater panels over research data, and reads as a
standalone check.

## When to use

- A scoring pipeline over-predicts a label (precision much lower than recall,
  e.g. P around 0.46 with R around 0.96) and someone proposes a prompt
  clarification to tighten it.
- A pilot or validation gate has failed and the fix candidates are prompt edits.
- Inter-rater agreement on the weak label was already low (Cohen's kappa below
  roughly 0.6), a warning sign that the construct is contested.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/llm-gold-bound-failure-check/` for Claude
Code or `~/.agents/skills/llm-gold-bound-failure-check/` for Codex. Both hosts
discover it when a task matches those conditions — a proposed prompt edit to
suppress over-prediction, a failed validation gate, or a contested label with
low rater agreement. Invoke it explicitly with `/llm-gold-bound-failure-check`
in Claude Code or `$llm-gold-bound-failure-check` in Codex to force the "is this
even fixable by prompt?" question before any pilot is built.

## The core check

Step 0, before building anything: read a sample of gold *positives* for the weak
label and compare them side by side with the false positives.

- If the gold positives and the false positives are the same kind of text, the
  failure is **gold-bound**. Stop. No prompt passes a gold-scored gate. The only
  real levers are to re-adjudicate the construct with the gold's owners (which
  changes the gold, not the scores) or to re-interpret the shipped measure
  honestly in downstream analysis.
- If the gold positives clearly differ from the false positives, a prompt
  revision is plausible — proceed to a gated pilot.

## The gated pilot design

1. Split gold into tune and holdout halves, stratified on the weak label's
   positives, with a fixed seed.
2. Draft one surgical edit from tune-half errors only, byte-identical elsewhere;
   verify the diff reverses cleanly.
3. Pre-register the gate on the holdout *before* scoring: target-label
   thresholds (precision and recall floors) plus a perturbation tolerance for
   the untouched labels.
4. Score everything fresh under both prompts on the same model revision and the
   same day (this doubles as a drift control). Never write through the
   production cache layer.
5. Adopt only on a full pass; a reject is a valid, cheap outcome.

## Requirements

None to install. The skill assumes you already have an LLM scoring pipeline, a
gold/validation set, and the ability to re-score a small sample.

## Notes and limitations

- Low inter-rater agreement on a label is the leading indicator that downstream
  failures will be gold-bound.
- If your pipeline scores all labels in one completion, any post-campaign prompt
  change forces a full re-score — run this check *before* the campaign.
- Run the companion `annotator-input-parity-check` skill first. If the model was
  never shown the document the annotators read, an apparent gold-bound failure
  can actually be an input mismatch, and the "contaminated" positives are
  recoverable from the right input.
- See also `llm-campaign-drift-gate` for the companion gate on resume boundaries
  and serving-revision drift.
