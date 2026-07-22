# Codex Audit: adversarial-empirical-review

Scope: independent read-only audit against the v2 design and `docs/CONTRACTS.md`, covering `scripts/`, `checks_builtin/`, prompts, schemas, and tests.

## Findings

[CRITICAL] `scripts/driver.py:305`, `scripts/workspace.py:288`

The driver enters `Phase.DRAFT` and dispatches the Claude drafter without first calling `workspace.make_candidate(run)`. `prepare_run()` leaves `candidate/` as an empty slot, while `make_candidate()` is the only function that copies `incumbent/` into `candidate/`. A live run can therefore ask the drafter to edit a missing or stale candidate tree, and the later battery phase may compare against an absent candidate.

Fix: call `workspace.make_candidate(r.run)` immediately before building the drafter request for a new attempt, and persist that transition. Add a driver-level test that `init` followed by the first `step` creates a candidate that is byte-identical to `incumbent/`.

[CRITICAL] `scripts/driver.py:372`, `scripts/driver.py:381`, `scripts/ledger.py:147`

The promotion gate only recognizes resolved issues whose `ref` is a currently red check id in `r.baseline.results`. Upheld residuals, probationary value assertions, and judged-closure issues use critique ids, so a correct prose or methodological fix resolves no issue under this logic and is discarded as a no-op. After retries, `mark_stuck()` makes those issues non-blocking, and `is_empty_except_escalations()` can allow convergence with unresolved residual defects.

Fix: ingest the drafter JSON summary, validate `diffs[].issue_id`, and pass issue-specific resolved ids into `evaluate_gate()` for non-mechanized issues once their closure condition is satisfied. Treat `stuck` residuals as blocking termination or route them to the human escalation queue.

[CRITICAL] `scripts/dispatch.py:251`, `scripts/dispatch.py:252`, `scripts/driver.py:592`

The reviewer request cannot be assembled as written. `build_reviewer_request()` sets `prompt_path="prompts/reviewer.md"` and `input_paths=[str(run.incumbent)]`; when the documented working directory is `scripts/`, the prompt path does not exist, and `_assemble_prompt()` then calls `Path(p).read_text()` on the incumbent directory. The review phase will raise before launching Codex.

Fix: resolve prompt paths relative to the skill root, and make `_assemble_prompt()` handle directories by either producing a manifest or relying on `cwd` without reading the directory as text. Add an end-to-end driver test for `_phase_review()` with `dispatch.codex_exec` mocked.

[CRITICAL] `scripts/driver.py:604`

Blind adjudication compares incomparable payloads. `_candidate_texts()` returns the full incumbent file as one version and `crit.proposed_change` as the other version. A judge sees a document excerpt on one side and an instruction such as "Change 0.34 to 0.032" on the other, which breaks blinding and prevents a valid version-to-version comparison.

Fix: construct two comparable excerpts around the target location: the current text and the same excerpt with the proposed change applied, or require reviewers to supply a full replacement snippet and validate it before adjudication.

[CRITICAL] `scripts/driver.py:557`

Infrastructure errors never halt the run. `battery_green` is computed only as "no `FAIL` results", so `INFRASTRUCTURE_ERROR` can pass through setup, promotion, and termination when the affected check was not previously green. This violates the taxonomy requiring infrastructure failures to retry and then halt for a human.

Fix: track infrastructure errors separately in every battery run, retry them according to policy, and set `StopReason.HALTED` after retry exhaustion. Termination should require no unresolved `INFRASTRUCTURE_ERROR`.

[MAJOR] `scripts/driver.py:498`, `scripts/driver.py:501`, `scripts/driver.py:474`

Routine split escalation is lost. `_close_adjudication()` opens a cross-family adjudication when an all-Codex routine panel lacks change support but has at least one substantive vote. `_phase_adjudicate()` then unconditionally sets `r.adjudication = None` after the call and pops the residual, discarding the new cross-family panel.

Fix: have `_close_adjudication()` return an explicit action such as `opened_escalation`, and let `_phase_adjudicate()` continue with the new adjudication instead of clearing it. Add a test for a 1/1/1 routine split that verifies a cross-family request is issued.

[MAJOR] `scripts/driver.py:458`

Adjudication seeding uses Python's salted `hash(cid)`, which changes across separate `driver.py step` processes unless the parent process was launched with a fixed `PYTHONHASHSEED`. This breaks deterministic blinding and crash-resume reproducibility.

Fix: derive seeds from a stable digest such as `int.from_bytes(sha256(cid.encode()).digest()[:8], "big")`, optionally combined with a persisted attempt counter.

[MAJOR] `scripts/driver.py:177`, `scripts/driver.py:178`, `scripts/reexec.py:109`

The driver passes the candidate root to `needs_reexec()`, although the contract names the incumbent argument. Because `needs_reexec()` scans the supplied tree for numeric macros, a candidate that removes or rewrites a generated numeric macro can be treated as prose-only and skip re-execution.

Fix: pass `self.run.incumbent` as the contracted argument, or change `needs_reexec()` to accept both incumbent and candidate roots and scan both changed versions.

[MAJOR] `scripts/dispatch.py:251`, `scripts/dispatch.py:256`, `scripts/workspace.py:440`

The reviewer does not run on a scanned/redacted workspace. The redaction utilities exist, but `build_reviewer_request()` points Codex at `run.incumbent` directly. A project credential in the incumbent tree can therefore reach the reviewer prompt or tools.

Fix: during setup or before review, call `workspace.secret_scan()` and `workspace.redact_workspace()` into an artifacts or scratch directory, then set reviewer `cwd` and `input_paths` to that redacted copy.

[MAJOR] `scripts/dispatch.py:47`, `scripts/dispatch.py:95`

Codex subprocess environment scrubbing is narrower than the workspace scrub. It removes Claude-specific keys but leaves `OPENAI_API_KEY`, `AWS_*`, generic `*_TOKEN`, and similar credentials available to reviewer and judge subprocesses.

Fix: reuse `workspace.scrub_env()` or implement the same generic name-based secret removal in `dispatch._scrub_env()`, while preserving only the minimal variables Codex needs for session authentication.

[MAJOR] `scripts/driver.py:541`, `scripts/driver.py:544`

Judged closure is weaker than the stated v1 simplification. The known simplification says closure is inferred when the next reviewer no longer raises the critique; the implementation checks only whether a critique with the same id is still pending. Reviewers commonly assign new ids in later rounds, so the same claim can be raised again and the original issue will still be marked resolved.

Fix: compare a stable claim hash and target-content hash, or require a dedicated closure review artifact keyed to the original issue. If the heuristic remains, match normalized claim and target location rather than the reviewer-supplied id.

[MAJOR] `scripts/driver.py:429`, `scripts/driver.py:430`, `scripts/driver.py:278`

The probationary value-template dispute path is absent. `template_value` critiques are marked probationary but are adjudicated immediately as residuals, while the drafter output is ignored and cannot record a dispute or rebuttal. This exceeds the stated simplification about deferred template registration because it removes the designed drafter recourse against hallucinated expected values.

Fix: add probationary issues to the ledger before adjudication, parse drafter `action="disputed"` entries, and send only disputed or unresolved probationary claims to a blind panel.

[MAJOR] `scripts/driver.py:569`, `scripts/driver.py:570`, `scripts/driver.py:381`

The append-only ratchet does not rebaseline the expanded battery. When `battery_dirty` is set, `_next_round()` refreezes the check list and clears the flag, but no full battery run is performed on the incumbent under the expanded battery. New check results are absent from `r.baseline`, so the regression gate cannot classify new failures, and the ledger receives no baseline-red issue for them.

Fix: after refreezing, run the full expanded battery on `incumbent/`, update `r.baseline`, add open issues for any new substantive reds, and keep `battery_dirty` true until this rebaseline completes.

[MAJOR] `scripts/driver.py:653`, `scripts/driver.py:654`, `scripts/driver.py:641`

The driver does not populate `audit.json`. It appends verdicts to `verdicts.jsonl`, but it never calls `AuditTrail.record_round()`, `record_gate()`, `record_critique()`, or `record_classification()`. `_finish()` creates a fresh empty `AuditTrail` and writes an empty audit, so reports lack the actual battery, critique, classification, and gate history promised by the design.

Fix: instantiate or persist an audit trail for the run, record each phase transition, and write it at finish without discarding accumulated records.

[MAJOR] `scripts/driver.py:203`, `scripts/workspace.py:265`

`init --fresh` does not clear a prior run root. `prepare_run()` reuses an existing `incumbent/`, and `cmd_init()` only bypasses the resume branch when `--fresh` is set. A fresh run can therefore rebaseline stale incumbent content instead of the current project.

Fix: when `--fresh` is supplied, remove the deterministic run root or at least `incumbent/`, `candidate/`, `artifacts/`, `sealed/`, and `judge_scratch/` before `prepare_run()` repopulates them.

[MAJOR] `scripts/checks_builtin/consistency.py:299`

`builtin.manuscript_numbers_consistency` misses literal manuscript mismatches unless a generated numeric macro can be matched to a `numbers.json` key. The comments describe checking explicit literal contradictions, but the code returns `CHECK_ERROR` when no bound macro is found. A paper that writes a wrong number directly in prose can pass the substantive battery path by remaining advisory.

Fix: implement the promised literal matching for key-name contexts and table references, or document the check as macro-only and add a separate literal-consistency check with conservative confidence handling.

[MAJOR] `scripts/checks_builtin/consistency.py:839`

`builtin.precision_format_consistency` can produce hard `FAIL` results for normal regression tables. It treats any column with both integer and decimal entries as inconsistent, so an estimate column containing coefficient rows plus an integer `N` row is likely to fail despite being conventional.

Fix: classify rows before checking precision, exclude known count rows such as `N`, `Observations`, and `df`, and downgrade ambiguous raw-LaTeX precision findings to `CHECK_ERROR` unless semantic metadata confirms the column role.

[MAJOR] `scripts/checks_builtin/bounds.py:43`, `scripts/checks_builtin/bounds.py:58`

The bounds key matching can both miss real p-value defects and flag unrelated values. `_PVAL_HINTS` omits a bare `p`, while `_SE_HINTS` includes the substring `se`, causing keys such as `baseline`, `case_count`, or `series_length` to be treated as standard errors. The result is a false-negative path for common `p` keys and a false-positive path for non-SE quantities.

Fix: use token-aware matching on normalized path segments, include exact `p` as a p-value key, and require exact or suffix tokens for `se` rather than arbitrary substring containment.

[MINOR] `docs/CONTRACTS.md:132`, `scripts/driver.py:266`

The contract advertises `class Driver` with `step() -> tuple[str, object]`, but the implementation exposes CLI functions and prints JSON actions. This mismatch will not be caught by import checks and will break any orchestrator code written to the documented Python API.

Fix: either implement the documented `Driver` class as a thin wrapper around the existing `Run` and `_advance()` logic, or update `CONTRACTS.md`, `README.md`, and tests to make the CLI-only contract authoritative.

[MINOR] `schemas/classification.json:24`, `scripts/classify.py:143`

The classification schema says `consequential` is true iff `effective_category` is in the consequential classes, while the code sets `consequential=True` for any reviewer/classifier disagreement and may leave `effective_category` as a non-consequential label before the driver forces the critique category. Schema validation can reject a legitimate disagreement record.

Fix: update the schema description and invariant to reflect escalation-on-disagreement, or make `merge_classification()` set a consequential effective category for all disagreements.

## Integration Risks

- The live driver path is essentially untested. The tests cover modules and the deterministic battery core, but there is no test that steps `driver.py` through draft, battery, review, adjudication, resolve, fingerprint, and termination.
- Codex/Claude agent error handling is fragile. `dispatch.CodexError`, invalid JSON, invalid vote choices, and missing Claude output files generally crash the step instead of producing a checkpointed halted state.
- Resume around adjudication depends on persisted `r.adjudication`, deterministic seeds, and valid vote files. The salted hash seed currently makes this path unstable across processes.
- Secret isolation depends on code paths that the driver does not call for the reviewer, while dispatch environment scrubbing is weaker than workspace environment scrubbing.
- The audit and report surface is likely to mislead users in a live run because the driver does not record the phase data that reports later summarize.

VERDICT: The skill requires fixes before live empirical review. The top three fixes are candidate creation plus drafter-output ingestion, a driver-tested review/adjudication path with valid redacted Codex dispatch, and correct residual/probationary closure semantics.

AUDIT_DONE
