#!/usr/bin/env python3
r"""Formatting a footnote rebuild must not destroy.

Two invariants, both broken by the live run:

* **Markers.** Every ``%CITE-PLACED`` line survives a rebuild wherever in the
  footnote it sits — the leading one, the per-citation interior ones that the
  manuscript convention puts above each ``;``-delimited part, and the
  ``\footnote{%`` line-continuation opener alike. A rebuild that re-emits at
  most one leading marker silently deletes the rest (the live manuscript lost
  68 of 333), and ``reorder_crossrefs`` did worse: it spliced a marker onto the
  front of a restored citation's own line, commenting the citation out.

* **Line endings.** ``Path.write_text`` in text mode translates ``\n`` to
  ``os.linesep``, so one run over an LF manuscript on Windows rewrites every
  line in the file. The three scripts must write back the terminator the input
  had.

Run: python -m pytest tests/test_format_preservation.py -q -p no:cacheprovider
"""

import json
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

import merge_adjacent_footnotes  # noqa: E402
import reorder_crossrefs  # noqa: E402
import short_form  # noqa: E402

MARKER = "%CITE-PLACED"


# ── Fixtures ─────────────────────────────────────────────────────────

# The live shape: an opening "{%" continuation comment, then one marker line
# above each of three citation parts. The middle work repeats footnote 1's, so
# short_form has to rewrite this footnote and cannot leave it byte-identical.
MULTI_TEX = r"""\documentclass{article}
\begin{document}

First claim.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}

Second claim.\footnote{%
%CITE-PLACED
See Frank H. Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984);
%CITE-PLACED
see also Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992);
%CITE-PLACED
Ronald J. Gilson, \textit{The Case Against Shark Repellent Amendments}, 34 \textsc{Stan.\ L.\ Rev.}\ 775 (1982).}

\end{document}
"""

# A marker sitting *inside* a citation part rather than above it: the part is
# replaced wholesale by an Id., so the marker has nowhere to ride except the
# replacement's prefix.
INNER_TEX = r"""\documentclass{article}
\begin{document}

A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}

B.\footnote{%CITE-PLACED
Louis Kaplow, %CITE-PLACED
\textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}

\end{document}
"""

# Two adjacent footnotes, each carrying its own marker.
ADJACENT_TEX = r"""\documentclass{article}
\begin{document}

Some text.\footnote{%CITE-PLACED
See Frank H. Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984).}\footnote{%CITE-PLACED
See also Ronald J. Gilson, \textit{The Case Against Shark Repellent Amendments}, 34 \textsc{Stan.\ L.\ Rev.}\ 775 (1982).}

\end{document}
"""


# ── Helpers ──────────────────────────────────────────────────────────


def write_lf(path: Path, text: str) -> Path:
    """Plant a fixture with LF terminators whatever this file's own are."""
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))
    return path


def write_crlf(path: Path, text: str) -> Path:
    path.write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
    return path


def count_markers(text: str) -> int:
    return text.count(MARKER)


def assert_markers_are_whole_lines(text: str) -> None:
    r"""Every marker opens a line (or follows ``\footnote{``) and closes it.

    A marker with anything after it on the same line comments that text out —
    which is how ``reorder_crossrefs`` turned a restored citation into a
    comment, and how a trailing marker would swallow the closing brace.
    """
    pos = 0
    while True:
        i = text.find(MARKER, pos)
        if i < 0:
            return
        before = text[:i]
        assert before.endswith("\n") or before.endswith("\\footnote{"), (
            f"marker at offset {i} does not open its line: "
            f"...{text[max(0, i - 40):i + 20]!r}"
        )
        rest = text[i + len(MARKER):].split("\n", 1)[0]
        assert rest.strip() == "", (
            f"marker at offset {i} comments out the rest of its line: {rest!r}"
        )
        pos = i + len(MARKER)


def line_after_marker(text: str, occurrence: int) -> str:
    """The line following the nth (0-based) marker."""
    lines = text.splitlines()
    hits = [i for i, ln in enumerate(lines) if MARKER in ln]
    return lines[hits[occurrence] + 1] if hits[occurrence] + 1 < len(lines) else ""


def run_short_form(tmp_path: Path, tex_path: Path) -> str:
    plan = tmp_path / "placement"
    plan.mkdir(exist_ok=True)
    short_form.process(str(tex_path), str(tex_path), plan_dir=str(plan),
                       style_id="bluebook", skill_dir=str(SKILL))
    return tex_path.read_text(encoding="utf-8")


# ── Defect 1: marker preservation, short_form ────────────────────────


def test_short_form_keeps_every_interior_marker(tmp_path):
    src = write_lf(tmp_path / "m.tex", MULTI_TEX)
    assert count_markers(MULTI_TEX) == 4
    out = run_short_form(tmp_path, src)
    assert r"\textit{supra} note 1" in out, "fixture must trigger a rebuild"
    assert count_markers(out) == 4
    assert_markers_are_whole_lines(out)


def test_short_form_normalises_the_percent_continuation_opener(tmp_path):
    r"""``\footnote{%`` + marker becomes ``\footnote{`` + marker.

    Only the marker is furniture; the bare ``%`` continuation comment is not,
    so it goes the way of every other ordinary comment in a rebuilt footnote.
    The result renders identically and gains something the input lacked:
    ``strip_citations.py`` reads the marker only when it is flush against the
    opening brace, so the ``{%`` form was invisible to it.
    """
    src = write_lf(tmp_path / "m.tex", MULTI_TEX)
    out = run_short_form(tmp_path, src)
    assert "\\footnote{" + MARKER + "\nSee Frank H. Easterbrook" in out
    assert "\\footnote{%\n" not in out


def test_short_form_keeps_each_marker_above_its_own_citation(tmp_path):
    src = write_lf(tmp_path / "m.tex", MULTI_TEX)
    out = run_short_form(tmp_path, src)
    # markers 1..3 head, in order: Easterbrook (kept full), Kaplow (now supra),
    # Gilson (kept full)
    assert line_after_marker(out, 1).startswith("See Frank H. Easterbrook")
    assert line_after_marker(out, 2).startswith("see also Kaplow, ")
    assert r"\textit{supra} note 1" in line_after_marker(out, 2)
    assert line_after_marker(out, 3).startswith("Ronald J. Gilson")


def test_short_form_carries_a_marker_out_of_a_replaced_citation(tmp_path):
    src = write_lf(tmp_path / "i.tex", INNER_TEX)
    assert count_markers(INNER_TEX) == 3
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger an Id. substitution"
    assert count_markers(out) == 3
    assert_markers_are_whole_lines(out)


def test_short_form_leaves_a_marker_free_manuscript_alone(tmp_path):
    plain = MULTI_TEX.replace(MARKER + "\n", "").replace("\\footnote{%\n", "\\footnote{")
    src = write_lf(tmp_path / "p.tex", plain)
    out = run_short_form(tmp_path, src)
    assert MARKER not in out
    assert r"\textit{supra} note 1" in out


KAPLOW = (r"Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, "
          r"42 \textsc{Duke L.J.}\ 557 (1992)")

# Every shape rewrites footnote B into an Id., so the rebuild runs each time.
EDGE_SHAPES = {
    "doubled leading marker":
        "A.\\footnote{%CITE-PLACED\n%CITE-PLACED\n" + KAPLOW + ".}\n"
        "B.\\footnote{%CITE-PLACED\n" + KAPLOW + ".}\n",
    "trailing marker":
        "A.\\footnote{%CITE-PLACED\n" + KAPLOW + ".}\n"
        "B.\\footnote{%CITE-PLACED\n" + KAPLOW + ".\n%CITE-PLACED\n}\n",
    "marker on a part that is no citation":
        "A.\\footnote{%CITE-PLACED\n" + KAPLOW + ".}\n"
        "B.\\footnote{%CITE-PLACED\nplain prose with no citation;\n"
        "%CITE-PLACED\n" + KAPLOW + ".}\n",
    "no marker at all":
        "A.\\footnote{" + KAPLOW + ".}\nB.\\footnote{" + KAPLOW + ".}\n",
}


@pytest.mark.parametrize("shape", sorted(EDGE_SHAPES))
def test_short_form_conserves_the_marker_multiset(tmp_path, shape):
    """The contract, as a property: markers in equals markers out.

    The prose part in one shape is still dropped by the rebuild — that predates
    this fix and is untouched by it — but its marker is not: it moves to the
    citation that follows.
    """
    tex = ("\\documentclass{article}\n\\begin{document}\n"
           + EDGE_SHAPES[shape] + "\\end{document}\n")
    src = write_lf(tmp_path / "e.tex", tex)
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "every shape must trigger a rebuild"
    assert count_markers(out) == count_markers(tex)
    assert_markers_are_whole_lines(out)


# ── Defect 1: marker preservation, reorder_crossrefs ─────────────────


def reorder_fixture(tmp_path: Path) -> tuple[Path, dict]:
    """Short-form the multi-marker fixture, returning (tex path, registry)."""
    src = write_lf(tmp_path / "r.tex", MULTI_TEX)
    run_short_form(tmp_path, src)
    registry = json.loads(
        (tmp_path / "placement" / "footnote_registry.json").read_text(encoding="utf-8")
    )
    return src, registry


# A hand-built short-formed manuscript with the live marker convention, so
# reorder's own handling is exercised whatever short_form did upstream.
REORDER_TEX = r"""\documentclass{article}
\begin{document}

First claim.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}

Second claim.\footnote{%
%CITE-PLACED
See Frank H. Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984);
%CITE-PLACED
see also Louis Kaplow, \textit{supra} note 1;
%CITE-PLACED
Ronald J. Gilson, \textit{The Case Against Shark Repellent Amendments}, 34 \textsc{Stan.\ L.\ Rev.}\ 775 (1982).}

\end{document}
"""

REORDER_REGISTRY = {
    "works": {
        "kaplow|rules versus standards: an economic analysis": {
            "author_key": "Kaplow",
            "title": "Rules Versus Standards: An Economic Analysis",
            "title_cmd": "textit",
            "short_title": None,
            "needs_hereinafter": False,
            "full_citation_text": (
                "Louis Kaplow, \\textit{Rules Versus Standards: An Economic "
                "Analysis}, 42 \\textsc{Duke L.J.}\\ 557 (1992)."
            ),
        },
    }
}


def test_reorder_never_comments_out_a_restored_citation():
    r"""The bug that ate a citation whole.

    ``pre_author = part[:m.start()].strip()`` swept the marker line up as if it
    were a signal, and the rebuild put it back as ``%CITE-PLACED <citation>`` —
    one line, the citation behind the comment character.
    """
    out = reorder_crossrefs.reverse_short_forms(REORDER_TEX, REORDER_REGISTRY)
    assert MARKER + " Louis Kaplow" not in out
    assert MARKER + " see also" not in out
    assert_markers_are_whole_lines(out)
    assert out.count("Rules Versus Standards") == 2
    assert r"\textit{supra}" not in out


def test_reorder_standalone_keeps_every_marker():
    out = reorder_crossrefs.reverse_short_forms(REORDER_TEX, REORDER_REGISTRY)
    assert count_markers(REORDER_TEX) == 4
    assert count_markers(out) == 4


def test_reorder_keeps_every_interior_marker(tmp_path):
    src, registry = reorder_fixture(tmp_path)
    tex = src.read_text(encoding="utf-8")
    out = reorder_crossrefs.reverse_short_forms(tex, registry)
    assert count_markers(out) == count_markers(tex) == 4
    assert r"\textit{supra}" not in out, "fixture must trigger a reversal"


def test_reorder_restores_the_full_citation_under_its_marker(tmp_path):
    """The restored citation opens the line its marker heads.

    ``reverse_short_forms`` drops the ``see also`` signal — ``SUPRA_PATTERN``
    swallows it in an optional group and nothing re-applies it. That predates
    this fix, is identical with and without markers, and is left alone here:
    what is asserted is only that the citation lands under its own marker
    rather than behind it on the same line.
    """
    src, registry = reorder_fixture(tmp_path)
    out = reorder_crossrefs.reverse_short_forms(
        src.read_text(encoding="utf-8"), registry
    )
    assert line_after_marker(out, 2).startswith("Louis Kaplow, ")
    assert "Rules Versus Standards" in line_after_marker(out, 2)


def test_reorder_reverses_an_id_under_a_continuation_opener(tmp_path):
    """An Id. in a ``\\footnote{%`` footnote is still an Id.

    The leading marker used to sit in the content, so ``ID_PATTERN`` — which
    anchors on the whole body — never matched and the Id. went unreversed.
    """
    tex = (
        "\\documentclass{article}\n\\begin{document}\n\n"
        "A.\\footnote{%CITE-PLACED\n"
        "Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, "
        "42 \\textsc{Duke L.J.}\\ 557 (1992).}\n\n"
        "B.\\footnote{%\n%CITE-PLACED\n\\textit{Id.}}\n\n"
        "\\end{document}\n"
    )
    src = write_lf(tmp_path / "id.tex", tex)
    run_short_form(tmp_path, src)
    registry = json.loads(
        (tmp_path / "placement" / "footnote_registry.json").read_text(encoding="utf-8")
    )
    out = reorder_crossrefs.reverse_short_forms(
        src.read_text(encoding="utf-8"), registry
    )
    assert r"\textit{Id.}" not in out
    assert out.count("Rules Versus Standards") == 2
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


# ── Defect 1: marker preservation, merge_adjacent_footnotes ──────────


def test_merge_keeps_every_constituent_marker(tmp_path):
    src = write_lf(tmp_path / "a.tex", ADJACENT_TEX)
    assert count_markers(ADJACENT_TEX) == 2
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert out.count("\\footnote{") == 1, "fixture must trigger a merge"
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


def test_merge_keeps_the_result_strippable(tmp_path):
    """strip_citations.py only sees a marker flush against the opening brace."""
    src = write_lf(tmp_path / "a.tex", ADJACENT_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert "\\footnote{" + MARKER in out


def test_merge_promotes_a_marker_when_the_first_footnote_lacks_one(tmp_path):
    mixed = ADJACENT_TEX.replace("\\footnote{%CITE-PLACED\nSee Frank",
                                 "\\footnote{See Frank")
    src = write_lf(tmp_path / "x.tex", mixed)
    assert count_markers(mixed) == 1
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert count_markers(out) == 1, "promotion must move a marker, not add one"
    assert "\\footnote{" + MARKER in out
    assert_markers_are_whole_lines(out)


def test_merge_leaves_marker_free_footnotes_marker_free(tmp_path):
    plain = ADJACENT_TEX.replace(MARKER + "\n", "")
    src = write_lf(tmp_path / "n.tex", plain)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert MARKER not in out
    assert out.count("\\footnote{") == 1


# ── Defect 2: line-ending preservation ───────────────────────────────


@pytest.mark.parametrize("style", ["bluebook", "oscola"])
def test_short_form_keeps_lf_endings(tmp_path, style):
    src = write_lf(tmp_path / f"lf_{style}.tex", MULTI_TEX)
    plan = tmp_path / "placement"
    plan.mkdir(exist_ok=True)
    short_form.process(str(src), str(src), plan_dir=str(plan), style_id=style,
                       skill_dir=str(SKILL))
    assert b"\r\n" not in src.read_bytes()


def test_short_form_keeps_crlf_endings(tmp_path):
    src = write_crlf(tmp_path / "crlf.tex", MULTI_TEX)
    plan = tmp_path / "placement"
    plan.mkdir(exist_ok=True)
    short_form.process(str(src), str(src), plan_dir=str(plan),
                       style_id="bluebook", skill_dir=str(SKILL))
    raw = src.read_bytes()
    assert b"\r\n" in raw
    assert raw.replace(b"\r\n", b"") .count(b"\n") == 0, "no bare LF may survive"


def test_short_form_takes_its_endings_from_the_input_not_the_output(tmp_path):
    src = write_lf(tmp_path / "in.tex", MULTI_TEX)
    out = tmp_path / "out.tex"
    write_crlf(out, "stale\n")
    plan = tmp_path / "placement"
    plan.mkdir(exist_ok=True)
    short_form.process(str(src), str(out), plan_dir=str(plan),
                       style_id="bluebook", skill_dir=str(SKILL))
    assert b"\r\n" not in out.read_bytes()


def test_merge_keeps_lf_endings(tmp_path):
    src = write_lf(tmp_path / "lf.tex", ADJACENT_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    assert b"\r\n" not in src.read_bytes()


def test_merge_keeps_crlf_endings(tmp_path):
    src = write_crlf(tmp_path / "crlf.tex", ADJACENT_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    raw = src.read_bytes()
    assert b"\r\n" in raw
    assert raw.replace(b"\r\n", b"").count(b"\n") == 0


def test_merge_keeps_lf_endings_when_nothing_merges(tmp_path):
    src = write_lf(tmp_path / "solo.tex", MULTI_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    assert b"\r\n" not in src.read_bytes()


def test_reorder_keeps_lf_endings(tmp_path, monkeypatch):
    src, _registry = reorder_fixture(tmp_path)
    assert b"\r\n" not in src.read_bytes()
    monkeypatch.setattr(
        sys, "argv",
        ["reorder_crossrefs.py", "--input", str(src),
         "--plan-dir", str(tmp_path / "placement")],
    )
    reorder_crossrefs.main()
    assert b"\r\n" not in src.read_bytes()


def test_reorder_keeps_crlf_endings(tmp_path, monkeypatch):
    src, _registry = reorder_fixture(tmp_path)
    write_crlf(src, src.read_text(encoding="utf-8"))
    monkeypatch.setattr(
        sys, "argv",
        ["reorder_crossrefs.py", "--input", str(src),
         "--plan-dir", str(tmp_path / "placement")],
    )
    reorder_crossrefs.main()
    raw = src.read_bytes()
    assert b"\r\n" in raw
    assert raw.replace(b"\r\n", b"").count(b"\n") == 0


def test_reorder_is_a_no_op_on_a_marker_free_manuscript():
    """Marker handling must not reach citations that have no markers."""
    plain = REORDER_TEX.replace(MARKER + "\n", "")
    out = reorder_crossrefs.reverse_short_forms(plain, REORDER_REGISTRY)
    assert MARKER not in out
    assert r"\textit{supra}" not in out
    assert out.count("Rules Versus Standards") == 2


def test_reorder_end_to_end_keeps_every_marker(tmp_path, monkeypatch):
    src, _registry = reorder_fixture(tmp_path)
    monkeypatch.setattr(
        sys, "argv",
        ["reorder_crossrefs.py", "--input", str(src),
         "--plan-dir", str(tmp_path / "placement")],
    )
    reorder_crossrefs.main()
    out = src.read_text(encoding="utf-8")
    assert count_markers(out) == 4
    assert_markers_are_whole_lines(out)


# ═════════════════════════════════════════════════════════════════════
# Round-1 audit findings
#
# The marker fix above handled the marker a footnote or a part OPENS with.
# A marker anywhere else in a part was still lost, copied, or left where it
# blocked a match, and a mixed-newline file was silently rewritten.
# ═════════════════════════════════════════════════════════════════════


# ── MAT-B: a marker is not always a prefix (reorder) ─────────────────

# The pipeline writes a marker above each part, so a part that ends a footnote
# can be followed by one more — the shape `merge_adjacent_footnotes` produces
# when the last constituent carried a trailing marker.
REORDER_TRAILING_TEX = (
    "\\documentclass{article}\n\\begin{document}\n\n"
    "First claim.\\footnote{%CITE-PLACED\n" + KAPLOW + ".}\n\n"
    "Second claim.\\footnote{%CITE-PLACED\n"
    "See Frank H. Easterbrook, \\textit{The Limits of Antitrust}, 63 "
    "\\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984);\n"
    "%CITE-PLACED\n"
    "see also Louis Kaplow, \\textit{supra} note 1.\n"
    "%CITE-PLACED\n}\n\n"
    "\\end{document}\n"
)

# A marker INSIDE the supra reference, between the author and the cross-
# reference: SUPRA_PATTERN cannot cross the comment, so the reference never
# matched and never reversed.
REORDER_SPLIT_SUPRA_TEX = (
    "\\documentclass{article}\n\\begin{document}\n\n"
    "First claim.\\footnote{%CITE-PLACED\n" + KAPLOW + ".}\n\n"
    "Second claim.\\footnote{%CITE-PLACED\n"
    "see also Kaplow, %CITE-PLACED\n"
    "\\textit{supra} note 1.}\n\n"
    "\\end{document}\n"
)


def test_reorder_keeps_a_marker_that_trails_a_reversed_supra():
    """A marker after the supra it follows went down with the citation.

    The replacement was ``lead + full_citation``, and ``lead`` held only what
    the part opened with, so everything after the matched reference — the
    trailing marker included — was dropped: 4 markers in, 3 out.
    """
    assert count_markers(REORDER_TRAILING_TEX) == 4
    out = reorder_crossrefs.reverse_short_forms(
        REORDER_TRAILING_TEX, REORDER_REGISTRY
    )
    assert r"\textit{supra}" not in out, "fixture must trigger a reversal"
    assert out.count("Rules Versus Standards") == 2
    assert count_markers(out) == 4
    assert_markers_are_whole_lines(out)


def test_reorder_reverses_a_supra_split_by_an_interior_marker():
    r"""``Kaplow, %CITE-PLACED\n\textit{supra}`` is still a supra reference.

    ``.`` matches no newline, so the comment line between the author and the
    cross-reference kept SUPRA_PATTERN from matching at all and the short form
    survived a reversal that was supposed to remove every one.
    """
    assert count_markers(REORDER_SPLIT_SUPRA_TEX) == 3
    out = reorder_crossrefs.reverse_short_forms(
        REORDER_SPLIT_SUPRA_TEX, REORDER_REGISTRY
    )
    assert r"\textit{supra}" not in out
    assert out.count("Rules Versus Standards") == 2
    assert count_markers(out) == 3
    assert_markers_are_whole_lines(out)


# ── MAT-C: the registry copies whatever the first occurrence held ────

# The marker sits inside the FIRST occurrence, which is the one the registry
# stores and the one every reversal copies back.
INNER_FIRST_TEX = (
    "\\documentclass{article}\n\\begin{document}\n\n"
    "A.\\footnote{%CITE-PLACED\n"
    "Louis Kaplow, %CITE-PLACED\n"
    "\\textit{Rules Versus Standards: An Economic Analysis}, 42 "
    "\\textsc{Duke L.J.}\\ 557 (1992).}\n\n"
    "B.\\footnote{%CITE-PLACED\n" + KAPLOW + ".}\n\n"
    "\\end{document}\n"
)


def test_registry_stores_a_marker_free_citation(tmp_path):
    """Markers are occurrence furniture; a stored citation must carry none.

    ``full_citation_texts[key] = cite.raw`` kept the marker that sat inside the
    first occurrence, and the reversal pasted it into every occurrence it
    restored — 3 markers in the manuscript became 4, mid-line, and stayed 4
    through the next short-form pass.
    """
    src = write_lf(tmp_path / "c.tex", INNER_FIRST_TEX)
    assert count_markers(INNER_FIRST_TEX) == 3

    short = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in short, "fixture must trigger a rebuild"
    assert count_markers(short) == 3

    registry = json.loads(
        (tmp_path / "placement" / "footnote_registry.json").read_text(encoding="utf-8")
    )
    stored = [w["full_citation_text"] for w in registry["works"].values()]
    assert stored, "the registry must hold the work"
    assert all(MARKER not in text for text in stored), stored

    # Footnote A is never rewritten, so its own mid-line marker stays where the
    # author put it: what must not appear is a SECOND copy of that line, minted
    # into the occurrence the reversal restored.
    restored = reorder_crossrefs.reverse_short_forms(short, registry)
    assert count_markers(restored) == 3
    assert restored.count("Louis Kaplow, " + MARKER) == 1, restored

    write_lf(src, restored)
    again = run_short_form(tmp_path, src)
    assert count_markers(again) == 3
    assert again.count("Louis Kaplow, " + MARKER) == 1, again


# ── MAT-D: a merged constituent's trailing marker ────────────────────

MERGE_TRAILING_MARKER_TEX = (
    "\\documentclass{article}\n\\begin{document}\n\n"
    "Some text.\\footnote{See Alpha.}\\footnote{See Beta.\n%CITE-PLACED\n}\n\n"
    "\\end{document}\n"
)


def test_merge_promotes_a_trailing_marker_and_punctuates_once(tmp_path):
    r"""``See Beta.`` + a trailing marker merged to a footnote with two periods.

    Only the leading marker was extracted, so the trailing one stayed in the
    body: the merge produced
    ``\footnote{See Alpha; see Beta.\n%CITE-PLACED\n.}`` — the marker nowhere
    ``strip_citations.py`` looks, and the end punctuation stranded on its own
    line behind it.
    """
    src = write_lf(tmp_path / "t.tex", MERGE_TRAILING_MARKER_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert out.count("\\footnote{") == 1, "fixture must trigger a merge"
    assert count_markers(out) == 1
    assert "\\footnote{" + MARKER in out, "the marker must head the merge"
    assert "See Alpha; see Beta.}" in out, out
    assert "\n.}" not in out, "the end punctuation must not strand on a line"
    assert_markers_are_whole_lines(out)


# ── MAT-E: an ordinary comment is the author's, not furniture ────────

MERGE_AUTHOR_NOTE_TEX = (
    "\\documentclass{article}\n\\begin{document}\n\n"
    "Some text.\\footnote{% keep this author note\n"
    "See Alpha.}\\footnote{See Beta.}\n\n"
    "\\end{document}\n"
)

MERGE_NOTE_AND_MARKER_TEX = (
    "\\documentclass{article}\n\\begin{document}\n\n"
    "Some text.\\footnote{% keep this author note\n"
    "See Alpha.}\\footnote{%CITE-PLACED\nSee Beta.}\n\n"
    "\\end{document}\n"
)


def test_merge_keeps_an_ordinary_author_comment(tmp_path):
    """The note the pre-marker-fix merge kept must still be kept.

    ``split_leading_markers`` consumed every leading comment and handed back
    only the markers, so an author's note on a marker-free manuscript — text
    the old merge carried through untouched — was silently deleted.
    """
    src = write_lf(tmp_path / "note.tex", MERGE_AUTHOR_NOTE_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert out.count("\\footnote{") == 1, "fixture must trigger a merge"
    assert "% keep this author note" in out, out
    assert "See Alpha; see Beta." in out
    assert MARKER not in out


def test_merge_keeps_an_author_comment_beside_a_promoted_marker(tmp_path):
    """The marker still heads the merge; the note keeps its own line under it."""
    src = write_lf(tmp_path / "both.tex", MERGE_NOTE_AND_MARKER_TEX)
    merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                     skill_dir=str(SKILL))
    out = src.read_text(encoding="utf-8")
    assert out.count("\\footnote{") == 1
    assert "\\footnote{" + MARKER in out
    assert "% keep this author note" in out, out
    assert count_markers(out) == 1
    assert_markers_are_whole_lines(out)


# ── MAT-F: a mixed-newline file has no convention to detect ──────────

NEWLINE_MODULES = [short_form, merge_adjacent_footnotes]
NEWLINE_IDS = ["short_form", "merge_adjacent_footnotes"]


@pytest.mark.parametrize("mod", NEWLINE_MODULES, ids=NEWLINE_IDS)
def test_detect_newline_reads_a_pure_lf_file(tmp_path, mod):
    p = tmp_path / "lf.txt"
    p.write_bytes(b"A\nB\n")
    assert mod.detect_newline(str(p)) == "\n"


@pytest.mark.parametrize("mod", NEWLINE_MODULES, ids=NEWLINE_IDS)
def test_detect_newline_reads_a_pure_crlf_file(tmp_path, mod):
    p = tmp_path / "crlf.txt"
    p.write_bytes(b"A\r\nB\r\n")
    assert mod.detect_newline(str(p)) == "\r\n"


@pytest.mark.parametrize("mod", NEWLINE_MODULES, ids=NEWLINE_IDS)
def test_detect_newline_refuses_a_mixed_file(tmp_path, mod):
    r"""``b"A\r\nB\n"`` has no convention to preserve.

    One CRLF anywhere made the whole file CRLF, so the audited writer turned
    ``b"A\r\nB\n"`` into ``b"A\r\nB\r\n"`` — a silent rewrite of lines the run
    never touched. A file whose endings disagree is refused instead.
    """
    p = tmp_path / "mixed.tex"
    p.write_bytes(b"A\r\nB\n")
    with pytest.raises(ValueError) as excinfo:
        mod.detect_newline(str(p))
    message = str(excinfo.value)
    assert "mixed.tex" in message, message
    assert "normalize" in message.lower(), message
    assert p.read_bytes() == b"A\r\nB\n", "refusing must not rewrite the file"


def test_short_form_refuses_a_mixed_newline_manuscript(tmp_path):
    src = tmp_path / "mixed.tex"
    src.write_bytes(MULTI_TEX.replace("\n", "\r\n", 1).encode("utf-8"))
    before = src.read_bytes()
    plan = tmp_path / "placement"
    plan.mkdir(exist_ok=True)
    with pytest.raises(ValueError):
        short_form.process(str(src), str(src), plan_dir=str(plan),
                           style_id="bluebook", skill_dir=str(SKILL))
    assert src.read_bytes() == before


def test_merge_refuses_a_mixed_newline_manuscript(tmp_path):
    src = tmp_path / "mixed.tex"
    src.write_bytes(ADJACENT_TEX.replace("\n", "\r\n", 1).encode("utf-8"))
    before = src.read_bytes()
    with pytest.raises(ValueError):
        merge_adjacent_footnotes.process(str(src), str(src), style="bluebook",
                                         skill_dir=str(SKILL))
    assert src.read_bytes() == before


# ── MAT-G: an author's note is the author's in a rebuilt footnote too ─
#
# A rebuild throws away the gaps between the citation parts and re-emits what
# it carried out of them. It carried the %CITE-PLACED markers and nothing
# else, so a note the author wrote above a citation disappeared the moment
# that citation turned into an Id. or a supra — silently, and only in the
# footnotes the run happened to rewrite. What must still go is a citation the
# author commented out: that line is not a note about a citation, it is one,
# and the rebuild drops it with the part it stood for, which is what the
# r4-F7 cases in tests/test_short_form_pincites.py pin down.

EASTERBROOK = (r"Frank H. Easterbrook, \textit{The Limits of Antitrust}, "
               r"63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984)")


def wrap_document(body: str) -> str:
    return ("\\documentclass{article}\n\\begin{document}\n"
            + body + "\\end{document}\n")


# The reproduction: the note heads the repeat, and the repeat becomes an Id.
NOTE_ABOVE_REWRITE_TEX = wrap_document(
    "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
    "B.\\footnote{" + MARKER + "\n% KEEP-AUTHOR-NOTE\n" + KAPLOW + ".}\n"
)

# The note heads a citation the run leaves in full, in a footnote it rebuilds
# for the sake of the other one.
NOTE_ABOVE_KEPT_TEX = wrap_document(
    "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
    "B.\\footnote{" + MARKER + "\n" + KAPLOW + ";\n"
    "% KEEP-THIS-NOTE\n" + EASTERBROOK + ".}\n"
)

# A note and a marker in one gap, the note first.
NOTE_BEFORE_MARKER_TEX = wrap_document(
    "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
    "B.\\footnote{" + MARKER + "\n" + EASTERBROOK + ";\n"
    "% note above the marker\n" + MARKER + "\n" + KAPLOW + ".}\n"
)

# The r4-F7 shape: the author commented a duplicate citation out, and the live
# repeat below it becomes an Id.
COMMENTED_CITATION_ABOVE_REWRITE_TEX = wrap_document(
    "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
    "B.\\footnote{" + MARKER + "\n% " + KAPLOW + ";\n" + KAPLOW + ".}\n"
)


def test_short_form_keeps_an_author_note_above_a_rewritten_citation(tmp_path):
    """The reproduction: ``% KEEP-AUTHOR-NOTE`` above a citation that becomes
    an Id. must come out above the Id., with both markers still in place."""
    src = write_lf(tmp_path / "note.tex", NOTE_ABOVE_REWRITE_TEX)
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger a rebuild"
    assert "% KEEP-AUTHOR-NOTE" in out, out
    assert ("B.\\footnote{" + MARKER + "\n% KEEP-AUTHOR-NOTE\n\\textit{Id.}}"
            in out), out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


def test_short_form_keeps_a_note_above_a_citation_it_does_not_rewrite(tmp_path):
    """The rebuild is triggered by the citation above; the note belongs to the
    one below and must still head it."""
    src = write_lf(tmp_path / "kept.tex", NOTE_ABOVE_KEPT_TEX)
    out = run_short_form(tmp_path, src)
    assert r"\textit{supra} note 1" in out, "fixture must trigger a rebuild"
    assert "% KEEP-THIS-NOTE\n" + EASTERBROOK in out, out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


def test_short_form_keeps_a_note_and_a_marker_in_source_order(tmp_path):
    """Both come out of the one gap, and neither jumps over the other."""
    src = write_lf(tmp_path / "order.tex", NOTE_BEFORE_MARKER_TEX)
    out = run_short_form(tmp_path, src)
    assert r"\textit{supra} note 1" in out, "fixture must trigger a rebuild"
    assert "% note above the marker\n" + MARKER + "\nKaplow, " in out, out
    assert count_markers(out) == 3
    assert_markers_are_whole_lines(out)


def test_short_form_still_deletes_a_commented_out_citation(tmp_path):
    """r4-F7: a commented-out citation above a rewritten one stays deleted.

    The gap's ordinary comments now ride the rebuild, and this one must not:
    it holds a citation, so it goes the way the part it duplicates went.
    """
    src = write_lf(tmp_path / "hidden.tex", COMMENTED_CITATION_ABOVE_REWRITE_TEX)
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger a rebuild"
    assert "B.\\footnote{" + MARKER + "\n\\textit{Id.}}" in out, out
    assert "% Louis Kaplow" not in out, out
    assert out.count(r"\textit{Rules Versus Standards") == 1, out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


# The r3 reproductions: recognising a commented-out citation by containment
# read two ordinary notes as citations and deleted them. A note that merely
# NAMES a work is not a citation of it, and neither is prose that happens to
# carry a citation word: what makes a comment a citation is that it is one from
# its first character, not that citation-like material can be found inside it.

KAPLOW_WORK = "kaplow1992rules"
KAPLOW_WORKS_JSON = {
    KAPLOW_WORK: {"title": "Rules Versus Standards: An Economic Analysis",
                  "type": "article"}
}

TITLE_NOTE = ("% TODO: verify pincite for Rules Versus Standards: "
              "An Economic Analysis")

# With a works.json in place, the title the note names is in the index, and
# containment found it there.
NOTE_NAMING_A_WORK_TEX = wrap_document(
    "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
    "B.\\footnote{" + MARKER + "\n" + TITLE_NOTE + "\n" + KAPLOW + ".}\n"
)

# No index at all: the ``;`` split handed ``ibid is wrong here`` to the parser,
# which reads any text holding "ibid" as a short form.
IBID_NOTE = "% TODO; ibid is wrong here"

NOTE_HOLDING_A_CITATION_WORD_TEX = wrap_document(
    "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
    "B.\\footnote{" + MARKER + "\n" + IBID_NOTE + "\n" + KAPLOW + ".}\n"
)


def write_works_json(tmp_path: Path, works: dict) -> None:
    """Lay down the pincite pass's work index where ``process`` reads it."""
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "works.json").write_text(json.dumps(works), encoding="utf-8")


def test_short_form_keeps_a_note_that_only_names_a_work(tmp_path):
    """The note names the title of the work cited under it; the index knows
    that title, and containment deleted the note as though it were the
    citation. A note about a citation is not a citation."""
    write_works_json(tmp_path, KAPLOW_WORKS_JSON)
    src = write_lf(tmp_path / "titlenote.tex", NOTE_NAMING_A_WORK_TEX)
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger a rebuild"
    assert ("B.\\footnote{" + MARKER + "\n" + TITLE_NOTE + "\n\\textit{Id.}}"
            in out), out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


def test_short_form_keeps_a_note_whose_prose_holds_a_citation_word(tmp_path):
    """``ibid`` inside a sentence about a citation is not a short form: the
    segment has to BE one, not contain the word."""
    src = write_lf(tmp_path / "ibidnote.tex", NOTE_HOLDING_A_CITATION_WORD_TEX)
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger a rebuild"
    assert ("B.\\footnote{" + MARKER + "\n" + IBID_NOTE + "\n\\textit{Id.}}"
            in out), out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


# Both directions of the recognizer, at the level it decides on. The rebuild
# tests above pin the two shapes that lost an author's note; these pin the
# rule that replaced the substring test, so a later loosening of it fails here
# rather than in a manuscript.

# Each case names the style it is a citation IN. Nine are Bluebook's own; the
# tenth is an author-date reference, and a footnote style has no author-date
# slot to read it with — a parenthesised year in a Bluebook author slot is the
# author writing something, not a name closing on its date (r4-F5).
COMMENTS_THAT_HIDE_A_CITATION = [
    ("bluebook", " " + KAPLOW + "."),
    ("bluebook", " See " + KAPLOW + "."),
    ("bluebook", r" Kaplow, \textit{supra} note 1, at 601."),
    ("bluebook", r" \textit{Id.} at 570."),
    ("bluebook", " Ibid."),
    ("bluebook", r" Kaplow (n 1) 601."),
    ("bluebook",
     r" Ronald J. Gilson \& Charles K. Whitehead, \textit{The Deconstruction of"
     r" Equity}, 108 \textsc{Colum. L. Rev.}\ 231 (2008)."),
    ("bluebook",
     r" Robert C. Ellickson et al., \textit{Perspectives on Property Law} (2002)."),
    ("bluebook", r" \textsc{Louis Kaplow, Rules Versus Standards} 557 (1992)."),
    # an accented name, and a reporter abbreviated across an apostrophe: both
    # are read as words, neither is prose
    ("bluebook",
     r" Jos\'e Ram\'on Ortega, \textit{Comparative Law}, 12"
     r" \textsc{Rev. Int'l L.}\ 1 (2015)."),
    ("bluebook",
     r" U.S. Dep't of Justice, \textit{Antitrust Guidelines} (2020)."),
    # the apparatus a citation may still carry after its date
    ("bluebook",
     r" Louis Kaplow, \textit{Rules Versus Standards}, 42 \textsc{Duke L.J.}\ "
     r"557, 560 (1992) (arguing that rules are cheaper to apply)."),
    ("bluebook",
     r" Louis Kaplow, \textit{Rules Versus Standards} 557 (Peter Smith trans.,"
     r" 2001)."),
    ("bluebook", r" Kaplow, \textit{supra} note 1, at 601 n.14."),
    # an author-date slot closes on its year, not on a comma
    ("apa",
     r" Kaplow, L. (1992). \textit{Rules versus standards}. Duke L.J., 42, 557."),
]

COMMENTS_THAT_ARE_NOTES = [
    " TODO: verify pincite for Rules Versus Standards: An Economic Analysis",
    " TODO; ibid is wrong here",
    " KEEP-AUTHOR-NOTE",
    r" TODO: check \textit{Rules Versus Standards} against the reprint",
    r" Check \textit{Rules Versus Standards} again before submission",
    r" Kaplow's \textit{Rules Versus Standards} is misdated here",
    r" \textit{Id.} is wrong; the antecedent is Easterbrook",
    " Ibid. should be supra; fix before submission",
    " ibid, but only if the reorder keeps note 1 first",
    r" See the discussion of \textit{Rules Versus Standards}, above",
    r" 42 \textsc{Duke L.J.}\ 557 (1992).",  # a continuation, not a citation
    # r4: prose where a citation writes its volume, reporter and page
    r" Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, is the"
    r" wrong cite here",
    " TODO; Ibid.",       # one segment is a short form; the comment is not
    " TODO Ibid.",        # a directive is not the author of the short form
    " TODO (n 1)",        # nor of a cross-reference
    " Ibid. ❌",      # a mark is not a locator
    r" Kaplow (1992, wrong cite). \textit{Rules Versus Standards: An Economic"
    r" Analysis}",        # an author-date slot holds a date, not a remark
    # the same rule where the note follows a whole citation rather than a head
    r" Kaplow, \textit{Rules Versus Standards}, 42 \textsc{Duke L.J.}\ 557"
    r" (1992) -- but check the page before submitting",
    r" Kaplow, \textit{Rules Versus Standards} (this is the wrong cite)",
    r" NB Kaplow, \textit{supra} note 1",
]


@pytest.mark.parametrize("style_id,body", COMMENTS_THAT_HIDE_A_CITATION)
def test_a_commented_out_citation_is_recognised(style_id, body):
    style = short_form.load_style(style_id, str(SKILL))
    assert short_form.comment_hides_citation(body, style), body


def test_an_author_date_reference_is_a_citation_only_in_an_author_date_style():
    """The one shape whose reading turned on the style (r4-F5).

    Under APA the parentheses hold the date the author slot closes on; under
    every footnote style they hold whatever the author put there, and the
    comment stays. Deleting a note is the expensive way to be wrong, keeping a
    commented-out APA reference in a Bluebook manuscript the cheap one.
    """
    body = COMMENTS_THAT_HIDE_A_CITATION[-1][1]
    assert short_form.comment_hides_citation(
        body, short_form.load_style("apa", str(SKILL)))
    for style_id in ("bluebook", "chicago", "oscola", "mcgill"):
        style = short_form.load_style(style_id, str(SKILL))
        assert not short_form.comment_hides_citation(body, style), style_id


@pytest.mark.parametrize("body", COMMENTS_THAT_ARE_NOTES)
def test_an_author_note_is_not_a_citation(body):
    """Containment is not recognition: naming a work, or using a citation word
    in a sentence about one, leaves the comment the author's own."""
    style = short_form.load_style("bluebook", str(SKILL))
    assert not short_form.comment_hides_citation(body, style), body


# ── r4: five shapes the note-versus-citation call still got wrong ────
#
# Every one is an ordinary author note the classifier read as a commented-out
# citation and deleted. They share a rule: a comment is a citation only when
# the WHOLE of it is one — every ``;``-segment a citation from its first
# character, every tail (the one after a short form and the one after a title
# alike) drawn from the citation grammar rather than from prose. Where the two
# readings are close the comment stays, because an invisible ``%`` line costs
# nothing and a deleted note costs the author's own words.

# F1: the head is a citation's own ("Kaplow, \textit{Title},"), and the
# sentence about it begins where the citation's apparatus should.
TAIL_PROSE_NOTE = (r"% Kaplow, \textit{Rules Versus Standards: An Economic "
                   r"Analysis}, is the wrong cite here")

# F1 again, in the \textsc form: no head at all in front of the title, so the
# head test had nothing to fail on and the index recognised the title.
SMALLCAPS_TAIL_PROSE_NOTE = (r"% \textsc{Rules Versus Standards: An Economic "
                             r"Analysis} is the wrong cite here")

# F2: one segment of the comment is a short form; the other is the note.
SEGMENTED_NOTE = "% TODO; Ibid."

# F3: a directive is capitalised exactly the way a surname is.
DIRECTIVE_SHORT_FORM_NOTE = "% TODO Ibid."
DIRECTIVE_CROSSREF_NOTE = "% TODO (n 1)"

# F4: what follows the short form is not a locator and not ASCII either.
MARKED_SHORT_FORM_NOTE = "% Ibid. ❌"

# F5: an author-date slot the author wrote a complaint into, in a footnote
# style that has no author-date slot to begin with.
DATED_PROSE_NOTE = (r"% Kaplow (1992, wrong cite). \textit{Rules Versus "
                    r"Standards: An Economic Analysis}")

R4_NOTES_THAT_MUST_SURVIVE = {
    "F1 prose where the apparatus belongs": TAIL_PROSE_NOTE,
    "F2 a directive beside a short form": SEGMENTED_NOTE,
    "F3 a directive in front of a short form": DIRECTIVE_SHORT_FORM_NOTE,
    "F3 a directive in front of a cross-reference": DIRECTIVE_CROSSREF_NOTE,
    "F4 a mark after a short form": MARKED_SHORT_FORM_NOTE,
    "F5 prose inside a dated parenthetical": DATED_PROSE_NOTE,
}


def note_above_a_rewrite(note: str) -> str:
    """`note` in the gap above a citation the run turns into an ``Id.``"""
    return wrap_document(
        "A.\\footnote{" + MARKER + "\n" + KAPLOW + ".}\n"
        "B.\\footnote{" + MARKER + "\n" + note + "\n" + KAPLOW + ".}\n"
    )


@pytest.mark.parametrize("note", list(R4_NOTES_THAT_MUST_SURVIVE.values()),
                         ids=list(R4_NOTES_THAT_MUST_SURVIVE))
def test_short_form_keeps_a_note_a_rebuild_read_as_a_citation(tmp_path, note):
    """The rebuild carries the note out of the gap it deleted it from."""
    src = write_lf(tmp_path / "r4note.tex", note_above_a_rewrite(note))
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger a rebuild"
    assert ("B.\\footnote{" + MARKER + "\n" + note + "\n\\textit{Id.}}"
            in out), out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


def test_short_form_keeps_a_note_after_a_title_the_index_knows(tmp_path):
    """F1, the \\textsc form: the work index recognises the title the note
    names, and nothing was read after it. The sentence that follows is the
    author's."""
    write_works_json(tmp_path, KAPLOW_WORKS_JSON)
    src = write_lf(tmp_path / "scnote.tex",
                   note_above_a_rewrite(SMALLCAPS_TAIL_PROSE_NOTE))
    out = run_short_form(tmp_path, src)
    assert r"\textit{Id.}" in out, "fixture must trigger a rebuild"
    assert SMALLCAPS_TAIL_PROSE_NOTE in out, out
    assert count_markers(out) == 2
    assert_markers_are_whole_lines(out)


def test_a_dated_parenthetical_is_read_only_where_a_style_has_one(tmp_path):
    """F5: Bluebook has no author-date slot, and APA's holds a date rather
    than a parenthetical remark. Neither reads this comment as a citation."""
    for style_id in ("bluebook", "apa"):
        style = short_form.load_style(style_id, str(SKILL))
        assert not short_form.comment_hides_citation(
            DATED_PROSE_NOTE[1:], style), style_id


def test_short_form_leaves_a_comment_free_footnote_byte_identical(tmp_path):
    """Nothing to carry, nothing carried: the run rewrites only the repeat."""
    tex = wrap_document(
        "A.\\footnote{" + KAPLOW + ".}\nB.\\footnote{" + KAPLOW + ".}\n"
    )
    src = write_lf(tmp_path / "plain.tex", tex)
    out = run_short_form(tmp_path, src)
    assert "%" not in out
    assert out == tex.replace("B.\\footnote{" + KAPLOW + ".}",
                              "B.\\footnote{\\textit{Id.}}")
