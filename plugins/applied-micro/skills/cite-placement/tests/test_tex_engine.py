"""Engine detection must preserve the author's toolchain (2026-09-01: the
blanket-xelatex rule silently swapped Linux Libertine for Computer Modern)."""
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from core.tex_engine import detect_engine  # noqa: E402


def _tex(tmp_path, preamble):
    p = tmp_path / "main.tex"
    p.write_text("\\documentclass{article}\n" + preamble
                 + "\\begin{document}x\\end{document}\n", encoding="utf-8")
    return p


def test_libertine_t1_is_pdflatex(tmp_path):
    p = _tex(tmp_path, "\\usepackage{libertine}\n\\usepackage[T1]{fontenc}\n")
    assert detect_engine(p) == "pdflatex"


def test_fontspec_is_xelatex(tmp_path):
    p = _tex(tmp_path, "\\usepackage{fontspec}\n")
    assert detect_engine(p) == "xelatex"


def test_luacode_is_lualatex(tmp_path):
    p = _tex(tmp_path, "\\usepackage{luacode}\n")
    assert detect_engine(p) == "lualatex"


def test_the_authors_build_log_wins(tmp_path):
    p = _tex(tmp_path, "\\usepackage{fontspec}\n")  # preamble says xelatex...
    (tmp_path / "main.log").write_text(
        "This is pdfTeX, Version 3.14 (MiKTeX) (preloaded format=pdflatex)\n",
        encoding="utf-8")  # ...but the author actually builds with pdfTeX
    assert detect_engine(p) == "pdflatex"


def test_bare_preamble_defaults_to_pdflatex(tmp_path):
    assert detect_engine(_tex(tmp_path, "")) == "pdflatex"


def test_commented_usepackage_is_ignored(tmp_path):
    p = _tex(tmp_path, "% \\usepackage{fontspec}\n\\usepackage{libertine}\n")
    assert detect_engine(p) == "pdflatex"


def test_the_live_manuscript_preamble_shape(tmp_path):
    p = _tex(tmp_path,
             "\\usepackage[margin=1in]{geometry}\n"
             "\\usepackage{libertine}\n"
             "\\usepackage[T1]{fontenc}\n"
             "\\usepackage[bottom]{footmisc}\n"
             "\\usepackage[colorlinks=true,allcolors=blue]{hyperref}\n")
    assert detect_engine(p) == "pdflatex"
