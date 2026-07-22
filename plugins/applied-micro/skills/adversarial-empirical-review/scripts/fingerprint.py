"""Full-state fingerprint for oscillation detection.

Codex review finding #5: hashing only the artifact mislabels a grown battery or a
changed issue-set as a loop, and vice versa. The fingerprint therefore covers the
artifact partitions, the snapshot provenance, the frozen battery (ids + definition
digests), and the open-issue ledger. Recurrence of the full tuple is true oscillation.

Depends only on `contracts` (and duck-typed ArtifactView / ledger).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

#: Partitions whose content participates in the artifact hash (snapshot is hashed via provenance).
_ARTIFACT_PARTITIONS = ("code", "output", "prose")


def _norm(text: str) -> str:
    """Normalize so cosmetic noise neither masks recurrence nor manufactures a difference."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [ln.rstrip() for ln in lines]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def _hash_artifact(view) -> str:
    h = hashlib.sha256()
    root = Path(view.root)
    entries: list[tuple[str, str]] = []
    for part in _ARTIFACT_PARTITIONS:
        try:
            files = view.files(part)
        except Exception:
            files = []
        for f in files:
            f = Path(f)
            try:
                rel = f.relative_to(root).as_posix()
            except ValueError:
                rel = f.name
            try:
                content = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
            entries.append((rel, _norm(content)))
    for rel, content in sorted(set(entries)):
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(content.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def _hash_battery(frozen_checks) -> str:
    h = hashlib.sha256()
    for spec in sorted(frozen_checks, key=lambda s: s.id):
        h.update(spec.id.encode("utf-8"))
        h.update(b"\x00")
        h.update((spec.definition_digest or "").encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def _hash_ledger(ledger) -> str:
    h = hashlib.sha256()
    records: list[tuple[str, str, str, str]] = []
    try:
        for i in ledger.all_issues():
            records.append((i.id, i.status.value, i.source.value, i.ref))
    except Exception:
        pass
    try:
        for i in ledger.escalations():
            records.append((i.id, "escalated", i.source.value, i.ref))
    except Exception:
        pass
    for rec in sorted(set(records)):
        h.update("|".join(rec).encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def state_fingerprint(view, snapshot_prov: str, frozen_checks, ledger) -> str:
    """SHA-256 over (artifact ⊕ snapshot provenance ⊕ frozen battery ⊕ ledger)."""
    h = hashlib.sha256()
    h.update(b"artifact:")
    h.update(_hash_artifact(view).encode("utf-8"))
    h.update(b"snapshot:")
    h.update((snapshot_prov or "").encode("utf-8"))
    h.update(b"battery:")
    h.update(_hash_battery(frozen_checks).encode("utf-8"))
    h.update(b"ledger:")
    h.update(_hash_ledger(ledger).encode("utf-8"))
    return h.hexdigest()
