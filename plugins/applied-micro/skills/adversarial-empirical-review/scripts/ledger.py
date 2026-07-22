"""Open-issue ledger for adversarial-empirical-review.

Tracks the drafter-facing open issues and the human-facing escalation queue. Drafter
issues with a blocking status (OPEN, DISPUTED) prevent convergence; escalations and
stuck/resolved issues do not. Serializable for checkpoint/resume.

Depends only on `contracts`.
"""

from __future__ import annotations

import dataclasses
import enum
import json
from pathlib import Path
from typing import Optional

from contracts import (
    Evidence,
    IssueSource,
    IssueStatus,
    Location,
    OpenIssue,
    ResolutionCondition,
    ResolutionMode,
)

#: Statuses that block convergence (the drafter still owes work).
_BLOCKING = (IssueStatus.OPEN, IssueStatus.DISPUTED)


# --------------------------------------------------------------------------- #
# (de)serialization for OpenIssue
# --------------------------------------------------------------------------- #

def _jsonable(obj):
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    return obj


def _location_from(d: dict) -> Location:
    return Location(**{k: d.get(k) for k in ("file", "line", "table", "cell", "quantity")})


def _evidence_from(d: Optional[dict]) -> Optional[Evidence]:
    if not d:
        return None
    return Evidence(
        quantity=d.get("quantity"),
        expected=d.get("expected"),
        found=d.get("found"),
        extra=d.get("extra", {}) or {},
    )


def _resolution_from(d: Optional[dict]) -> Optional[ResolutionCondition]:
    if not d:
        return None
    return ResolutionCondition(
        mode=ResolutionMode(d["mode"]),
        check_id=d.get("check_id"),
        readjudication_id=d.get("readjudication_id"),
        description=d.get("description", ""),
    )


def issue_from_dict(d: dict) -> OpenIssue:
    return OpenIssue(
        id=d["id"],
        round_opened=d["round_opened"],
        source=IssueSource(d["source"]),
        ref=d["ref"],
        status=IssueStatus(d.get("status", "open")),
        evidence=_evidence_from(d.get("evidence")),
        locations=[_location_from(x) for x in d.get("locations", [])],
        allowed_partitions=list(d.get("allowed_partitions", [])),
        resolution=_resolution_from(d.get("resolution")),
        description=d.get("description", ""),
        category=d.get("category", ""),
    )


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #

class OpenIssueLedger:
    """Drafter-facing issues plus a separate human escalation queue."""

    def __init__(self) -> None:
        self._issues: dict[str, OpenIssue] = {}
        self._escalations: dict[str, OpenIssue] = {}

    # -- mutation ----------------------------------------------------------- #
    def add(self, issue: OpenIssue) -> OpenIssue:
        """Add or replace a drafter-facing open issue."""
        self._issues[issue.id] = issue
        return issue

    def escalate(self, issue: OpenIssue) -> OpenIssue:
        """Route an issue to the human queue (does not block convergence)."""
        issue.status = IssueStatus.OPEN  # 'open' for the human, but tracked separately
        self._escalations[issue.id] = issue
        self._issues.pop(issue.id, None)
        return issue

    def _set_status(self, issue_id: str, status: IssueStatus) -> None:
        if issue_id in self._issues:
            self._issues[issue_id].status = status

    def resolve(self, issue_id: str) -> None:
        self._set_status(issue_id, IssueStatus.RESOLVED)

    def mark_stuck(self, issue_id: str) -> None:
        self._set_status(issue_id, IssueStatus.STUCK)

    def mark_disputed(self, issue_id: str) -> None:
        self._set_status(issue_id, IssueStatus.DISPUTED)

    # -- queries ------------------------------------------------------------ #
    def get(self, issue_id: str) -> Optional[OpenIssue]:
        return self._issues.get(issue_id) or self._escalations.get(issue_id)

    def all_issues(self) -> list[OpenIssue]:
        return list(self._issues.values())

    def open_issues(self) -> list[OpenIssue]:
        """Drafter-facing issues the drafter must still act on."""
        return [i for i in self._issues.values() if i.status in _BLOCKING]

    def escalations(self) -> list[OpenIssue]:
        return list(self._escalations.values())

    def stuck(self) -> list[OpenIssue]:
        return [i for i in self._issues.values() if i.status is IssueStatus.STUCK]

    def is_empty_except_escalations(self) -> bool:
        """True when no drafter-facing issue is still blocking (escalations/stuck/resolved aside)."""
        return not any(i.status in _BLOCKING for i in self._issues.values())

    # -- persistence -------------------------------------------------------- #
    def to_json(self) -> str:
        return json.dumps(
            {
                "issues": [_jsonable(i) for i in self._issues.values()],
                "escalations": [_jsonable(i) for i in self._escalations.values()],
            },
            indent=2,
        )

    @classmethod
    def from_json(cls, s: str) -> "OpenIssueLedger":
        data = json.loads(s)
        led = cls()
        for d in data.get("issues", []):
            led._issues[d["id"]] = issue_from_dict(d)
        for d in data.get("escalations", []):
            led._escalations[d["id"]] = issue_from_dict(d)
        return led

    def save(self, path: Path | str) -> None:
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> "OpenIssueLedger":
        return cls.from_json(Path(path).read_text(encoding="utf-8"))
