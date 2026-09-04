"""Detect which TeX engine a manuscript's own toolchain uses, so pipeline
compiles reproduce the author's build byte-for-byte in look (fonts above
all) instead of imposing one engine on every manuscript.

Lesson (2026-09-01, live manuscript): the footnote pipeline's blanket
"compile with xelatex" rule silently substituted Computer Modern for the
manuscript's Linux Libertine — `\\usepackage{libertine}` + `[T1]{fontenc}`
is a pdfTeX toolchain, and under xetex the T1/LinLibertine shapes are
undefined (a font WARNING, not an error, so the compile "succeeds").
The manuscript's own build artifacts and preamble say which engine is
intended; use them, in this order:

1. A build log/artifact beside the source (`<stem>.log` first line names
   the engine; `.fdb_latexmk` records it) — the author's actual build.
2. Preamble signals: `fontspec`/`unicode-math`/`polyglossia`/`mathspec`
   require xelatex (or lualatex — `luacode`/`luatexbase` pick lua);
   `[T1]{fontenc}`, `inputenc`, and the classic Type1 font packages
   (libertine, mathptmx, times, palatino, lmodern, newtx*, ...) target
   pdflatex.
3. Default: pdflatex (the conservative choice for article-class legal/
   econ manuscripts; xelatex only on positive evidence).
"""
from __future__ import annotations

import re
from pathlib import Path

_XETEX_PKGS = ("fontspec", "unicode-math", "polyglossia", "mathspec")
_LUATEX_PKGS = ("luacode", "luatexbase")
_PDFTEX_PKGS = ("fontenc", "inputenc", "libertine", "mathptmx", "times",
                "palatino", "lmodern", "newtxtext", "newtxmath", "mathpazo")

_USEPKG = re.compile(r"^[^%\n]*\\usepackage(?:\[[^\]]*\])?\{([^}]*)\}",
                     re.MULTILINE)


def _log_engine(tex_path: Path) -> str | None:
    """The engine named by the manuscript's own build log, if one sits
    beside it (the strongest signal: the author's actual toolchain)."""
    log = tex_path.with_suffix(".log")
    try:
        head = log.read_text(encoding="utf-8", errors="replace")[:200]
    except OSError:
        return None
    low = head.lower()
    if "xetex" in low:
        return "xelatex"
    if "luatex" in low or "luahbtex" in low:
        return "lualatex"
    if "pdftex" in low:
        return "pdflatex"
    return None


def detect_engine(tex_path: str | Path) -> str:
    """'pdflatex' | 'xelatex' | 'lualatex' for this manuscript."""
    p = Path(tex_path)
    from_log = _log_engine(p)
    if from_log:
        return from_log
    try:
        src = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "pdflatex"
    preamble = src.split(r"\begin{document}", 1)[0]
    pkgs = {name.strip() for m in _USEPKG.finditer(preamble)
            for name in m.group(1).split(",")}
    if pkgs & set(_LUATEX_PKGS):
        return "lualatex"
    if pkgs & set(_XETEX_PKGS):
        return "xelatex"
    if pkgs & set(_PDFTEX_PKGS):
        return "pdflatex"
    return "pdflatex"


if __name__ == "__main__":
    import sys
    print(detect_engine(sys.argv[1]))
