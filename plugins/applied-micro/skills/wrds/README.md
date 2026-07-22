# wrds

A Claude Code and Codex skill for connecting to and querying **WRDS (Wharton Research Data Services)** from Python. Its central component is a fail-fast connection guard that validates your credentials offline before any network call and makes at most one authentication attempt, so an unattended agent session cannot trigger the repeated failed logins that lock a WRDS account. Alongside the guard, the skill documents the databases the author works with most (Compustat, CRSP, FactSet, I/B/E/S, and the SEC Analytics Suite) with query patterns, table maps, and identifier-linking recipes.

## When to use

Claude Code and Codex load this skill whenever a task involves WRDS, for example:

- Downloading, querying, or exploring data from any WRDS-hosted database (Compustat, CRSP, FactSet, I/B/E/S, and others).
- Working with WRDS tables or libraries, or joining WRDS datasets to one another.
- Looking up variable definitions or checking coverage in a WRDS dataset.

It is scoped to WRDS specifically and does not trigger on general SQL or database questions unrelated to WRDS.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/wrds/` for Claude Code or
`~/.agents/skills/wrds/` for Codex. Both hosts use the frontmatter description
to discover WRDS tasks, then read `SKILL.md` and follow its connection and query
patterns. Invoke it explicitly with `/wrds` in Claude Code, `$wrds` in Codex, or
by naming the skill. Once loaded, it instructs the agent to connect only through
the bundled guard and never to call `wrds.Connection()` directly.

## Requirements

- **A WRDS subscription and account.** WRDS is a paid, licensed service; this skill provides no credentials and grants no access. You supply your own account, and access to any given library (Compustat, CRSP, FactSet, and so on) depends on what your institution subscribes to.
- **Python 3** with the WRDS client library:
  ```bash
  pip install wrds
  ```
  The client depends on `pandas` and the PostgreSQL driver stack that `wrds` installs. `raw_sql()` and `get_table()` return pandas DataFrames; convert to `polars` downstream if you prefer.
- **A configured `.pgpass` credentials file** (or a password supplied through the environment). See the next section.

## Credentials

Authentication uses the standard libpq `.pgpass` mechanism, and every credential is resolved from an argument or an environment variable at call time. No password is ever stored in a script, in `SKILL.md`, or in any version-controlled file. External users configure the skill entirely through environment variables and the standard `.pgpass` file.

**Account (username):** set `WRDS_USERNAME` (the skill also honors the libpq-standard `PGUSER`):

```bash
# PowerShell
$env:WRDS_USERNAME = "your_wrds_username"

# bash / zsh
export WRDS_USERNAME="your_wrds_username"
```

**Password:** the recommended path is a `.pgpass` file rather than an environment password. Create a `.pgpass` file whose single relevant line has the libpq five-field form:

```
wrds-pgdata.wharton.upenn.edu:9737:wrds:your_wrds_username:your_password
```

Point the `PGPASSFILE` environment variable at that file, or place it at the OS-default libpq location so libpq finds it without any variable:

- **Windows:** `%APPDATA%\postgresql\pgpass.conf`
- **macOS / Linux:** `~/.pgpass` (restrict its permissions with `chmod 600 ~/.pgpass`)

```bash
# Explicitly point at a file anywhere:
export PGPASSFILE="/path/to/your/.pgpass"     # bash / zsh
$env:PGPASSFILE = "C:\path\to\your\.pgpass"   # PowerShell
```

The credential-resolution order the guard applies is:

- **Account:** an explicit `username=` argument, then `$WRDS_USERNAME`, then `$PGUSER`.
- **Credentials file:** an explicit `pgpass=` argument, then `$PGPASSFILE`, then the OS-default libpq location. A file named explicitly (by argument or by `$PGPASSFILE`) is authoritative: if it does not exist, the guard fails loudly rather than silently falling back to another account.
- **Password:** an explicit `password=` argument, then `$WRDS_PASSWORD`. When a password is supplied this way, the guard authenticates directly with that username and password and the `.pgpass` file is bypassed. This is the path for credentials passed in a single command; keep the password in the environment and never write it to a file.

> The script defaults were tuned for the author's own machine and are not meant for external use. Set `WRDS_USERNAME` and configure your own `.pgpass` (or `PGPASSFILE`) so the skill authenticates as your account against your credentials file.

## The connection guard

`scripts/wrds_connect.py` exists because a naive `wrds.Connection()` is unsafe to run unattended. When the `.pgpass` file is missing, points nowhere, or holds an expired password, the `wrds` package silently falls back to an interactive `input()`/`getpass()` prompt and then retries the connection. In an agent session there is no human to answer the prompt, so the run either hangs on stdin or fails and is retried, and WRDS locks an account after a few consecutive failed logins (unlocking requires a request to WRDS support).

The guard closes that hole:

1. **Preflight.** It parses the `.pgpass` file offline and confirms a usable line exists for the WRDS host before any network call, so the common misconfiguration costs zero login attempts. Run it on its own with `--check`:
   ```bash
   python scripts/wrds_connect.py --check
   ```
2. **No interactive fallback.** It neutralizes the `wrds` package's credential prompt through two independent defenses, so a present-but-stale password can never open a prompt.
3. **At most one attempt,** with a connection timeout, then it stops.
4. **A loud, actionable error.** On any authentication or configuration problem it raises `WRDSAuthError` carrying an explanatory message instead of prompting, hanging, or retrying.

When `WRDSAuthError` is raised, the correct response is to stop and refresh the credentials, not to re-run. The contract holds for both the `.pgpass` path and the direct-password path: one attempt, no prompt, no retry.

Connection pattern used throughout the skill:

```python
import sys
sys.path.insert(0, "<skills-directory>/wrds/scripts")   # ~/.claude/skills or ~/.agents/skills
from wrds_connect import connect, WRDSAuthError

try:
    db = connect()                 # one guarded attempt; account/file/password from env
except WRDSAuthError as e:
    print(e)                       # STOP — surface to the user, do not retry
    raise
try:
    df = db.raw_sql("SELECT * FROM comp.funda LIMIT 10")
finally:
    db.close()
```

## Folder contents

- **`SKILL.md`** — the instructions Claude Code or Codex loads: the fail-fast connection contract, the connection and schema-peek patterns, library and table maps for FactSet ownership tables and the SEC Analytics Suite (DEF 14A filings, CIK linking via `wciklink_*`), and query best practices (filter in SQL, cache to parquet, close connections).
- **`scripts/wrds_connect.py`** — the connection guard: offline preflight, interactive-prompt suppression, single-attempt connect, and `WRDSAuthError`. Importable as a module (`connect`, `preflight`, `WRDSAuthError`) and runnable as a CLI (`--check` for an offline validation, no argument for one guarded live test).
- **`scripts/peek_tables.py`** — a schema-exploration helper that prints columns, types, comments, and a few sample rows for a list of `(library, table)` pairs, faster than browsing the WRDS web manual. Edit its `TABLES` list for whatever you are exploring.
- **`scripts/check_html_preservation.py`** — checks whether HTML markup is preserved in `wrds_sec_search.filing_*` payloads for a given table, form, and date range, since pre-processing varies by era and matters for parsing.
- **`scripts/test_wrds_connect.py`** — tests for the guard's credential resolution and fail-fast behavior.

## Limitations and platform notes

- **A subscription is mandatory.** Without a WRDS account and the relevant library subscriptions, the skill cannot connect or return data. A "permission denied" on a table generally means your account lacks that subscription.
- **The guard is protective by design.** It will refuse to keep trying. When it stops with `WRDSAuthError`, fix the credentials (confirm a current password at the WRDS website, update your `.pgpass`, re-run `--check` to confirm offline) and only then run again. Do not defeat the guard by calling `wrds.Connection()` directly, because that reopens the lockout risk.
- **Network-bound queries.** WRDS queries run over the network and are slow for large tables. Push date, identifier, and country filters into SQL, and cache results locally as parquet rather than re-downloading.
- **OS-default `.pgpass` path differs by platform.** The guard resolves `%APPDATA%\postgresql\pgpass.conf` on Windows and `~/.pgpass` elsewhere when `PGPASSFILE` is unset. Setting `PGPASSFILE` explicitly works identically on every platform and is the most portable option.
- The database-specific documentation in `SKILL.md` (FactSet ownership tables, the SEC Analytics Suite, index-constituent notes) reflects the libraries the author has access to and is non-exhaustive. Use `db.list_libraries()` and `db.list_tables(library=...)` to discover what your own account can reach.
