"""Fail-fast WRDS connection guard.

Why this exists
---------------
``wrds.Connection()`` authenticates through the libpq ``.pgpass`` file. When
that file is missing, points nowhere, or holds an expired password, the wrds
package silently falls back to an INTERACTIVE prompt (``input()`` for the
username, ``getpass()`` for the password) and then makes a second connection
attempt that raises on failure. In an automated agent session that fallback is
dangerous for two reasons:

  * the prompt has no human to answer it, so the process either hangs waiting
    on stdin or is fed junk input, and
  * WRDS locks an account after a few consecutive failed logins. An agent that
    "just retries" the failing script burns one failed login per run and can
    lock the account, after which it takes a request to WRDS support to unlock.

This guard makes WRDS connections safe to call unattended:

  1. Preflight -- verify the ``.pgpass`` file exists and contains a usable line
     for the WRDS host BEFORE any network attempt, so the common
     misconfiguration case costs zero failed logins.
  2. Neutralize the interactive fallback so a present-but-stale password can
     never trigger a prompt (two independent defenses, see ``_no_interactive_auth``).
  3. Make at most ONE connection attempt, with a timeout, then stop.
  4. On any auth or config problem, raise ``WRDSAuthError`` carrying a loud,
     actionable message instead of prompting, hanging, or retrying.

Choosing the account and credentials (resolved at call time)
------------------------------------------------------------
A different login needs no code edit -- pass an argument or export an
environment variable. Resolution happens at call time, so a variable exported
any time before the call is honored even if it was set after import.

  * Account: an explicit ``username=`` argument, else ``$WRDS_USERNAME``, else
    ``$PGUSER``.
  * Credentials file: an explicit ``pgpass=`` argument, else ``$PGPASSFILE``,
    else the OS-default libpq location. A file
    named explicitly (by argument or ``$PGPASSFILE``) is authoritative: when it
    does not exist the guard fails rather than silently falling back to the
    default file.
  * Password: an explicit ``password=`` argument, else ``$WRDS_PASSWORD``. When
    a password is supplied the guard authenticates with the username and that
    password DIRECTLY and the ``.pgpass`` file is bypassed entirely. This is the
    path for credentials a user supplies in chat; keep the password in the
    environment, never in a file.

With no arguments and no environment overrides the guard fails closed with
instructions, instead of guessing an account.

Usage from a script
-------------------
    import os, sys
    sys.path.insert(0, os.path.expanduser("~/.claude/skills/wrds/scripts"))
    from wrds_connect import connect, WRDSAuthError

    try:
        db = connect()                 # account/file/password from args or env
    except WRDSAuthError as e:
        print(e)                       # STOP. Surface to the user. Do NOT retry.
        raise
    try:
        df = db.raw_sql("SELECT 1")
    finally:
        db.close()

Usage from the CLI
------------------
    python wrds_connect.py --check     # offline: validate .pgpass only, no network
    python wrds_connect.py             # preflight + exactly ONE guarded connection test

    # PowerShell, a different account in one invocation (scoped to that run):
    #   $env:WRDS_USERNAME = "your_wrds_username"; $env:WRDS_PASSWORD = "..."; python wrds_connect.py

Exit codes: 0 = ok, 2 = auth/config problem (do not retry).
"""
from __future__ import annotations

import argparse
import builtins
import contextlib
import io
import os
import sys

WRDS_HOST = "wrds-pgdata.wharton.upenn.edu"
WRDS_PORT = "9737"
WRDS_DB = "wrds"
DEFAULT_PGPASS = None  # no baked-in path; set $PGPASSFILE or use the OS-default libpq location
DEFAULT_USERNAME = None  # no baked-in account; set $WRDS_USERNAME/$PGUSER or pass username=
CONNECT_TIMEOUT = 12  # seconds; keeps a network stall from hanging the run


class WRDSAuthError(RuntimeError):
    """Raised when WRDS credentials are missing or invalid.

    Seeing this means the caller must STOP: do not retry the connection, do not
    re-run the script, do not supply a password. Each failed attempt moves the
    account toward a lockout.
    """


def _resolve_username(username: str | None = None) -> str:
    """Resolve the WRDS account at call time.

    Precedence: an explicit argument, then ``$WRDS_USERNAME``, then ``$PGUSER``
    (the libpq standard), then the module default. Reading the environment here
    rather than at import time means a variable exported just before the call is
    still honored.
    """
    resolved = (
        username
        or os.environ.get("WRDS_USERNAME")
        or os.environ.get("PGUSER")
        or DEFAULT_USERNAME
    )
    if not resolved:
        raise WRDSAuthError(
            "No WRDS username configured. Set $WRDS_USERNAME (or $PGUSER), "
            "or pass username= explicitly."
        )
    return resolved


def _resolve_password(password: str | None = None) -> str | None:
    """Resolve a direct-auth password at call time.

    Precedence: an explicit argument, then ``$WRDS_PASSWORD``. ``None`` (or an
    empty value) means no password was supplied, so the ``.pgpass`` file is used
    instead. Reading the environment here keeps the password off disk and lets a
    caller supply it for one run without editing any script.
    """
    return password or os.environ.get("WRDS_PASSWORD") or None


def _os_default_pgpass() -> str | None:
    """The location libpq reads when PGPASSFILE is unset."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        return os.path.join(appdata, "postgresql", "pgpass.conf") if appdata else None
    return os.path.join(os.path.expanduser("~"), ".pgpass")


def resolve_pgpass(pgpass: str | None = None) -> str | None:
    """Return the ``.pgpass`` path libpq will use, exporting PGPASSFILE to match.

    Precedence: an explicit ``pgpass`` argument, then ``$PGPASSFILE``, then
    the OS-default libpq location. A source named
    explicitly (the argument or ``$PGPASSFILE``) is authoritative -- when it
    does not exist this returns ``None`` instead of falling back, so a wrong
    path fails loudly rather than silently connecting as the default account.
    """
    for explicit in (pgpass, os.environ.get("PGPASSFILE")):
        if explicit:
            if os.path.isfile(explicit):
                os.environ["PGPASSFILE"] = explicit
                return explicit
            return None  # named explicitly but absent -> do not fall back

    for path in (DEFAULT_PGPASS, _os_default_pgpass()):
        if path and os.path.isfile(path):
            os.environ["PGPASSFILE"] = path
            return path
    return None


def _split_pgpass_line(line: str) -> list[str] | None:
    """Split a pgpass line into its 5 fields, honoring backslash escapes.

    The password is the final field, so colons inside it are preserved.
    """
    fields: list[str] = []
    buf: list[str] = []
    esc = False
    for ch in line:
        if esc:
            buf.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":" and len(fields) < 4:
            fields.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    fields.append("".join(buf))
    return fields if len(fields) == 5 else None


def _line_matches(fields: list[str], username: str) -> bool:
    host, port, db, user, passwd = fields
    if not passwd:
        return False
    if host not in (WRDS_HOST, "*"):
        return False
    if port not in (WRDS_PORT, "*"):
        return False
    if db not in (WRDS_DB, "*"):
        return False
    if username and user not in (username, "*"):
        return False
    return True


def preflight(username: str | None = None, pgpass: str | None = None):
    """Offline ``.pgpass`` credential check. Returns ``(ok: bool, detail: str)``.

    Makes NO network calls, so it never costs a login attempt. A ``True`` here
    means a usable WRDS line exists in the pgpass file; it does not prove the
    password is current (only an actual connection can). This concerns the
    ``.pgpass`` path only; a directly supplied password (see ``connect``) does
    not use the pgpass file and is not checked here.
    """
    username = _resolve_username(username)
    path = resolve_pgpass(pgpass)
    if not path:
        explicit = pgpass or os.environ.get("PGPASSFILE")
        if explicit:
            return False, (
                f"the credentials file '{explicit}' (named by the pgpass "
                "argument or $PGPASSFILE) does not exist."
            )
        return False, (
            "No .pgpass file found. Set $PGPASSFILE, supply a password via "
            "$WRDS_PASSWORD, or place the file at the OS-default libpq "
            "location."
        )
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.readlines()
    except OSError as e:
        return False, f"Cannot read .pgpass at {path}: {e}"

    for line in raw:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        fields = _split_pgpass_line(s)
        if fields and _line_matches(fields, username):
            return True, f"Found WRDS credentials for '{fields[3]}' in {path}."

    target = f"{WRDS_HOST}:{WRDS_PORT}:{WRDS_DB}:{username}"
    return False, (
        f"{path} has no usable line for {target} "
        "(a matching line with a non-empty password field is required)."
    )


def _warning(detail: str, username: str | None = None) -> str:
    username = _resolve_username(username)
    path = os.environ.get("PGPASSFILE", DEFAULT_PGPASS)
    bar = "=" * 68
    return "\n".join(
        [
            bar,
            "WRDS AUTHENTICATION REQUIRED -- STOPPING TO AVOID ACCOUNT LOCKOUT",
            bar,
            "The .pgpass credentials are missing or were rejected, so the wrds",
            "package was about to fall back to an interactive username/password",
            "prompt. Unattended retries lock the WRDS account after a few failed",
            "logins, and unlocking it requires a request to WRDS support.",
            "",
            "This guard made AT MOST ONE attempt, then stopped. It did not",
            "prompt, retry, or guess a password.",
            "",
            f"Account: {username}",
            f"Reason: {detail}",
            "",
            "Fix this yourself in a terminal -- do NOT have the agent retry:",
            "  1. Confirm a current password at https://wrds-www.wharton.upenn.edu",
            "  2. Update the password in the file PGPASSFILE points to:",
            f"       {path}",
            "     The matching line has the form",
            f"       {WRDS_HOST}:{WRDS_PORT}:{WRDS_DB}:{username}:PASSWORD",
            "  3. Re-run the task once.",
            "",
            "Do NOT re-run the WRDS script repeatedly hoping it connects -- every",
            "failed attempt moves the account closer to a lockout.",
            bar,
        ]
    )


def _warning_password(username: str) -> str:
    """Failure message for the direct username+password path.

    Deliberately never includes the password.
    """
    bar = "=" * 68
    return "\n".join(
        [
            bar,
            "WRDS AUTHENTICATION FAILED -- STOPPING TO AVOID ACCOUNT LOCKOUT",
            bar,
            f"The supplied password for account '{username}' was rejected, or the",
            "connection could not be completed.",
            "",
            "This guard made AT MOST ONE attempt, then stopped. It did not",
            "prompt, retry, or guess a password.",
            "",
            "Do NOT re-run with the same or guessed passwords -- WRDS locks the",
            "account after a few consecutive failed logins, and unlocking it",
            "requires a request to WRDS support. Confirm the username and a",
            "current password with the user (or at",
            "https://wrds-www.wharton.upenn.edu), then try once more.",
            bar,
        ]
    )


@contextlib.contextmanager
def _no_interactive_auth():
    """Guarantee the wrds credential prompt can never run during a connect.

    Two independent defenses, so the guard holds even if one of them stops
    matching a future wrds release:

      1. Replace the package's private credential-prompt method so a stale
         password raises ``WRDSAuthError`` instead of prompting.
      2. Replace ``input``/``getpass`` and close ``stdin`` so that, even if the
         package internals are renamed, any prompt raises immediately rather
         than blocking the process.
    """
    import getpass
    import wrds.sql as wsql

    def _raise(*_args, **_kwargs):
        raise WRDSAuthError("interactive credential prompt suppressed")

    saved: dict = {}
    mangled = "_Connection__get_user_credentials"
    if hasattr(wsql.Connection, mangled):
        saved[mangled] = getattr(wsql.Connection, mangled)
        setattr(wsql.Connection, mangled, lambda self: _raise())

    saved["input"] = builtins.input
    saved["getpass"] = getpass.getpass
    saved["stdin"] = sys.stdin
    builtins.input = _raise
    getpass.getpass = _raise
    try:
        sys.stdin = io.StringIO("")
    except Exception:
        pass

    try:
        yield
    finally:
        if mangled in saved:
            setattr(wsql.Connection, mangled, saved[mangled])
        builtins.input = saved["input"]
        getpass.getpass = saved["getpass"]
        sys.stdin = saved["stdin"]


def _build_connection(username, password, verbose):
    """Construct a wrds.Connection with the prompt suppressed and a timeout.

    Exactly one attempt. ``password`` may be ``""`` for the pgpass path (libpq
    then reads the file) or a real secret for direct auth.
    """
    import wrds
    import wrds.sql as wsql

    connect_args = dict(wsql.WRDS_CONNECT_ARGS)
    connect_args.setdefault("connect_timeout", CONNECT_TIMEOUT)
    with _no_interactive_auth():
        return wrds.Connection(
            wrds_username=username,
            wrds_password=password,
            wrds_connect_args=connect_args,
            verbose=verbose,
        )


def connect(
    username: str | None = None,
    password: str | None = None,
    pgpass: str | None = None,
    verbose: bool = False,
):
    """Return a connected ``wrds.Connection``, or raise ``WRDSAuthError``.

    The account, credentials file, and password are resolved from the arguments
    or the environment (see the module docstring). When a password is supplied
    the guard authenticates with the username and that password directly and the
    ``.pgpass`` file is bypassed; otherwise it uses the validated ``.pgpass``
    flow. Fail-fast contract either way: at most ONE WRDS authentication
    attempt, no interactive prompt, no retry. On any problem the caller must
    STOP and surface the message, because retrying risks locking the WRDS
    account.
    """
    username = _resolve_username(username)
    password = _resolve_password(password)

    if password:
        # Direct username+password auth. .pgpass is not consulted. The original
        # exception is suppressed (`from None`) so a password-bearing connection
        # URI can never leak into the traceback.
        try:
            return _build_connection(username, password, verbose)
        except Exception:
            raise WRDSAuthError(_warning_password(username)) from None

    ok, detail = preflight(username, pgpass)
    if not ok:
        raise WRDSAuthError(_warning(detail, username))
    try:
        return _build_connection(username, "", verbose)
    except WRDSAuthError:
        raise WRDSAuthError(
            _warning(
                "the .pgpass password was rejected by WRDS (it is likely expired).",
                username,
            )
        )
    except Exception as e:  # network error, timeout, driver problem, etc.
        raise WRDSAuthError(_warning(f"the connection attempt failed: {e!r}", username))


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Fail-fast WRDS connection guard.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="offline: validate .pgpass only, make no network call",
    )
    parser.add_argument(
        "--username",
        default=None,
        help="WRDS account; defaults to $WRDS_USERNAME, then $PGUSER",
    )
    parser.add_argument(
        "--pgpass",
        default=None,
        help="credentials file; defaults to $PGPASSFILE, then the OS-default libpq location",
    )
    args = parser.parse_args(argv)

    username = _resolve_username(args.username)
    password = _resolve_password(None)  # password is read from $WRDS_PASSWORD only

    if password:
        # Direct-auth mode: nothing to validate offline beyond "a password exists".
        if args.check:
            print(
                f"[preflight] OK -- account '{username}' will authenticate with the "
                "supplied $WRDS_PASSWORD; .pgpass is not used."
            )
            return 0
        try:
            db = connect(username, password=password)
        except WRDSAuthError as e:
            print(e, file=sys.stderr)
            return 2
        try:
            db.raw_sql("SELECT 1")
            print(f"[connect] OK -- authenticated as '{username}' with the supplied password.")
        finally:
            db.close()
        return 0

    ok, detail = preflight(username, args.pgpass)
    if not ok:
        print(_warning(detail, username), file=sys.stderr)
        return 2
    print(f"[preflight] OK -- {detail}")
    if args.check:
        return 0

    try:
        db = connect(username, pgpass=args.pgpass)
    except WRDSAuthError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        db.raw_sql("SELECT 1")
        print("[connect] OK -- authenticated and ran SELECT 1.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(_main())
