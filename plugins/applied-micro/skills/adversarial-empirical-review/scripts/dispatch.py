"""Agentic dispatch: Codex subprocess wrapper + typed AgentRequest builders.

The Claude-vs-Codex split (CONTRACTS.md): Python can launch Codex directly as a
subprocess but cannot launch Claude subagents. Therefore Codex roles (reviewer,
``all_codex`` judges, the classifier) run inline via :func:`codex_exec`, while
Claude roles (drafter, the Claude member of a ``cross_family`` panel) are returned
as :class:`AgentRequest` objects for the orchestrator to fulfil with the Agent
tool. The functions below either call Codex or *build a request* accordingly.

Windows specifics:
* The ``codex`` binary is resolved via ``shutil.which("codex")`` and falls back to
  the npm-global shim ``%APPDATA%\\npm\\codex.cmd``,
  because ``subprocess`` on Windows does not consult the PATHEXT/``.cmd`` resolution
  the shell does (a bare ``"codex"`` raises ``FileNotFoundError``).
* Every Codex invocation passes ``--dangerously-bypass-approvals-and-sandbox``:
  Codex 0.133.0's ``read-only`` / ``workspace-write`` sandboxes fail on Windows
  with ``windows sandbox: spawn setup refused`` (openai/codex#24259); only
  full-access runs reliably.

The subprocess environment is scrubbed of ``ANTHROPIC_API_KEY`` (and obvious
unrelated secrets) so a Codex worker never sees Claude credentials. This module
deliberately does NOT import ``workspace.py`` (to avoid coupling the judge path to
the full workspace machinery); a small inline scrub is used instead.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from contracts import (
    AgentRequest,
    Config,
    OpenIssue,
    PanelKind,
    RunPaths,
    Adjudication,
)

#: npm-global fallback for the Codex CLI shim on this Windows host.
_CODEX_FALLBACK = os.path.join(os.environ.get("APPDATA", ""), "npm", "codex.cmd")

#: Explicit Claude keys always stripped before launching any Codex subprocess.
_SECRET_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_API_KEY",
)

#: Codex needs its OWN credentials to authenticate, so names under these prefixes are
#: PRESERVED even though they look secret-like. Everything else matching the secret
#: pattern below is stripped, so a reviewer/judge never inherits unrelated credentials.
_CODEX_AUTH_PREFIXES = ("OPENAI", "CODEX", "CHATGPT")
_SECRET_NAME_RE = re.compile(
    r"(SECRET|PASSWORD|PASSWD|CREDENTIAL|_TOKEN$|_API_KEY$|ANTHROPIC|CLAUDE"
    r"|^AWS_|^GITHUB|^GH_|^SLACK|^HF_|^HUGGINGFACE|^GOOGLE_|^GCP_|^AZURE_|^GEMINI)",
    re.IGNORECASE,
)


def _is_secret_env(name: str) -> bool:
    """True if env var ``name`` should be stripped from a Codex subprocess (Codex's own
    auth under _CODEX_AUTH_PREFIXES is preserved)."""
    if any(name.upper().startswith(p) for p in _CODEX_AUTH_PREFIXES):
        return False
    return bool(_SECRET_NAME_RE.search(name))


class CodexError(RuntimeError):
    """Raised on a nonzero Codex exit or a timeout.

    The driver catches this to mark the affected step ``INFRASTRUCTURE_ERROR``
    (retry, then halt-for-human) rather than treating it as a substantive result.
    """


def _resolve_codex() -> str:
    """Locate the Codex CLI robustly on Windows.

    Prefers ``shutil.which("codex")`` (honours PATH + PATHEXT); falls back to the
    known npm-global ``codex.cmd`` shim. Raises :class:`CodexError` if neither
    resolves so the caller can surface an infrastructure failure.
    """
    found = shutil.which("codex")
    if found:
        return found
    if Path(_CODEX_FALLBACK).exists():
        return _CODEX_FALLBACK
    raise CodexError(
        "Codex CLI not found: 'codex' is not on PATH and the npm-global "
        f"fallback {_CODEX_FALLBACK!r} does not exist."
    )


def _scrub_env(no_network: bool) -> dict[str, str]:
    """Return a copy of ``os.environ`` with secrets removed.

    Inlined here (rather than importing ``workspace.scrub_env``) to keep the judge
    dispatch path decoupled from the workspace module.

    ``no_network`` is best-effort on Windows: there is no portable, in-process way
    to deny a child process all network access without OS-level support
    (firewall rule, job object, container, or separate-user sandbox). As a minimal
    measure we unset HTTP(S) proxy variables and set ``NO_PROXY=*`` and a couple of
    common "offline" hints. **Documented limitation:** a Codex worker launched with
    ``--dangerously-bypass-approvals-and-sandbox`` retains latent network reach;
    hard isolation requires OS support and is a deferred hardening item (spec §6,
    §10). Judge inputs are fully inline precisely so no network read is needed.
    """
    env = dict(os.environ)
    for k in list(env):
        if k in _SECRET_ENV_KEYS or _is_secret_env(k):
            env.pop(k, None)
    if no_network:
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                    "ALL_PROXY", "all_proxy"):
            env.pop(var, None)
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
        # Hint to tools that honour it; not a guarantee.
        env.setdefault("CODEX_OFFLINE", "1")
    return env


def codex_exec(
    prompt: str,
    cwd: str,
    output_last_message: str | None = None,
    no_network: bool = False,
    model: str = "gpt-5.5",
    reasoning: str = "xhigh",
    timeout: int = 1800,
) -> str:
    """Run one Codex ``exec`` turn and return its last message.

    Command:
        codex exec -m <model> --skip-git-repo-check
                   --dangerously-bypass-approvals-and-sandbox
                   -c model_reasoning_effort=<reasoning>
                   -C <cwd> [-o <output_last_message>]

    The prompt is delivered on stdin. ``encoding="utf-8", errors="replace"`` guards
    against non-UTF-8 bytes in Codex output on Windows. The environment is scrubbed
    of Claude credentials; ``no_network`` applies the best-effort proxy unset
    described in :func:`_scrub_env`.

    Returns the last assistant message: the contents of ``output_last_message`` if
    that path was supplied (Codex writes the final message there), otherwise
    captured stdout. Raises :class:`CodexError` on a nonzero exit or timeout so the
    driver can mark the step ``INFRASTRUCTURE_ERROR``.
    """
    codex = _resolve_codex()
    work = Path(cwd)
    work.mkdir(parents=True, exist_ok=True)

    cmd = [
        codex, "exec",
        "-m", model,
        "--skip-git-repo-check",
        "--dangerously-bypass-approvals-and-sandbox",
        "-c", f"model_reasoning_effort={reasoning}",
        "-C", str(work),
    ]
    if output_last_message:
        out_path = Path(output_last_message)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["-o", str(out_path)]

    env = _scrub_env(no_network)

    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            cwd=str(work),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise CodexError(
            f"Codex timed out after {timeout}s (cwd={work})."
        ) from exc
    except FileNotFoundError as exc:
        raise CodexError(f"Codex binary not launchable: {codex!r} ({exc}).") from exc

    if proc.returncode != 0:
        stderr_tail = (proc.stderr or "")[-2000:]
        stdout_tail = (proc.stdout or "")[-1000:]
        raise CodexError(
            f"Codex exited {proc.returncode} (cwd={work}).\n"
            f"--- stderr (tail) ---\n{stderr_tail}\n"
            f"--- stdout (tail) ---\n{stdout_tail}"
        )

    if output_last_message:
        try:
            return Path(output_last_message).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as exc:
            raise CodexError(
                f"Codex exited 0 but the output file {output_last_message!r} "
                f"could not be read ({exc})."
            ) from exc
    return proc.stdout or ""


# --------------------------------------------------------------------------- #
# AgentRequest builders
# --------------------------------------------------------------------------- #
#
# Claude work is fulfilled by the orchestrator, so these return a *request*, not a
# call. Codex work could be executed here, but the driver builds the request and
# decides when to invoke codex_exec; for symmetry every role is expressed as an
# AgentRequest, and the driver runs Codex requests through codex_exec itself.

def build_drafter_request(
    run: RunPaths,
    open_issues: list[OpenIssue],
    cfg: Config,
) -> AgentRequest:
    """Build the drafter request (role ``"drafter"``, family ``"claude"``).

    The drafter is a Claude subagent the orchestrator dispatches via the Agent
    tool. It reads the round's prompt and the candidate artifact + ledger, edits a
    minimal diff in ``candidate/``, and writes its structured result to
    ``output_path``. ``input_paths`` therefore points at the candidate tree and the
    prompt; the open-issue list is serialized into ``meta`` so the orchestrator can
    surface it without a separate file read.
    """
    out_path = str(run.artifacts / "drafter_result.json")
    return AgentRequest(
        role="drafter",
        family="claude",
        prompt_path="prompts/drafter.md",
        input_paths=[str(run.candidate), str(run.artifacts / "ledger.json")],
        output_path=out_path,
        inline=None,
        no_network=False,
        cwd=str(run.candidate),
        meta={
            "open_issue_ids": [iss.id for iss in open_issues],
            "diff_budget_lines": cfg.diff_budget_lines,
            "allowed_partitions": {
                iss.id: list(iss.allowed_partitions) for iss in open_issues
            },
        },
    )


def build_reviewer_request(run: RunPaths, cfg: Config) -> AgentRequest:
    """Build the reviewer request (role ``"reviewer"``, family ``"codex"``).

    The reviewer is a Codex run over the scanned/redacted incumbent workspace. It
    reads the reviewer prompt and the incumbent artifact and writes structured,
    category-tagged critiques to ``output_path``. The driver executes this request
    through :func:`codex_exec` (cwd = the redacted workspace).
    """
    out_path = str(run.artifacts / "reviewer_critiques.json")
    return AgentRequest(
        role="reviewer",
        family="codex",
        prompt_path="prompts/reviewer.md",
        input_paths=[str(run.incumbent)],
        output_path=out_path,
        inline=None,
        no_network=False,
        cwd=str(run.incumbent),
        meta={
            "numbers_artifact": cfg.numbers_artifact,
            "escalation_classes": list(cfg.escalation_classes),
        },
    )


def build_judge_requests(adj: Adjudication, cfg: Config) -> list[AgentRequest]:
    """Build the panel's judge requests for one adjudication.

    Produces ``cfg.judge_panel.size`` requests. The disputed payload is delivered
    fully inline (``adj.inline_payload``) so no judge reads a file. Each judge runs
    with ``no_network=True`` and a throwaway ``cwd`` under ``run.judge_scratch``
    (derived from ``adj.dir``), never pointed at the run root or the sealed mapping.

    Panel composition:
      * ``all_codex``    -> every request family ``"codex"``.
      * ``cross_family`` -> the same, except ONE request is family ``"claude"``
        (a fresh isolated Claude subagent, dispatched by the orchestrator).

    The ``panel_kind`` carried on the request comes from ``adj.panel_kind`` (the
    kind chosen when the adjudication was built); ``cfg`` supplies the panel size.
    """
    size = cfg.judge_panel.size
    panel_kind = adj.panel_kind
    scratch_base = Path(adj.dir)
    safe_cid = str(adj.critique_id).replace("/", "_").replace("\\", "_")

    requests: list[AgentRequest] = []
    for i in range(size):
        # cross_family: make exactly the last member a fresh Claude subagent.
        family = "codex"
        if panel_kind is PanelKind.CROSS_FAMILY and i == size - 1:
            family = "claude"

        judge_cwd = str(scratch_base / f"judge_{i}")
        out_path = str(scratch_base / f"vote_{i}.json")
        requests.append(
            AgentRequest(
                role="judge",
                family=family,
                prompt_path="prompts/judge.md",
                input_paths=[],
                output_path=out_path,
                inline=adj.inline_payload,
                no_network=True,
                cwd=judge_cwd,
                meta={
                    "critique_id": safe_cid,
                    "judge_index": i,
                    "panel_kind": panel_kind.value,
                },
            )
        )
    return requests
