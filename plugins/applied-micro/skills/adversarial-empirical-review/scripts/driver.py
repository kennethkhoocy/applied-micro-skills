"""driver.py — deterministic state machine for adversarial-empirical-review.

The model (orchestrator) steps this; the driver owns every transition, enforces the
invariants (failure-set regression gate, append-only ratchet with rebaseline, blind-mapping
disposal, full-state termination, infrastructure-error halt), runs Codex roles inline, and
PAUSES for Claude roles.

Usage
-----
    python driver.py init --config <aer.config.json> [--fresh] [--out <dir>]
    python driver.py step

Each call prints exactly one JSON action to stdout:
    {"action": "dispatch", "request": {...}}  # run a Claude agent, write JSON to output_path, then step
    {"action": "continue"}                     # call step again
    {"action": "done", "stop_reason": "...", "artifacts": "<dir>"}

Codex roles (reviewer, classifier, all_codex judges) run inline via dispatch.codex_exec;
Claude roles (drafter, the cross_family Claude judge) are returned as dispatch actions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Optional

import battery
import blinding
import classify as classify_mod
import config as config_mod
import cost as cost_mod
import dispatch
import fingerprint as fingerprint_mod
import reexec
import regression
import serde
import workspace
from contracts import (
    Adjudication,
    Backing,
    BackingKind,
    BatteryResult,
    CheckResult,
    CheckStatus,
    Choice,
    Config,
    CONSEQUENTIAL_CLASSES,
    Critique,
    Disposition,
    DriverState,
    IssueSource,
    IssueStatus,
    Location,
    OpenIssue,
    Outcome,
    PanelKind,
    Phase,
    ResolutionCondition,
    ResolutionMode,
    RunPaths,
    StopReason,
    Verdict,
    Vote,
)
from ledger import OpenIssueLedger

from checks_builtin.reproduction import RAW_CHECK_IDS, REPRODUCTION_CHECK_IDS

POINTER = Path(__file__).resolve().parent / ".aer_current_run.json"
SKILL_ROOT = Path(__file__).resolve().parent.parent
REPRO_IDS = REPRODUCTION_CHECK_IDS + RAW_CHECK_IDS
_RUN_PATH_KEYS = ("run_root", "incumbent", "candidate", "sealed", "artifacts", "judge_scratch")


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def _stable_seed(s: str) -> int:
    """Deterministic across separate processes (Python's hash() is salted)."""
    return int.from_bytes(hashlib.sha256(s.encode("utf-8")).digest()[:8], "big")


def _norm_claim(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _extract_json(text: str) -> Any:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.lstrip().startswith("json"):
            text = text.lstrip()[4:]
        text = text.strip()
    # Whole-text parse first: cleanly handles a bare top-level JSON array (which the
    # reviewer emits) or object. The span scan below tries '{' before '[', so on a
    # bare array it would otherwise return only the first object element and silently
    # drop the rest of the critiques.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Fall back to the earliest balanced {...} or [...] span embedded in prose.
    spans = sorted((text.find(o), o, c) for o, c in (("{", "}"), ("[", "]")) if text.find(o) != -1)
    for i, opener, closer in spans:
        depth = 0
        for j in range(i, len(text)):
            if text[j] == opener:
                depth += 1
            elif text[j] == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[i : j + 1])
                    except json.JSONDecodeError:
                        break
    return json.loads(text)


# --------------------------------------------------------------------------- #
# Persisted run state
# --------------------------------------------------------------------------- #

class Run:
    def __init__(self, progress_path: Path):
        self.progress_path = progress_path
        data = serde.read_json(progress_path)
        self.config_path: str = data["config_path"]
        self.out_dir: Optional[str] = data.get("out_dir")
        self.cfg: Config = config_mod.load(self.config_path)
        self.state: DriverState = serde.from_jsonable(DriverState, data["state"])
        self.run = RunPaths(**{k: Path(v) for k, v in data["run_paths"].items()})
        self.snapshot_prov: str = data.get("snapshot_prov", "")
        self.baseline = BatteryResult(results={
            k: serde.from_jsonable(CheckResult, v) for k, v in data.get("baseline_results", {}).items()})
        self.frozen_ids: list[str] = data.get("frozen_check_ids", [])
        self.drafter_retries: int = data.get("drafter_retries", 0)
        self.addressed_issue_ids: list[str] = data.get("addressed_issue_ids", [])
        self.round_critiques: list[Critique] = [
            serde.from_jsonable(Critique, c) for c in data.get("round_critiques", [])]
        self.residual_queue: list[str] = data.get("residual_queue", [])
        self.adjudication: Optional[dict] = data.get("adjudication")
        self.awaiting: Optional[dict] = data.get("awaiting")
        self.ledger = OpenIssueLedger.load(self.run.artifacts / "ledger.json")
        self._all_checks = battery.discover_checks(self.cfg)
        frozen = [c for c in self._all_checks if c.id in self.frozen_ids] or self._all_checks
        self.frozen = battery.freeze(frozen)

    def save(self) -> None:
        self.ledger.save(self.run.artifacts / "ledger.json")
        serde.write_json(self.progress_path, {
            "config_path": self.config_path,
            "out_dir": self.out_dir,
            "state": self.state,
            "run_paths": {k: str(getattr(self.run, k)) for k in _RUN_PATH_KEYS},
            "snapshot_prov": self.snapshot_prov,
            "baseline_results": dict(self.baseline.results),
            "frozen_check_ids": [c.id for c in self.frozen],
            "drafter_retries": self.drafter_retries,
            "addressed_issue_ids": self.addressed_issue_ids,
            "round_critiques": self.round_critiques,
            "residual_queue": self.residual_queue,
            "adjudication": self.adjudication,
            "awaiting": self.awaiting,
        })

    def incumbent_view(self):
        return workspace.view(self.run.incumbent, self.cfg)

    def candidate_view(self):
        return workspace.view(self.run.candidate, self.cfg)

    def fingerprint(self) -> str:
        return fingerprint_mod.state_fingerprint(
            self.incumbent_view(), self.snapshot_prov, self.frozen, self.ledger)

    def run_battery(self, view, prior: Optional[BatteryResult] = None) -> BatteryResult:
        changed = reexec.changed_partitions(self.run.incumbent, view.root, self.cfg)
        # Fail-safe: re-execute if a numeric macro lives in EITHER the incumbent or the candidate.
        need = (reexec.needs_reexec(changed, self.run.incumbent, self.cfg)
                or reexec.needs_reexec(changed, view.root, self.cfg))
        if need:
            reexec_results = reexec.run_all_reexec(view, self.cfg)
        elif prior is not None:
            reexec_results = {cid: prior.results[cid] for cid in REPRO_IDS if cid in prior.results}
        else:
            reexec_results = {}
        return battery.run_battery(view, self.frozen, self.cfg, reexec_results)


# --------------------------------------------------------------------------- #
# audit event log (assembled into audit.json at finish — survives separate processes)
# --------------------------------------------------------------------------- #

def _audit(r: Run, section: str, obj: Any) -> None:
    p = r.run.artifacts / "audit_events.jsonl"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"section": section, "data": serde.to_jsonable(obj)}) + "\n")


def _assemble_audit(r: Run) -> None:
    audit: dict[str, list] = {"rounds": [], "gates": [], "critiques": [],
                              "classifications": [], "verdicts": []}
    ev_path = r.run.artifacts / "audit_events.jsonl"
    if ev_path.exists():
        for line in ev_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            audit.setdefault(ev.get("section", "rounds"), []).append(ev.get("data"))
    serde.write_json(r.run.artifacts / "audit.json", audit)


def _emit(action: dict) -> None:
    print(json.dumps(action))


def _halt(r: "Run", message: str) -> None:
    """Stop the run for a human (infrastructure failure / unsafe state), incumbent preserved.

    Required-agent failures and tooling errors route here rather than being synthesized into a
    benign empty/no-clear result that could let a defective run look convergent.
    """
    print(f"[halt] {message}", file=sys.stderr)
    r.state.stop_reason = StopReason.HALTED
    r.state.phase = Phase.DONE


# --------------------------------------------------------------------------- #
# init
# --------------------------------------------------------------------------- #

def cmd_init(args) -> None:
    cfg = config_mod.load(args.config)
    lint_warnings = config_mod.lint_partitions(cfg)
    for w in lint_warnings:
        print(f"[lint] {w}", file=sys.stderr)
    blockers = config_mod.raw_lint_blockers(cfg, lint_warnings)
    if blockers:
        raise SystemExit(
            "from-raw mode is fail-closed on purge coverage: every project file "
            f"must match a partition glob, but {len(blockers)} file(s) are "
            "unclassified (see [lint] lines above). A stale intermediate hiding "
            "in an unclassified file would survive the purge and could feed the "
            "pipeline. Classify the files (or disable snapshot_from_raw)."
        )

    run = workspace.prepare_run(cfg)
    if args.fresh and run.run_root.exists():
        shutil.rmtree(run.run_root, ignore_errors=True)
        run = workspace.prepare_run(cfg)          # clean re-copy of the project
    run.artifacts.mkdir(parents=True, exist_ok=True)
    progress_path = run.artifacts / "progress.json"

    if progress_path.exists() and not args.fresh:
        serde.write_json(POINTER, {"progress_path": str(progress_path)})
        _emit({"action": "continue"})
        return

    checks = battery.freeze(battery.discover_checks(cfg))
    view = workspace.view(run.incumbent, cfg)
    snapshot_prov = reexec.snapshot_provenance(cfg)
    if cfg.snapshot_from_raw:
        # Fold the raw-input provenance into the recorded hash so a changed raw
        # file invalidates the fingerprint exactly like a changed snapshot.
        snapshot_prov = snapshot_prov + ":" + reexec.raw_provenance(cfg)
    reexec_results = reexec.run_all_reexec(view, cfg)
    baseline = battery.run_battery(view, checks, cfg, reexec_results)

    ledger = OpenIssueLedger()
    for cid, res in baseline.results.items():
        if res.is_red:
            ledger.add(OpenIssue(
                id=f"oi.baseline.{cid}", round_opened=1, source=IssueSource.BASELINE_RED,
                ref=cid, evidence=res.evidence, locations=res.locations,
                allowed_partitions=["code", "output", "prose"], description=res.message))
    ledger.save(run.artifacts / "ledger.json")

    state = DriverState(
        phase=Phase.DRAFT, round=1, battery_dirty=False,
        baseline_green=sorted(baseline.green_ids),
        fingerprints=[fingerprint_mod.state_fingerprint(view, snapshot_prov, checks, ledger)])
    serde.write_json(progress_path, {
        "config_path": str(Path(args.config).resolve()), "out_dir": args.out, "state": state,
        "run_paths": {k: str(getattr(run, k)) for k in _RUN_PATH_KEYS},
        "snapshot_prov": snapshot_prov, "baseline_results": dict(baseline.results),
        "frozen_check_ids": [c.id for c in checks], "drafter_retries": 0,
        "addressed_issue_ids": [], "round_critiques": [], "residual_queue": [],
        "adjudication": None, "awaiting": None})
    (run.artifacts / "audit_events.jsonl").write_text("", encoding="utf-8")
    serde.write_json(POINTER, {"progress_path": str(progress_path)})
    _emit({"action": "continue"})


# --------------------------------------------------------------------------- #
# step
# --------------------------------------------------------------------------- #

def _load_run() -> Run:
    if not POINTER.exists():
        raise SystemExit("no active run; call `driver.py init --config ...` first")
    return Run(Path(serde.read_json(POINTER)["progress_path"]))


def cmd_step(_args) -> None:
    r = _load_run()
    if r.awaiting:
        _ingest_agent_output(r)
    _advance(r)


def _ingest_agent_output(r: Run) -> None:
    req = r.awaiting
    out = Path(req["output_path"]) if req.get("output_path") else None
    role = req.get("role")
    if role == "drafter":
        # the drafter edited candidate/ in place; parse its summary for addressed issue ids
        r.addressed_issue_ids = []
        if out and out.exists():
            try:
                summary = _extract_json(out.read_text(encoding="utf-8", errors="replace"))
                diffs = summary.get("diffs", summary) if isinstance(summary, dict) else summary
                for d in (diffs if isinstance(diffs, list) else []):
                    if not isinstance(d, dict):
                        continue
                    iid = d.get("issue_id")
                    action = str(d.get("action", "addressed")).lower()
                    if iid and action == "addressed":      # disputed/untouched/rebutted are NOT resolutions
                        r.addressed_issue_ids.append(iid)
            except Exception:
                pass
        r.state.phase = Phase.BATTERY
    elif role == "judge":
        vote = _extract_json(out.read_text(encoding="utf-8", errors="replace")) if (out and out.exists()) else {}
        adj = r.adjudication or {}
        adj.setdefault("votes", []).append({
            "judge": len(adj.get("votes", [])), "family": "claude",
            "choice": vote.get("choice", "no_clear_difference"), "rationale": vote.get("rationale", "")})
        adj["awaiting_claude"] = False
        r.adjudication = adj
    r.awaiting = None
    r.save()


def _advance(r: Run) -> None:
    guard = 0
    while True:
        guard += 1
        if guard > 128:
            r.save()
            _emit({"action": "continue"})
            return
        ph = r.state.phase

        if ph is Phase.DRAFT:
            if not r.ledger.open_issues():
                # Nothing to draft (green baseline / all issues closed). A
                # candidate that resolves no issue can never be promoted (the
                # gate requires >=1 resolved), so dispatching a drafter here
                # would only burn no-op draft->battery cycles. Go straight to
                # review and let the reviewer open issues if it finds defects.
                _audit(r, "rounds", {"round": r.state.round,
                                     "event": "draft_skipped_no_open_issues"})
                r.state.phase = Phase.REVIEW
                r.save()
                continue
            workspace.make_candidate(r.run)                     # fresh candidate := copy of incumbent
            req = dispatch.build_drafter_request(r.run, r.ledger.open_issues(), r.cfg)
            req = _resolve_prompt(req)
            r.awaiting = serde.to_jsonable(req)
            r.save()
            _emit({"action": "dispatch", "request": serde.to_jsonable(req)})   # AGENT-SEAM: Claude drafter
            return

        if ph is Phase.BATTERY:
            _phase_battery(r); r.save(); continue
        if ph is Phase.REVIEW:
            _phase_review(r); r.save(); continue
        if ph is Phase.ADJUDICATE:
            if _phase_adjudicate(r):
                r.save()
                _emit({"action": "dispatch", "request": r.awaiting})   # AGENT-SEAM: Claude judge
                return
            r.save(); continue
        if ph is Phase.RESOLVE:
            _phase_resolve(r); r.save(); continue
        if ph is Phase.FINGERPRINT:
            fp = r.fingerprint()
            if fp in set(r.state.fingerprints):
                r.state.stop_reason = StopReason.OSCILLATION
            r.state.fingerprints.append(fp)
            r.state.phase = Phase.TERMINATE
            r.save(); continue
        if ph is Phase.TERMINATE:
            _audit(r, "rounds", {"round": r.state.round,
                                 "battery": {cid: res.status.value for cid, res in r.baseline.results.items()},
                                 "battery_red": sorted(r.baseline.red_ids),
                                 "open_issues": len(r.ledger.open_issues()),
                                 "escalations": len(r.ledger.escalations())})
            if _terminated(r):
                r.state.phase = Phase.DONE
            else:
                _next_round(r)
            r.save(); continue
        if ph is Phase.DONE:
            _finish(r)
            _emit({"action": "done",
                   "stop_reason": (r.state.stop_reason or StopReason.CONVERGED).value,
                   "artifacts": str(r.run.artifacts)})
            return


# --------------------------------------------------------------------------- #
# phases
# --------------------------------------------------------------------------- #

def _phase_battery(r: Run) -> None:
    allowed = sorted({p for i in r.ledger.open_issues() for p in i.allowed_partitions}) \
        or ["code", "output", "prose"]
    violations = workspace.assert_diff_allowed(r.run.incumbent, r.run.candidate, allowed, r.cfg)
    candidate = r.run_battery(r.candidate_view(), prior=r.baseline)

    infra = sorted(cid for cid, res in candidate.results.items()
                   if res.status is CheckStatus.INFRASTRUCTURE_ERROR)
    if infra:                                              # never promote across a tooling failure
        workspace.discard_candidate(r.run)
        _halt(r, f"infrastructure error during battery on {infra}; preserving incumbent")
        return

    targeted: set = set()
    resolved: list[str] = []
    addressed = set(r.addressed_issue_ids)
    for iss in r.ledger.open_issues():
        if iss.ref in r.baseline.results:
            targeted |= r.baseline.failure_set(iss.ref)
            now = candidate.results.get(iss.ref)
            if now is not None and now.status is CheckStatus.PASS and r.baseline.results[iss.ref].is_red:
                resolved.append(iss.id)            # mechanically verified green
        elif iss.id in addressed:
            resolved.append(iss.id)                # non-mechanized issue the drafter claims to address

    gate = regression.evaluate_gate(r.baseline, candidate, targeted, resolved)
    if violations:
        gate.promoted = False
        gate.reason = (gate.reason + " | diff violations: " + "; ".join(violations)).strip(" |")
    _audit(r, "gates", gate)

    if gate.promoted:
        workspace.promote(r.run)
        r.baseline = candidate
        r.state.baseline_green = sorted(set(r.state.baseline_green) | candidate.green_ids)
        for iid in resolved:
            iss = r.ledger.get(iid)
            # mechanized issues are resolved now; non-mechanized closure is verified in RESOLVE
            if iss and iss.ref in candidate.results and candidate.results[iss.ref].status is CheckStatus.PASS:
                r.ledger.resolve(iid)
        r.drafter_retries = 0
        r.addressed_issue_ids = []
        r.state.phase = Phase.REVIEW
    else:
        workspace.discard_candidate(r.run)
        reg_ids = []
        for cid in gate.regressed_green + gate.regressed_error + gate.worsened_red:
            iid = f"oi.reg.{r.state.round}.{cid}"
            r.ledger.add(OpenIssue(id=iid, round_opened=r.state.round, source=IssueSource.REGRESSION,
                                   ref=cid, allowed_partitions=["code", "output", "prose"],
                                   description=f"regression on {cid}: {gate.reason}"))
            reg_ids.append(iid)
        r.drafter_retries += 1
        if r.drafter_retries <= r.cfg.max_drafter_retries:
            r.state.phase = Phase.DRAFT
        else:
            for iid in reg_ids:                    # only the regressions go stuck; residuals stay blocking
                r.ledger.mark_stuck(iid)
            r.drafter_retries = 0
            r.state.phase = Phase.REVIEW


def _phase_review(r: Run) -> None:
    # The reviewer reads a secret-scanned, redacted copy of the incumbent (never the raw tree).
    review_cwd = str(r.run.incumbent)
    try:
        findings = workspace.secret_scan(r.run.incumbent)
    except Exception as exc:
        _halt(r, f"reviewer secret scan failed: {exc}")
        return
    if findings:                                          # fail safe: never expose an unredacted secret tree
        try:
            redacted = r.run.run_root / "reviewer_ws"
            if redacted.exists():
                shutil.rmtree(redacted, ignore_errors=True)
            workspace.redact_workspace(r.run.incumbent, redacted, findings)
            review_cwd = str(redacted)
        except Exception as exc:
            _halt(r, f"reviewer redaction failed with secrets present: {exc}")
            return

    req = _resolve_prompt(dispatch.build_reviewer_request(r.run, r.cfg))
    req.cwd = review_cwd
    req.input_paths = [review_cwd]
    try:
        raw = _run_codex(r, req)
    except Exception as exc:
        _halt(r, f"reviewer dispatch failed (infrastructure): {exc}")     # do not synthesize an empty review
        return
    crits = _parse_critiques(raw, r.state.round)
    r.round_critiques = crits
    residuals: list[str] = []
    for c in crits:
        _audit(r, "critiques", c)
        existing_red = (c.backing.kind is BackingKind.EXISTING_CHECK and c.backing.check_id
                        and c.backing.check_id in r.baseline.results
                        and r.baseline.results[c.backing.check_id].is_red)
        if existing_red:
            c.disposition = Disposition.MECHANICAL
            r.ledger.add(OpenIssue(id=f"oi.rev.{c.id}", round_opened=r.state.round,
                                   source=IssueSource.REVIEWER_CHECK, ref=c.backing.check_id,
                                   allowed_partitions=["code", "output", "prose"], description=c.claim))
            # NOTE: existing_check references an already-frozen check; no new check is added,
            # so the battery is NOT marked dirty (avoids a spurious rebaseline).
        else:
            c.probationary = c.backing.kind is BackingKind.TEMPLATE_VALUE
            residuals.append(c.id)

    if r.cfg.classifier_enabled:
        for cid in residuals:
            c = next(x for x in crits if x.id == cid)
            try:
                creq = _resolve_prompt(classify_mod.build_classifier_request(c, r.run))
                cat = _extract_json(_run_codex(r, creq)).get("category")
                if not cat:
                    raise ValueError("classifier returned no category")
                cls = classify_mod.merge_classification(c, cat)
                _audit(r, "classifications", cls)
                if cls.consequential:
                    c.category = cls.effective_category if cls.effective_category in CONSEQUENTIAL_CLASSES \
                        else "identification"
                else:
                    c.category = cls.effective_category
            except Exception as exc:
                # classifier unavailable -> fail safe: treat as consequential (never silently dismissable)
                print(f"[review] classifier failed for {c.id}; treating consequential: {exc}", file=sys.stderr)
                c.category = c.category if c.category in CONSEQUENTIAL_CLASSES else "identification"
    r.residual_queue = residuals
    r.state.phase = Phase.ADJUDICATE


def _phase_adjudicate(r: Run) -> bool:
    while r.residual_queue or r.adjudication:
        if r.adjudication is None:
            cid = r.residual_queue[0]
            crit = next(x for x in r.round_critiques if x.id == cid)
            consequential = crit.category in CONSEQUENTIAL_CLASSES
            if not (crit.replacement or crit.proposed_change or "").strip():
                # no comparable challenger text: a consequential critique must escalate, never be dismissed
                if consequential:
                    r.ledger.escalate(OpenIssue(
                        id=f"oi.esc.{crit.id}", round_opened=r.state.round,
                        source=IssueSource.UPHELD_RESIDUAL, ref=crit.id, locations=crit.target_locations,
                        description=crit.claim, category=crit.category))
                _record_verdict(r, Verdict(
                    critique_id=crit.id, round=r.state.round, votes=[],
                    panel_kind=PanelKind.CROSS_FAMILY if consequential else PanelKind.ALL_CODEX,
                    outcome=Outcome.ESCALATED if consequential else Outcome.DISMISSED, change_supported=False))
                r.residual_queue.pop(0)
                continue
            panel = PanelKind.CROSS_FAMILY if consequential else PanelKind.ALL_CODEX
            r.adjudication = _open_adjudication(r, crit, panel, _stable_seed(cid))

        adj = r.adjudication
        crit = next(x for x in r.round_critiques if x.id == adj["critique_id"])
        for jr in adj["judge_requests"][len(adj["votes"]):]:
            if jr["family"] == "claude":
                r.awaiting = jr
                adj["awaiting_claude"] = True
                return True                                     # AGENT-SEAM: Claude judge pause
            try:
                vote = _extract_json(_run_codex(r, jr))
                choice = vote.get("choice", "no_clear_difference")
            except Exception as exc:
                _halt(r, f"judge dispatch failed (infrastructure): {exc}")   # no fabricated vote
                return False
            adj["votes"].append({"judge": len(adj["votes"]), "family": "codex",
                                 "choice": choice, "rationale": vote.get("rationale", "")})

        reopened = _close_adjudication(r, crit, adj)
        if reopened:
            continue                                            # new cross-family panel in r.adjudication
        r.adjudication = None
        if r.residual_queue:
            r.residual_queue.pop(0)
    r.state.phase = Phase.RESOLVE
    return False


def _open_adjudication(r: Run, crit: Critique, panel: PanelKind, seed: int) -> dict:
    inc_text, chal_text = _candidate_texts(r, crit)
    evidence = _evidence_for(r, crit)
    adj_obj = blinding.build_adjudication(
        r.run, crit, inc_text, chal_text, panel, seed, evidence_text=evidence)
    reqs = [_resolve_prompt_dict(serde.to_jsonable(q)) for q in dispatch.build_judge_requests(adj_obj, r.cfg)]
    return {"critique_id": crit.id, "panel": panel.value, "adj": serde.to_jsonable(adj_obj),
            "judge_requests": reqs, "votes": [], "seed": seed}


def _close_adjudication(r: Run, crit: Critique, adj: dict) -> bool:
    adj_obj = serde.from_jsonable(Adjudication, adj["adj"])
    votes = [Vote(judge=v["judge"], family=v["family"], choice=Choice(v["choice"]),
                  rationale=v.get("rationale", "")) for v in adj["votes"]]
    outcome, change, inc_was = blinding.deblind(adj_obj, votes, r.cfg.judge_panel.supermajority)
    consequential = crit.category in CONSEQUENTIAL_CLASSES

    # hybrid escalation: a non-consequential routine split goes once to a cross-family panel
    if (not consequential and PanelKind(adj["panel"]) is PanelKind.ALL_CODEX and not change
            and any(v.choice != Choice.NO_CLEAR_DIFFERENCE for v in votes)):
        blinding.cleanup(adj_obj)
        r.adjudication = _open_adjudication(r, crit, PanelKind.CROSS_FAMILY, adj["seed"] + 1)
        return True

    final = (Outcome.UPHELD if change else Outcome.ESCALATED) if consequential \
        else (Outcome.UPHELD if change else Outcome.DISMISSED)

    res = None
    if final is Outcome.UPHELD:
        res = ResolutionCondition(mode=ResolutionMode.JUDGED, description=f"address: {crit.claim}")
        r.ledger.add(OpenIssue(id=f"oi.up.{crit.id}", round_opened=r.state.round,
                               source=IssueSource.UPHELD_RESIDUAL, ref=crit.id,
                               locations=crit.target_locations,
                               allowed_partitions=["prose", "output", "code"],
                               resolution=res, description=crit.claim))
    elif final is Outcome.ESCALATED:
        iss = OpenIssue(id=f"oi.esc.{crit.id}", round_opened=r.state.round,
                        source=IssueSource.UPHELD_RESIDUAL, ref=crit.id,
                        locations=crit.target_locations, description=crit.claim)
        iss.category = crit.category                            # carried for the escalation report
        r.ledger.escalate(iss)

    verdict = Verdict(critique_id=crit.id, round=r.state.round, panel_kind=PanelKind(adj["panel"]),
                      votes=votes, incumbent_was=inc_was, outcome=final, change_supported=change,
                      resolution=res)
    _record_verdict(r, verdict)
    blinding.cleanup(adj_obj)
    return False


def _phase_resolve(r: Run) -> None:
    raised = {(_norm_claim(c.claim), c.target_locations[0].file if c.target_locations else "")
              for c in r.round_critiques}
    for iss in list(r.ledger.open_issues()):
        if iss.source is not IssueSource.UPHELD_RESIDUAL or iss.resolution is None:
            continue
        if iss.resolution.mode is ResolutionMode.MECHANIZABLE and iss.resolution.check_id:
            res = r.baseline.results.get(iss.resolution.check_id)
            if res is not None and res.status is CheckStatus.PASS:
                r.ledger.resolve(iss.id)
        elif iss.resolution.mode is ResolutionMode.JUDGED:
            # closed when the current reviewer no longer raises the same claim+location
            key = (_norm_claim(iss.description), iss.locations[0].file if iss.locations else "")
            if key not in raised:
                r.ledger.resolve(iss.id)
    r.state.phase = Phase.FINGERPRINT


def _required_checks_pass(r: Run) -> bool:
    """True iff every check named in ``cfg.required_checks`` is present in the current
    incumbent battery AND returned PASS. The fail-closed certification gate: a run must
    not converge while the table-number crux is absent, errored, or failing."""
    for cid in (r.cfg.required_checks or []):
        res = r.baseline.results.get(cid)
        if res is None or res.status is not CheckStatus.PASS:
            return False
    return True


def _terminated(r: Run) -> bool:
    infra = [cid for cid, res in r.baseline.results.items()
             if res.status is CheckStatus.INFRASTRUCTURE_ERROR]
    if infra:                                                   # taxonomy: infra errors halt for a human
        r.state.stop_reason = StopReason.HALTED
        return True
    if r.state.stop_reason is StopReason.OSCILLATION:
        return True
    battery_clean = not any(res.is_red for res in r.baseline.results.values())
    quiet = r.ledger.is_empty_except_escalations() and not r.state.battery_dirty
    if battery_clean and quiet and _required_checks_pass(r):
        r.state.stop_reason = StopReason.CONVERGED
        return True
    if battery_clean and quiet:
        # Battery is otherwise clean with no open work, but a REQUIRED certification
        # check (default: the table-number crux) is absent or did not PASS, so the run
        # must not claim success. Stop with an explicit reason instead of the old bug
        # (silently converging) or spinning to the round cap.
        r.state.stop_reason = StopReason.CRUX_UNVERIFIED
        return True
    if r.state.round >= r.cfg.N:
        r.state.stop_reason = StopReason.ROUND_CAP
        return True
    return False


def _next_round(r: Run) -> None:
    r.state.round += 1
    if r.state.battery_dirty:
        # rebaseline the expanded battery on the incumbent before the next attempt
        r.frozen = battery.freeze(battery.discover_checks(r.cfg))
        r.baseline = r.run_battery(r.incumbent_view(), prior=r.baseline)
        r.state.baseline_green = sorted(r.baseline.green_ids)
        known = {i.ref for i in r.ledger.all_issues()}
        for cid, res in r.baseline.results.items():
            if res.is_red and cid not in known:
                r.ledger.add(OpenIssue(id=f"oi.ratchet.{r.state.round}.{cid}", round_opened=r.state.round,
                                       source=IssueSource.REVIEWER_CHECK, ref=cid, evidence=res.evidence,
                                       locations=res.locations, allowed_partitions=["code", "output", "prose"],
                                       description=res.message))
        r.state.battery_dirty = False
    r.round_critiques = []
    r.residual_queue = []
    r.adjudication = None
    r.addressed_issue_ids = []
    r.state.phase = Phase.DRAFT


# --------------------------------------------------------------------------- #
# agent seams + records
# --------------------------------------------------------------------------- #

def _resolve_prompt(req):
    """Make a request's prompt_path absolute against the skill root (cwd-independent)."""
    pp = getattr(req, "prompt_path", None)
    if pp and not Path(pp).is_absolute():
        cand = (SKILL_ROOT / pp)
        if cand.exists():
            req.prompt_path = str(cand)
    return req


def _resolve_prompt_dict(req: dict) -> dict:
    pp = req.get("prompt_path")
    if pp and not Path(pp).is_absolute():
        cand = SKILL_ROOT / pp
        if cand.exists():
            req["prompt_path"] = str(cand)
    return req


def _run_codex(r: Run, request) -> str:
    req = request if isinstance(request, dict) else serde.to_jsonable(request)
    inline = req.get("inline")
    if inline:
        # An inline payload (judge / classifier) is the CASE. When the role also
        # carries a prompt_path (its rubric + output contract — judges do), prepend
        # it so the agent has its instructions, not just the data. Without this a
        # Codex judge receives only the disputed claim and the two versions, answers
        # in prose, and the vote fails to parse. The classifier packs its own
        # instructions into ``inline`` and sets no prompt_path, so this augments
        # only the judge path and leaves the classifier unchanged.
        pp = req.get("prompt_path")
        rubric = ""
        if pp and Path(pp).is_file():
            rubric = Path(pp).read_text(encoding="utf-8", errors="replace").rstrip() + "\n\n"
        prompt = rubric + inline
    else:
        prompt = _assemble_prompt(req)
    cwd = req.get("cwd") or str(r.run.incumbent)
    return dispatch.codex_exec(prompt=prompt, cwd=cwd,
                               output_last_message=req.get("output_path"),
                               no_network=bool(req.get("no_network")))


def _assemble_prompt(req: dict) -> str:
    parts: list[str] = []
    pp = req.get("prompt_path")
    if pp and Path(pp).is_file():
        parts.append(Path(pp).read_text(encoding="utf-8", errors="replace"))
    for p in req.get("input_paths", []):
        pth = Path(p)
        if pth.is_file():
            parts.append(f"\n----- {p} -----\n" + pth.read_text(encoding="utf-8", errors="replace"))
        elif pth.is_dir():
            parts.append(f"\n[Project files are under: {p} — read them with your tools.]")
    if req.get("output_path"):
        parts.append(f"\nWrite your strict-JSON result to: {req['output_path']}")
    return "\n".join(parts)


def _candidate_texts(r: Run, crit: Critique) -> tuple[str, str]:
    """Comparable excerpts: the incumbent text around the target vs the proposed replacement."""
    inc = ""
    if crit.target_locations:
        loc = crit.target_locations[0]
        try:
            full = r.incumbent_view().read(loc.file)
        except Exception:
            full = ""
        if full and loc.line:
            lines = full.splitlines()
            i = max(0, loc.line - 1)
            inc = "\n".join(lines[max(0, i - 3): i + 4])
        else:
            inc = full[:1500]
    return inc, (crit.replacement or crit.proposed_change or "")


def _evidence_for(r: Run, crit: Critique) -> str:
    """Curated, provenance-neutral evidence packet for the blind judge.

    Gathers the NON-prose material the critique cites (table fragments, code
    excerpts, numbers-artifact values) from its target_locations, so a judge can
    verify the disputed point from the inline payload without reading files and
    without learning which version is the incumbent. Prose-partition targets are
    excluded: prose is version-specific, and the disputed manuscript passage already
    appears as the two Versions, so echoing it as "evidence" would both leak
    incumbency and add nothing. The result is bounded; blinding.build_adjudication
    strips provenance before it reaches a judge.
    """
    view = r.incumbent_view()
    classifier = workspace._PartitionClassifier(r.cfg)
    nums: Optional[dict] = None
    blocks: list[str] = []
    seen_files: set[str] = set()
    total = 0
    locs = crit.target_locations[1:] if len(crit.target_locations) > 1 else list(crit.target_locations)
    for loc in locs:
        if loc.quantity:
            if nums is None:
                try:
                    nums = view.numbers() or {}
                except Exception:
                    nums = {}
            val = _lookup_quantity(nums, loc.quantity)
            if val is not None:
                blocks.append(f"[cited value: {loc.quantity}] = {val}")
        if not loc.file:
            continue
        try:
            part = classifier.partition_of(loc.file.replace("\\", "/"))
        except Exception:
            part = "code"
        if part == "prose":          # version-specific; would leak incumbency
            continue
        if loc.file in seen_files:
            continue
        seen_files.add(loc.file)
        try:
            text = view.read(loc.file)
        except Exception:
            text = ""
        if not text.strip():
            continue
        remaining = 6000 - total
        if remaining <= 0:
            break
        excerpt = _bounded_excerpt(text, loc.line)
        if len(excerpt) > remaining:
            excerpt = excerpt[:remaining]
        label = loc.table or "cited source"
        blocks.append(f"[{label}]\n{excerpt}")
        total += len(excerpt)
    return "\n\n".join(b for b in blocks if b.strip())


def _bounded_excerpt(text: str, line: Optional[int], max_lines: int = 160, radius: int = 30) -> str:
    """Whole text when short, else a window of +-radius lines around ``line``."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text.strip()
    if line:
        i = max(0, line - 1)
        return "\n".join(lines[max(0, i - radius): i + radius + 1]).strip()
    return "\n".join(lines[:max_lines]).strip()


def _lookup_quantity(nums: dict, quantity: str) -> Any:
    """Best-effort lookup of a cited quantity in the (possibly nested) numbers artifact."""
    if not nums:
        return None
    if quantity in nums:
        return nums[quantity]
    flat: dict[str, Any] = {}

    def _fl(o: Any, p: str = "") -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                _fl(v, f"{p}.{k}" if p else str(k))
        else:
            flat[p] = o

    _fl(nums)
    if quantity in flat:
        return flat[quantity]
    qn = re.sub(r"[^a-z0-9]", "", quantity.lower())
    if len(qn) < 4:
        return None
    for k, v in flat.items():
        if re.sub(r"[^a-z0-9]", "", k.lower()).endswith(qn):
            return v
    return None


def _parse_critiques(raw: str, rnd: int) -> list[Critique]:
    try:
        data = _extract_json(raw)
    except Exception:
        return []
    items = data.get("critiques", data) if isinstance(data, dict) else data
    out: list[Critique] = []
    for i, d in enumerate(items if isinstance(items, list) else []):
        if not isinstance(d, dict):
            continue
        try:
            b = d.get("backing", {}) or {}
            out.append(Critique(
                id=d.get("id", f"r{rnd}.c{i}"), round=rnd, category=d.get("category", "other"),
                claim=d.get("claim", ""),
                target_locations=[Location(**{k: l.get(k) for k in
                                  ("file", "line", "table", "cell", "quantity")})
                                  for l in d.get("target_locations", []) if isinstance(l, dict)],
                backing=Backing(kind=BackingKind(b.get("kind", "none")), check_id=b.get("check_id"),
                                template=b.get("template"), params=b.get("params", {}) or {}),
                proposed_change=d.get("proposed_change", ""),
                replacement=d.get("replacement", "")))
        except Exception:
            continue
    return out


def _record_verdict(r: Run, v: Verdict) -> None:
    _audit(r, "verdicts", v)
    with (r.run.artifacts / "verdicts.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(serde.dumps(v).replace("\n", " ") + "\n")


def _finish(r: Run) -> None:
    _assemble_audit(r)
    try:
        from audit import write_reports
        write_reports(r.run, r.ledger, r.state, cost_mod.preflight(r.cfg))
    except Exception as exc:
        print(f"[finish] report warning: {exc}", file=sys.stderr)
    if r.out_dir:
        try:
            workspace.copy_back(r.run, r.cfg, r.out_dir)
        except Exception as exc:
            print(f"[finish] copy_back warning: {exc}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: Optional[list[str]] = None) -> None:
    p = argparse.ArgumentParser(prog="driver.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("init")
    pi.add_argument("--config", required=True)
    pi.add_argument("--out", default=None)
    pi.add_argument("--fresh", action="store_true")
    sub.add_parser("step")
    args = p.parse_args(argv)
    (cmd_init if args.cmd == "init" else cmd_step)(args)


if __name__ == "__main__":
    main()
