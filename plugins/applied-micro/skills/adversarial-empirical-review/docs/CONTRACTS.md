# Module API Contract — adversarial-empirical-review

Authoritative public-interface map for the implementation. Every module imports its
shared types from `scripts/contracts.py` and exposes **exactly** the public functions and
classes below. Do not change a signature without updating this file; the driver is written
against these.

## Conventions

- **Imports:** working directory is `scripts/`. Use flat imports: `from contracts import ...`.
  The only package is `checks_builtin/` (has `__init__.py`); import `from checks_builtin import all_builtin_checks`.
- **Tests:** live in `tests/`. Each test file starts with
  `import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))`.
  Use `pytest`. Name files `test_<area>.py`.
- **Stdlib only** unless a module genuinely needs a third-party lib (polars is acceptable in
  `reexec`/`checks_builtin` for parquet/number handling; guard imports and degrade to
  `CHECK_ERROR`/`INFRASTRUCTURE_ERROR` if unavailable).
- **Determinism:** no wall-clock in logic that affects fingerprints. Seed any RNG.
- **Errors:** a check that cannot evaluate returns `CHECK_ERROR`; a tooling/environment failure
  returns `INFRASTRUCTURE_ERROR`. Never raise out of a check — convert to a result.

## The Claude-vs-Codex dispatch split (important)

Python can launch **Codex** (subprocess) directly but cannot launch **Claude subagents**.
Therefore:
- Codex roles (reviewer, `all_codex` judges) run **inline** via `dispatch.codex_exec(...)`.
- Claude roles (drafter, the Claude member of a `cross_family` panel) are returned by the
  driver as an `AgentRequest`; the **orchestrator** (the model running SKILL.md) performs the
  Agent-tool dispatch, writes the agent's JSON to `request.output_path`, and re-enters the driver.

So `driver.step()` returns either `("await_agent", AgentRequest)` (orchestrator must act) or
`("continue", state)` (Python advanced on its own).

---

## config.py  — Agent D
- `class ConfigError(Exception)`
- `load(path: str | pathlib.Path) -> Config` — parse JSON, validate, populate `Config`. Keep the
  original dict in `Config.raw`.
- `lint_partitions(cfg: Config) -> list[str]` — warnings: files under `project_root` matching no
  partition glob; prose files containing generated numeric macros (`\newcommand`/`\def` whose body
  is numeric). Used at SETUP.
- `load_decisions(cfg) -> dict` / `decision_is_live(decision, claim_hash, target_hash) -> bool`
  — content-hash-scoped settled decisions (`decisions.json`).

## battery.py  — Agent A
- `discover_checks(cfg: Config) -> list[CheckSpec]` — enabled built-ins (`from checks_builtin import
  all_builtin_checks`) + auto-discovered project `checks/` modules (each exposes `get_checks(cfg)`).
  Resolve `.run` callables; set `definition_digest` (hash of source/params).
- `freeze(checks: list[CheckSpec]) -> list[CheckSpec]` — deterministic, id-sorted snapshot.
- `run_battery(view: ArtifactView, checks: list[CheckSpec], cfg: Config, reexec_results: dict[str, CheckResult] | None = None) -> BatteryResult`
  — run static checks directly; for `Tier.REEXEC` checks, take results from `reexec_results`
  (the driver passes them in when re-execution ran; otherwise skip/carry prior). Convert any
  exception to `CHECK_ERROR`/`INFRASTRUCTURE_ERROR`.

## regression.py  — Agent A
- `evaluate_gate(baseline: BatteryResult, candidate: BatteryResult, targeted_failure_keys: set[tuple], resolved_issue_ids: list[str]) -> GateOutcome`
  — `regressed_green` = baseline-green now red; `regressed_error` = baseline-green now check_error;
  `worsened_red` = a baseline-red check whose candidate failure_set gained a key not in
  `targeted_failure_keys`. `promoted = (no regressions and no worsening) and len(resolved_issue_ids) >= 1`.

## checks_builtin/  — Agent A  (package; owns `__init__.py`)
- `__init__.py`: `all_builtin_checks(cfg: Config) -> list[CheckSpec]` — aggregate the three modules,
  filtered by `cfg.builtin[...]["enabled"]`.
- `consistency.py`, `bounds.py`, `reproduction.py`: each `get_checks(cfg) -> list[CheckSpec]`.
  Consistency/bounds are `Tier.STATIC`; reproduction is `Tier.REEXEC`. Prefer the semantic
  `cfg.numbers_artifact` as source of truth; LaTeX parsing is best-effort with `confidence < 1.0`
  and returns `CHECK_ERROR` (not `FAIL`) on low confidence. See spec §5 for the catalog.

## workspace.py  — Agent B
- `class ArtifactView` — `root: Path`, `config: Config`; `read(rel) -> str`, `files(partition) -> list[Path]`,
  `numbers() -> dict` (load `numbers_artifact` if present).
- `prepare_run(cfg: Config) -> RunPaths` — create a local temp run root **off any Dropbox path**
  (mirror adversarial-refinement's temp strategy); copy project → `incumbent/`; make `sealed/`,
  `artifacts/`, `judge_scratch/`.
- `make_candidate(run: RunPaths) -> Path`; `promote(run) -> None`; `discard_candidate(run) -> None`.
- `view(root: Path, cfg: Config) -> ArtifactView`.
- `scrub_env(base: dict | None = None, cfg: Config | None = None) -> dict` — strip `ANTHROPIC_API_KEY`
  and unrelated secrets; add determinism env (`OMP_NUM_THREADS`, seeds, `LC_ALL`) from `cfg.determinism`.
- `secret_scan(root: Path) -> list` and `redact_workspace(src, dst, findings) -> Path` — build a
  scanned/redacted copy for the reviewer; exclude `.env`, key-like files, flagged matches.
- `assert_diff_allowed(incumbent: Path, candidate: Path, allowed_partitions: list[str], cfg: Config) -> list[str]`
  — return violations: snapshot/protected edits, out-of-partition edits, over-`diff_budget_lines`.
- `copy_back(run: RunPaths, cfg: Config, out_dir: str) -> None` — `.bak` then copy incumbent + artifacts.

## reexec.py  — Agent B
- `changed_partitions(incumbent: Path, candidate: Path, cfg: Config) -> set[str]` — partitions a diff
  touches; unknown files count as `"code"` (conservative).
- `needs_reexec(changed: set[str], incumbent: Path, cfg: Config) -> bool` — **fail-safe**: True unless
  `changed ⊆ {"prose"}` AND no changed prose file carries a generated numeric macro.
- `snapshot_provenance(cfg: Config) -> str` — hash of snapshot files.
- `raw_provenance(cfg: Config) -> str` — hash of raw-input files (`partitions.raw`).
- `rebuild_and_compare(view: ArtifactView, cfg: Config) -> list[CheckResult]` — run `cfg.rebuild_*`
  in a scrubbed deterministic env from the snapshot; compare regenerated numbers/outputs to the
  committed/typeset values within `cfg.tolerance`; classify `PASS` / `FAIL` / reproducibility-drift
  (`CHECK_ERROR`, when difference is unstable across two runs) / `INFRASTRUCTURE_ERROR`.
- `rebuild_from_raw_and_compare(view: ArtifactView, cfg: Config) -> list[CheckResult]` — active when
  `cfg.snapshot_from_raw`: copy the tree, **delete every committed intermediate** (snapshot +
  output partitions + `protected_paths` + numbers artifact; directory-glob matches expanded to the
  files beneath; deletions confined to the copy — escaping targets skipped), run the full raw →
  tables pipeline (`cfg.raw_rebuild_argv` wins over `cfg.raw_rebuild_command`) twice, and emit
  `builtin.raw_table_identity` (committed output files identical to the
  regenerated ones, modulo line endings/trailing whitespace — no numeric tolerance),
  `builtin.raw_numbers_agreement` (numbers artifact within `cfg.tolerance`), and
  `builtin.raw_determinism`. A pipeline crash caused by reading a purged intermediate is an
  `INFRASTRUCTURE_ERROR` naming the independence requirement. In raw mode `driver init` halts on
  unclassified files (`config.raw_lint_blockers`) — purge coverage requires every file classified.
- `snapshot_reexec_enabled(cfg) -> bool` — whether the snapshot trio applies (always outside raw
  mode; in raw mode only when a snapshot rebuild is configured).
- `run_all_reexec(view, cfg) -> dict[str, CheckResult]` — the driver's single entry point; merges
  both tiers.

## blinding.py  — Agent C
- `build_adjudication(run: RunPaths, critique: Critique, incumbent_text: str, challenger_text: str, panel_kind: PanelKind, seed: int) -> Adjudication`
  — seeded randomize v1/v2; write the inline payload (disputed claim + both versions, provenance
  stripped) into a fresh dir under `run.judge_scratch`; seal the mapping under `run.sealed`
  (never under judge_scratch).
- `deblind(adj: Adjudication, votes: list[Vote], supermajority: int) -> tuple[Outcome, bool, Choice]`
  — read sealed mapping; apply "no clear difference keeps incumbent" + supermajority-to-change.
- `cleanup(adj: Adjudication) -> None`.

## classify.py  — Agent C
- `build_classifier_request(critique: Critique, run: RunPaths) -> AgentRequest` (role `"classifier"`,
  family `"codex"`).
- `merge_classification(critique: Critique, classifier_category: str) -> Classification` —
  effective is consequential if either category is consequential OR they disagree.

## dispatch.py  — Agent C
- `codex_exec(prompt: str, cwd: str, output_last_message: str | None = None, no_network: bool = False, model: str = "gpt-5.5", reasoning: str = "xhigh", timeout: int = 1800) -> str`
  — subprocess wrapper: `codex exec` with `--skip-git-repo-check`,
  `--dangerously-bypass-approvals-and-sandbox`, `-c model_reasoning_effort=<reasoning>`,
  `-C <cwd>`, optional `-o`, `encoding="utf-8", errors="replace"`, scrubbed env, best-effort
  network denial when `no_network`.
- `build_drafter_request(run, open_issues, cfg) -> AgentRequest` (role `"drafter"`, family `"claude"`).
- `build_reviewer_request(run, cfg) -> AgentRequest` (role `"reviewer"`, family `"codex"`).
- `build_judge_requests(adj: Adjudication, cfg) -> list[AgentRequest]` — `size` requests; `all_codex`
  → all family `"codex"`; `cross_family` → mix incl. one family `"claude"`.

## fingerprint.py  — (owner: integration / me)
- `state_fingerprint(view: ArtifactView, snapshot_prov: str, frozen_checks: list[CheckSpec], ledger) -> str`

## ledger.py  — (owner: integration / me)
- `class OpenIssueLedger` — `add(issue)`, `get(id)`, `resolve(id)`, `mark_stuck(id)`, `mark_disputed(id)`,
  `open_issues() -> list[OpenIssue]`, `escalations() -> list[OpenIssue]`,
  `is_empty_except_escalations() -> bool`, `to_json()/from_json()`.

## driver.py  — (owner: integration)
A CLI state machine (no `Driver` class is exported). The orchestrator drives it:
- `python driver.py init --config <path> [--fresh] [--out <dir>]` — setup + baseline; prints a JSON action.
- `python driver.py step` — advance to the next Claude pause or termination; prints exactly one action:
  `{"action":"dispatch","request":{...}}` (run the Claude agent, write its JSON to `request.output_path`,
  then `step` again), `{"action":"continue"}`, or `{"action":"done","stop_reason":...,"artifacts":...}`.
  Codex roles (reviewer, classifier, all_codex judges) run inline; only Claude roles pause.
State persists atomically to `progress.json` + `ledger.json` after every transition; resume is a fresh `step`.

## cost.py  — Agent D
- `preflight(cfg: Config) -> dict` (estimated reexecs, judge calls, wall-clock band).
- `class RebuildCache` — `key(code_hash, snapshot_hash) -> str`, `get(key)`, `put(key, results)`.
- `class BudgetTracker` — `start()`, `exceeded() -> bool`, `report() -> dict`.

## audit.py  — Agent D
- `class AuditTrail` — `record_round(...)`, `record_critique(c)`, `record_verdict(v)`,
  `record_classification(c)`, `record_gate(g)`; `write(run: RunPaths)` → `audit.json`.
- `write_reports(run, ledger, state, cost) -> None` → `escalations.md`, `battery_report.md`,
  `cost_report.md`, `run_summary.json`.

## prompts/  and  schemas/  and README.md  — Agent E
- `prompts/{drafter,reviewer,classifier,judge}.md` — role instructions per spec §3/§4/§6. The judge
  prompt is fully self-contained (inline payload; "you may not read files"); blind; "no clear
  difference keeps Version with fewer changes / the incumbent role you are not told".
- `schemas/{check_result,critique,verdict,classification,open_issue,audit}.json` — JSON Schema
  mirroring `contracts.py` dataclasses.
- `README.md` — install/usage, config reference, the dispatch model, limitations (§ deferred).

## tests/fixture/  and tests/test_acceptance.py  — Codex
- A small fixture project (data snapshot, rebuild script, tables, manuscript, `numbers.json`,
  `checks/`) carrying the spec §11 injected defects, plus an acceptance test that drives the
  deterministic core (config → battery → regression gate → fingerprint/ledger) over it.
