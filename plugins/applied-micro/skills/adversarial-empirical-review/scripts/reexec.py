"""Re-execution subsystem for adversarial-empirical-review.

This module decides WHEN re-execution is required (the fail-safe partition
rule), hashes the snapshot for provenance, and performs the deterministic
rebuild-and-compare that produces the three reproduction checks. See
docs/2026-06-08-adversarial-empirical-review-design.md §5 ("The battery
model" — two tiers, fail-safe trigger, determinism controls, snapshot
provenance) and docs/CONTRACTS.md (``reexec.py`` section).

Flat imports (cwd is ``scripts/``)::

    from contracts import Config, CheckResult, CheckStatus, Tier, Evidence
    import workspace  # for scrub_env + the partition classifier
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Optional

from contracts import (
    CheckResult,
    CheckStatus,
    Config,
    Evidence,
    Location,
    Tier,
)

import workspace


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

#: Re-execution check ids (must be EXACTLY these; the battery wires
#: Tier.REEXEC results to the reproduction catalog by id).
CHECK_REPRODUCIBILITY = "builtin.reproducibility_tolerance"
CHECK_NO_DIVERGENCE = "builtin.no_divergence"
CHECK_DETERMINISM = "builtin.determinism"

#: From-raw re-execution check ids (active when ``cfg.snapshot_from_raw``).
#: The ultimate test is ``raw_table_identity``: the LaTeX table fragments an
#: independent raw -> tables pipeline run produces must be IDENTICAL (modulo
#: line endings / trailing whitespace) to the committed fragments.
CHECK_RAW_TABLE_IDENTITY = "builtin.raw_table_identity"
CHECK_RAW_NUMBERS = "builtin.raw_numbers_agreement"
CHECK_RAW_DETERMINISM = "builtin.raw_determinism"

#: Default per-rebuild subprocess timeout (seconds).
_REBUILD_TIMEOUT_DEFAULT = 1800

#: Default from-raw pipeline timeout (seconds). A full raw -> tables pipeline
#: (cleaning + estimation + rendering) is expected to run far longer than a
#: snapshot-forward rebuild; override via ``rebuild.from_raw_timeout``.
_RAW_REBUILD_TIMEOUT_DEFAULT = 7200

#: A LaTeX ``\newcommand``/``\def``/``\renewcommand``/``\providecommand`` whose
#: replacement text is purely a number (optionally signed, with a decimal part,
#: percent sign, thin-space, or simple grouping) is a *generated numeric macro*:
#: editing the prose file that defines it can silently change a reported value,
#: so its presence forces re-execution and bars "provably prose-only".
#:
#: We match the macro name and then a brace-balanced body of length 1 (LaTeX
#: macro bodies are a single balanced group) and test that body for numeric-only
#: content. The regex captures the body; the numeric test is applied in Python
#: so we are not fighting brace nesting inside one monster pattern.
_MACRO_DEF_RE = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand|def)\s*"
    r"\*?\s*"                      # optional starred form
    r"\{?\\[A-Za-z@]+\}?"         # the macro name, with or without braces
    r"(?:\[[0-9]\])?"             # optional [n] arg count (newcommand family)
    r"\s*\{",                     # opening brace of the body
)

#: After stripping LaTeX number-formatting wrappers, a "numeric body" is a
#: signed decimal, optionally with grouping commas, an exponent, or a trailing
#: percent. This is intentionally permissive: a body that is *mostly* a number
#: still triggers reexec (fail-safe).
_NUMERIC_BODY_RE = re.compile(
    r"^[\s$]*[-+]?\$?\\?-?\s*"
    r"\d[\d,]*(?:\.\d+)?"
    r"(?:[eE][-+]?\d+)?"
    r"\s*\\?%?\s*\$?\s*$"
)

#: LaTeX wrappers commonly placed around a generated number; stripped before the
#: numeric test so ``\num{12.3}`` / ``$0.45$`` / ``\,`` count as numeric bodies.
_NUM_WRAPPERS = (
    (re.compile(r"\\num\s*\{"), "{"),
    (re.compile(r"\\numprint\s*\{"), "{"),
    (re.compile(r"\\siunitx\s*\{"), "{"),
    (re.compile(r"\\ensuremath\s*\{"), "{"),
)


# --------------------------------------------------------------------------- #
# Partition change classification
# --------------------------------------------------------------------------- #

def changed_partitions(incumbent: Path, candidate: Path, cfg: Config) -> set[str]:
    """Return the set of partition names a candidate diff touches.

    Each changed file is classified by :class:`workspace._PartitionClassifier`
    (resolution order ``snapshot > output > prose > code``); a changed file that
    matches no glob is counted as ``"code"`` — the conservative default that
    forces re-execution. The result is a subset of
    ``{"code","snapshot","output","prose"}``; an unchanged tree yields ``set()``.
    """
    incumbent = Path(incumbent)
    candidate = Path(candidate)
    changed = workspace._changed_files(incumbent, candidate)
    classifier = workspace._PartitionClassifier(cfg)
    return {classifier.partition_of(rel) for rel in changed}


def needs_reexec(changed: set[str], incumbent: Path, cfg: Config) -> bool:
    """Fail-safe decision: should the reexec tier run for this diff?

    Returns ``True`` UNLESS BOTH hold:
      1. ``changed`` is a subset of ``{"prose"}`` (only prose files changed, or
         nothing changed at all); AND
      2. none of the changed prose files contains a *generated numeric macro*
         (a ``\\newcommand``/``\\def`` whose body is a number).

    Any change touching code, snapshot, output, an unclassified file (counted as
    code), or a prose file carrying a numeric macro forces re-execution. An
    empty ``changed`` set returns ``False`` (nothing to rebuild), which is safe
    because the caller only rebuilds when something changed; the driver still
    runs the baseline reexec once at SETUP regardless.

    ``incumbent`` is the tree whose prose files we inspect for numeric macros
    (the candidate's prose is what changed, but a numeric macro present in
    *either* version makes the file reproduction-relevant; we inspect the
    incumbent to detect a macro that a prose edit might have just altered, and
    the candidate side is covered because the changed-file set already includes
    any file whose macro body changed).
    """
    changed = set(changed or set())

    # Anything outside {"prose"} -> reexec.
    if not changed.issubset({"prose"}):
        return True

    # changed == set() (no changes) -> no rebuild needed here.
    if not changed:
        return False

    # changed == {"prose"}: reexec only if a changed prose file carries a
    # generated numeric macro. We must look at the actual changed prose files,
    # comparing incumbent vs candidate is not available here (only one tree is
    # passed), so we scan every prose file in the given tree: if ANY prose file
    # defines a numeric macro, treat the prose change as reproduction-relevant.
    # This is deliberately conservative (fail-safe): a manuscript that defines
    # numeric macros at all keeps reexec on for prose edits.
    view = workspace.view(incumbent, cfg)
    for path in view.files("prose"):
        text = _safe_read(path)
        if prose_has_numeric_macro(text):
            return True
    return False


def prose_has_numeric_macro(text: str) -> bool:
    """True if ``text`` defines at least one generated numeric macro.

    A generated numeric macro is a ``\\newcommand``/``\\renewcommand``/
    ``\\providecommand``/``\\def`` whose brace-balanced body is numeric (a number,
    possibly wrapped in ``\\num{...}``/``$...$``/``\\,`` formatting). Comment
    lines (a ``%`` not preceded by a backslash) are stripped first so a
    commented-out definition does not trigger.
    """
    if not text or "\\" not in text:
        return False
    cleaned = _strip_latex_comments(text)
    for m in _MACRO_DEF_RE.finditer(cleaned):
        body = _read_balanced_group(cleaned, m.end() - 1)
        if body is None:
            continue
        if _body_is_numeric(body):
            return True
    return False


# --------------------------------------------------------------------------- #
# Snapshot provenance
# --------------------------------------------------------------------------- #

def snapshot_provenance(cfg: Config) -> str:
    """SHA-256 over the sorted snapshot files (relative path + content).

    The snapshot is the declared re-execution starting point; hashing it lets
    the driver detect a changed or stale snapshot rather than silently trusting
    it (§5 "Snapshot boundary and provenance"). Paths are resolved against
    ``cfg.project_root`` via the snapshot globs. The digest folds in each file's
    POSIX-relative path and its bytes; a missing-but-globbed file folds in a
    sentinel so its disappearance also changes the hash. Determinism: inputs are
    sorted; no wall-clock.
    """
    return _partition_provenance(cfg, list(cfg.partitions.snapshot or []),
                                 b"aer.snapshot.v1\n")


def raw_provenance(cfg: Config) -> str:
    """SHA-256 over the sorted raw-input files (relative path + content).

    The from-raw analogue of :func:`snapshot_provenance`: when
    ``cfg.snapshot_from_raw`` is on, the raw inputs are the declared starting
    point of the whole pipeline, so their provenance is hashed and folded into
    the run fingerprint exactly like the snapshot's.
    """
    return _partition_provenance(cfg, list(getattr(cfg.partitions, "raw", []) or []),
                                 b"aer.raw.v1\n")


def _partition_provenance(cfg: Config, patterns: list[str], sentinel: bytes) -> str:
    files = _resolve_partition_files(cfg, patterns)
    h = hashlib.sha256()
    h.update(sentinel)
    for rel, path in files:
        h.update(rel.encode("utf-8", "replace"))
        h.update(b"\0")
        digest = workspace._file_digest(path)
        if digest is None:
            h.update(b"<MISSING>")
        else:
            h.update(digest.encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def _resolve_partition_files(cfg: Config, patterns: list[str]) -> list[tuple[str, Path]]:
    """Return sorted ``(rel POSIX, abs Path)`` for every glob match under root."""
    root = Path(cfg.project_root)
    found: dict[str, Path] = {}
    for pat in patterns:
        for p in root.glob(pat.replace("\\", "/")):
            if p.is_file():
                try:
                    rel = p.resolve().relative_to(root.resolve()).as_posix()
                except (ValueError, OSError):
                    rel = p.name
                found[rel] = p
    return sorted(found.items(), key=lambda kv: kv[0])


def _resolve_snapshot_files(cfg: Config) -> list[tuple[str, Path]]:
    """Return sorted ``(rel POSIX, abs Path)`` for every snapshot-glob match."""
    return _resolve_partition_files(cfg, list(cfg.partitions.snapshot or []))


# --------------------------------------------------------------------------- #
# Rebuild and compare
# --------------------------------------------------------------------------- #

def rebuild_and_compare(view: "workspace.ArtifactView", cfg: Config) -> list[CheckResult]:
    """Rebuild outputs from the snapshot and compare to committed values.

    Procedure:
      1. Make an isolated copy of ``view.root`` so the rebuild never touches the
         canonical tree, and capture the committed outputs/numbers BEFORE the
         rebuild overwrites them.
      2. Run ``cfg.rebuild_command`` (or, if absent, ``cfg.rebuild_target``) in a
         scrubbed, single-thread, fixed-seed/locale env (``workspace.scrub_env``)
         with ``cwd = <copy>/<cfg.rebuild_working_dir>``. Subprocess decoding is
         ``encoding="utf-8", errors="replace"``.
      3. Run the rebuild a SECOND time in a fresh copy to test determinism.
      4. Emit exactly three :class:`CheckResult` objects:

         * ``builtin.reproducibility_tolerance`` — regenerated numbers vs the
           committed ``numbers_artifact`` (or typeset values), within
           ``cfg.tolerance`` (match at displayed precision, else relative
           ``cfg.tolerance.relative``).
         * ``builtin.no_divergence`` — regenerated output files byte/numerically
           equal to the committed output files (catches hand-edits).
         * ``builtin.determinism`` — the two rebuild runs produced identical
           regenerated numbers/outputs.

    Status taxonomy (§5):
      * A beyond-tolerance difference that is STABLE across the two runs -> FAIL.
      * A difference that is UNSTABLE across the two runs -> CHECK_ERROR
        (reproducibility drift; not a correctness verdict).
      * A tooling failure (no rebuild configured, missing interpreter, nonzero
        exit, timeout, copy failure) -> INFRASTRUCTURE_ERROR on all three.

    Never raises; every failure path is converted to a CheckResult.
    """
    root = Path(view.root)

    # -- 0. Must have something to run. ------------------------------------- #
    if not cfg.rebuild_command and not cfg.rebuild_target:
        return _all_infra(
            "no rebuild configured (cfg.rebuild_command and cfg.rebuild_target both empty)"
        )

    # -- 1. Capture committed state from the canonical tree. ---------------- #
    committed_numbers = _load_numbers_from(root, cfg)
    committed_outputs = _read_output_files(root, cfg)

    env = workspace.scrub_env(base=None, cfg=cfg)
    timeout = _rebuild_timeout(cfg)

    # -- 2. First rebuild in an isolated copy. ------------------------------ #
    run1 = _do_one_rebuild(root, cfg, env, timeout, tag="run1")
    if run1.infra is not None:
        return _all_infra(run1.infra)

    # -- 3. Second rebuild (determinism probe). ----------------------------- #
    run2 = _do_one_rebuild(root, cfg, env, timeout, tag="run2")
    if run2.infra is not None:
        return _all_infra(run2.infra)

    regenerated_numbers = run1.numbers
    regenerated_outputs = run1.outputs

    # -- 4a. Determinism: run1 vs run2. ------------------------------------- #
    determinism_result = _determinism_check(run1, run2)

    # Whether the two runs agreed governs FAIL-vs-CHECK_ERROR for the other two
    # checks: an observed difference that is itself unstable is drift, not a
    # substantive red.
    runs_stable = determinism_result.status is CheckStatus.PASS

    # -- 4b. Reproducibility tolerance: regenerated numbers vs committed. ---- #
    repro_result = _reproducibility_check(
        committed_numbers, regenerated_numbers, cfg, runs_stable
    )

    # -- 4c. No-divergence: regenerated outputs vs committed outputs. -------- #
    divergence_result = _no_divergence_check(
        committed_outputs, regenerated_outputs, cfg, runs_stable
    )

    return [repro_result, divergence_result, determinism_result]


# --------------------------------------------------------------------------- #
# From-raw re-execution (raw inputs -> cleaned data -> analysis -> tables)
# --------------------------------------------------------------------------- #

def snapshot_reexec_enabled(cfg: Config) -> bool:
    """Whether the snapshot-forward reproduction trio should run/be declared.

    Always on outside from-raw mode (an unconfigured rebuild is then a hard
    INFRASTRUCTURE_ERROR, by design). In from-raw mode a project may verify the
    full pipeline only, so the snapshot trio is declared exactly when a
    snapshot-forward rebuild is configured.
    """
    if cfg.rebuild_command or cfg.rebuild_target:
        return True
    return not cfg.snapshot_from_raw


def run_all_reexec(view: "workspace.ArtifactView", cfg: Config) -> dict[str, CheckResult]:
    """Run every enabled re-execution tier and return results keyed by check id.

    The driver's single entry point: the snapshot-forward trio (when enabled)
    plus the from-raw trio (when ``cfg.snapshot_from_raw``).
    """
    results: dict[str, CheckResult] = {}
    if snapshot_reexec_enabled(cfg):
        for r in rebuild_and_compare(view, cfg):
            results[r.check_id] = r
    if cfg.snapshot_from_raw:
        for r in rebuild_from_raw_and_compare(view, cfg):
            results[r.check_id] = r
    return results


def rebuild_from_raw_and_compare(
    view: "workspace.ArtifactView", cfg: Config
) -> list[CheckResult]:
    """Run the FULL pipeline from raw inputs in an isolated copy and compare.

    The independence property under test: with every committed intermediate
    DELETED — all snapshot-partition files, all output-partition files, and the
    numbers artifact — the pipeline must reconstruct the cleaned data, the
    analysis, the numbers artifact, and the LaTeX table fragments from the raw
    inputs and the code alone. Procedure:

      1. Capture the committed outputs/numbers from the canonical tree.
      2. Copy the tree to a scratch dir, purge the committed intermediates, and
         run ``cfg.raw_rebuild_command`` in a scrubbed deterministic env.
      3. Repeat in a second fresh copy (determinism probe).
      4. Emit exactly three :class:`CheckResult` objects:

         * ``builtin.raw_table_identity`` — every committed output file (except
           the numbers artifact) is IDENTICAL to its regenerated counterpart,
           modulo line endings and trailing whitespace. The ultimate from-raw
           test: any drift at all is a FAIL, with the first differing lines as
           evidence. A file missing on either side also fails.
         * ``builtin.raw_numbers_agreement`` — the committed numbers artifact
           matches the regenerated one within ``cfg.tolerance`` (diagnostic
           localization: separates a value change from a formatting change).
         * ``builtin.raw_determinism`` — the two pipeline runs agree exactly.

    A pipeline that crashes because a deleted intermediate was silently read is
    an INFRASTRUCTURE_ERROR whose message names the independence requirement.
    Status taxonomy mirrors :func:`rebuild_and_compare`: a stable difference is
    FAIL; an unstable one is CHECK_ERROR (drift). Never raises.
    """
    if not cfg.snapshot_from_raw:
        return []

    root = Path(view.root)

    raw_files = view.files("raw")
    if not raw_files:
        return _all_raw_infra(
            "from-raw mode is on but partitions.raw matches no files in the "
            "working tree (nothing to rebuild from)"
        )
    if not cfg.raw_rebuild_command and not getattr(cfg, "raw_rebuild_argv", None):
        return _all_raw_infra(
            "from-raw mode is on but neither rebuild.from_raw_command nor "
            "rebuild.from_raw_argv is configured"
        )

    committed_numbers = _load_numbers_from(root, cfg)
    committed_outputs = _read_output_files(root, cfg)

    env = workspace.scrub_env(base=None, cfg=cfg)
    timeout = int(cfg.raw_rebuild_timeout or _RAW_REBUILD_TIMEOUT_DEFAULT)

    run1 = _do_one_raw_rebuild(root, cfg, env, timeout, tag="run1")
    if run1.infra is not None:
        return _all_raw_infra(run1.infra)
    run2 = _do_one_raw_rebuild(root, cfg, env, timeout, tag="run2")
    if run2.infra is not None:
        return _all_raw_infra(run2.infra)

    determinism_result = _raw_determinism_check(run1, run2)
    runs_stable = determinism_result.status is CheckStatus.PASS

    identity_result = _raw_table_identity_check(
        committed_outputs, run1.outputs, cfg, runs_stable
    )
    numbers_result = _reproducibility_check(
        committed_numbers, run1.numbers, cfg, runs_stable,
        check_id=CHECK_RAW_NUMBERS,
    )

    return [identity_result, numbers_result, determinism_result]


def _do_one_raw_rebuild(
    root: Path, cfg: Config, env: dict, timeout: int, tag: str
) -> "_RebuildRun":
    """Copy ``root`` to a scratch dir, PURGE committed intermediates, run the
    full raw pipeline, and read the regenerated state.

    The purge (snapshot partition + output partition + numbers artifact) is what
    makes the run independent: nothing the pipeline is supposed to produce
    survives from the committed tree, so a silent read of a committed
    intermediate becomes a crash instead of a vacuous pass.
    """
    scratch = root.with_name(f"{root.name}.rawexec_{tag}")
    try:
        workspace._rmtree(scratch)
        workspace._copy_tree(root, scratch)
    except OSError as exc:
        return _RebuildRun(None, {}, f"failed to stage from-raw copy ({tag}): {exc!r}")

    try:
        try:
            purged = _purge_committed_intermediates(scratch, cfg)
        except OSError as exc:
            return _RebuildRun(
                None, {}, f"failed to purge committed intermediates ({tag}): {exc!r}"
            )

        work_dir = (scratch / (cfg.raw_rebuild_working_dir or ".")).resolve()
        # An explicit argv list wins over the command string: POSIX shlex
        # mangles Windows backslash paths, so argv is the lossless form there.
        argv = list(getattr(cfg, "raw_rebuild_argv", None) or [])
        if not argv:
            import shlex

            argv = shlex.split(cfg.raw_rebuild_command or "", posix=True)
        if not argv:
            return _RebuildRun(None, {}, "rebuild.from_raw_command is empty")

        try:
            proc = subprocess.run(
                argv,
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
            )
        except FileNotFoundError as exc:
            return _RebuildRun(None, {}, f"from-raw interpreter not found: {exc!r}")
        except subprocess.TimeoutExpired:
            return _RebuildRun(
                None, {}, f"from-raw pipeline timed out after {timeout}s ({tag})"
            )
        except OSError as exc:
            return _RebuildRun(None, {}, f"from-raw pipeline failed to launch: {exc!r}")

        if proc.returncode != 0:
            tail = _tail(proc.stderr or proc.stdout or "", 800)
            return _RebuildRun(
                None,
                {},
                f"from-raw pipeline exited {proc.returncode} ({tag}); "
                f"{len(purged)} committed intermediate file(s) were deleted before "
                "the run — the pipeline must regenerate the cleaned data and every "
                f"output from the raw inputs alone; stderr tail: {tail}",
            )

        numbers = _load_numbers_from(scratch, cfg)
        outputs = _read_output_files(scratch, cfg)
        return _RebuildRun(numbers, outputs, None)
    finally:
        try:
            workspace._rmtree(scratch)
        except OSError:
            # Best-effort cleanup of a temp copy (e.g. a transient Windows file
            # lock); the contract is that re-execution never raises.
            pass


def _purge_committed_intermediates(scratch: Path, cfg: Config) -> list[str]:
    """Delete every committed intermediate from the from-raw rebuild copy:
    snapshot-partition files, output-partition files, protected-path files
    (caches), and the numbers artifact.

    A glob that matches a directory purges every file beneath it, so a
    directory-only pattern (``"cache"`` instead of ``"cache/**"``) cannot
    silently leave a stale intermediate behind for the pipeline to read.
    Deletion is confined to ``scratch``: a target that resolves outside the
    isolated copy (absolute path, ``..`` segment, symlink escape) is skipped,
    never deleted. Returns the deleted rel paths. Raises OSError if a deletion
    fails (caller converts to INFRASTRUCTURE_ERROR).
    """
    scratch_resolved = scratch.resolve()
    patterns: list[str] = (
        list(cfg.partitions.snapshot or [])
        + list(cfg.partitions.output or [])
        + list(cfg.protected_paths or [])
    )
    targets: set[Path] = set()
    for pat in patterns:
        for p in scratch.glob(pat.replace("\\", "/")):
            if p.is_dir():
                targets.update(q for q in p.rglob("*") if q.is_file())
            elif p.is_file():
                targets.add(p)
    if cfg.numbers_artifact:
        p = scratch / cfg.numbers_artifact
        if p.is_file():
            targets.add(p)
    removed: list[str] = []
    for p in sorted(targets):
        try:
            rel = p.resolve().relative_to(scratch_resolved).as_posix()
        except (ValueError, OSError):
            # Resolves outside the isolated copy -> never delete it.
            continue
        p.unlink()
        removed.append(rel)
    return removed


def _raw_table_identity_check(
    committed: dict[str, str],
    regenerated: dict[str, str],
    cfg: Config,
    runs_stable: bool,
) -> CheckResult:
    """``builtin.raw_table_identity``: committed output files are identical to
    the from-raw regenerated ones, modulo line endings / trailing whitespace.

    The numbers artifact is excluded (it has its own tolerance-based check);
    every other output-partition file must match line-for-line. No numeric
    tolerance applies here: identity is the bar.
    """
    excluded = _posix_norm(cfg.numbers_artifact) if cfg.numbers_artifact else None
    rels = {r for r in (set(committed) | set(regenerated))
            if _posix_norm(r) != excluded}

    if not rels:
        return CheckResult(
            check_id=CHECK_RAW_TABLE_IDENTITY,
            tier=Tier.REEXEC,
            status=CheckStatus.CHECK_ERROR,
            confidence=0.0,
            message="no output files found to compare (cfg.partitions.output empty?)",
        )

    diffs: list[dict] = []
    for rel in sorted(rels):
        if rel not in committed:
            diffs.append({"file": rel, "reason": "MISSING_COMMITTED",
                          "detail": "regenerated by the pipeline but absent from the committed tree"})
            continue
        if rel not in regenerated:
            diffs.append({"file": rel, "reason": "MISSING_REGENERATED",
                          "detail": "committed but the from-raw pipeline did not produce it"})
            continue
        first = _first_line_divergence(committed[rel], regenerated[rel])
        if first is not None:
            line_no, c_line, r_line = first
            diffs.append({
                "file": rel, "reason": "CONTENT_DIFFERS", "line": line_no,
                "committed": c_line[:200], "regenerated": r_line[:200],
            })

    if not diffs:
        return _ok(
            CHECK_RAW_TABLE_IDENTITY,
            f"all {len(rels)} output file(s) regenerated from raw are identical "
            "to the committed files (modulo line endings / trailing whitespace)",
        )

    status, note = _stable_status(runs_stable)
    return CheckResult(
        check_id=CHECK_RAW_TABLE_IDENTITY,
        tier=Tier.REEXEC,
        status=status,
        evidence=Evidence(extra={"divergences": diffs[:25]}),
        locations=[Location(file=d["file"], line=d.get("line")) for d in diffs[:25]],
        confidence=1.0 if runs_stable else 0.0,
        message=(
            f"{len(diffs)} output file(s) differ from the from-raw regenerated "
            f"versions (identity required){note}"
        ),
    )


def _raw_determinism_check(run1: "_RebuildRun", run2: "_RebuildRun") -> CheckResult:
    """``builtin.raw_determinism``: two from-raw pipeline runs agree exactly."""
    number_diffs = _diff_numbers_exact(run1.numbers, run2.numbers)
    output_diffs = _diff_outputs_exact(run1.outputs, run2.outputs)
    if not number_diffs and not output_diffs:
        return _ok(
            CHECK_RAW_DETERMINISM,
            "two from-raw pipeline runs produced identical outputs and numbers",
        )
    return CheckResult(
        check_id=CHECK_RAW_DETERMINISM,
        tier=Tier.REEXEC,
        status=CheckStatus.FAIL,
        evidence=Evidence(
            extra={
                "unstable_numbers": sorted(number_diffs)[:50],
                "unstable_outputs": sorted(output_diffs)[:50],
            }
        ),
        locations=_locs_from_keys(number_diffs, output_diffs),
        message=(
            "non-determinism: two identical from-raw runs disagreed on "
            f"{len(number_diffs)} number(s) and {len(output_diffs)} output file(s)"
        ),
    )


def _first_line_divergence(a: str, b: str) -> Optional[tuple[int, str, str]]:
    """First (1-based line no, line_a, line_b) where the texts differ after
    normalizing line endings and trailing whitespace, else ``None``."""
    la = _identity_lines(a)
    lb = _identity_lines(b)
    for i, (x, y) in enumerate(zip(la, lb), start=1):
        if x != y:
            return (i, x, y)
    if len(la) != len(lb):
        i = min(len(la), len(lb)) + 1
        x = la[i - 1] if i - 1 < len(la) else "<absent>"
        y = lb[i - 1] if i - 1 < len(lb) else "<absent>"
        return (i, x, y)
    return None


def _identity_lines(text: str) -> list[str]:
    """Lines normalized for identity comparison: trailing whitespace stripped
    per line, trailing blank lines dropped. Everything else must match."""
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def _posix_norm(rel: Optional[str]) -> Optional[str]:
    if rel is None:
        return None
    return rel.replace("\\", "/").lstrip("./")


def _all_raw_infra(message: str) -> list[CheckResult]:
    """All three from-raw checks as INFRASTRUCTURE_ERROR (tooling failure)."""
    return [
        _infra_one(CHECK_RAW_TABLE_IDENTITY, message),
        _infra_one(CHECK_RAW_NUMBERS, message),
        _infra_one(CHECK_RAW_DETERMINISM, message),
    ]


# --------------------------------------------------------------------------- #
# Rebuild execution (one run -> regenerated numbers + outputs)
# --------------------------------------------------------------------------- #

class _RebuildRun:
    """Outcome of a single rebuild attempt in an isolated copy."""

    __slots__ = ("numbers", "outputs", "infra")

    def __init__(
        self,
        numbers: Optional[dict],
        outputs: dict[str, str],
        infra: Optional[str],
    ) -> None:
        self.numbers = numbers
        self.outputs = outputs
        self.infra = infra


def _do_one_rebuild(
    root: Path, cfg: Config, env: dict, timeout: int, tag: str
) -> _RebuildRun:
    """Copy ``root`` to a scratch dir, run the rebuild, read regenerated state.

    The copy is taken inside the same run root's parent so it lands on local
    (non-Dropbox) disk when ``root`` is already a local run tree. We do NOT seed
    from the committed outputs deliberately overwritten — the rebuild regenerates
    them from the snapshot, which is exactly the property under test. Returns a
    :class:`_RebuildRun`; any tooling failure populates ``infra``.
    """
    scratch = root.with_name(f"{root.name}.reexec_{tag}")
    try:
        workspace._rmtree(scratch)
        workspace._copy_tree(root, scratch)
    except OSError as exc:
        return _RebuildRun(None, {}, f"failed to stage rebuild copy ({tag}): {exc!r}")

    try:
        work_dir = (scratch / (cfg.rebuild_working_dir or ".")).resolve()
        argv = _rebuild_argv(cfg)
        if argv is None:
            return _RebuildRun(None, {}, "rebuild_target without a runnable command")

        try:
            proc = subprocess.run(
                argv,
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
            )
        except FileNotFoundError as exc:
            return _RebuildRun(None, {}, f"rebuild interpreter not found: {exc!r}")
        except subprocess.TimeoutExpired:
            return _RebuildRun(None, {}, f"rebuild timed out after {timeout}s ({tag})")
        except OSError as exc:
            return _RebuildRun(None, {}, f"rebuild failed to launch: {exc!r}")

        if proc.returncode != 0:
            tail = _tail(proc.stderr or proc.stdout or "", 800)
            return _RebuildRun(
                None,
                {},
                f"rebuild exited {proc.returncode} ({tag}); stderr tail: {tail}",
            )

        numbers = _load_numbers_from(scratch, cfg)
        outputs = _read_output_files(scratch, cfg)
        return _RebuildRun(numbers, outputs, None)
    finally:
        try:
            workspace._rmtree(scratch)
        except OSError:
            # Best-effort cleanup of a temp copy (e.g. a transient Windows file
            # lock); the contract is that re-execution never raises.
            pass


def _rebuild_argv(cfg: Config) -> Optional[list[str]]:
    """Build the argv list for the rebuild command.

    Prefer ``cfg.rebuild_command`` (a shell-style string, split with ``shlex``
    in POSIX mode for cross-platform stability). If absent, fall back to
    ``cfg.rebuild_target`` when it carries an explicit ``command`` (string) or
    ``argv`` (list). Returns ``None`` when nothing runnable is available.
    """
    if cfg.rebuild_command:
        import shlex

        # POSIX split keeps quoting rules deterministic on Windows too; the
        # tokens are passed with shell=False so no shell metacharacters apply.
        return shlex.split(cfg.rebuild_command, posix=True)

    target = cfg.rebuild_target or {}
    if isinstance(target, dict):
        if isinstance(target.get("argv"), list):
            return [str(x) for x in target["argv"]]
        if isinstance(target.get("command"), str) and target["command"].strip():
            import shlex

            return shlex.split(target["command"], posix=True)
    return None


def _rebuild_timeout(cfg: Config) -> int:
    target = cfg.rebuild_target or {}
    if isinstance(target, dict) and isinstance(target.get("timeout"), (int, float)):
        return int(target["timeout"])
    return _REBUILD_TIMEOUT_DEFAULT


# --------------------------------------------------------------------------- #
# The three comparisons
# --------------------------------------------------------------------------- #

def _determinism_check(run1: _RebuildRun, run2: _RebuildRun) -> CheckResult:
    """``builtin.determinism``: the two rebuilds produced identical state."""
    number_diffs = _diff_numbers_exact(run1.numbers, run2.numbers)
    output_diffs = _diff_outputs_exact(run1.outputs, run2.outputs)

    if not number_diffs and not output_diffs:
        return _ok(CHECK_DETERMINISM, "two rebuild runs produced identical outputs and numbers")

    locs = _locs_from_keys(number_diffs, output_diffs)
    return CheckResult(
        check_id=CHECK_DETERMINISM,
        tier=Tier.REEXEC,
        status=CheckStatus.FAIL,
        evidence=Evidence(
            extra={
                "unstable_numbers": sorted(number_diffs)[:50],
                "unstable_outputs": sorted(output_diffs)[:50],
            }
        ),
        locations=locs,
        message=(
            "non-determinism: two identical rebuilds disagreed on "
            f"{len(number_diffs)} number(s) and {len(output_diffs)} output file(s)"
        ),
    )


def _reproducibility_check(
    committed: Optional[dict],
    regenerated: Optional[dict],
    cfg: Config,
    runs_stable: bool,
    check_id: str = CHECK_REPRODUCIBILITY,
) -> CheckResult:
    """Regenerated numbers vs committed, within tolerance.

    Emits ``builtin.reproducibility_tolerance`` for the snapshot tier and (via
    ``check_id``) ``builtin.raw_numbers_agreement`` for the from-raw tier — the
    comparison semantics are identical, only the provenance of ``regenerated``
    differs.
    """
    if committed is None or not committed:
        return CheckResult(
            check_id=check_id,
            tier=Tier.REEXEC,
            status=CheckStatus.CHECK_ERROR,
            confidence=0.0,
            message=(
                "no committed numbers_artifact to compare against "
                "(cfg.numbers_artifact missing or empty)"
            ),
        )
    if regenerated is None:
        return _infra_one(
            check_id, "rebuild produced no numbers artifact to compare"
        )

    mismatches = _diff_numbers_tolerance(committed, regenerated, cfg)
    if not mismatches:
        return _ok(
            check_id,
            f"all {len(committed)} committed number(s) reproduced within tolerance",
        )

    status, note = _stable_status(runs_stable)
    return CheckResult(
        check_id=check_id,
        tier=Tier.REEXEC,
        status=status,
        evidence=Evidence(extra={"mismatches": mismatches[:50]}),
        locations=[Location(file=cfg.numbers_artifact or "numbers.json", quantity=m["key"])
                   for m in mismatches[:50]],
        confidence=1.0 if runs_stable else 0.0,
        message=(
            f"{len(mismatches)} regenerated number(s) differ from committed beyond "
            f"tolerance{note}"
        ),
    )


def _no_divergence_check(
    committed: dict[str, str],
    regenerated: dict[str, str],
    cfg: Config,
    runs_stable: bool,
) -> CheckResult:
    """``builtin.no_divergence``: regenerated outputs equal committed outputs."""
    if not committed and not regenerated:
        return CheckResult(
            check_id=CHECK_NO_DIVERGENCE,
            tier=Tier.REEXEC,
            status=CheckStatus.CHECK_ERROR,
            confidence=0.0,
            message="no output files found to compare (cfg.partitions.output empty?)",
        )

    diffs = _diff_outputs_numeric(committed, regenerated, cfg)
    if not diffs:
        return _ok(
            CHECK_NO_DIVERGENCE,
            f"all {len(regenerated) or len(committed)} output file(s) match regenerated "
            "(no hand-edit divergence)",
        )

    status, note = _stable_status(runs_stable)
    return CheckResult(
        check_id=CHECK_NO_DIVERGENCE,
        tier=Tier.REEXEC,
        status=status,
        evidence=Evidence(extra={"divergent_files": sorted(diffs)[:50]}),
        locations=[Location(file=f) for f in sorted(diffs)[:50]],
        confidence=1.0 if runs_stable else 0.0,
        message=(
            f"{len(diffs)} committed output file(s) diverge from regenerated "
            f"(possible hand-edit){note}"
        ),
    )


def _stable_status(runs_stable: bool) -> tuple[CheckStatus, str]:
    """A difference is FAIL if reproducible across runs, else drift CHECK_ERROR."""
    if runs_stable:
        return CheckStatus.FAIL, ""
    return (
        CheckStatus.CHECK_ERROR,
        " (UNSTABLE across two runs — reported as reproducibility drift, not a red)",
    )


# --------------------------------------------------------------------------- #
# Number / output loading and comparison
# --------------------------------------------------------------------------- #

def _load_numbers_from(root: Path, cfg: Config) -> Optional[dict]:
    """Load ``cfg.numbers_artifact`` JSON under ``root``; flatten to leaf scalars.

    Returns a flat ``{dotted.key: value}`` dict of numeric/string leaves so two
    artifacts can be compared key-by-key regardless of nesting. ``None`` means
    the artifact path is configured but unreadable/malformed; ``{}`` means it is
    configured and parses to an empty object; absence of config also yields
    ``None`` (nothing to compare).
    """
    rel = cfg.numbers_artifact
    if not rel:
        return None
    path = (Path(root) / rel)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    flat: dict[str, Any] = {}
    _flatten(data, "", flat)
    return flat


def _flatten(obj: Any, prefix: str, out: dict[str, Any]) -> None:
    """Flatten nested dict/list JSON into dotted-key leaves (deterministic order)."""
    if isinstance(obj, dict):
        for k in sorted(obj.keys(), key=str):
            key = f"{prefix}.{k}" if prefix else str(k)
            _flatten(obj[k], key, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            key = f"{prefix}[{i}]"
            _flatten(v, key, out)
    else:
        out[prefix] = obj


def _read_output_files(root: Path, cfg: Config) -> dict[str, str]:
    """Map ``rel POSIX -> text`` for every file matching the output partition."""
    out: dict[str, str] = {}
    v = workspace.view(root, cfg)
    for path in v.files("output"):
        try:
            rel = path.resolve().relative_to(Path(root).resolve()).as_posix()
        except (ValueError, OSError):
            rel = path.name
        out[rel] = _safe_read(path)
    return out


def _diff_numbers_exact(a: Optional[dict], b: Optional[dict]) -> list[str]:
    """Keys whose values differ EXACTLY (string-normalized) between two number sets.

    Used for the determinism probe, where any divergence between two identical
    rebuilds is meaningful. Missing-on-one-side counts as a difference.
    """
    if a is None and b is None:
        return []
    a = a or {}
    b = b or {}
    diffs: list[str] = []
    for key in set(a) | set(b):
        if _norm_scalar(a.get(key)) != _norm_scalar(b.get(key)):
            diffs.append(key)
    return diffs


def _diff_numbers_tolerance(committed: dict, regenerated: dict, cfg: Config) -> list[dict]:
    """Keys where regenerated differs from committed BEYOND tolerance.

    For each common key: if both parse as floats, compare at displayed precision
    when ``cfg.tolerance.display_precision`` is on (round both to the committed
    value's decimal places) and fall back to a relative-``cfg.tolerance.relative``
    test; non-numeric leaves are compared as normalized strings. A key present in
    committed but absent from regenerated (or vice versa) is a mismatch.
    """
    tol = cfg.tolerance
    rel_tol = float(getattr(tol, "relative", 1e-6) or 1e-6)
    use_display = bool(getattr(tol, "display_precision", True))

    mismatches: list[dict] = []
    for key in sorted(set(committed) | set(regenerated)):
        if key not in committed or key not in regenerated:
            mismatches.append(
                {
                    "key": key,
                    "committed": _norm_scalar(committed.get(key)),
                    "regenerated": _norm_scalar(regenerated.get(key)),
                    "reason": "missing_on_one_side",
                }
            )
            continue
        cv = committed[key]
        rv = regenerated[key]
        cf = _as_float(cv)
        rf = _as_float(rv)
        if cf is None or rf is None:
            if _norm_scalar(cv) != _norm_scalar(rv):
                mismatches.append(
                    {"key": key, "committed": _norm_scalar(cv),
                     "regenerated": _norm_scalar(rv), "reason": "string_mismatch"}
                )
            continue
        if _within_tolerance(cf, rf, cv, use_display, rel_tol):
            continue
        mismatches.append(
            {"key": key, "committed": cv, "regenerated": rv, "reason": "beyond_tolerance"}
        )
    return mismatches


def _within_tolerance(
    committed_f: float,
    regen_f: float,
    committed_raw: Any,
    use_display: bool,
    rel_tol: float,
) -> bool:
    """True if ``regen_f`` matches ``committed_f`` within the configured tolerance."""
    if committed_f == regen_f:
        return True
    # Displayed-precision match: round both to the committed value's decimals.
    if use_display:
        decimals = _decimals_of(committed_raw)
        if decimals is not None:
            if round(committed_f, decimals) == round(regen_f, decimals):
                return True
    # Relative fallback.
    denom = max(abs(committed_f), abs(regen_f), 1e-300)
    return abs(committed_f - regen_f) / denom <= rel_tol


def _diff_outputs_exact(a: dict[str, str], b: dict[str, str]) -> list[str]:
    """Output files whose text differs EXACTLY between two rebuild runs."""
    diffs: list[str] = []
    for rel in set(a) | set(b):
        if a.get(rel) != b.get(rel):
            diffs.append(rel)
    return diffs


def _diff_outputs_numeric(committed: dict[str, str], regenerated: dict[str, str], cfg: Config) -> list[str]:
    """Output files where committed text diverges from regenerated.

    Compares with whitespace and numeric tolerance so an immaterial formatting
    difference (trailing spaces, equal numbers printed identically) does not flag
    a hand-edit, while a genuine value change or hand-edit does. A file present
    on only one side is divergent.
    """
    diffs: list[str] = []
    for rel in sorted(set(committed) | set(regenerated)):
        if rel not in committed or rel not in regenerated:
            diffs.append(rel)
            continue
        if not _text_equal_with_numeric_tolerance(committed[rel], regenerated[rel], cfg):
            diffs.append(rel)
    return diffs


def _text_equal_with_numeric_tolerance(a: str, b: str, cfg: Config) -> bool:
    """Compare two texts token-wise, allowing numeric tokens to match within tol."""
    if a == b:
        return True
    a_toks = _tokenize(a)
    b_toks = _tokenize(b)
    if len(a_toks) != len(b_toks):
        return False
    rel_tol = float(getattr(cfg.tolerance, "relative", 1e-6) or 1e-6)
    use_display = bool(getattr(cfg.tolerance, "display_precision", True))
    for ta, tb in zip(a_toks, b_toks):
        if ta == tb:
            continue
        fa = _as_float(ta)
        fb = _as_float(tb)
        if fa is None or fb is None:
            return False
        if not _within_tolerance(fa, fb, ta, use_display, rel_tol):
            return False
    return True


_TOKEN_RE = re.compile(r"\s+")


def _tokenize(text: str) -> list[str]:
    """Whitespace-collapsed token list (so trailing/indent diffs are immaterial)."""
    return [t for t in _TOKEN_RE.split(text.strip()) if t]


# --------------------------------------------------------------------------- #
# Scalar / number parsing helpers
# --------------------------------------------------------------------------- #

def _as_float(value: Any) -> Optional[float]:
    """Best-effort float parse: strips ``$``, ``%``, commas, and LaTeX ``\\,``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    s = s.replace("\\,", "").replace("\\%", "").replace("$", "").replace("%", "")
    s = s.replace(",", "")
    s = s.strip()
    # Strip surrounding stars/parens sometimes attached to significance.
    s = s.strip("*").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _decimals_of(value: Any) -> Optional[int]:
    """Number of decimal places shown in ``value`` (for displayed-precision match)."""
    if isinstance(value, (int,)) and not isinstance(value, bool):
        return 0
    s = str(value)
    s = s.replace("\\,", "").replace("$", "").replace("%", "").replace(",", "").strip().strip("*")
    if "e" in s.lower():
        # Scientific notation: fall back to relative tolerance only.
        return None
    if "." in s:
        frac = s.split(".", 1)[1]
        frac = "".join(ch for ch in frac if ch.isdigit())
        return len(frac)
    return 0


def _norm_scalar(value: Any) -> str:
    """Normalize a scalar to a stable string for exact comparison."""
    if value is None:
        return "\0<absent>"
    if isinstance(value, float):
        # Avoid 1.0 vs 1 spurious diffs in exact mode by normalizing floats.
        if value.is_integer():
            return repr(int(value))
        return repr(value)
    return str(value)


# --------------------------------------------------------------------------- #
# LaTeX macro / comment parsing
# --------------------------------------------------------------------------- #

def _strip_latex_comments(text: str) -> str:
    """Remove LaTeX line comments (a ``%`` not escaped as ``\\%``)."""
    out_lines = []
    for line in text.splitlines():
        idx = _find_comment(line)
        out_lines.append(line if idx is None else line[:idx])
    return "\n".join(out_lines)


def _find_comment(line: str) -> Optional[int]:
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2  # skip escaped char (covers \% and \\)
            continue
        if ch == "%":
            return i
        i += 1
    return None


def _read_balanced_group(text: str, open_brace_idx: int) -> Optional[str]:
    """Return the contents of the ``{...}`` group whose ``{`` is at ``open_brace_idx``.

    ``None`` if braces are unbalanced (truncated macro). Nested braces are
    honored so ``\\num{\\,12.3}`` returns ``\\,12.3``.
    """
    if open_brace_idx >= len(text) or text[open_brace_idx] != "{":
        return None
    depth = 0
    i = open_brace_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx + 1 : i]
        i += 1
    return None


def _body_is_numeric(body: str) -> bool:
    """True if a macro body is (essentially) a number after stripping wrappers."""
    s = body.strip()
    if not s:
        return False
    # Peel one layer of a known numeric wrapper, e.g. \num{...}.
    for pat, _open in _NUM_WRAPPERS:
        m = pat.search(s)
        if m:
            inner = _read_balanced_group(s, m.end() - 1)
            if inner is not None:
                s = inner.strip()
                break
    # Strip math delimiters and thin-spaces that commonly wrap a printed number.
    s = s.replace("$", "").replace("\\,", "").replace("\\!", "").replace("~", " ").strip()
    s = s.strip("{}").strip()
    return bool(_NUMERIC_BODY_RE.match(s))


# --------------------------------------------------------------------------- #
# Result constructors
# --------------------------------------------------------------------------- #

def _ok(check_id: str, message: str) -> CheckResult:
    return CheckResult(
        check_id=check_id, tier=Tier.REEXEC, status=CheckStatus.PASS, message=message
    )


def _infra_one(check_id: str, message: str) -> CheckResult:
    return CheckResult(
        check_id=check_id,
        tier=Tier.REEXEC,
        status=CheckStatus.INFRASTRUCTURE_ERROR,
        confidence=0.0,
        message=message,
    )


def _all_infra(message: str) -> list[CheckResult]:
    """All three reproduction checks as INFRASTRUCTURE_ERROR (tooling failure)."""
    return [
        _infra_one(CHECK_REPRODUCIBILITY, message),
        _infra_one(CHECK_NO_DIVERGENCE, message),
        _infra_one(CHECK_DETERMINISM, message),
    ]


def _locs_from_keys(number_keys: list[str], output_keys: list[str]) -> list[Location]:
    locs = [Location(file="<numbers>", quantity=k) for k in sorted(number_keys)[:25]]
    locs += [Location(file=f) for f in sorted(output_keys)[:25]]
    return locs


# --------------------------------------------------------------------------- #
# Small IO helpers
# --------------------------------------------------------------------------- #

def _safe_read(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _tail(text: str, limit: int) -> str:
    text = text.strip()
    return text[-limit:] if len(text) > limit else text
