"""A manuscript's newline convention must survive every utility that rewrites it.

Text-mode writes (``Path.write_text`` / ``open(..., "w")`` without an explicit
``newline=``) translate ``\\n`` to ``os.linesep``, so on Windows one pass over an
LF manuscript rewrote every line in the file as CRLF -- a whole-file diff for a
two-footnote edit, and a churned diff for anyone tracking the .tex in git.

Fixtures here are pure LF or pure CRLF; ``detect_newline`` is entitled to refuse
mixed-newline files, so none are constructed.
"""

import json
import sys
import types
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

import launcher  # noqa: E402
import migrate_markers  # noqa: E402
import strip_citations  # noqa: E402
import tex_restyle  # noqa: E402

# ── fixtures ─────────────────────────────────────────────────────────

MARKED_TEX = (
    "\\documentclass{article}\n"
    "\\begin{document}\n"
    "\n"
    "A first claim about governance.\\footnote{%CITE-PLACED\n"
    "See Jeffrey N. Gordon, \\textit{The Rise of Independent Directors}, 59\n"
    "\\textsc{Stan.\\ L.\\ Rev.}\\ 1465 (2007).}\n"
    "\n"
    "A discursive aside.\\footnote{This note carries no citation.}\n"
    "\n"
    "\\end{document}\n"
)

UNMARKED_TEX = (
    "\\documentclass{article}\n"
    "\\begin{document}\n"
    "\n"
    "A first claim about governance.\\footnote{See Gordon, \\textit{Rise}, 59\n"
    "\\textsc{Stan.\\ L.\\ Rev.}\\ 1465 (2007).}\n"
    "\n"
    "A discursive aside.\\footnote{This note carries no citation.}\n"
    "\n"
    "\\end{document}\n"
)

ALL_MARKED_TEX = (
    "\\documentclass{article}\n"
    "\\begin{document}\n"
    "\n"
    "A first claim.\\footnote{%CITE-PLACED\n"
    "See Gordon, \\textit{Rise}, 59 \\textsc{Stan.\\ L.\\ Rev.}\\ 1465 (2007).}\n"
    "\n"
    "\\end{document}\n"
)


def _write(path: Path, text: str, newline: str) -> Path:
    """Write `text` with exactly `newline` as its terminator, bytes verified."""
    data = text.replace("\n", newline).encode("utf-8")
    path.write_bytes(data)
    return path


def _assert_lf(path: Path) -> None:
    data = Path(path).read_bytes()
    assert b"\r\n" not in data, f"{path} was rewritten with CRLF terminators"
    assert b"\r" not in data, f"{path} contains a stray CR"


def _assert_crlf(path: Path) -> None:
    data = Path(path).read_bytes()
    assert b"\r\n" in data, f"{path} lost its CRLF terminators"
    assert b"\n" not in data.replace(b"\r\n", b""), f"{path} has bare LF terminators"


# ── strip_citations.process ──────────────────────────────────────────


def test_strip_citations_lf_manuscript_stays_lf(tmp_path):
    inp = _write(tmp_path / "in.tex", MARKED_TEX, "\n")
    out = tmp_path / "out.tex"
    assert strip_citations.process(str(inp), str(out)) == 1
    _assert_lf(out)


def test_strip_citations_crlf_manuscript_stays_crlf(tmp_path):
    inp = _write(tmp_path / "in.tex", MARKED_TEX, "\r\n")
    out = tmp_path / "out.tex"
    assert strip_citations.process(str(inp), str(out)) == 1
    _assert_crlf(out)


def test_strip_citations_passthrough_lf_manuscript_stays_lf(tmp_path):
    """The nothing-to-strip branch copies the text through and must not flip it."""
    inp = _write(tmp_path / "in.tex", UNMARKED_TEX, "\n")
    out = tmp_path / "out.tex"
    assert strip_citations.process(str(inp), str(out)) == 0
    _assert_lf(out)
    assert out.read_bytes() == inp.read_bytes()


def test_strip_citations_passthrough_crlf_manuscript_stays_crlf(tmp_path):
    inp = _write(tmp_path / "in.tex", UNMARKED_TEX, "\r\n")
    out = tmp_path / "out.tex"
    assert strip_citations.process(str(inp), str(out)) == 0
    _assert_crlf(out)
    assert out.read_bytes() == inp.read_bytes()


# ── migrate_markers.process ──────────────────────────────────────────


def test_migrate_markers_lf_manuscript_stays_lf(tmp_path):
    inp = _write(tmp_path / "in.tex", UNMARKED_TEX, "\n")
    out = tmp_path / "out.tex"
    tagged, already = migrate_markers.process(str(inp), str(out))
    assert (tagged, already) == (2, 0)
    _assert_lf(out)
    assert "%CITE-PLACED" in out.read_text(encoding="utf-8")


def test_migrate_markers_crlf_manuscript_stays_crlf(tmp_path):
    inp = _write(tmp_path / "in.tex", UNMARKED_TEX, "\r\n")
    out = tmp_path / "out.tex"
    tagged, already = migrate_markers.process(str(inp), str(out))
    assert (tagged, already) == (2, 0)
    _assert_crlf(out)


def test_migrate_markers_passthrough_lf_manuscript_stays_lf(tmp_path):
    """Every footnote already tagged: the copy-through branch must not flip it."""
    inp = _write(tmp_path / "in.tex", ALL_MARKED_TEX, "\n")
    out = tmp_path / "out.tex"
    assert migrate_markers.process(str(inp), str(out)) == (0, 1)
    _assert_lf(out)
    assert out.read_bytes() == inp.read_bytes()


def test_migrate_markers_passthrough_crlf_manuscript_stays_crlf(tmp_path):
    inp = _write(tmp_path / "in.tex", ALL_MARKED_TEX, "\r\n")
    out = tmp_path / "out.tex"
    assert migrate_markers.process(str(inp), str(out)) == (0, 1)
    _assert_crlf(out)
    assert out.read_bytes() == inp.read_bytes()


# ── tex_restyle.restyle_tex ──────────────────────────────────────────


def _stub_llm(monkeypatch, new_text: str) -> None:
    """Answer the one batch with a restyled footnote 1, no network."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    monkeypatch.setattr(
        tex_restyle,
        "_call_llm",
        lambda prompt: json.dumps([{"number": 1, "new_text": new_text}]),
    )


def test_tex_restyle_lf_manuscript_stays_lf(tmp_path, monkeypatch):
    _stub_llm(monkeypatch, "Gordon, 'The Rise of Independent Directors' (2007) 59 Stan L Rev 1465.")
    inp = _write(tmp_path / "in.tex", MARKED_TEX, "\n")
    out = tmp_path / "out.tex"
    res = tex_restyle.restyle_tex({
        "input_tex": str(inp),
        "output_tex": str(out),
        "current_style": "bluebook",
        "target_style": "oscola",
    })
    assert res["changed"] == 1
    _assert_lf(out)


def test_tex_restyle_crlf_manuscript_stays_crlf(tmp_path, monkeypatch):
    _stub_llm(monkeypatch, "Gordon, 'The Rise of Independent Directors' (2007) 59 Stan L Rev 1465.")
    inp = _write(tmp_path / "in.tex", MARKED_TEX, "\r\n")
    out = tmp_path / "out.tex"
    res = tex_restyle.restyle_tex({
        "input_tex": str(inp),
        "output_tex": str(out),
        "current_style": "bluebook",
        "target_style": "oscola",
    })
    assert res["changed"] == 1
    _assert_crlf(out)


# ── launcher regen-with-registry restore ─────────────────────────────


def _fake_reorder_module():
    """Stand in for reorder_crossrefs: a text edit with no newline opinion."""
    return types.SimpleNamespace(
        reverse_short_forms=lambda tex, registry: tex.replace(
            "%CITE-PLACED", "%CITE-PLACED" + registry["suffix"]
        )
    )


def test_launcher_restore_short_forms_lf_manuscript_stays_lf(tmp_path):
    p = _write(tmp_path / "main.tex", MARKED_TEX, "\n")
    launcher._restore_short_forms(_fake_reorder_module(), p, {"suffix": ""})
    _assert_lf(p)
    assert p.read_bytes() == MARKED_TEX.encode("utf-8")


def test_launcher_restore_short_forms_crlf_manuscript_stays_crlf(tmp_path):
    p = _write(tmp_path / "main.tex", MARKED_TEX, "\r\n")
    launcher._restore_short_forms(_fake_reorder_module(), p, {"suffix": ""})
    _assert_crlf(p)
    assert p.read_bytes() == MARKED_TEX.replace("\n", "\r\n").encode("utf-8")


def test_launcher_restore_short_forms_applies_the_edit(tmp_path):
    """The refactored helper still routes text through reverse_short_forms."""
    p = _write(tmp_path / "main.tex", MARKED_TEX, "\n")
    launcher._restore_short_forms(_fake_reorder_module(), p, {"suffix": " RESTORED"})
    assert "%CITE-PLACED RESTORED" in p.read_text(encoding="utf-8")
    _assert_lf(p)
