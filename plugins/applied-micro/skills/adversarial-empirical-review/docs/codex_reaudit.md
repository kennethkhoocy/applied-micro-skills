# Codex Re-Audit: adversarial-empirical-review

Scope: focused read-only re-audit of the prior Codex findings and the rewritten `scripts/driver.py`, with supporting checks against `dispatch.py`, `ledger.py`, `fingerprint.py`, `serde.py`, `schemas/classification.json`, and `docs/CONTRACTS.md`.

I counted 20 explicit findings in `docs/codex_audit.md`: 5 critical, 13 major, and 2 minor. The status labels below evaluate the current tree against those findings.

## Section A: Prior-Findings Verification

| Prior finding | Status | Evidence |
|---|---:|---|
| Candidate creation before drafter dispatch | RESOLVED | `scripts/driver.py:326-332` calls `workspace.make_candidate(r.run)` before `dispatch.build_drafter_request`; `scripts/workspace.py:288-296` copies `incumbent/` to a fresh `candidate/`. |
| Promotion gate ignored non-mechanized issues; retry exhaustion marked residuals stuck | PARTIAL | `scripts/driver.py:290-303` ingests `diffs[].issue_id`, and `scripts/driver.py:382-392` passes non-mechanized addressed ids into `evaluate_gate`. `scripts/driver.py:412-424` marks only new regression issues stuck. The remaining gap is that the ingestion accepts any action, including `disputed` or `untouched`, as an addressed issue; closure is still inferred later by reviewer omission rather than by a closure condition. |
| Reviewer request assembly failed because prompt path was relative and directory input was read as text | RESOLVED | `scripts/driver.py:639-646` resolves prompt paths against the skill root; `scripts/driver.py:667-680` handles directory inputs by adding a manifest-style note instead of reading the directory as a file. `_phase_review` overrides the reviewer request to use the actual review workspace at `scripts/driver.py:442-444`. |
| Blind adjudication compared full incumbent text with an instruction-like proposed change | PARTIAL | `scripts/driver.py:683-698` now narrows the incumbent side to a local excerpt, which removes the full-file asymmetry. The challenger side is still `crit.proposed_change` without applying it to the excerpt, while `prompts/reviewer.md:61` and `prompts/reviewer.md:70` show instruction-style proposed changes. Judges can still compare an excerpt against an instruction rather than two versions of the same passage. |
| Infrastructure errors never halted the run | PARTIAL | `scripts/driver.py:595-600` halts at termination when the incumbent baseline contains `INFRASTRUCTURE_ERROR`, and `scripts/regression.py:86-95` blocks previously green checks that become errors. The battery phase still has no infrastructure retry or pre-promotion halt, so infrastructure errors on checks that were not previously green can survive gate evaluation until after promotion. |
| Routine split escalation was discarded by `_phase_adjudicate` | RESOLVED | `_close_adjudication` returns a reopened flag and installs a cross-family panel at `scripts/driver.py:537-549`; `_phase_adjudicate` respects that flag at `scripts/driver.py:519-524` and keeps processing the new adjudication. |
| Adjudication seeding used salted `hash()` | RESOLVED | `scripts/driver.py:83-85` derives `_stable_seed` from SHA-256; `scripts/driver.py:502` uses it for the first panel, and `scripts/driver.py:548` uses `seed + 1` for the reopened cross-family panel. |
| Re-execution scanning used only the candidate tree | RESOLVED | `scripts/driver.py:173-177` computes changed partitions once and calls `reexec.needs_reexec` on both `incumbent` and the active view root. |
| Reviewer did not run on a scanned/redacted workspace | PARTIAL | `scripts/driver.py:429-438` scans and redacts the incumbent and points Codex to `reviewer_ws`; `scripts/driver.py:442-444` also updates `cwd` and `input_paths`. The path fails open: `scripts/driver.py:439-440` falls back to the raw incumbent after any redaction exception. |
| Codex subprocess environment scrub was too narrow | RESOLVED | `scripts/dispatch.py:57-69` implements `_is_secret_env`; `scripts/dispatch.py:98-125` removes Claude, AWS, GitHub, Google, Azure, generic token, API-key, credential, password, and related names while preserving Codex/OpenAI session variables. |
| Judged closure matched only reviewer ids | PARTIAL | `scripts/driver.py:577-591` now matches normalized claim plus the first target file, which is stronger than id matching. It still ignores line, table, cell, quantity, and target content, and it does not run the fresh blind closure panel required by the v2 design. |
| Probationary value-template dispute path was absent | OPEN | `scripts/driver.py:466-467` only marks `template_value` critiques as probationary and sends them to the residual queue. There is no `IssueSource.PROBATIONARY_CHECK` ledger issue, no drafter dispute ingestion, no panel ruling on the asserted value, and no conditional ratchet into the permanent battery. |
| Append-only ratchet rebaseline was missing | PARTIAL | `scripts/driver.py:615-627` now re-freezes and rebaselines if `battery_dirty` is true, and `scripts/driver.py:455-465` correctly avoids setting `battery_dirty` for `existing_check`. The live driver never sets `battery_dirty` for a trusted `template_selfvalidating` reviewer check, so the rebaseline path currently has no reviewer-template entry point. |
| `audit.json` was empty because the driver discarded accumulated records | PARTIAL | `scripts/driver.py:191-210` assembles `audit.json` from `audit_events.jsonl`, and events are written for gates, critiques, classifications, and verdicts at `scripts/driver.py:396`, `scripts/driver.py:454`, `scripts/driver.py:478`, and `scripts/driver.py:727-730`. Full battery results and diffs are still absent; `scripts/driver.py:353-356` records only a short round summary with red ids. |
| `init --fresh` reused stale run roots | RESOLVED | `scripts/driver.py:226-229` removes the deterministic run root when `--fresh` is supplied and then calls `workspace.prepare_run` again, forcing a clean project copy. |
| `manuscript_numbers_consistency` missed literal manuscript mismatches | RESOLVED | `scripts/checks_builtin/consistency.py:259-307` adds literal-proximity mismatch detection alongside macro binding; `scripts/checks_builtin/consistency.py:334-344` reports advisory status only when neither path is bindable; `scripts/checks_builtin/consistency.py:414-484` implements the literal scanner. |
| `precision_format_consistency` flagged conventional integer rows | RESOLVED | `scripts/checks_builtin/consistency.py:1002-1011` states the row-role policy; count and statistic rows are excluded at `scripts/checks_builtin/consistency.py:1019-1045`; row classification and downgrade behavior are implemented at `scripts/checks_builtin/consistency.py:1078-1105` and `scripts/checks_builtin/consistency.py:1135-1168`. |
| Bounds matching missed bare `p` and overmatched substring `se` | RESOLVED | `scripts/checks_builtin/bounds.py:41-58` defines token-aware matching; `_PVAL_HINTS` includes exact `p` at `scripts/checks_builtin/bounds.py:105-110`; `_SE_HINTS` requires exact `se` or unambiguous standard-error tokens at `scripts/checks_builtin/bounds.py:111-116`; `_key_matches` applies the token logic at `scripts/checks_builtin/bounds.py:132-151`. |
| Driver contract advertised a `Driver` class while implementation was CLI-only | RESOLVED | `docs/CONTRACTS.md:131-138` now makes the CLI state machine authoritative and states that no `Driver` class is exported. |
| Classification schema invariant rejected consequential disagreement records | RESOLVED | `schemas/classification.json:24-31` explicitly allows `consequential=true` while `effective_category` remains non-consequential in pure-disagreement cases. |

## Section B: New Findings

[CRITICAL] `scripts/driver.py:445-449`, `scripts/driver.py:511-517`, `scripts/driver.py:472-476`

Codex role failures are converted into successful empty or no-clear outputs. A reviewer dispatch exception becomes `[]`, which can let a clean battery and empty ledger converge without a real review. Judge dispatch or parse failure becomes `no_clear_difference`, which can dismiss a non-consequential residual without a valid panel. Classifier failure defaults to the reviewer category, disabling the independent consequential safeguard for that critique.

Fix: treat required Codex role failure as an infrastructure failure with a persisted retry counter and then `StopReason.HALTED`. Do not synthesize `[]`, `no_clear_difference`, or a reviewer-category classifier result after dispatch, parse, or schema failure.

[CRITICAL] `scripts/driver.py:491-499`

A residual critique with an empty `proposed_change` is dismissed before category handling. If the critique is `identification`, `specification`, or `causal_overclaim`, this path violates the non-dismissable rule because the driver records `Outcome.DISMISSED` with no panel and no human escalation.

Fix: validate residual critiques before adjudication. For consequential critiques with no comparable challenger text, create a human escalation or halt for reviewer-output repair. For routine critiques, record invalid reviewer output or request a comparable replacement rather than treating missing text as dismissal.

[MAJOR] `scripts/driver.py:290-303`, `scripts/driver.py:382-390`

Drafter summary ingestion treats every listed `issue_id` as addressed, regardless of `action`. The drafter prompt allows `addressed`, `disputed`, `rebutted`, and `untouched`; under the current ingestion, `disputed` or `untouched` can satisfy the gate's "resolved issue" requirement. A no-op candidate can then promote if it has no battery regressions, after which `_phase_resolve` may close the issue if the next reviewer omits the same claim.

Fix: pass only validated `action == "addressed"` records, and only when the issue is open and `closes_resolution` is true where applicable, into `resolved_issue_ids`. Persist disputes and rebuttals in separate state fields and route them through their own adjudication paths.

[MAJOR] `scripts/driver.py:455-467`, `scripts/driver.py:615-627`

Trusted reviewer templates have no live ratchet path. `existing_check` references are handled, but `template_selfvalidating` is sent to residual adjudication rather than instantiated as a trusted check, while `template_value` is merely marked probationary and adjudicated as an ordinary residual. Because no path sets `battery_dirty`, the rebaseline branch is effectively unreachable for reviewer-registered templates.

Fix: implement template instantiation in the review phase. Self-validating templates should create frozen check specs, set `battery_dirty=true`, and rebaseline in `_next_round`. Value templates should create `PROBATIONARY_CHECK` ledger issues and join the battery only after a panel upholds the asserted property.

[MAJOR] `scripts/driver.py:392-400`, `scripts/regression.py:86-107`, `scripts/driver.py:595-600`

Infrastructure errors can still reach promotion when they occur on checks outside the previously-green set. The regression gate blocks green-to-error transitions and red-check worsening, but it does not reject a candidate that resolves one issue while a baseline-red or previously-errored check becomes `INFRASTRUCTURE_ERROR`. The driver then promotes the candidate and halts only later in `_terminated`.

Fix: inspect the full candidate battery for `INFRASTRUCTURE_ERROR` before promotion. Retry the affected battery run according to policy, and halt with the incumbent preserved after retry exhaustion.

[MAJOR] `scripts/driver.py:683-698`, `prompts/reviewer.md:61`, `prompts/reviewer.md:70`

The adjudication payload is still not reliably version-to-version. The incumbent side is a local excerpt, while the challenger side is the reviewer's `proposed_change`, which the prompt examples phrase as an instruction. This can ask judges to compare an existing passage with a command such as "Change 0.34 to 0.032" rather than with the passage after that edit.

Fix: require reviewers to emit a full replacement snippet for each adjudicated location, validate that shape, and build both versions as comparable excerpts around the same target. An alternative is to apply a constrained replacement transform and reject the critique if the transform is ambiguous.

[MINOR] `scripts/driver.py:563-567`, `scripts/ledger.py:78-90`, `scripts/ledger.py:152-168`

Escalation categories are attached as a dynamic `category` attribute on `OpenIssue`, but ledger serialization only writes dataclass fields. A separate-process resume before `_finish` reloads escalations without that category, so `escalations.md` can fall back to a source-derived label rather than the classifier-confirmed consequential category.

Fix: add `category` to the `OpenIssue` dataclass and ledger serializer, or persist a dedicated escalation record that includes category and classification provenance.

## VERDICT

The skill remains unsound for live use. The fixture and deterministic modules are in much better condition, and many prior defects are fixed. Live use still needs must-fix changes in agent failure handling, non-dismissable consequential handling, reviewer-template ratcheting/probation, infrastructure-error gating before promotion, and comparable adjudication payload construction. The current implementation is suitable for continued fixture testing and targeted driver tests. It should not be trusted for a full empirical review loop until those items are corrected.

AUDIT2_DONE
