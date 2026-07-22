"""Offline regression test for the WRDS fail-fast guard (wrds_connect.py).

Runs entirely without contacting WRDS: the connection builder is stubbed out,
so no real login attempt is ever made and no account is touched. Run it after
editing wrds_connect.py or upgrading the `wrds` package to confirm the
safety contract still holds:

    python test_wrds_connect.py

Properties verified:
  A. Missing / wrong-path .pgpass -> WRDSAuthError, ZERO connection attempts.
  B. Present-but-stale .pgpass     -> WRDSAuthError, EXACTLY ONE attempt, and
                                      the interactive prompt is never reached.
  C. The CLI --check path is offline and returns exit code 2 on failure.
  D. $WRDS_USERNAME is honored at call time.
  E. An explicit username argument overrides $WRDS_USERNAME.
  F. $PGPASSFILE is honored and authoritative (a missing path does not fall back).
  G. A supplied password authenticates directly, bypassing .pgpass, with one
     attempt, no prompt, and the password never echoed in the error.
  H. $WRDS_PASSWORD is honored at call time.
"""
import builtins
import getpass
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import wrds.sql as wsql  # noqa: E402
import wrds_connect as wc  # noqa: E402

results = []

# Snapshot the environment so the env-var tests cannot leak between checks.
_ENV_KEYS = ("WRDS_USERNAME", "PGUSER", "PGPASSFILE", "WRDS_PASSWORD")
_saved_env = {k: os.environ.get(k) for k in _ENV_KEYS}


def set_env(key, value):
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS" if cond else "FAIL"), "-", name)


# Start from a clean credential environment.
for _k in _ENV_KEYS:
    set_env(_k, None)

attempts = {"n": 0}
captured = {}
orig_builder = wsql.Connection._Connection__make_sa_engine_conn
orig_input, orig_getpass = builtins.input, getpass.getpass


def counting_builder_fail(self, raise_err=False):
    attempts["n"] += 1
    captured["user"] = self._username
    captured["pass"] = self._password
    self.engine = None
    if raise_err:
        raise RuntimeError("simulated auth failure (no network)")


def tripwire(*_a, **_k):
    prompted["hit"] = True
    raise AssertionError("a real interactive prompt was reached")


prompted = {"hit": False}

# --- A. Missing pgpass: an explicit non-existent path fails with no attempt ---
wsql.Connection._Connection__make_sa_engine_conn = counting_builder_fail

bogus = os.path.join(tempfile.gettempdir(), "wrds_missing_pgpass_test.conf")
if os.path.exists(bogus):
    os.remove(bogus)
attempts["n"] = 0
try:
    wc.connect(username="testuser", pgpass=bogus)
    check("A: missing pgpass raises", False)
except wc.WRDSAuthError:
    check("A: missing pgpass raises WRDSAuthError", True)
except BaseException as e:
    check(f"A: missing pgpass raises WRDSAuthError (got {type(e).__name__})", False)
check("A: zero connection attempts for missing pgpass", attempts["n"] == 0)

# --- B. Present-but-stale pgpass: one attempt, prompt never reached ----------
builtins.input = tripwire
getpass.getpass = tripwire

stale = os.path.join(tempfile.gettempdir(), "wrds_stale_pgpass_test.conf")
with open(stale, "w", encoding="utf-8") as fh:
    fh.write("wrds-pgdata.wharton.upenn.edu:9737:wrds:testuser:STALEPASSWORD\n")

ok, _ = wc.preflight(username="testuser", pgpass=stale)
check("B: preflight accepts well-formed stale line", ok)

attempts["n"] = 0
prompted["hit"] = False
try:
    wc.connect(username="testuser", pgpass=stale)
    check("B: stale pgpass raises", False)
except wc.WRDSAuthError:
    check("B: stale pgpass raises WRDSAuthError", True)
except BaseException as e:
    check(f"B: stale pgpass raises WRDSAuthError (got {type(e).__name__})", False)
check("B: exactly one connection attempt", attempts["n"] == 1)
check("B: interactive prompt never reached", prompted["hit"] is False)
check("B: pgpass path sends an empty password (libpq reads the file)", captured.get("pass") == "")

# --- C. CLI --check is offline and returns 2 for a bad explicit path --------
builtins.input, getpass.getpass = orig_input, orig_getpass
check("C: --check returns 2 for missing pgpass", wc._main(["--check", "--pgpass", bogus]) == 2)

# --- D/E. Account fast-path: $WRDS_USERNAME honored, explicit arg wins -------
alice = os.path.join(tempfile.gettempdir(), "wrds_alice_pgpass_test.conf")
with open(alice, "w", encoding="utf-8") as fh:
    fh.write("wrds-pgdata.wharton.upenn.edu:9737:wrds:alice:SECRET\n")

set_env("PGUSER", None)
set_env("PGPASSFILE", None)
set_env("WRDS_USERNAME", "alice")
ok_d, _ = wc.preflight(pgpass=alice)            # username comes from the env
check("D: $WRDS_USERNAME honored for matching line", ok_d)
ok_d2, _ = wc.preflight(pgpass=stale)           # stale holds only a 'testuser' line
check("D: $WRDS_USERNAME=alice rejects testuser-only pgpass", not ok_d2)

ok_e, _ = wc.preflight(username="testuser", pgpass=stale)
check("E: explicit username overrides $WRDS_USERNAME", ok_e)

# --- F. File fast-path: $PGPASSFILE honored and authoritative ---------------
set_env("WRDS_USERNAME", None)
set_env("PGUSER", None)
set_env("PGPASSFILE", alice)
check("F: $PGPASSFILE resolved", wc.resolve_pgpass() == alice)

missing = os.path.join(tempfile.gettempdir(), "wrds_no_such_pgpass.conf")
if os.path.exists(missing):
    os.remove(missing)
set_env("PGPASSFILE", missing)
check("F: $PGPASSFILE to a missing file does not fall back", wc.resolve_pgpass() is None)

# --- G. Supplied password authenticates directly and bypasses .pgpass -------
wsql.Connection._Connection__make_sa_engine_conn = counting_builder_fail
builtins.input = tripwire
getpass.getpass = tripwire
for _k in _ENV_KEYS:
    set_env(_k, None)

attempts["n"] = 0
prompted["hit"] = False
captured.clear()
err_msg = ""
try:
    # Bogus pgpass on purpose: a supplied password must ignore it entirely.
    wc.connect(username="walter", password="HUNTER2", pgpass=bogus)
    check("G: password path raises on wrong password", False)
except wc.WRDSAuthError as e:
    err_msg = str(e)
    check("G: password path raises WRDSAuthError", True)
except BaseException as e:
    check(f"G: password path raises WRDSAuthError (got {type(e).__name__})", False)
check("G: .pgpass bypassed (one attempt despite a bogus pgpass path)", attempts["n"] == 1)
check(
    "G: builder received the supplied username and password",
    captured.get("user") == "walter" and captured.get("pass") == "HUNTER2",
)
check("G: interactive prompt never reached", prompted["hit"] is False)
check("G: the password is never echoed in the error message", "HUNTER2" not in err_msg)

# --- H. $WRDS_PASSWORD honored at call time ---------------------------------
set_env("WRDS_USERNAME", "walter")
set_env("WRDS_PASSWORD", "ENVPASS")
attempts["n"] = 0
captured.clear()
try:
    wc.connect()  # username and password both from the environment
except wc.WRDSAuthError:
    pass
check(
    "H: $WRDS_PASSWORD honored (builder got the env username and password)",
    captured.get("user") == "walter" and captured.get("pass") == "ENVPASS",
)

# --- restore + cleanup ------------------------------------------------------
wsql.Connection._Connection__make_sa_engine_conn = orig_builder
builtins.input, getpass.getpass = orig_input, orig_getpass
for k, v in _saved_env.items():
    set_env(k, v)
for f in (bogus, stale, alice):
    if os.path.exists(f):
        os.remove(f)

print()
n_pass = sum(1 for _, ok in results if ok)
print(f"{n_pass}/{len(results)} checks passed")
sys.exit(0 if n_pass == len(results) else 1)
