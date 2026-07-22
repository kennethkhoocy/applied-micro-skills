"""Inline-blind adjudication: payload build, randomize, sealed mapping, deblind.

This module prepares the blinded comparison handed to a judge panel and tallies
the panel's votes after the fact. The design follows spec §6 ("Judge isolation
threat model"):

* The judge sees only the disputed claim and two versions, presented INLINE as
  "Version 1" / "Version 2". No file read is required to vote.
* The assignment of incumbent/challenger to Version 1 / Version 2 is randomized
  with a *seeded* RNG (``random.Random(seed)``) so a resumed run reconstructs the
  exact same blinding deterministically.
* Before the versions are written, provenance is stripped from each version's
  text — LaTeX comments, VCS hashes, timestamps, and filename / path hints —
  so a judge cannot infer which side is the incumbent from incidental metadata.
* The version -> incumbent/challenger mapping is sealed as JSON under
  ``run.sealed`` (orchestrator-private), NEVER under ``run.judge_scratch`` where a
  judge's working directory is rooted. ``cleanup`` later removes only the
  judge_scratch payload directory; the sealed mapping is retained for the audit.

Deblinding applies the incumbent-preserving rules of spec §4/§6:

* A vote for the CHALLENGER version counts toward *change*.
* A ``NO_CLEAR_DIFFERENCE`` vote, and any vote for the incumbent version, count
  toward *keeping the incumbent*.
* ``change_supported`` is true only when challenger votes reach the supermajority
  threshold; otherwise the incumbent is kept.

The caller (the driver) is responsible for overriding the returned ``Outcome`` to
``ESCALATED`` when the critique is consequential or when no supermajority was
reached on a routine panel, per the §4 contract. This module returns
``UPHELD`` / ``DISMISSED`` purely on the vote tally.
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path

from contracts import (
    Adjudication,
    Choice,
    Critique,
    Outcome,
    PanelKind,
    RunPaths,
    Vote,
)

# Sentinel role labels used inside the sealed mapping.
_INCUMBENT = "incumbent"
_CHALLENGER = "challenger"


# --------------------------------------------------------------------------- #
# Provenance stripping
# --------------------------------------------------------------------------- #

# A LaTeX comment runs from an UNESCAPED percent sign to end of line. We must not
# strip an escaped ``\%`` (a literal percent in the rendered text). The pattern
# below matches a ``%`` that is not preceded by a backslash, then everything to
# the newline. Using a negative lookbehind keeps ``\%`` intact.
_LATEX_COMMENT = re.compile(r"(?<!\\)%.*?$", re.MULTILINE)

# Full-line VCS / provenance annotation markers: "% commit: <hash>",
# "Revision: abcdef0", "git: <sha>". The keyword must sit in a LINE-LABEL position
# (line start, after only optional whitespace and an optional comment marker such
# as %, #, //, or --) so substantive prose that merely mentions a word like "hash"
# or "rev" mid-sentence is preserved. A hex hash must follow the label.
_LINE_LABEL = r"^[ \t]*(?:%+|\#+|//+|--+)?[ \t]*"
_VCS_HASH = re.compile(
    r"(?im)" + _LINE_LABEL +
    r"(?:commit|revision|rev|sha|git|changeset|hash)\b"
    r"[ \t]*[:#=]?[ \t]*[0-9a-f]{7,40}\b.*$"
)
# A bare git-style hash token embedded anywhere (e.g. "@a1b2c3d4e5f6...").
_BARE_HASH = re.compile(r"\b[0-9a-f]{40}\b|(?<![0-9a-f])[0-9a-f]{12}(?![0-9a-f])")

# ISO-8601 timestamps and common date/time stamps.
_TIMESTAMP = re.compile(
    r"""(?ix)
    \b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b
    |
    \b\d{2}:\d{2}:\d{2}\b
    |
    \b\d{4}/\d{2}/\d{2}\b
    """
)
# "% Generated on ...", "Last modified: ...", "Timestamp: ..." annotation lines.
# Keyword must be in a line-label position so prose like "We modified the
# estimator: ..." is not deleted; a real timestamp inside such prose is still
# scrubbed by the token-level _TIMESTAMP pattern.
_TIMESTAMP_LINE = re.compile(
    r"(?im)" + _LINE_LABEL +
    r"(?:generated(?:\s+on)?|last\s+modified|date\s+modified|created(?:\s+on)?|"
    r"timestamp|datestamp)\b[ \t]*[:=].*$"
)

# Filename / path hints: anything that looks like a path with a slash and an
# extension, or a bare "<name>.<ext>" token for common source/output extensions.
_PATH_HINT = re.compile(
    r"""(?ix)
    (?:[A-Za-z]:)?            # optional drive letter
    (?:[\\/][\w.\-]+){1,}     # one or more path segments
    \.[A-Za-z0-9]{1,6}\b      # a file extension
    """
)
_FILENAME_TOKEN = re.compile(
    r"(?i)\b[\w\-]+\.(?:tex|py|do|dta|csv|parquet|pkl|json|log|sty|cls|bib|R|ipynb)\b"
)
# Source/path annotation lines, e.g. "% source: paper/tables/t1.tex". Anchored to
# a line-label position so a substantive sentence such as "Our data source:
# Compustat" is preserved; any actual path in such a line is still removed by the
# token-level _PATH_HINT / _FILENAME_TOKEN strippers.
_SOURCE_LINE = re.compile(
    r"(?im)" + _LINE_LABEL +
    r"(?:source\s*file|sourcefile|file\s*name|filename|file\s*path|filepath|"
    r"input\s*file|generated\s*from|produced\s*by)\b[ \t]*[:=].*$"
)


def _strip_provenance(text: str) -> str:
    """Remove provenance that could deblind a version for a judge.

    Strips, in order: VCS/timestamp/source annotation LINES (whole-line removal
    so the leftover label does not survive), then ISO timestamps, bare hashes,
    path/filename tokens, and finally LaTeX comments. Whitespace is normalized so
    the two versions cannot be told apart by stray blank lines left behind.
    """
    if text is None:
        return ""
    s = text
    # Whole-line annotation removal first (these lines often *contain* a comment
    # marker, a colon, and the sensitive value together).
    s = _VCS_HASH.sub("", s)
    s = _TIMESTAMP_LINE.sub("", s)
    s = _SOURCE_LINE.sub("", s)
    # Token-level scrubbing.
    s = _TIMESTAMP.sub("", s)
    s = _BARE_HASH.sub("", s)
    s = _PATH_HINT.sub("", s)
    s = _FILENAME_TOKEN.sub("", s)
    # LaTeX comments last: removing a comment may expose a trailing newline only,
    # which the normalization below collapses.
    s = _LATEX_COMMENT.sub("", s)
    # Normalize: drop trailing whitespace per line, collapse runs of >1 blank
    # line to a single blank line, strip leading/trailing blank lines.
    lines = [ln.rstrip() for ln in s.splitlines()]
    out: list[str] = []
    blank_run = 0
    for ln in lines:
        if ln.strip() == "":
            blank_run += 1
            if blank_run <= 1:
                out.append("")
        else:
            blank_run = 0
            out.append(ln)
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Payload assembly
# --------------------------------------------------------------------------- #

def _render_payload(
    claim: str, version_1: str, version_2: str, evidence: str = ""
) -> str:
    """The exact inline text shown to a judge.

    Contains the disputed claim, an optional shared *reference evidence* block (the
    non-prose material the claim cites — table cells, code, numbers — identical for
    both versions and provenance-stripped, so it carries no incumbency signal), and
    the two (provenance-stripped) versions under neutral "Version 1" / "Version 2"
    headers. No incumbent/challenger label, no filename, no provenance. When
    ``evidence`` is empty the output is byte-identical to the prior claim+versions
    form, so the evidence packet is purely additive.
    """
    claim_block = (claim or "").strip()
    parts = ["Disputed claim:", claim_block, ""]
    if evidence and evidence.strip():
        parts += [
            "Reference evidence (shared context the claim cites — e.g. the table "
            "cells or values in question. It is identical for both versions, "
            "carries no indication of which version is the existing text, and is "
            "provided so you can verify the disputed point):",
            evidence.strip(),
            "",
        ]
    parts += ["Version 1:", version_1, "", "Version 2:", version_2]
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def build_adjudication(
    run: RunPaths,
    critique: Critique,
    incumbent_text: str,
    challenger_text: str,
    panel_kind: PanelKind,
    seed: int,
    evidence_text: str = "",
) -> Adjudication:
    """Prepare a blinded comparison for the panel.

    The incumbent and challenger texts are provenance-stripped, then assigned to
    Version 1 / Version 2 by a seeded RNG (deterministic for resume). One inline
    payload file is written into a fresh directory under ``run.judge_scratch``,
    containing ONLY the disputed claim and the two versions. The version ->
    role mapping is sealed as JSON under ``run.sealed`` (never under
    judge_scratch).

    Returns an ``Adjudication`` whose ``inline_payload`` is the payload text and
    whose ``dir`` is the throwaway directory holding the payload file.
    """
    rng = __import__("random").Random(seed)

    inc_clean = _strip_provenance(incumbent_text)
    chal_clean = _strip_provenance(challenger_text)
    # The evidence packet is shared context (not version-specific), so it is
    # provenance-stripped once and rendered between the claim and the two versions.
    evidence_clean = _strip_provenance(evidence_text) if evidence_text else ""

    # Seeded coin flip: True -> incumbent is Version 1; False -> challenger is V1.
    incumbent_is_v1 = rng.random() < 0.5
    if incumbent_is_v1:
        version_1, version_2 = inc_clean, chal_clean
        v1_role, v2_role = _INCUMBENT, _CHALLENGER
    else:
        version_1, version_2 = chal_clean, inc_clean
        v1_role, v2_role = _CHALLENGER, _INCUMBENT

    payload = _render_payload(critique.claim, version_1, version_2, evidence_clean)

    # Fresh isolated dir under judge_scratch for the inline payload. Deterministic
    # name from the critique id + seed so a resume targets the same directory.
    scratch_root = Path(run.judge_scratch)
    scratch_root.mkdir(parents=True, exist_ok=True)
    safe_cid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(critique.id))
    adj_dir = scratch_root / f"adj_{safe_cid}_{seed}"
    # Re-randomizable on retry: clear any stale payload from a prior crashed try.
    if adj_dir.exists():
        shutil.rmtree(adj_dir, ignore_errors=True)
    adj_dir.mkdir(parents=True, exist_ok=True)
    payload_path = adj_dir / "payload.txt"
    payload_path.write_text(payload, encoding="utf-8")

    # Seal the mapping under run.sealed (orchestrator-private). NEVER under
    # judge_scratch. The write is atomic (temp + replace) so a crash mid-write
    # cannot leave a half-written mapping.
    sealed_root = Path(run.sealed)
    sealed_root.mkdir(parents=True, exist_ok=True)
    sealed_path = sealed_root / f"mapping_{safe_cid}_{seed}.json"
    mapping = {
        "critique_id": str(critique.id),
        "seed": seed,
        "panel_kind": panel_kind.value,
        "incumbent_is_v1": incumbent_is_v1,
        "version_1": v1_role,
        "version_2": v2_role,
    }
    tmp_path = sealed_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
    tmp_path.replace(sealed_path)

    return Adjudication(
        critique_id=str(critique.id),
        dir=str(adj_dir),
        inline_payload=payload,
        sealed_mapping_path=str(sealed_path),
        panel_kind=panel_kind,
    )


def _read_mapping(adj: Adjudication) -> dict:
    return json.loads(Path(adj.sealed_mapping_path).read_text(encoding="utf-8"))


def deblind(
    adj: Adjudication,
    votes: list[Vote],
    supermajority: int,
) -> tuple[Outcome, bool, Choice]:
    """Tally panel votes against the sealed mapping.

    Counting rule (spec §4/§6):
      * a vote for the CHALLENGER version counts toward change;
      * a ``NO_CLEAR_DIFFERENCE`` vote, or a vote for the incumbent version,
        counts toward keeping the incumbent.

    ``change_supported = challenger_votes >= supermajority``. If the change is
    supported the outcome is ``UPHELD`` (the challenger edit prevails); otherwise
    ``DISMISSED`` and the incumbent is kept. The caller overrides ``DISMISSED`` to
    ``ESCALATED`` for consequential critiques or a no-supermajority routine panel.

    Returns ``(outcome, change_supported, incumbent_was)`` where ``incumbent_was``
    is the ``Choice`` (Version 1 or Version 2) that mapped to the incumbent —
    recorded post hoc for the audit, never shown to a judge.
    """
    mapping = _read_mapping(adj)
    incumbent_is_v1 = bool(mapping["incumbent_is_v1"])
    incumbent_choice = Choice.VERSION_1 if incumbent_is_v1 else Choice.VERSION_2
    challenger_choice = Choice.VERSION_2 if incumbent_is_v1 else Choice.VERSION_1

    challenger_votes = 0
    for v in votes:
        if v.choice is challenger_choice:
            challenger_votes += 1
        # incumbent-choice votes and NO_CLEAR_DIFFERENCE both keep the incumbent;
        # they are not counted toward change.

    change_supported = challenger_votes >= supermajority
    outcome = Outcome.UPHELD if change_supported else Outcome.DISMISSED
    return outcome, change_supported, incumbent_choice


def cleanup(adj: Adjudication) -> None:
    """Remove the judge_scratch payload directory; KEEP the sealed mapping.

    The sealed mapping is retained so the post-hoc audit can reconstruct which
    version was the incumbent. Only the throwaway payload directory under
    judge_scratch is deleted.
    """
    try:
        shutil.rmtree(adj.dir, ignore_errors=True)
    except Exception:
        # Cleanup is best-effort; never raise out of teardown.
        pass
