# stata

A Claude Code and Codex skill that drives Stata through **pystata**, Stata's official Python integration, rather than shelling out to `.do` files or launching `StataBE-64.exe` as a subprocess. It keeps a single live Stata session inside the Python process, so commands and whole do-files run through `stata.run(...)`, data moves between Stata and pandas in memory without intermediate `.dta` files, stored results come back as plain Python dicts, and a failing command raises a real Python exception instead of leaving a log to parse. The skill was developed against **StataNow 19.5 BE**.

## When to use

Claude Code and Codex load this skill for statistical work where Stata is the natural tool, for example when a request:

- Asks to run Stata commands, generate Stata output, or run a `.do` file.
- Estimates econometric models (regressions, IV, difference-in-differences, RDD, panel data, clustering, summary statistics, margins).
- Works with `.dta` files or mentions Stata variables or Stata syntax.

It is preferred over subprocess calls or do-file shelling for Stata work, including cases where the user does not mention pystata by name.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/stata/` for Claude Code or
`~/.agents/skills/stata/` for Codex. Both hosts use the frontmatter description
to discover relevant Stata or econometrics tasks, then read `SKILL.md` and
follow its pystata patterns. Invoke it explicitly with `/stata` in Claude Code,
`$stata` in Codex, or by naming the skill. Once loaded, it directs the agent to
configure pystata once and run everything through the live session rather than
batch-mode do-files.

## Requirements

- **A licensed, locally installed Stata.** The skill drives your own Stata through its Python bridge; it does not bundle or license Stata. It was developed against **StataNow 19.5 BE** (Basic Edition). BE is the only edition the author has licensed, so the bundled helper initializes `"be"`; `"se"` and `"mp"` cannot be initialized without the corresponding license and shared libraries. If you run SE or MP, pass your edition where the setup calls take one.
- **The Python side of the bridge:** `pystata` and `stata_setup`, which ship with your Stata installation. Run them under a Python interpreter compatible with your Stata version.
- **`pandas`** for in-memory data exchange (and `numpy`, used for matrix results such as `e(b)` and `e(V)`).

## One-time setup and configuration

pystata must be configured once per Python process, pointed at your Stata installation directory and edition. The plain pattern:

```python
import stata_setup
stata_setup.config(r"C:\Program Files\StataNow19", "be")
from pystata import stata
```

For clean output without the StataCorp splash banner, drive `pystata.config` directly:

```python
import sys
sys.path.insert(0, r"C:\Program Files\StataNow19\utilities")
import pystata
pystata.config.init("be", splash=False)
from pystata import stata
```

`config.init` runs only once per process; to start over, launch a fresh Python process.

**Locating your Stata install directory.** The bundled helper (`scripts/stata_runner.py`) bakes in the install path and edition as module constants (`STATA_DIR` and `EDITION`) so callers avoid the boilerplate. The default `STATA_DIR` (`C:\Program Files\StataNow19`) and `EDITION` (`be`) reflect the machine the skill was developed on. On a different machine, either edit those two constants or pass your own values through `init()`:

```python
import sys
sys.path.insert(0, "<skills-directory>/stata/scripts")   # ~/.claude/skills or ~/.agents/skills
import stata_runner as sr

sr.init(stata_dir=r"C:\Program Files\Stata19", edition="se")   # your install and license
sr.run("sysuse auto, clear")
log = sr.run("regress price mpg weight, robust", capture=True)
print(log)
print("R-squared:", sr.ereturn()["e(r2)"])
```

The helper is a convenience for scripts that make several Stata calls; the three-line `stata_setup` pattern above works equally well on its own.

## Folder contents

- **`SKILL.md`** — the instructions Claude Code or Codex loads: the "always go through pystata" rule, setup, running commands and do-files, capturing output, error handling (a failing command raises `SystemError` ending in the Stata return code, e.g. `r(111);`), in-memory data exchange with pandas and named frames, reading stored `r()`/`e()`/`s()` results, BE edition constraints, and applied-microeconomics workflow conventions.
- **`scripts/stata_runner.py`** — the optional helper: lazy one-time configuration, plus thin wrappers for running commands (`run`), executing do-files (`do_file`), moving data to and from pandas (`to_stata`, `from_stata`, `to_frame`, `from_frame`), and reading stored results (`ereturn`, `rreturn`, `sreturn`).
- **`references/pystata-api.md`** — extended pystata API reference (output-file teeing, full data-exchange options, the `sfi` module for reading and writing Stata objects inside `python:` blocks).
- **`evals/evals.json`** — evaluation cases for the skill.

## Limitations and platform notes

- **Developed on Windows against StataNow 19.5 BE.** The pystata approach itself is cross-platform: pystata and `stata_setup` run on Windows, macOS, and Linux, and the only platform-specific input is the Stata installation directory you pass to the setup call. The baked-in default install path (`C:\Program Files\StataNow19`) and the `StataBE-64.exe` reference are Windows-specific; on macOS or Linux, point the setup at your own Stata directory (for example `/Applications/Stata` or `/usr/local/stata19`). Nothing in the command-running, data-exchange, or result-reading logic is tied to Windows.
- **Edition depends on your license.** The helper defaults to `"be"`. Basic Edition imposes a **2048-variable ceiling** (`c(maxvar)`; trim wide datasets with `keep`/`drop` before loading), uses a **single computational core** for estimation, and has no MP parallelism. SE and MP raise those limits but must be initialized with the matching edition string and license.
- **This skill does not open a Stata GUI window,** call `StataBE-64.exe` as a subprocess, run do-files in batch mode, or leave permanent `.do` files behind unless you ask for one. Everything runs through pystata's live session.
- **User-written commands** (`reghdfe`, `ftools`, `estout`, `csdid`, and so on) install with `ssc install <pkg>` from inside a `stata.run(...)` call; check availability with `which <cmd>` first.
