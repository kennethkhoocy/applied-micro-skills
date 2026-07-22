# pystata API reference (StataNow 19.5 BE)

Detailed reference for the pystata interface installed on this machine. The
SKILL.md covers the common path; consult this file when you need data-exchange
options, fine-grained access to stored results, graph export, or notebook
magics. All signatures below were verified against the installed build
(`pystata` shipped with StataNow 19.5 at `C:\Program Files\StataNow19`).

## Contents
1. Configuration (`pystata.config`)
2. Running commands (`pystata.stata.run`)
3. Capturing output
4. Data exchange (pandas, frames, numpy)
5. Reading stored results (`r()`, `e()`, `s()`)
6. Fine-grained access via `sfi`
7. Graphs
8. IPython / Jupyter magics
9. Gotchas

---

## 1. Configuration (`pystata.config`)

Two equivalent ways to configure. The `stata_setup` package is the shortest:

```python
import stata_setup
stata_setup.config(r"C:\Program Files\StataNow19", "be")   # path, edition
```

Or drive `pystata.config` directly when you want options such as suppressing
the splash banner:

```python
import sys
sys.path.insert(0, r"C:\Program Files\StataNow19\utilities")
import pystata
pystata.config.init("be", splash=False)
```

Verified `pystata.config` members:

| Call | Purpose |
|---|---|
| `init(edition, splash=True)` | Initialize Stata. `edition` is `"be"` here. Once per process. |
| `is_stata_initialized()` | Returns True after a successful `init` — use it to guard re-init. |
| `status()` | Print the active configuration (edition, version, paths). |
| `set_output_file(filename, replace=False)` | Tee subsequent Stata output to a log file. |
| `close_output_file()` | Stop teeing to the log file. |
| `set_graph_format(gformat, perm=False)` | Default export format: `"svg"`, `"png"`, `"pdf"`, `"eps"`, `"tif"`. |
| `set_graph_size(...)`, `set_graph_show(flag)` | Graph dimensions / whether graphs display. |
| `set_streaming_output(flag, perm=False)` | Stream output as it is produced rather than buffering. |
| `save_config()` | Persist path+edition so future sessions can `init()` without arguments. |

`init` only accepts `"be"` on this machine; `"se"` and `"mp"` raise
`FileNotFoundError` because their shared libraries are not installed.

---

## 2. Running commands (`pystata.stata.run`)

```python
from pystata import stata
stata.run(cmd, quietly=False, echo=None, inline=None)
```

- `cmd` — a single command or several newline-separated commands (a whole
  do-file body works).
- `quietly=True` — suppress the command's output (results still stored in
  `r()`/`e()`).
- `echo=True` — echo each command line before its output.
- A command that errors **raises `SystemError`**, with a message ending in
  `r(<code>);`. There is no need to parse logs for error codes — catch the
  exception.

Run an existing do-file through pystata (never via subprocess):

```python
stata.run('do "C:/path/to/analysis.do"')
```

---

## 3. Capturing output

Two reliable strategies.

**In-memory (most common):** redirect stdout.

```python
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    stata.run("regress price mpg weight, robust")
log = buf.getvalue()
```

**To disk:** tee through a log file when you want a persistent `.log`.

```python
pystata.config.set_output_file("session.log", replace=True)
stata.run("regress price mpg weight, robust")
pystata.config.close_output_file()
log = open("session.log", encoding="utf-8", errors="replace").read()
```

---

## 4. Data exchange (pandas, frames, numpy)

Data moves between Python and Stata in memory; no `.dta` shuttling required.

### pandas ↔ current dataset

```python
stata.pdataframe_to_data(df, force=False)
# force=True replaces data already in memory.

df = stata.pdataframe_from_data(
        var=None,          # list/str of variables to pull; None = all
        obs=None,          # observation range, e.g. range(0, 100)
        selectvar=None,    # keep obs where this var != 0 (a Stata "if" filter)
        valuelabel=False,  # True returns labels instead of numeric codes
        missingval=NA)     # Python value used for Stata missing
```

### pandas ↔ named frames

Stata frames let multiple datasets coexist. Move a DataFrame into a frame and
back without disturbing the current dataset:

```python
stata.pdataframe_to_frame(df, "myframe", force=False)
df = stata.pdataframe_from_frame("myframe", var=None, obs=None)
```

### numpy

Same four operations for `numpy` arrays:

```python
stata.nparray_to_data(arr, force=False)
arr = stata.nparray_from_data(var=None, obs=None, selectvar=None, missingval=...)
stata.nparray_to_frame(arr, "myframe", force=False)
arr = stata.nparray_from_frame("myframe", ...)
```

`nparray_*` carry only numeric content (no column names / string variables);
prefer the `pdataframe_*` calls when columns or labels matter.

---

## 5. Reading stored results (`r()`, `e()`, `s()`)

After any command, the stored results are available as plain Python dicts:

```python
stata.run("summarize price", quietly=True)
r = stata.get_return()          # {'r(N)': 74.0, 'r(mean)': 6165.26, ...}

stata.run("regress price mpg weight", quietly=True)
e = stata.get_ereturn()         # {'e(N)': 74.0, 'e(r2)': 0.4996, 'e(b)': <matrix>, ...}

s = stata.get_sreturn()         # s() results, e.g. after parsing commands
```

Scalars come back as Python floats; macros as strings; matrices (`e(b)`,
`e(V)`) as numpy arrays. Keys retain the Stata form, e.g. `e(r2)`, `r(mean)`.

---

## 6. Fine-grained access via `sfi`

The Stata Function Interface (`sfi`) is bundled and importable after `init`.
Use it for targeted reads/writes that bypass dataset-wide transfers.

```python
from sfi import Scalar, Macro, Matrix, Data, Frame, SFIToolkit, ValueLabel

Scalar.getValue("e(r2)")          # single scalar
Macro.getLocal("varname")          # a local macro inside a running block
Macro.getGlobal("S_level")
Matrix.get("e(b)")                 # coefficient vector as a list-of-lists
Data.getAt("price", 0)             # value of price in observation 0
Data.get("mpg")                    # a variable as a Python list
SFIToolkit.stata("display 2+2")    # run a command from within sfi
```

`sfi` is most useful inside `python:` blocks in a do-file, where you want to
read or set specific cells, locals, or scalars without round-tripping the whole
dataset.

---

## 7. Graphs

Set a default format and export from Stata, then load the file in Python if
needed:

```python
pystata.config.set_graph_format("png")
stata.run('''
    sysuse auto, clear
    scatter price mpg
    graph export "scatter.png", replace width(1600)
''')
```

In a Jupyter context, graphs render inline automatically; `set_graph_show(False)`
disables that.

---

## 8. IPython / Jupyter magics

When running inside IPython/Jupyter, `init` registers cell and line magics:

```python
%%stata
sysuse auto, clear
regress price mpg weight

%stata -d df_in -force          # push the pandas df_in into Stata
%stata_data ...                  # data-movement magics
```

These are convenience wrappers around the same `stata.run` / data-exchange
calls. In plain scripts (the usual case here) call the functions directly.

---

## 9. Gotchas

- **Single initialization.** `config.init` runs once per process; guard with
  `is_stata_initialized()`. To "reset," start a fresh Python process.
- **Errors raise.** A bad command raises `SystemError`; do not expect a return
  value to inspect. The `r(<code>)` is in the exception message.
- **BE variable ceiling.** `c(maxvar)` is 2048. Wide datasets that exceed this
  must be trimmed (`keep`/`drop`) before loading.
- **`force=True` discards data in memory.** `pdataframe_to_data(df, force=True)`
  replaces the current dataset without warning — use frames to keep several
  datasets alive at once.
- **Value labels.** `pdataframe_from_data(valuelabel=True)` returns labels as
  strings; the default returns the underlying numeric codes.
