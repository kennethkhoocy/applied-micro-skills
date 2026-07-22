"""Configuration loading, validation, the partition linter, and settled-decision
re-use for adversarial-empirical-review (spec §7, §9; CONTRACTS.md config.py).

Responsibilities
----------------
* ``load(path)`` parses the run's JSON config, maps the nested objects into the
  typed dataclasses declared in :mod:`contracts` (``Partitions``,
  ``JudgePanelCfg``, ``Tolerance``, ``Budget``), coerces the ``PanelKind`` enums,
  validates the required keys, and keeps the original dict in ``Config.raw``.
* ``lint_partitions(cfg)`` produces human-readable SETUP warnings for files under
  ``project_root`` that match no partition glob (which would silently skip
  re-execution under the fail-safe rule) and for prose-partition files that carry
  a generated numeric macro (which must instead trigger re-execution).
* ``load_decisions`` / ``decision_is_live`` implement the content-hash-scoped
  settled-decision store (``decisions.json``): a recorded resolution is honoured
  on a re-run only while both its claim hash and its target content hash still
  match, so a settled decision self-invalidates when its claim or target changes.

The module imports only shared contract types and the standard library, and the
loader is the single place that raises (``ConfigError``); the linter and the
decision helpers never raise for ordinary inputs.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from contracts import (
    CONSEQUENTIAL_CLASSES,
    Budget,
    Config,
    JudgePanelCfg,
    PanelKind,
    Partitions,
    Tolerance,
)


class ConfigError(Exception):
    """Raised when the run config is missing a required key or is malformed."""


# Keys the run cannot proceed without. ``manuscript`` and ``tables_dir`` live
# under the nested ``artifact`` object in the spec's example config but are
# flattened onto ``Config``; ``project_root`` is top-level.
_REQUIRED = ("project_root", "manuscript", "tables_dir")

# Files we never expect to be partition-classified; excluded from the
# unclassified-file warning so the linter flags genuine source, not run debris.
_LINT_IGNORE_DIRS = frozenset(
    {".git", ".hg", ".svn", "__pycache__", ".ipynb_checkpoints",
     ".mypy_cache", ".pytest_cache", ".venv", "venv", "node_modules",
     ".firecrawl"}
)
_LINT_IGNORE_NAMES = frozenset(
    {".gitignore", ".gitattributes", "decisions.json", "progress.json",
     "audit.json", "run_summary.json"}
)
_LINT_IGNORE_SUFFIXES = frozenset({".bak"})

# A \newcommand / \def whose *body* (the brace-delimited replacement text) is a
# pure number, e.g. ``\newcommand{\betahat}{0.042}`` or ``\def\nobs{12,345}``.
# Such a macro embeds a generated value in a prose file and so must trigger
# re-execution rather than being treated as inert prose.
_NUMERIC_BODY = r"-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?\*?"
_NEWCOMMAND_NUMERIC = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand)\s*\*?\s*\{\s*\\[A-Za-z@]+\s*\}"
    r"(?:\s*\[\s*\d+\s*\])?"          # optional arity, e.g. [0]
    r"\s*\{\s*(?:\$)?\s*" + _NUMERIC_BODY + r"\s*(?:\$)?\s*\}"
)
_DEF_NUMERIC = re.compile(
    r"\\def\s*\\[A-Za-z@]+\s*\{\s*(?:\$)?\s*" + _NUMERIC_BODY + r"\s*(?:\$)?\s*\}"
)


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #

def load(path: str | Path) -> Config:
    """Parse, validate, and materialize the run config at ``path``.

    Raises
    ------
    ConfigError
        If the file is missing, is not valid JSON, is not a JSON object, or omits
        one of the required keys (``project_root``, ``manuscript``,
        ``tables_dir``).
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {p}") from exc
    except OSError as exc:  # pragma: no cover - unusual IO failure
        raise ConfigError(f"could not read config file {p}: {exc}") from exc

    try:
        raw: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config file {p} is not valid JSON: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(
            f"config file {p} must contain a JSON object at the top level, "
            f"got {type(raw).__name__}"
        )

    artifact = raw.get("artifact") or {}
    if not isinstance(artifact, dict):
        raise ConfigError("config key 'artifact' must be an object if present")

    # Resolve the flattened required values, tolerating either the nested
    # `artifact.{manuscript,tables_dir}` form from the spec example or a
    # top-level placement.
    manuscript = artifact.get("manuscript", raw.get("manuscript"))
    tables_dir = artifact.get("tables_dir", raw.get("tables_dir"))
    flattened = {
        "project_root": raw.get("project_root"),
        "manuscript": manuscript,
        "tables_dir": tables_dir,
    }
    missing = [k for k in _REQUIRED if not flattened.get(k)]
    if missing:
        raise ConfigError(
            "config is missing required key(s): "
            + ", ".join(missing)
            + " (expected 'project_root' at top level and "
            "'manuscript'/'tables_dir' under 'artifact')"
        )

    loop = raw.get("loop") or {}
    if not isinstance(loop, dict):
        raise ConfigError("config key 'loop' must be an object if present")
    rebuild = raw.get("rebuild") or {}
    if not isinstance(rebuild, dict):
        raise ConfigError("config key 'rebuild' must be an object if present")
    battery = raw.get("battery") or {}
    if not isinstance(battery, dict):
        raise ConfigError("config key 'battery' must be an object if present")

    partitions = _partitions(artifact.get("partitions"))
    builtin_map = _builtin(battery.get("builtin"))
    required_checks = _required_checks(raw.get("required_checks"))
    snapshot_from_raw = bool(raw.get("snapshot_from_raw", False))
    raw_rebuild_command = _opt_str(rebuild.get("from_raw_command"))
    raw_rebuild_argv = _opt_argv(rebuild.get("from_raw_argv"), key="rebuild.from_raw_argv")
    frt = rebuild.get("from_raw_timeout")
    raw_rebuild_timeout = (
        None if frt is None else _int(frt, default=0, key="rebuild.from_raw_timeout")
    )

    numbers_artifact = _opt_str(artifact.get("numbers_artifact"))
    if numbers_artifact:
        norm = numbers_artifact.replace("\\", "/")
        if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or ".." in norm.split("/"):
            raise ConfigError(
                "artifact.numbers_artifact must be a project-relative path without "
                f"'..' segments, got {numbers_artifact!r} (an absolute or escaping "
                "path would let workspace operations reach outside the project copy)"
            )

    if snapshot_from_raw:
        # Fail-closed activation: from-raw mode without its inputs is a config
        # error, never a silently-degraded run.
        if not partitions.raw:
            raise ConfigError(
                "snapshot_from_raw is true but artifact.partitions.raw is empty; "
                "declare the raw-input globs (the pre-cleaning data files)"
            )
        if not raw_rebuild_command and not raw_rebuild_argv:
            raise ConfigError(
                "snapshot_from_raw is true but neither rebuild.from_raw_command nor "
                "rebuild.from_raw_argv is configured; declare the command that runs "
                "the full raw -> tables pipeline"
            )
        # The ultimate from-raw test is byte identity of the regenerated tables.
        # Enabling the mode adds it to the required-checks certification gate so
        # an unevaluated or failing identity check blocks convergence; disabling
        # the check explicitly (battery.builtin) is the visible opt-out.
        entry = builtin_map.get("builtin.raw_table_identity", {})
        enabled = entry.get("enabled", True) if isinstance(entry, dict) else bool(entry)
        if enabled and "builtin.raw_table_identity" not in required_checks:
            required_checks = list(required_checks) + ["builtin.raw_table_identity"]

    cfg = Config(
        project_root=str(flattened["project_root"]),
        manuscript=str(manuscript),
        tables_dir=str(tables_dir),
        numbers_artifact=numbers_artifact,
        partitions=partitions,
        protected_paths=_str_list(artifact.get("protected_paths")),
        rebuild_command=_opt_str(rebuild.get("command")),
        rebuild_target=rebuild.get("target")
        if isinstance(rebuild.get("target"), dict)
        else None,
        rebuild_working_dir=str(rebuild.get("working_dir", ".")),
        determinism=_dict(raw.get("determinism")),
        tolerance=_tolerance(raw.get("tolerance")),
        checks_dir=str(battery.get("checks_dir", "checks/")),
        builtin=builtin_map,
        N=_int(loop.get("N"), default=6, key="loop.N"),
        max_drafter_retries=_int(
            loop.get("max_drafter_retries"), default=3, key="loop.max_drafter_retries"
        ),
        diff_budget_lines=_int(
            loop.get("diff_budget_lines"), default=200, key="loop.diff_budget_lines"
        ),
        judge_panel=_judge_panel(loop.get("judge_panel")),
        classifier_enabled=bool(_get(raw, "classifier", "enabled", default=True)),
        escalation_classes=_escalation_classes(raw.get("escalation_classes")),
        required_checks=required_checks,
        budget=_budget(raw.get("budget")),
        snapshot_from_raw=snapshot_from_raw,
        raw_rebuild_command=raw_rebuild_command,
        raw_rebuild_argv=raw_rebuild_argv,
        raw_rebuild_working_dir=str(rebuild.get("from_raw_working_dir", ".")),
        raw_rebuild_timeout=raw_rebuild_timeout,
        raw=raw,
    )
    return cfg


# --------------------------------------------------------------------------- #
# Sub-object coercion helpers
# --------------------------------------------------------------------------- #

def _partitions(obj: Any) -> Partitions:
    if obj is None:
        return Partitions()
    if not isinstance(obj, dict):
        raise ConfigError("artifact.partitions must be an object")
    return Partitions(
        code=_str_list(obj.get("code")),
        snapshot=_str_list(obj.get("snapshot")),
        output=_str_list(obj.get("output")),
        prose=_str_list(obj.get("prose")),
        raw=_str_list(obj.get("raw")),
    )


def _tolerance(obj: Any) -> Tolerance:
    if obj is None:
        return Tolerance()
    if not isinstance(obj, dict):
        raise ConfigError("tolerance must be an object")
    rel = obj.get("relative", 1e-6)
    try:
        rel_f = float(rel)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"tolerance.relative must be a number, got {rel!r}") from exc
    return Tolerance(
        display_precision=bool(obj.get("display_precision", True)),
        relative=rel_f,
    )


def _budget(obj: Any) -> Budget:
    if obj is None:
        return Budget()
    if not isinstance(obj, dict):
        raise ConfigError("budget must be an object")
    wall = obj.get("wall_clock_min")
    wall_i: int | None
    if wall is None:
        wall_i = None
    else:
        wall_i = _int(wall, default=0, key="budget.wall_clock_min")
    return Budget(
        wall_clock_min=wall_i,
        preflight=bool(obj.get("preflight", True)),
    )


def _judge_panel(obj: Any) -> JudgePanelCfg:
    if obj is None:
        return JudgePanelCfg()
    if not isinstance(obj, dict):
        raise ConfigError("loop.judge_panel must be an object")
    return JudgePanelCfg(
        routine=_panel_kind(obj.get("routine"), PanelKind.ALL_CODEX, "loop.judge_panel.routine"),
        escalate_to=_panel_kind(
            obj.get("escalate_to"), PanelKind.CROSS_FAMILY, "loop.judge_panel.escalate_to"
        ),
        size=_int(obj.get("size"), default=3, key="loop.judge_panel.size"),
        supermajority=_int(
            obj.get("supermajority"), default=2, key="loop.judge_panel.supermajority"
        ),
    )


def _panel_kind(value: Any, default: PanelKind, key: str) -> PanelKind:
    if value is None:
        return default
    if isinstance(value, PanelKind):
        return value
    try:
        return PanelKind(str(value))
    except ValueError as exc:
        valid = ", ".join(k.value for k in PanelKind)
        raise ConfigError(
            f"{key} must be one of {{{valid}}}, got {value!r}"
        ) from exc


def _builtin(obj: Any) -> dict[str, dict[str, Any]]:
    if obj is None:
        return {}
    if not isinstance(obj, dict):
        raise ConfigError("battery.builtin must be an object")
    out: dict[str, dict[str, Any]] = {}
    for name, spec in obj.items():
        # Keys may be written bare ("placeholder_scan") or fully qualified
        # ("builtin.placeholder_scan"); normalize to the qualified id, which is
        # what every consumer (checks_builtin._enabled, the raw-mode opt-out,
        # generation options) looks up.
        key = str(name)
        if not key.startswith("builtin."):
            key = "builtin." + key
        if spec is None:
            out[key] = {}
        elif isinstance(spec, dict):
            out[key] = dict(spec)
        elif isinstance(spec, bool):
            # Tolerate the shorthand `"check": true`.
            out[key] = {"enabled": spec}
        else:
            raise ConfigError(
                f"battery.builtin['{name}'] must be an object or boolean, "
                f"got {type(spec).__name__}"
            )
    return out


def _escalation_classes(obj: Any) -> list[str]:
    if obj is None:
        return list(CONSEQUENTIAL_CLASSES)
    return _str_list(obj)


def _required_checks(obj: Any) -> list[str]:
    # The default fail-closed certification gate is the table-number crux. An explicit
    # list (including the empty list, to disable the gate) overrides it.
    if obj is None:
        return ["builtin.table_source_agreement"]
    return _str_list(obj)


# --------------------------------------------------------------------------- #
# Scalar / list helpers
# --------------------------------------------------------------------------- #

def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _opt_argv(value: Any, *, key: str) -> list[str] | None:
    """An optional argv list (exact tokens, no shell parsing). Preferred over a
    command string on Windows, where POSIX shlex mangles backslash paths."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value:
        raise ConfigError(f"{key} must be a non-empty list of strings")
    return [str(v) for v in value]


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    raise ConfigError(f"expected a list of strings, got {type(value).__name__}")


def _dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    raise ConfigError(f"expected an object, got {type(value).__name__}")


def _int(value: Any, *, default: int, key: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool):  # bool is an int subclass; reject explicitly
        raise ConfigError(f"{key} must be an integer, got a boolean")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{key} must be an integer, got {value!r}") from exc


def _get(raw: dict, *keys: str, default: Any = None) -> Any:
    cur: Any = raw
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


# --------------------------------------------------------------------------- #
# Partition linter
# --------------------------------------------------------------------------- #

def lint_partitions(cfg: Config) -> list[str]:
    """Return human-readable SETUP warnings about the partition configuration.

    Two classes of warning (spec §5, §7):

    (a) Files under ``project_root`` that match *no* partition glob. Under the
        fail-safe re-execution rule an unclassified file is treated
        conservatively, but a misclassification should still surface so the user
        can place the file in the right partition instead of relying on the
        fallback.
    (b) Prose-partition files that contain a *generated numeric macro* — a
        ``\\newcommand`` / ``\\def`` whose body is a bare number. Such a macro
        embeds a regenerated value in prose; the file must trigger re-execution,
        and the user is warned to move the macro into a generated output file (or
        to confirm the partitioning).

    The linter reads files but never raises for ordinary inputs; unreadable files
    are reported rather than propagated.
    """
    warnings: list[str] = []
    root = Path(cfg.project_root)

    parts = cfg.partitions
    all_globs: list[str] = (
        list(parts.code) + list(parts.snapshot) + list(parts.output)
        + list(parts.prose) + list(parts.raw)
    )
    # Snapshot/output/protected globs may legitimately point outside the prose
    # tree; protected paths also count as "classified" for the purpose of (a).
    classified_globs = all_globs + list(cfg.protected_paths)

    if not root.exists():
        warnings.append(
            f"[partitions] project_root does not exist: {root} "
            "(cannot scan for unclassified files)"
        )
        # Still lint any prose globs we can resolve relative to a missing root?
        # Nothing to read, so return what we have.
        return warnings

    prose_set = _resolve_globs(root, parts.prose)

    for f in _iter_project_files(root):
        rel = f.relative_to(root)
        rel_posix = rel.as_posix()

        if not _matches_any(rel_posix, classified_globs):
            warnings.append(
                f"[partitions] unclassified file matches no partition glob: "
                f"{rel_posix} (will be treated as 'code' and force re-execution; "
                "classify it explicitly to silence this)"
            )

        if f in prose_set:
            hit = _numeric_macro_in(f)
            if hit is not None:
                macro, body = hit
                warnings.append(
                    f"[partitions] prose file {rel_posix} defines a generated "
                    f"numeric macro {macro} = {body!r}; this will force "
                    "re-execution. Move generated values into a numbers artifact "
                    "or output file, or confirm the partitioning."
                )

    return warnings


def raw_lint_blockers(cfg: Config, warnings: list[str]) -> list[str]:
    """The lint warnings that BLOCK a from-raw run (empty outside raw mode).

    From-raw independence rests on the purge deleting every committed
    intermediate, and the purge can only target classified files — so in raw
    mode an unclassified file is a coverage hole (a stale intermediate could
    survive the purge and feed the pipeline), and SETUP must halt until every
    project file matches a partition glob.
    """
    if not getattr(cfg, "snapshot_from_raw", False):
        return []
    return [w for w in warnings if "unclassified file" in w]


def _iter_project_files(root: Path):
    for f in root.rglob("*"):
        if not f.is_file():
            continue
        # ``.aer_run_<token>/`` is the audit's own scratch (a prior or current
        # run root living under the project); its contents are harness state,
        # not project files, and must never count as unclassified.
        if any(part in _LINT_IGNORE_DIRS or part.startswith(".aer_run_")
               for part in f.relative_to(root).parts):
            continue
        if f.name in _LINT_IGNORE_NAMES:
            continue
        if f.suffix in _LINT_IGNORE_SUFFIXES:
            continue
        yield f


def _resolve_globs(root: Path, globs: list[str]) -> set[Path]:
    out: set[Path] = set()
    for g in globs:
        for m in root.glob(g):
            if m.is_file():
                out.add(m)
    return out


def _matches_any(rel_posix: str, globs: list[str]) -> bool:
    name = rel_posix.rsplit("/", 1)[-1]
    for g in globs:
        gp = g.replace("\\", "/")
        # fnmatch on POSIX-normalized paths; also match against the bare name so
        # a glob like "*.tex" without a directory prefix still matches nested
        # files the way a partition author intends.
        if fnmatch.fnmatch(rel_posix, gp) or fnmatch.fnmatch(name, gp):
            return True
        # Support the common "dir/**/*.ext" recursive form, which fnmatch only
        # honours when "**" is collapsed; also try a "**/"-prefixed variant.
        if "**" in gp and fnmatch.fnmatch(rel_posix, gp.replace("**/", "")):
            return True
        if not gp.startswith("**/") and fnmatch.fnmatch(rel_posix, "**/" + gp):
            return True
    return False


def _numeric_macro_in(path: Path) -> tuple[str, str] | None:
    """Return ``(macro_name, body)`` for the first generated numeric macro found
    in ``path``, or ``None``. Comment lines (``%`` to end of line) are ignored."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for raw_line in text.splitlines():
        line = _strip_tex_comment(raw_line)
        if "\\newcommand" in line or "\\providecommand" in line or "\\renewcommand" in line:
            m = _NEWCOMMAND_NUMERIC.search(line)
            if m:
                return _macro_parts(m.group(0))
        if "\\def" in line:
            m = _DEF_NUMERIC.search(line)
            if m:
                return _macro_parts(m.group(0))
    return None


def _strip_tex_comment(line: str) -> str:
    out_chars: list[str] = []
    escaped = False
    for ch in line:
        if escaped:
            out_chars.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out_chars.append(ch)
            escaped = True
            continue
        if ch == "%":
            break
        out_chars.append(ch)
    return "".join(out_chars)


def _macro_parts(matched: str) -> tuple[str, str]:
    name_m = re.search(r"\\[A-Za-z@]+", matched.split("{", 1)[1] if "{" in matched else matched)
    # The first control sequence after the command name is the defined macro.
    seqs = re.findall(r"\\[A-Za-z@]+", matched)
    macro = seqs[1] if len(seqs) >= 2 else (seqs[0] if seqs else "?")
    body_m = re.search(r"\{\s*(?:\$)?\s*(" + _NUMERIC_BODY + r")\s*(?:\$)?\s*\}\s*$", matched)
    body = body_m.group(1) if body_m else ""
    return macro, body


# --------------------------------------------------------------------------- #
# Settled decisions (decisions.json) — content-hash-scoped
# --------------------------------------------------------------------------- #

def decisions_path(cfg: Config) -> Path:
    """Canonical location of the settled-decision store for a project."""
    return Path(cfg.project_root) / "decisions.json"


def load_decisions(cfg: Config) -> dict:
    """Load ``decisions.json`` from ``project_root`` as a plain dict.

    Returns an empty dict when the file is absent or unreadable; a malformed file
    is reported via a ``"_error"`` key rather than raised, so a corrupt decision
    store degrades to "no settled decisions" instead of halting the run. The
    expected shape is::

        {"decisions": [
            {"claim_hash": "...", "target_content_hash": "...",
             "outcome": "...", ...},
            ...
        ]}

    but a bare top-level list is also accepted and normalized.
    """
    p = decisions_path(cfg)
    if not p.exists():
        return {"decisions": []}
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - unusual IO failure
        return {"decisions": [], "_error": f"could not read {p}: {exc}"}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"decisions": [], "_error": f"{p} is not valid JSON: {exc}"}

    if isinstance(data, list):
        return {"decisions": list(data)}
    if isinstance(data, dict):
        if "decisions" not in data or not isinstance(data.get("decisions"), list):
            data = dict(data)
            data["decisions"] = []
        return data
    return {"decisions": [], "_error": f"{p} has unexpected top-level type"}


def decision_is_live(decision: dict, claim_hash: str, target_hash: str) -> bool:
    """A settled decision is *live* only while both content hashes still match.

    A decision recorded against ``{claim_hash, target_content_hash}`` may be
    re-used on a subsequent run to avoid re-litigating a settled matter, but only
    when the current claim hash and the current target content hash both equal the
    ones stored with the decision (spec §8, §9). If either side of the underlying
    content has changed, the decision is stale and must be re-adjudicated.
    """
    if not isinstance(decision, dict):
        return False
    stored_claim = decision.get("claim_hash")
    stored_target = decision.get("target_content_hash")
    if stored_claim is None or stored_target is None:
        return False
    return stored_claim == claim_hash and stored_target == target_hash


def find_live_decision(
    decisions: dict, claim_hash: str, target_hash: str
) -> dict | None:
    """Return the first live decision matching both hashes, or ``None``.

    Convenience for the driver: scans ``load_decisions(...)`` output and applies
    :func:`decision_is_live` to each entry.
    """
    for d in decisions.get("decisions", []):
        if decision_is_live(d, claim_hash, target_hash):
            return d
    return None
