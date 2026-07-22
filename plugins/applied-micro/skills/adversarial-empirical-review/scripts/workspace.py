"""Workspace management for adversarial-empirical-review.

This module owns the on-disk run layout, the incumbent/candidate promotion
protocol, the determinism/secret env scrub, the secret scan + redaction that
builds a reviewer-safe copy, the diff-discipline guard, and the final
copy-back. It also provides the concrete :class:`ArtifactView` that checks
read through (declared as a forward type in ``contracts.py``).

Design constraints (see docs/2026-06-08-adversarial-empirical-review-design.md
§4, §5, §7 and docs/CONTRACTS.md):

- The run executes in a LOCAL temp directory OFF any Dropbox-synced path, so
  Dropbox's sync service cannot lock files mid-run: if ``project_root``
  resolves under a Dropbox path, work under
  ``<machine-local temp>/aer_<token>`` (``tempfile.gettempdir()``).
- The ``token`` is DETERMINISTIC (a hash of the resolved ``project_root``), not
  wall-clock, so that resume lands on the same run root.
- All file reads/writes use ``encoding="utf-8", errors="replace"`` and never
  leak secrets into a returned env or into logs.

Imports are flat (cwd is ``scripts/``)::

    from contracts import Config, RunPaths, ArtifactView  # forward type only
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Iterable, Optional

from contracts import Config, RunPaths


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

#: Local temp base used when the project lives under a Dropbox-synced path.
#: Run roots are namespaced ``aer_<token>`` beneath this base.
LOCAL_TEMP_BASE = Path(tempfile.gettempdir())

#: Directory / path fragments that mark a cloud-synced location we must avoid.
#: Matched case-insensitively against each resolved path component.
_CLOUD_SYNC_MARKERS = ("dropbox", "onedrive", "google drive", "googledrive")

#: Environment variable name fragments that mark a secret. Anything whose name
#: contains one of these (case-insensitive) is stripped from a scrubbed env.
_SECRET_NAME_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)

#: A short allow-list of benign names that happen to match _SECRET_NAME_RE but
#: are not secrets and are safe (even useful) to keep in a subprocess env.
_SECRET_NAME_ALLOW = frozenset(
    {
        # Windows shell / path plumbing that sometimes contains "KEY"-like text
        # is not expected here; keep the allow-list conservative and explicit.
    }
)

#: File-name globs that are presumed to hold secrets regardless of content.
_SECRET_FILENAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*secret*",
    "*secrets*",
    "*credential*",
    "*credentials*",
    "id_rsa",
    "id_rsa.*",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "*.pem",
    "*.pfx",
    "*.p12",
    "*.keystore",
)

#: Content signatures that indicate an embedded secret. Each is a compiled
#: regex applied to text file contents (best-effort; binary files are skipped).
_SECRET_CONTENT_SIGNATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("pem_any", re.compile(r"-----BEGIN [A-Z ]+-----")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA|AROA|AIDA)[0-9A-Z]{16,}")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    # KEY = <long base64-ish blob>  (>=24 chars of base64 alphabet after =)
    (
        "assigned_secret",
        re.compile(
            r"(?im)^[^\n=#]*\b(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)\b[^\n=]*=\s*"
            r"['\"]?([A-Za-z0-9+/=_\-]{24,})['\"]?\s*$"
        ),
    ),
)

#: VCS / cache directories skipped when copying the project tree and when
#: diffing. Keeps the local copy small and avoids Dropbox/VCS lock churn.
_COPY_IGNORE = shutil.ignore_patterns(
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "*.pyc",
    ".mypy_cache",
    ".pytest_cache",
    ".ipynb_checkpoints",
    ".DS_Store",
    # The audit's own run scratch. prepare_run already excludes the CURRENT
    # run root by name, but a stale root from an earlier config (different
    # token) must equally never be copied into an incumbent/candidate tree.
    ".aer_run_*",
)

#: Names ignored when walking a tree to compute a diff (mirrors _COPY_IGNORE).
_DIFF_IGNORE_DIRS = frozenset(
    {".git", ".hg", ".svn", "__pycache__", ".mypy_cache", ".pytest_cache", ".ipynb_checkpoints"}
)


# --------------------------------------------------------------------------- #
# ArtifactView
# --------------------------------------------------------------------------- #

class ArtifactView:
    """Read-oriented view of one artifact tree (``incumbent/`` or ``candidate/``).

    Checks receive this and read the manuscript, partitioned files, and the
    numbers artifact through it. The view never mutates the tree; it only
    resolves paths under ``root`` and reads them defensively.
    """

    def __init__(self, root: Path, config: Config) -> None:
        self.root: Path = Path(root)
        self.config: Config = config

    # -- single-file read --------------------------------------------------- #
    def read(self, rel: str) -> str:
        """Return the UTF-8 text of ``rel`` (relative to ``root``).

        Missing files yield ``""`` rather than raising, so a check can treat an
        absent artifact as an empty one and downgrade itself to CHECK_ERROR on
        its own terms. Decoding never raises (``errors="replace"``).
        """
        path = self._resolve(rel)
        if not path.is_file():
            return ""
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    # -- partition enumeration --------------------------------------------- #
    def files(self, partition: str) -> list[Path]:
        """Resolve the configured globs for ``partition`` to concrete files.

        ``partition`` is one of ``code|snapshot|output|prose|raw`` (the fields
        of :class:`contracts.Partitions`). Globs are evaluated relative to
        ``root``. Results are de-duplicated and sorted for determinism. Run-
        internal directories are never returned.
        """
        patterns = _partition_patterns(self.config).get(partition, [])
        out: set[Path] = set()
        for pat in patterns:
            for p in self.root.glob(_normalize_glob(pat)):
                if p.is_file() and not _is_run_internal(p, self.root):
                    out.add(p)
        return sorted(out)

    # -- semantic numbers artifact ----------------------------------------- #
    def numbers(self) -> dict:
        """Load ``cfg.numbers_artifact`` (JSON) if present, else ``{}``.

        A malformed or unreadable artifact yields ``{}``; the calling check is
        responsible for deciding whether absence is a CHECK_ERROR. We import
        ``json`` lazily and never raise out of here.
        """
        import json

        rel = self.config.numbers_artifact
        if not rel:
            return {}
        path = self._resolve(rel)
        if not path.is_file():
            return {}
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            data = json.loads(text)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    # -- internals ---------------------------------------------------------- #
    def _resolve(self, rel: str) -> Path:
        """Resolve ``rel`` under ``root``, refusing escapes via ``..``.

        An absolute ``rel`` or one that climbs out of ``root`` is clamped to a
        guaranteed-missing path so a check sees an empty artifact instead of
        reading something outside the workspace.
        """
        candidate = (self.root / rel)
        try:
            resolved = candidate.resolve()
            root_resolved = self.root.resolve()
        except OSError:
            return candidate
        if resolved == root_resolved or _is_relative_to(resolved, root_resolved):
            return candidate
        # Escape attempt: return a path that cannot exist.
        return self.root / "__out_of_tree__" / rel.replace("..", "_")


def view(root: Path, cfg: Config) -> ArtifactView:
    """Factory mirroring the CONTRACTS.md signature."""
    return ArtifactView(Path(root), cfg)


# --------------------------------------------------------------------------- #
# Run preparation / layout
# --------------------------------------------------------------------------- #

def prepare_run(cfg: Config) -> RunPaths:
    """Create the run layout in a local temp root off any Dropbox path.

    Steps:
      1. Choose ``run_root``: if ``cfg.project_root`` resolves under a cloud-
         synced path, use ``LOCAL_TEMP_BASE / ("aer_" + token)`` where ``token``
         is a deterministic hash of the resolved project root; otherwise nest
         under the project itself (``<project>/.aer_run``). Either way the root
         is stable across resume because nothing here uses wall-clock.
      2. Copy the project tree -> ``incumbent/`` (idempotent: only copied if
         ``incumbent/`` does not already exist, so resume reuses prior work).
      3. Create ``sealed/``, ``artifacts/``, ``judge_scratch/`` (and an empty
         ``candidate/`` slot is left for :func:`make_candidate`).

    Returns a fully-populated :class:`RunPaths`.
    """
    project_root = Path(cfg.project_root).resolve()
    token = run_token(cfg)

    if _under_cloud_sync(project_root):
        run_root = LOCAL_TEMP_BASE / f"aer_{token}"
    else:
        run_root = project_root / f".aer_run_{token}"

    run_root.mkdir(parents=True, exist_ok=True)

    incumbent = run_root / "incumbent"
    candidate = run_root / "candidate"
    sealed = run_root / "sealed"
    artifacts = run_root / "artifacts"
    judge_scratch = run_root / "judge_scratch"

    for d in (sealed, artifacts, judge_scratch):
        d.mkdir(parents=True, exist_ok=True)

    # Populate incumbent only on first prepare; resume keeps the prior tree.
    # When the run root nests under the project (non-Dropbox layout), exclude
    # the run-root directory itself so the copy never recurses into its own
    # destination. shutil.copytree's ``ignore`` callback only sees basenames,
    # so we exclude by the run-root's directory name.
    if not incumbent.exists():
        _copy_tree(project_root, incumbent, extra_ignore=(run_root.name,))

    return RunPaths(
        run_root=run_root,
        incumbent=incumbent,
        candidate=candidate,
        sealed=sealed,
        artifacts=artifacts,
        judge_scratch=judge_scratch,
    )


def run_token(cfg: Config) -> str:
    """Deterministic 16-hex token derived from the resolved project root.

    Stable across runs/resume (no wall-clock). Two distinct projects get
    distinct roots, so concurrent reviews of different projects do not collide.
    """
    key = str(Path(cfg.project_root).resolve()).casefold().encode("utf-8", "replace")
    return hashlib.sha256(key).hexdigest()[:16]


def make_candidate(run: RunPaths) -> Path:
    """Create a fresh ``candidate/`` as a clean copy of ``incumbent/``.

    Any prior candidate is removed first so the drafter always starts from the
    canonical incumbent. Returns the candidate path.
    """
    _rmtree(run.candidate)
    _copy_tree(run.incumbent, run.candidate)
    return run.candidate


def promote(run: RunPaths) -> None:
    """Atomically replace ``incumbent/`` with the current ``candidate/``.

    Strategy: move the old incumbent aside to a sibling temp name, rename
    candidate -> incumbent, then delete the old incumbent. The rename is the
    commit point; a crash before it leaves the old incumbent intact, and a
    crash after it leaves the new incumbent intact with at most a stale
    ``*.old`` directory to garbage-collect on the next prepare.
    """
    if not run.candidate.exists():
        raise FileNotFoundError(f"no candidate to promote at {run.candidate}")

    old = run.incumbent.with_name(run.incumbent.name + ".old")
    _rmtree(old)

    if run.incumbent.exists():
        os.replace(run.incumbent, old)
    try:
        os.replace(run.candidate, run.incumbent)
    except OSError:
        # Roll back: restore the old incumbent if the commit rename failed.
        if old.exists() and not run.incumbent.exists():
            os.replace(old, run.incumbent)
        raise
    _rmtree(old)


def discard_candidate(run: RunPaths) -> None:
    """Drop the current candidate (the "revert" is simply not promoting)."""
    _rmtree(run.candidate)


def copy_back(run: RunPaths, cfg: Config, out_dir: str) -> None:
    """Copy the final incumbent + run artifacts back to ``out_dir``.

    A one-level ``.bak`` of any file we are about to overwrite is taken first
    (mirrors the deliverables contract in §9). The incumbent tree is copied
    over ``out_dir``; the run's ``artifacts/`` directory is copied to
    ``out_dir/aer_artifacts/``. Writes tolerate Dropbox locks via a short
    retry inside :func:`_copy_file_with_bak`.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # 1. Incumbent tree -> out_dir, with per-file .bak of anything overwritten.
    for src in _iter_files(run.incumbent):
        rel = src.relative_to(run.incumbent)
        dst = out / rel
        _copy_file_with_bak(src, dst)

    # 2. Run artifacts -> out_dir/aer_artifacts (no .bak needed; namespaced).
    art_out = out / "aer_artifacts"
    if run.artifacts.exists():
        for src in _iter_files(run.artifacts):
            rel = src.relative_to(run.artifacts)
            dst = art_out / rel
            _copy_file_with_bak(src, dst)


# --------------------------------------------------------------------------- #
# Environment scrub (secrets + determinism)
# --------------------------------------------------------------------------- #

def scrub_env(base: Optional[dict] = None, cfg: Optional[Config] = None) -> dict:
    """Return a NEW env dict with secrets stripped and determinism vars added.

    Removes ``ANTHROPIC_API_KEY`` and anything whose name matches
    ``(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)`` (case-insensitive), except names
    on the explicit allow-list. Then layers determinism settings from
    ``cfg.determinism`` over sane single-thread defaults:

      OMP_NUM_THREADS / OPENBLAS_NUM_THREADS / MKL_NUM_THREADS / NUMEXPR_NUM_THREADS
      / VECLIB_MAXIMUM_THREADS = "1"
      PYTHONHASHSEED = "0" (overridable)
      LC_ALL / LANG = "C" (overridable via cfg.determinism["locale"])

    ``cfg.determinism`` may carry, per the config schema:
      ``omp_num_threads`` (int), ``seed_env`` (dict[str, str]), ``locale`` (str),
      and/or an ``env`` (dict[str, str]) of arbitrary extra determinism vars.
    The original mapping is never mutated; the secret-stripped result is a fresh
    ``dict`` safe to hand to ``subprocess`` and to log (it holds no secrets).
    """
    source = os.environ if base is None else base
    scrubbed: dict[str, str] = {}
    for name, value in source.items():
        if _is_secret_env_name(name):
            continue
        scrubbed[str(name)] = str(value)

    # Determinism defaults (applied first so cfg can override them).
    thread_default = "1"
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        scrubbed[var] = thread_default
    scrubbed["PYTHONHASHSEED"] = "0"
    scrubbed["LC_ALL"] = "C"
    scrubbed["LANG"] = "C"

    det = (cfg.determinism if cfg is not None else None) or {}
    if isinstance(det, dict):
        omp = det.get("omp_num_threads")
        if omp is not None:
            omp_s = str(omp)
            for var in (
                "OMP_NUM_THREADS",
                "OPENBLAS_NUM_THREADS",
                "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS",
                "VECLIB_MAXIMUM_THREADS",
            ):
                scrubbed[var] = omp_s

        locale = det.get("locale")
        if locale:
            scrubbed["LC_ALL"] = str(locale)
            scrubbed["LANG"] = str(locale)

        seed_env = det.get("seed_env")
        if isinstance(seed_env, dict):
            for k, v in seed_env.items():
                scrubbed[str(k)] = str(v)

        extra = det.get("env")
        if isinstance(extra, dict):
            for k, v in extra.items():
                # Never let a determinism override re-introduce a secret name.
                if not _is_secret_env_name(k):
                    scrubbed[str(k)] = str(v)

    return scrubbed


# --------------------------------------------------------------------------- #
# Secret scan + redaction
# --------------------------------------------------------------------------- #

def secret_scan(root: Path) -> list[dict]:
    """Scan ``root`` for secret-bearing files; return a list of findings.

    Each finding is a dict::

        {
          "rel": "<path relative to root, POSIX separators>",
          "kind": "filename" | "content",
          "reason": "<which pattern matched>",
          "exclude": True | False,   # filename hits are excluded wholesale;
                                     # content hits are redacted in place
        }

    Run-internal directories and obvious binaries are skipped. Reading is
    best-effort and never raises. Results are sorted by ``rel`` for determinism.
    """
    root = Path(root)
    findings: list[dict] = []
    if not root.exists():
        return findings

    for path in _iter_files(root):
        if _is_run_internal(path, root):
            continue
        rel = path.relative_to(root).as_posix()
        name = path.name

        fn_reason = _filename_secret_reason(name)
        if fn_reason is not None:
            findings.append(
                {"rel": rel, "kind": "filename", "reason": fn_reason, "exclude": True}
            )
            # A flagged filename is excluded wholesale; no need to scan content.
            continue

        if _looks_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for sig_name, pattern in _SECRET_CONTENT_SIGNATURES:
            if pattern.search(text):
                findings.append(
                    {"rel": rel, "kind": "content", "reason": sig_name, "exclude": False}
                )
                break  # one reason per file is enough to mark it for redaction

    findings.sort(key=lambda f: (f["rel"], f["kind"]))
    return findings


def redact_workspace(src: Path, dst: Path, findings: Iterable[dict]) -> Path:
    """Build a redacted copy of ``src`` at ``dst`` using ``findings``.

    Files flagged with ``exclude=True`` (filename hits) are omitted entirely.
    Files flagged ``exclude=False`` (content hits) are copied with their secret
    spans replaced by a ``[REDACTED:<reason>]`` marker. Every other file is
    copied verbatim. Returns ``dst``.

    Used to construct the reviewer's workspace so no credential reaches the
    Codex subprocess. The redaction is applied per-line/per-match using the
    same signature patterns, so even a content hit that the scan reported only
    once has all of its occurrences masked.
    """
    src = Path(src)
    dst = Path(dst)
    _rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)

    findings = list(findings)
    excluded = {f["rel"] for f in findings if f.get("exclude")}
    redact_rels = {f["rel"] for f in findings if not f.get("exclude")}

    for path in _iter_files(src):
        if _is_run_internal(path, src):
            continue
        rel = path.relative_to(src).as_posix()
        if rel in excluded:
            continue
        out_path = dst / Path(rel)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if rel in redact_rels and not _looks_binary(path):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                # Could not read to redact: drop the file rather than risk a leak.
                continue
            out_path.write_text(_redact_text(text), encoding="utf-8", errors="replace")
        else:
            _copy_file(path, out_path)

    return dst


def _redact_text(text: str) -> str:
    """Mask every secret signature occurrence in ``text``."""
    for sig_name, pattern in _SECRET_CONTENT_SIGNATURES:
        if sig_name == "assigned_secret":
            # Preserve the KEY= prefix; mask only the captured value group.
            def _mask_assigned(m: "re.Match[str]") -> str:
                whole = m.group(0)
                value = m.group(1)
                return whole.replace(value, f"[REDACTED:{sig_name}]")

            text = pattern.sub(_mask_assigned, text)
        else:
            text = pattern.sub(f"[REDACTED:{sig_name}]", text)
    return text


# --------------------------------------------------------------------------- #
# Diff discipline
# --------------------------------------------------------------------------- #

def assert_diff_allowed(
    incumbent: Path,
    candidate: Path,
    allowed_partitions: list[str],
    cfg: Config,
) -> list[str]:
    """Return human-readable violation strings for a candidate diff.

    Three classes of violation (per §4 "Diff discipline" and CONTRACTS.md):
      (a) any change under ``cfg.partitions.raw``, ``cfg.partitions.snapshot``,
          or ``cfg.protected_paths`` — raw inputs and the snapshot are READ-ONLY
          to the drafter;
      (b) any changed file outside ``allowed_partitions`` (a file's partition is
          resolved against ``cfg.partitions``; an unclassified changed file is
          treated as ``"code"``, matching the conservative reexec rule);
      (c) total changed line count exceeding ``cfg.diff_budget_lines``.

    An empty list means the diff is allowed. The function only inspects files;
    it does not modify either tree.
    """
    incumbent = Path(incumbent)
    candidate = Path(candidate)
    violations: list[str] = []

    changed = _changed_files(incumbent, candidate)  # set[str] rel POSIX paths
    classifier = _PartitionClassifier(cfg)
    allowed = set(allowed_partitions or [])

    snapshot_globs = list(cfg.partitions.snapshot or [])
    raw_globs = list(getattr(cfg.partitions, "raw", []) or [])
    protected_globs = list(cfg.protected_paths or [])

    total_changed_lines = 0
    for rel in sorted(changed):
        # (a) raw / snapshot / protected — read-only to the drafter.
        if _rel_matches_any(rel, raw_globs):
            violations.append(
                f"raw inputs are read-only: '{rel}' was modified (matches partitions.raw)"
            )
        if _rel_matches_any(rel, snapshot_globs):
            violations.append(
                f"snapshot is read-only: '{rel}' was modified (matches partitions.snapshot)"
            )
        if _rel_matches_any(rel, protected_globs):
            violations.append(
                f"protected path modified: '{rel}' (matches protected_paths)"
            )

        # (b) out-of-partition. Raw/snapshot edits already reported under (a);
        # avoid a duplicate 'outside allowed' line for the same file when those
        # partitions are not in allowed_partitions (they never should be).
        part = classifier.partition_of(rel)
        if (part not in allowed
                and not _rel_matches_any(rel, snapshot_globs)
                and not _rel_matches_any(rel, raw_globs)):
            violations.append(
                f"out-of-scope edit: '{rel}' is partition '{part}', "
                f"not in allowed {sorted(allowed)}"
            )

        # (c) accumulate changed-line count across all changed files.
        total_changed_lines += _changed_line_count(incumbent / rel, candidate / rel)

    budget = cfg.diff_budget_lines
    if budget is not None and total_changed_lines > budget:
        violations.append(
            f"diff budget exceeded: {total_changed_lines} changed lines > "
            f"diff_budget_lines={budget}"
        )

    return violations


# --------------------------------------------------------------------------- #
# Partition resolution (shared with reexec via _partition_patterns)
# --------------------------------------------------------------------------- #

def _partition_patterns(cfg: Config) -> dict[str, list[str]]:
    """Map each partition name to its configured globs (possibly empty)."""
    p = cfg.partitions
    return {
        "code": list(p.code or []),
        "snapshot": list(p.snapshot or []),
        "output": list(p.output or []),
        "prose": list(p.prose or []),
        "raw": list(getattr(p, "raw", []) or []),
    }


class _PartitionClassifier:
    """Classify a project-relative path into a partition name.

    Resolution order is deterministic: ``raw`` > ``snapshot`` > ``output`` >
    ``prose`` > ``code``. A path matching no glob is ``"code"`` (conservative),
    so an unclassified change is treated as reproduction-relevant. The order
    places the most restrictive partition first so a file that (mis)matches
    several globs is governed by the strongest rule.
    """

    _ORDER = ("raw", "snapshot", "output", "prose", "code")

    def __init__(self, cfg: Config) -> None:
        self._patterns = _partition_patterns(cfg)

    def partition_of(self, rel: str) -> str:
        for part in self._ORDER:
            if _rel_matches_any(rel, self._patterns.get(part, [])):
                return part
        return "code"


# --------------------------------------------------------------------------- #
# Path / glob helpers
# --------------------------------------------------------------------------- #

def _normalize_glob(pat: str) -> str:
    """Normalize a config glob to forward slashes for ``Path.glob``."""
    return pat.replace("\\", "/")


def _rel_matches_any(rel: str, patterns: Iterable[str]) -> bool:
    """True if POSIX-relative ``rel`` matches any of ``patterns``.

    Uses :func:`pathlib.PurePosixPath.full_match` when available (Python 3.13+),
    which supports the ``**`` recursive wildcard with correct semantics; falls
    back to :func:`fnmatch` otherwise. Both ``rel`` and patterns are normalized
    to forward slashes.
    """
    from pathlib import PurePosixPath

    rel_norm = rel.replace("\\", "/")
    pp = PurePosixPath(rel_norm)
    for pat in patterns:
        pat_norm = _normalize_glob(pat)
        try:
            if pp.full_match(pat_norm):  # type: ignore[attr-defined]
                return True
        except AttributeError:
            import fnmatch

            if fnmatch.fnmatch(rel_norm, pat_norm):
                return True
            # Approximate ** for the fnmatch fallback: collapse '**/' so a
            # top-level file also matches a recursive pattern.
            if "**/" in pat_norm and fnmatch.fnmatch(rel_norm, pat_norm.replace("**/", "")):
                return True
    return False


def _is_relative_to(path: Path, base: Path) -> bool:
    """Backport-safe ``path.is_relative_to(base)``."""
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _under_cloud_sync(path: Path) -> bool:
    """True if any component of the resolved ``path`` names a cloud-sync root."""
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    parts = [p.casefold() for p in resolved.parts]
    return any(marker in parts for marker in _CLOUD_SYNC_MARKERS)


def _is_run_internal(path: Path, root: Path) -> bool:
    """True if ``path`` lives inside a nested run root relative to ``root``.

    The only run-internal tree that can appear *under a project root* is the
    nested run directory the non-Dropbox layout creates (``.aer_run_<token>/``).
    We flag a path iff any of its components (relative to ``root``) is such a
    directory. We deliberately do NOT key off the bare names
    ``incumbent``/``artifacts``/``output``/... because a real project may use
    those as legitimate top-level directories; when ``root`` is itself the
    incumbent or candidate, its children are project content and must not be
    filtered.
    """
    try:
        rel_parts = path.resolve().relative_to(root.resolve()).parts
    except (ValueError, OSError):
        return False
    return any(part.startswith(".aer_run_") for part in rel_parts)


def _filename_secret_reason(name: str) -> Optional[str]:
    """Return the matched filename pattern if ``name`` looks secret-bearing."""
    import fnmatch

    lname = name.casefold()
    for pat in _SECRET_FILENAME_PATTERNS:
        if fnmatch.fnmatch(lname, pat.casefold()):
            return pat
    return None


def _is_secret_env_name(name: str) -> bool:
    """True if an env var ``name`` should be stripped as a secret."""
    if not name:
        return False
    if name in _SECRET_NAME_ALLOW:
        return False
    if name.upper() == "ANTHROPIC_API_KEY":
        return True
    return bool(_SECRET_NAME_RE.search(name))


# --------------------------------------------------------------------------- #
# File-system primitives (copy / remove / diff) with Dropbox-lock tolerance
# --------------------------------------------------------------------------- #

def _iter_files(root: Path) -> Iterable[Path]:
    """Yield every file under ``root`` (skipping VCS/cache dirs), deterministic."""
    root = Path(root)
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune ignored directories in place for both speed and correctness.
        # Also prune nested run roots so a project that contains its own run
        # directory (non-Dropbox layout) is never walked into.
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _DIFF_IGNORE_DIRS and not d.startswith(".aer_run_")
        )
        for fname in sorted(filenames):
            yield Path(dirpath) / fname


def _copy_tree(src: Path, dst: Path, extra_ignore: Iterable[str] = ()) -> None:
    """Copy ``src`` -> ``dst`` honoring the ignore patterns, lock-tolerant.

    ``extra_ignore`` adds directory/file basenames to drop (used to exclude the
    run-root directory when the run nests under the project, so the copy cannot
    recurse into its own destination). A hard guard also skips any directory
    that resolves to ``dst`` itself — defense in depth against a destination
    living under the source on a resume.
    """
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst_resolved = dst.resolve()
    extra = frozenset(extra_ignore)

    def _ignore(dirpath: str, names: list[str]) -> set[str]:
        ignored = set(_COPY_IGNORE(dirpath, names))
        ignored |= {n for n in names if n in extra}
        # Never descend into the destination tree if it is nested under src.
        base = Path(dirpath)
        for n in names:
            try:
                if (base / n).resolve() == dst_resolved:
                    ignored.add(n)
            except OSError:
                pass
        return ignored

    shutil.copytree(
        src,
        dst,
        ignore=_ignore,
        copy_function=_copy_file,
        dirs_exist_ok=True,
    )


def _copy_file(src: str | Path, dst: str | Path) -> None:
    """Copy a single file with a short retry for transient Dropbox locks."""
    src_p = Path(src)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    last: Optional[BaseException] = None
    for _ in range(4):
        try:
            shutil.copy2(src_p, dst_p)
            return
        except PermissionError as exc:  # WinError 32 / 5 during sync
            last = exc
            _brief_backoff()
        except OSError as exc:
            last = exc
            _brief_backoff()
    if last is not None:
        raise last


def _copy_file_with_bak(src: Path, dst: Path) -> None:
    """Copy ``src`` -> ``dst``; if ``dst`` exists, snapshot it to ``dst.bak`` first.

    One-level ``.bak`` only: an existing ``dst.bak`` is overwritten so repeated
    copy-backs do not accumulate ``.bak.bak`` chains.
    """
    dst = Path(dst)
    if dst.exists():
        bak = dst.with_name(dst.name + ".bak")
        try:
            if bak.exists():
                _force_remove(bak)
            shutil.copy2(dst, bak)
        except OSError:
            # A failed backup must not block the copy-back itself.
            pass
    _copy_file(src, dst)


def _rmtree(path: Path) -> None:
    """Remove a directory tree, clearing read-only bits, tolerant of locks."""
    path = Path(path)
    if not path.exists():
        return
    for _ in range(4):
        try:
            shutil.rmtree(path, onerror=_on_rm_error)
            return
        except OSError:
            _brief_backoff()
    # Final attempt; let a persistent failure surface.
    shutil.rmtree(path, onerror=_on_rm_error)


def _force_remove(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    try:
        path.unlink()
    except OSError:
        pass


def _on_rm_error(func, path, exc_info) -> None:
    """``shutil.rmtree`` onerror: clear read-only and retry once."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _brief_backoff() -> None:
    """Short sleep for lock retries. Tiny and bounded; never used in fingerprint
    logic, so it does not affect determinism of any hashed state."""
    import time

    time.sleep(0.2)


# --------------------------------------------------------------------------- #
# Diff computation (content-hash based, ignores VCS/cache)
# --------------------------------------------------------------------------- #

def _file_digest(path: Path) -> Optional[str]:
    """SHA-256 of a file's bytes, or ``None`` if it cannot be read."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _tree_digests(root: Path) -> dict[str, Optional[str]]:
    """Map ``rel POSIX path -> content digest`` for every file under ``root``."""
    out: dict[str, Optional[str]] = {}
    root = Path(root)
    for path in _iter_files(root):
        if _is_run_internal(path, root):
            continue
        rel = path.relative_to(root).as_posix()
        out[rel] = _file_digest(path)
    return out


def _changed_files(incumbent: Path, candidate: Path) -> set[str]:
    """Set of rel POSIX paths that differ between the two trees.

    A file counts as changed if it is added, removed, or has a different
    content digest. Run-internal and VCS/cache files are excluded.
    """
    a = _tree_digests(incumbent)
    b = _tree_digests(candidate)
    changed: set[str] = set()
    for rel in set(a) | set(b):
        if a.get(rel) != b.get(rel):
            changed.add(rel)
    return changed


def _read_lines(path: Path) -> list[str]:
    try:
        if not path.is_file():
            return []
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _changed_line_count(incumbent_file: Path, candidate_file: Path) -> int:
    """Number of changed lines between two file versions (unified-diff sense).

    Uses :class:`difflib.SequenceMatcher` so the count reflects inserted plus
    deleted lines, matching how a reviewer would read a diff budget. A pure
    addition (new file) counts its full length; a deletion counts the removed
    length.
    """
    import difflib

    a = _read_lines(Path(incumbent_file))
    b = _read_lines(Path(candidate_file))
    if a == b:
        return 0
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    changed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace":
            changed += max(i2 - i1, j2 - j1)
        elif tag == "delete":
            changed += i2 - i1
        elif tag == "insert":
            changed += j2 - j1
    return changed


def _looks_binary(path: Path) -> bool:
    """Heuristic: a file is binary if its first 8 KiB contains a NUL byte."""
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(8192)
    except OSError:
        return True
    return b"\x00" in chunk
