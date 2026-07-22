# Annotator Input Parity Check

A guardrail for any project that builds a model — a classifier, an LLM
extractor, or a scorer — to replicate a set of human-annotated labels. Before
you design, train, or audit such a model, this skill makes you write down the
exact evidence the human annotators actually consulted and confirm the model is
given that same input. Its central claim is that a large share of apparent
"modeling" or "construct" failures in label-replication work are really an input
mismatch: the model was scored against labels the annotators produced from a
document the model was never shown. It is part of a small cluster of
LLM-pipeline methods skills for running classifiers and rater panels over
research data without fooling yourself, but it stands on its own.

## When to use

- You are starting any label-replication build (classifier, LLM scorer,
  extractor) against a hand-coded gold set.
- A label-replication model shows low recall concentrated in one label subset,
  and the explanation on offer is "the label's information is not in the
  features."
- A validation report claims some share of gold positives have "zero signal" in
  the model's input.
- Reviewers propose construct splits (what the model *can* see versus what the
  label encodes), human adjudication sittings for "contested" cases, or
  per-domain stop rules to explain residual disagreement with gold.
- You are validating an extraction pipeline against labels that were transcribed
  from a source document.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/annotator-input-parity-check/` for
Claude Code or `~/.agents/skills/annotator-input-parity-check/` for Codex. Both
hosts discover it when a task matches the conditions above. Invoke it explicitly
with `/annotator-input-parity-check` in Claude Code,
`$annotator-input-parity-check` in Codex, or by naming the skill when you want
the parity question asked before any other diagnosis.

## What it has you do

1. Write down the annotation protocol as the annotators executed it: which
   source documents they saw, what they could not see, and whether any exogenous
   data entered. Take this from the codebook or methodology section, not from
   memory; if the protocol is unwritten, ask the annotators' lead directly.
2. Compare that inventory against the model's planned input. Any evidence the
   annotators had that the model lacks is a hard recall ceiling on exactly the
   labels that evidence determines.
3. Prefer restoring input parity (give the model the annotators' document) over
   modeling around the gap. For transcription-style protocols the task becomes
   extraction rather than prediction.
4. Only when parity is genuinely impossible (annotators used private knowledge,
   interviews, or paywalled data) is a construct split honest — and then the
   model's output must be named as a different variable, not graded raw against
   the full gold.
5. When auditing an existing pipeline, ask the parity question first, before
   critiquing rubrics, thresholds, or gold quality.

A quick falsification test for a claimed "unpredictable" label subset: pull a
handful of such gold positives, open the annotators' source document for each,
and check whether the label is visible there. If it is, the problem is input,
not construct.

## Requirements

None. This is a methodology and diagnostic skill — no scripts, packages, or
services to install.

## Notes and limitations

- Run this check *before* gold-bound analysis (see the companion
  `llm-gold-bound-failure-check` skill). Gold-bound reasoning about a
  parity-broken system wastes effort, because "invisible" labels are recoverable
  once the input is fixed.
- The mismatch is self-perpetuating across model generations: each successor
  inherits the predecessor's feature pipeline and each audit optimizes within
  it. Breaking the frame requires asking about the annotators, not the model.
- Construct splits built on a parity-broken system can still hold salvage value
  for a *different* research question; reframe them rather than discarding them
  outright.
