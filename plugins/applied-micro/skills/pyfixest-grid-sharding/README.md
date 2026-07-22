# pyfixest-grid-sharding

A diagnosis-and-fix note for slow [pyfixest](https://github.com/py-econometrics/pyfixest)
regression **grids** — scripts that run many `feols`/`fepois` models in a
sequential loop and stay slow even with `demeaner_backend="cupy64"` set and the
GPU sitting idle. The root cause is that per-model, single-threaded CPU work
(building the model matrix, constructing interactions, singleton detection, the
cluster-robust variance-covariance computation) dominates wall time, while GPU
demeaning is only a small slice. The fix is to shard the model grid across
operating-system processes and to amortize the fixed per-model costs.

## When to use

- A script looping dozens of `pf.feols` models on a 100k+ row panel takes on
  the order of a minute per model.
- Process inspection shows roughly one to one-and-a-half cores busy while GPU
  utilization sits near 0% with a resident cupy context.
- Planning any worker prompt that will run a model grid (robustness variants ×
  fixed-effect structures × domains) and you want the execution structure
  specified up front.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/pyfixest-grid-sharding/` for Claude Code
or `~/.agents/skills/pyfixest-grid-sharding/` for Codex. Both hosts discover
this knowledge skill for a slow sequential model grid or when you are scoping a
job that will run many regressions. Invoke it explicitly with
`/pyfixest-grid-sharding` in Claude Code or `$pyfixest-grid-sharding` in Codex.
There is nothing to run; the guidance shapes how the grid is executed.

## The core issue

The `cupy64` kwarg is still correct — it just cannot fix a CPU-dominated
pipeline. In a controlled escalation experiment (a large panel with
high-cardinality fixed effects), mean GPU utilization stayed around 1% whether
the grid ran across 4, 8, or 12 concurrent shard processes, with peaks only a
few percent and total VRAM roughly flat. GPU saturation is effectively
unattainable for pyfixest `cupy64` grids because the demeaning kernel is a brief
burst inside a CPU-bound per-model pipeline. The correct objective is therefore
CPU-core saturation via process shards, keeping `cupy64` on where project rules
call for it.

## What to do

1. **Diagnose before blaming the GPU.** Compare process CPU-minutes against
   wall-clock time (roughly one core means serial CPU-bound) and check GPU
   utilization (near 0% means demeaning is not the constraint).
2. **Shard the grid, not the data.** Split the model list across N
   operating-system processes (`--shard i --nshards N` over the model index,
   one output part-file each, with a merge step at the end), sizing N to about
   cores minus four. The models are independent, so this is ordinary
   process-level parallelism applied to regressions.
3. **Amortize fixed costs inside a shard.** Build the panel and interactions
   once per variant and reuse them; where specifications share the same
   right-hand side and fixed effects, use pyfixest's multiple-estimation syntax
   (multiple dependent variables, or `sw()`/`csw()` stepwise) so one model
   matrix serves several reported cells.
4. **Specify the structure in the worker prompt** for any grid larger than
   about ten models — a worker left to its own devices defaults to a sequential
   loop.
5. **Mid-flight rule:** if a sequential grid is already more than a third done
   with no per-model checkpoint, let it finish; restarting to shard usually
   nets slower because killing and re-launching loses in-flight fits. Grids
   launched fresh should checkpoint per model (an append-only part file) so this
   trade-off never binds.

Sharded reruns should show near-linear speedup up to memory limits, and
per-model results should be identical to the sequential run (feols is
deterministic, so matching seeds are not required).

## Resource caveats

- **Pick N once, from cores and RAM.** Escalating the shard count mid-run
  measurably lowered throughput because it discarded in-flight fits.
- **RAM per shard:** each shard holds the panel in memory (on the order of a
  gigabyte for a few-hundred-thousand-row panel, scaling linearly), so cap N by
  free RAM before capping it by cores.
- **VRAM per shard:** N concurrent `cupy64` processes each hold their own cupy
  context (several gigabytes observed on a large high-cardinality problem). On a
  memory-limited GPU (for example, an RTX-class card with 16 GB), cap the number
  of GPU-sharing shards accordingly, or run overflow shards on the `numba`
  default and flag them per project rules.

## Requirements

- **pyfixest** — the library whose grid execution this addresses.
- **cupy** is optional; the sharding advice applies regardless of whether a GPU
  is present.

## Folder contents

- `SKILL.md` — the full note (this README summarizes it).

Knowledge-only skill; no scripts.

## Related skill

Complementary to
[`pyfixest-cupy64-absorbed-regressors`](../pyfixest-cupy64-absorbed-regressors):
this skill covers grid-level parallelization (speed), while that one covers the
`cupy64` backend's numerical and report-shape differences (correctness of the
printed table) — a separate concern from execution speed.
