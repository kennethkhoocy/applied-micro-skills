"""Reusable pystata launcher for StataNow 19.5 BE on this machine.

The whole point of this helper is to remove boilerplate: it bakes in the
install path and edition, configures pystata exactly once (lazily, on first
use), and exposes thin wrappers for the operations a Stata session needs most
— running commands, capturing output, exchanging data with pandas, and reading
back stored results.

Typical use from any analysis script:

    import os, sys
    sys.path.insert(0, os.path.expanduser("~/.claude/skills/stata/scripts"))
    import stata_runner as sr

    sr.run("sysuse auto, clear")
    log = sr.run("regress price mpg weight, robust", capture=True)
    print(log)
    print(sr.ereturn()["e(r2)"])

You do not have to use this helper — the three-line pystata pattern in SKILL.md
works equally well. Prefer the helper when a script issues several Stata calls,
because the one-time configuration and the output-capture plumbing are handled
for you.
"""
from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

# StataNow 19.5 BE is the only licensed edition installed here. The shared
# libraries for "se"/"mp" are absent, so those editions cannot be initialized.
STATA_DIR = r"C:\Program Files\StataNow19"
EDITION = "be"

_stata = None  # populated with the pystata.stata module after init()


def init(stata_dir: str = STATA_DIR, edition: str = EDITION, splash: bool = False):
    """Configure pystata once. Safe to call repeatedly within a process.

    pystata can only be initialized a single time per Python process, so this
    guards on ``is_stata_initialized`` and is a no-op on subsequent calls.
    ``splash=False`` suppresses the StataCorp banner for clean output.
    """
    global _stata
    sys.path.insert(0, str(Path(stata_dir) / "utilities"))
    import pystata

    if not pystata.config.is_stata_initialized():
        pystata.config.init(edition, splash=splash)
    from pystata import stata as _st

    _stata = _st
    return _st


def _ensure():
    return _stata if _stata is not None else init()


def run(cmds: str, quietly: bool = False, echo: bool = False, capture: bool = False):
    """Run one or more Stata commands (newline-separated for multiple).

    A failing command raises ``SystemError`` whose message ends in
    ``r(<code>);`` — wrap calls in try/except to handle Stata errors. With
    ``capture=True`` the Stata output is returned as a string instead of
    printing to stdout.
    """
    st = _ensure()
    if not capture:
        st.run(cmds, quietly=quietly, echo=echo)
        return None
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        st.run(cmds, quietly=quietly, echo=echo)
    return buf.getvalue()


def do_file(path: str, capture: bool = False):
    """Execute an existing .do file through pystata."""
    p = Path(path).resolve()
    return run(f'do "{p}"', capture=capture)


def to_stata(df, force: bool = True):
    """Load a pandas DataFrame as Stata's current dataset (replaces data in memory)."""
    _ensure().pdataframe_to_data(df, force=force)


def from_stata(**kwargs):
    """Return Stata's current dataset as a pandas DataFrame.

    Optional keywords mirror pystata: var=, obs=, selectvar=, valuelabel=,
    missingval=.
    """
    return _ensure().pdataframe_from_data(**kwargs)


def to_frame(df, frame_name: str, force: bool = True):
    """Load a pandas DataFrame into a named Stata frame."""
    _ensure().pdataframe_to_frame(df, frame_name, force=force)


def from_frame(frame_name: str, **kwargs):
    """Return a named Stata frame as a pandas DataFrame."""
    return _ensure().pdataframe_from_frame(frame_name, **kwargs)


def ereturn():
    """Dict of e() results from the last estimation command (keys like 'e(N)')."""
    return _ensure().get_ereturn()


def rreturn():
    """Dict of r() results from the last general command (keys like 'r(mean)')."""
    return _ensure().get_return()


def sreturn():
    """Dict of s() results (keys like 's(...)')."""
    return _ensure().get_sreturn()


if __name__ == "__main__":
    init()
    out = run("sysuse auto, clear\nsummarize price", capture=True)
    print(out)
    print("r(mean) =", rreturn().get("r(mean)"))
