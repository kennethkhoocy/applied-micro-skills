# pyfixest-cupy64-absorbed-regressors

A troubleshooting note for a subtle behavior change in
[pyfixest](https://github.com/py-econometrics/pyfixest): adding
`demeaner_backend="cupy64"` to an existing `pf.feols()` or `pf.fepois()` call is
not a pure performance switch. The `cupy64` path (including its CPU fallback
when cupy is not installed) is not numerically identical to the default `numba`
backend, and it does not drop fully-absorbed or collinear regressors the same
way. Use this skill to understand why a coefficient table changes shape after a
backend switch and how to verify the estimates you actually care about.

## When to use

- Adding `demeaner_backend="cupy64"` to existing `pf.feols`/`pf.fepois` calls
  changes the printed coefficient table.
- A regression report suddenly gains rows with absurd estimates (a huge
  coefficient with a huge standard error) for controls that are fully absorbed
  by the fixed effects.
- Diffing regression outputs before and after a backend change.
- Any code that parses a pyfixest text report by line position.

## Using it in Claude Code and Codex

Install this folder at
`~/.claude/skills/pyfixest-cupy64-absorbed-regressors/` for Claude Code or
`~/.agents/skills/pyfixest-cupy64-absorbed-regressors/` for Codex. Both hosts
discover this knowledge skill when a task matches the conditions above. Invoke
it explicitly with `/pyfixest-cupy64-absorbed-regressors` in Claude Code or
`$pyfixest-cupy64-absorbed-regressors` in Codex. There is nothing to run; the
guidance is applied while diagnosing or writing the code.

## The core issue

Regressors with zero within-fixed-effect identifying variation (fully absorbed
by the fixed effects) that the default `numba` backend silently drops are
**retained** by the `cupy64` path. They surface in the coefficient table as
non-identified rows — a large coefficient paired with a large standard error —
and they are not meaningful estimates. The identified coefficients and their
clustered standard errors still agree with the `numba` backend to reporting
precision, so this is a report-shape and nuisance-row difference rather than a
correctness problem for the estimates of interest.

## What to do

1. Treat a backend change as potentially output-changing. Diff the report and
   expect schema changes rather than byte-for-byte equality; verify the
   coefficients of interest to roughly four decimal places instead.
2. Never read a retained absorbed-regressor row as an estimate. Check
   within-fixed-effect variation before interpreting any nuisance coefficient.
3. Never parse pyfixest text reports by line position — anchor on the variable
   name of the coefficient you need.
4. When byte-stable reports matter (for example, a regression-tested pipeline),
   pin the backend consistently everywhere rather than mixing backends across
   runs.

To confirm the behavior, re-run one model with and without the kwarg: the
headline coefficient should match closely while the set of coefficient rows
differs, with the absorbed regressors present only under `cupy64`.

## Requirements

- **pyfixest** — the library whose backend behavior this documents.
- **cupy** is optional. The behavior described here appears even with no GPU,
  because the fail-open CPU fallback retains absorbed regressors the same way;
  "cupy isn't installed" does not make the kwarg inert.

## Folder contents

- `SKILL.md` — the full note (this README summarizes it).

Knowledge-only skill; no scripts.

## Related skill

Complementary to
[`pyfixest-grid-sharding`](../pyfixest-grid-sharding): this skill covers the
`cupy64` backend's numerical and report-shape differences, while
`pyfixest-grid-sharding` covers grid-level parallelization to speed up many
sequential regressions.
