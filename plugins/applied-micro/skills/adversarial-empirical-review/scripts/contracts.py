"""Shared types and contracts for adversarial-empirical-review.

This module is the single source of truth for cross-module data structures and
enumerations. Every other module imports its types from here so that parallel
implementation work stays interface-compatible. It has NO dependencies beyond the
standard library and MUST NOT import any sibling module (avoid import cycles).

Layout / import convention (cwd is `scripts/`):
    from contracts import CheckResult, CheckStatus, Config, ...
    from checks_builtin import consistency, bounds, reproduction

See docs/CONTRACTS.md for each module's public function/class signatures.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #

class CheckStatus(str, enum.Enum):
    """Outcome of running one check.

    PASS                  -> the property holds.
    FAIL                  -> a substantive empirical violation (a real red).
    CHECK_ERROR           -> the check could not evaluate (e.g. parse failure).
                             Never counted as a substantive red; advisory. If a
                             previously-green check now errors, promotion is blocked.
    INFRASTRUCTURE_ERROR  -> environment/tooling failure (missing license, timeout,
                             crash). Retried, then halts for a human. Never substantive.
    """
    PASS = "pass"
    FAIL = "fail"
    CHECK_ERROR = "check_error"
    INFRASTRUCTURE_ERROR = "infrastructure_error"


class Tier(str, enum.Enum):
    STATIC = "static"
    REEXEC = "reexec"


class BackingKind(str, enum.Enum):
    """How a reviewer critique is mechanized (or not).

    EXISTING_CHECK         -> references an already-enabled catalog/project check. Trusted.
    TEMPLATE_SELFVALIDATING -> instantiates an internal-invariant template (e.g. t = coef/SE)
                              with no externally supplied value claim. Trusted; ratchets.
    TEMPLATE_VALUE         -> a template asserting a reviewer-supplied expected value.
                              PROBATIONARY: handled as a residual, never auto-trusted.
    NONE                   -> not mechanizable; a pure residual.
    """
    EXISTING_CHECK = "existing_check"
    TEMPLATE_SELFVALIDATING = "template_selfvalidating"
    TEMPLATE_VALUE = "template_value"
    NONE = "none"


class IssueSource(str, enum.Enum):
    BASELINE_RED = "baseline_red"
    REGRESSION = "regression"
    REVIEWER_CHECK = "reviewer_check"
    PROBATIONARY_CHECK = "probationary_check"
    UPHELD_RESIDUAL = "upheld_residual"


class IssueStatus(str, enum.Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    STUCK = "stuck"
    DISPUTED = "disputed"


class Disposition(str, enum.Enum):
    PENDING = "pending"
    MECHANICAL = "mechanical"
    UPHELD = "upheld"
    DISMISSED = "dismissed"
    ESCALATED = "escalated"


class PanelKind(str, enum.Enum):
    ALL_CODEX = "all_codex"
    CROSS_FAMILY = "cross_family"


class Choice(str, enum.Enum):
    VERSION_1 = "version_1"
    VERSION_2 = "version_2"
    NO_CLEAR_DIFFERENCE = "no_clear_difference"


class Outcome(str, enum.Enum):
    UPHELD = "upheld"
    DISMISSED = "dismissed"
    ESCALATED = "escalated"


class ResolutionMode(str, enum.Enum):
    MECHANIZABLE = "mechanizable"   # closed by a promoted check going green
    JUDGED = "judged"               # closed by a fresh blind panel confirming the edit


class Phase(str, enum.Enum):
    """Driver phases. The state machine advances through these deterministically."""
    SETUP = "setup"
    DRAFT = "draft"
    BATTERY = "battery"
    REVIEW = "review"
    ADJUDICATE = "adjudicate"
    RESOLVE = "resolve"
    FINGERPRINT = "fingerprint"
    TERMINATE = "terminate"
    DONE = "done"


class StopReason(str, enum.Enum):
    CONVERGED = "converged"          # battery green, ledger empty except escalations
    OSCILLATION = "oscillation"      # full-state fingerprint recurred
    ROUND_CAP = "round_cap"          # r == N
    BUDGET = "budget"                # wall-clock / token budget exhausted
    HALTED = "halted"                # infrastructure error requiring a human
    CRUX_UNVERIFIED = "crux_unverified"  # a required certification check never PASSed


#: Critique categories that may never be dismissed by a panel (only upheld or escalated).
CONSEQUENTIAL_CLASSES: frozenset[str] = frozenset(
    {"identification", "specification", "causal_overclaim"}
)


# --------------------------------------------------------------------------- #
# Leaf value types
# --------------------------------------------------------------------------- #

@dataclass
class Location:
    """A pointer into the artifact. Any subset of fields may be populated."""
    file: str
    line: Optional[int] = None
    table: Optional[str] = None
    cell: Optional[str] = None          # e.g. "r3c2"
    quantity: Optional[str] = None      # e.g. "coef_x"


@dataclass
class Evidence:
    """Machine-readable justification for a check result or critique."""
    quantity: Optional[str] = None
    expected: Optional[str] = None
    found: Optional[str] = None
    extra: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Battery / checks
# --------------------------------------------------------------------------- #

@dataclass
class CheckResult:
    check_id: str
    tier: Tier
    status: CheckStatus
    evidence: Optional[Evidence] = None
    locations: list[Location] = field(default_factory=list)
    confidence: float = 1.0             # < 1.0 for best-effort parse-based checks
    message: str = ""

    @property
    def is_red(self) -> bool:
        """A substantive red that blocks promotion. CHECK_ERROR is NOT substantive."""
        return self.status is CheckStatus.FAIL

    def failure_key(self) -> tuple:
        """Stable identity of a single failure instance, for failure-set comparison."""
        locs = tuple(
            (l.file, l.line, l.table, l.cell, l.quantity) for l in self.locations
        )
        ev = (self.evidence.quantity, self.evidence.expected, self.evidence.found) \
            if self.evidence else ()
        return (self.check_id, locs, ev)


@dataclass
class CheckSpec:
    """A registered check. `run` is resolved at load time for callable checks."""
    id: str
    tier: Tier
    kind: str                           # "python" | "command" | "template:<name>"
    params: dict[str, Any] = field(default_factory=dict)
    source: str = "builtin"             # builtin | project | reviewer
    probationary: bool = False
    definition_digest: str = ""         # hash of the check definition (for fingerprint/freeze)
    run: Optional[Callable[["ArtifactView", "Config"], CheckResult]] = None


@dataclass
class BatteryResult:
    """The outcome of running the frozen battery once on a candidate artifact."""
    results: dict[str, CheckResult] = field(default_factory=dict)

    @property
    def green_ids(self) -> set[str]:
        return {cid for cid, r in self.results.items()
                if r.status is CheckStatus.PASS}

    @property
    def red_ids(self) -> set[str]:
        return {cid for cid, r in self.results.items() if r.is_red}

    @property
    def errored_ids(self) -> set[str]:
        return {cid for cid, r in self.results.items()
                if r.status in (CheckStatus.CHECK_ERROR,
                                CheckStatus.INFRASTRUCTURE_ERROR)}

    def failure_set(self, check_id: str) -> set[tuple]:
        r = self.results.get(check_id)
        return {r.failure_key()} if (r and r.is_red) else set()


@dataclass
class GateOutcome:
    """Result of the failure-set regression gate."""
    promoted: bool
    regressed_green: list[str] = field(default_factory=list)   # green -> red
    regressed_error: list[str] = field(default_factory=list)   # green -> check_error
    worsened_red: list[str] = field(default_factory=list)      # red gained new failures
    resolved_issue_ids: list[str] = field(default_factory=list)
    reason: str = ""


# --------------------------------------------------------------------------- #
# Critiques / adjudication
# --------------------------------------------------------------------------- #

@dataclass
class Backing:
    kind: BackingKind
    check_id: Optional[str] = None
    template: Optional[str] = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Rebuttal:
    filed: bool = False
    text: str = ""
    ruling: Optional[str] = None        # "sustained" | "reversed"


@dataclass
class ResolutionCondition:
    mode: ResolutionMode
    check_id: Optional[str] = None          # for MECHANIZABLE
    readjudication_id: Optional[str] = None  # for JUDGED
    description: str = ""


@dataclass
class Critique:
    id: str                              # e.g. "r3.c2"
    round: int
    category: str
    claim: str
    target_locations: list[Location] = field(default_factory=list)
    backing: Backing = field(default_factory=lambda: Backing(BackingKind.NONE))
    proposed_change: str = ""
    replacement: str = ""               # full replacement snippet for the target (comparable to the incumbent excerpt)
    disposition: Disposition = Disposition.PENDING
    probationary: bool = False
    dispute: Optional[str] = None        # drafter's dispute text, if any
    adjudication: Optional[str] = None   # verdict id
    rebuttal: Rebuttal = field(default_factory=Rebuttal)
    resolution: Optional[ResolutionCondition] = None

    @property
    def reviewer_consequential(self) -> bool:
        return self.category in CONSEQUENTIAL_CLASSES


@dataclass
class Classification:
    """Independent re-derivation of a residual's category (guards the gate)."""
    critique_id: str
    reviewer_category: str
    classifier_category: str
    effective_category: str              # escalated-on-disagreement
    consequential: bool


@dataclass
class Vote:
    judge: int
    family: str                          # "codex" | "claude"
    choice: Choice
    rationale: str = ""


@dataclass
class Verdict:
    critique_id: str
    round: int
    panel_kind: PanelKind
    votes: list[Vote] = field(default_factory=list)
    incumbent_was: Optional[Choice] = None   # recorded post hoc; never shown to a judge
    outcome: Outcome = Outcome.DISMISSED
    change_supported: bool = False
    resolution: Optional[ResolutionCondition] = None
    rebuttal_ruling: Optional[str] = None


# --------------------------------------------------------------------------- #
# Open-issue ledger
# --------------------------------------------------------------------------- #

@dataclass
class OpenIssue:
    id: str
    round_opened: int
    source: IssueSource
    ref: str                             # check_id or critique_id
    status: IssueStatus = IssueStatus.OPEN
    evidence: Optional[Evidence] = None
    locations: list[Location] = field(default_factory=list)
    allowed_partitions: list[str] = field(default_factory=list)
    resolution: Optional[ResolutionCondition] = None
    description: str = ""
    category: str = ""                  # effective (classifier-confirmed) category, for the escalation report


# --------------------------------------------------------------------------- #
# Agentic dispatch requests (orchestrator fulfils these; harness builds them)
# --------------------------------------------------------------------------- #

@dataclass
class AgentRequest:
    """A typed request the Python driver hands to the orchestrator, which performs
    the actual Agent-tool / Codex dispatch and returns the structured result.

    role        : "drafter" | "reviewer" | "classifier" | "judge"
    family      : "claude"  | "codex"
    prompt_path : file the agent should read for full instructions
    input_paths : files the agent reads (agentic dispatch; no content packed inline
                  except for judges, whose payload is fully inline for blinding)
    output_path : where the agent must write its structured JSON result
    inline      : fully-inline payload (judges only), or None
    no_network  : judges run with network denied
    cwd         : working directory for the agent/subprocess (isolated for judges)
    """
    role: str
    family: str
    prompt_path: Optional[str] = None
    input_paths: list[str] = field(default_factory=list)
    output_path: Optional[str] = None
    inline: Optional[str] = None
    no_network: bool = False
    cwd: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Adjudication:
    """A blinded comparison prepared for the panel. The mapping is sealed on disk
    OUTSIDE any judge-reachable path; only `dir` is shown to judges."""
    critique_id: str
    dir: str                             # isolated dir containing only the inline payload
    inline_payload: str                  # disputed claim + version_1 / version_2
    sealed_mapping_path: str             # private: version_1/2 -> incumbent/challenger
    panel_kind: PanelKind


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

@dataclass
class Partitions:
    code: list[str] = field(default_factory=list)
    snapshot: list[str] = field(default_factory=list)
    output: list[str] = field(default_factory=list)
    prose: list[str] = field(default_factory=list)
    # Raw inputs (the original, pre-cleaning data). Read-only to every agent,
    # provenance-hashed, and the starting point of from-raw re-execution when
    # ``Config.snapshot_from_raw`` is true.
    raw: list[str] = field(default_factory=list)


@dataclass
class JudgePanelCfg:
    routine: PanelKind = PanelKind.ALL_CODEX
    escalate_to: PanelKind = PanelKind.CROSS_FAMILY
    size: int = 3
    supermajority: int = 2


@dataclass
class Tolerance:
    display_precision: bool = True
    relative: float = 1e-6


@dataclass
class Budget:
    wall_clock_min: Optional[int] = None
    preflight: bool = True


@dataclass
class Config:
    project_root: str
    manuscript: str
    tables_dir: str
    numbers_artifact: Optional[str] = None
    partitions: Partitions = field(default_factory=Partitions)
    protected_paths: list[str] = field(default_factory=list)
    rebuild_command: Optional[str] = None
    rebuild_target: Optional[dict[str, Any]] = None
    rebuild_working_dir: str = "."
    determinism: dict[str, Any] = field(default_factory=dict)
    tolerance: Tolerance = field(default_factory=Tolerance)
    checks_dir: str = "checks/"
    builtin: dict[str, dict[str, Any]] = field(default_factory=dict)
    N: int = 6
    max_drafter_retries: int = 3
    diff_budget_lines: int = 200
    judge_panel: JudgePanelCfg = field(default_factory=JudgePanelCfg)
    classifier_enabled: bool = True
    escalation_classes: list[str] = field(default_factory=lambda: list(CONSEQUENTIAL_CLASSES))
    # Checks that MUST be present in the battery and PASS for a run to report
    # convergence (the fail-closed certification gate). Default: the table-number crux.
    # Set to [] to disable the gate.
    required_checks: list[str] = field(
        default_factory=lambda: ["builtin.table_source_agreement"])
    budget: Budget = field(default_factory=Budget)
    snapshot_from_raw: bool = False
    # From-raw re-execution (active when ``snapshot_from_raw`` is true): the
    # command that runs the FULL pipeline raw inputs -> cleaned data -> analysis
    # -> numbers artifact -> table fragments, inside an isolated copy whose
    # committed snapshot/output files have been deleted first.
    raw_rebuild_command: Optional[str] = None
    raw_rebuild_argv: Optional[list[str]] = None        # exact argv; wins over command
    raw_rebuild_working_dir: str = "."
    raw_rebuild_timeout: Optional[int] = None           # seconds; None = default
    raw: dict[str, Any] = field(default_factory=dict)   # original parsed config

    def abs_path(self, rel: str) -> Path:
        return (Path(self.project_root) / rel).resolve()


# --------------------------------------------------------------------------- #
# Run paths / driver state
# --------------------------------------------------------------------------- #

@dataclass
class RunPaths:
    run_root: Path                       # local temp, off Dropbox
    incumbent: Path
    candidate: Path
    sealed: Path                         # orchestrator-private (mappings); never judge-reachable
    artifacts: Path                      # audit / progress / reports
    judge_scratch: Path                  # throwaway isolated dirs for judges


class ArtifactView:
    """Read-only-ish view of an artifact tree handed to checks. Implemented in
    workspace.py; declared here only as a forward type for CheckSpec.run."""
    root: Path
    config: "Config"


@dataclass
class DriverState:
    """Serialized to progress.json after every transition (atomic write)."""
    phase: Phase = Phase.SETUP
    round: int = 0
    battery_dirty: bool = False
    baseline_green: list[str] = field(default_factory=list)
    fingerprints: list[str] = field(default_factory=list)
    stop_reason: Optional[StopReason] = None
    open_issue_ids: list[str] = field(default_factory=list)
    escalation_ids: list[str] = field(default_factory=list)
