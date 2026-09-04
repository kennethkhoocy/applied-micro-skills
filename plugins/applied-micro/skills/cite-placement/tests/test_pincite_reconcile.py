"""Sibling context refresh (repin) and loud map reconciliation (apply).

Round-8 live failure, 2026-09-01: revising one citation staled every
sibling target in its footnote; the next apply skipped them as stale and
silently withdrew their placed pincites while the tex still carried them.
"""
import json
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from pincite_pass import context_hash  # noqa: E402

from test_pincite_apply import (  # noqa: E402
    BOOK_RAW, BOOK_TEX, _mk_book_placement, _run_apply)
from test_pincite_collect import run_collect  # noqa: E402
from test_pincite_repin_v2 import _run, _target  # noqa: E402

PAGES = [{"pdf_page": 0, "printed_page": 34, "text": "a quoted passage"}]


def _seed_quotes(pdir, oids):
    ts = {o: _target(pdir, o) for o in oids}
    (pdir / "quotes.jsonl").write_text("".join(
        json.dumps({"occurrence_id": o, "context_hash": ts[o]["context_hash"],
                    "quote": "q-" + o, "confidence": "high"}) + "\n"
        for o in oids), encoding="utf-8")
    return ts


def test_repin_refreshes_sibling_hashes(tmp_path):
    pdir = run_collect(tmp_path)
    # fn2 carries two targets: editing kaplow's citation must not strand
    # easterbrook's hash (the context covers the whole footnote)
    ts = _seed_quotes(pdir, ["kaplow1992rules#fn2", "easterbrook1984limits#fn2"])
    t_k, t_e = ts["kaplow1992rules#fn2"], ts["easterbrook1984limits#fn2"]
    new_cit = t_k["citation_raw"] + " (a revised parenthetical)"
    tex_path = Path(json.loads((pdir.parent / "run_config.json")
                               .read_text(encoding="utf-8"))["output_tex"])
    tex = tex_path.read_text(encoding="utf-8")
    # fn2's raw is a substring of fn1's ("See Louis Kaplow...") — edit the
    # LAST occurrence, which is fn2's own copy
    i = tex.rfind(t_k["citation_raw"])
    assert i > 0
    tex_path.write_text(tex[:i] + new_cit + tex[i + len(t_k["citation_raw"]):],
                        encoding="utf-8")
    r = _run(pdir, "kaplow1992rules#fn2", citation=new_cit)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 sibling hash(es) refreshed" in r.stdout
    t_e2 = _target(pdir, "easterbrook1984limits#fn2")
    assert t_e2["context_hash"] != t_e["context_hash"]
    # self-consistent: stored hash matches stored fields
    assert t_e2["context_hash"] == context_hash(t_e2["citation_raw"],
                                                t_e2["context"])
    qs = {q["occurrence_id"]: q for q in
          (json.loads(l) for l in
           (pdir / "quotes.jsonl").read_text(encoding="utf-8").splitlines()
           if l.strip())}
    # both quote rows re-keyed to the fresh hashes -> apply's gates pass
    assert qs["easterbrook1984limits#fn2"]["context_hash"] == t_e2["context_hash"]
    assert qs["kaplow1992rules#fn2"]["context_hash"] == \
        _target(pdir, "kaplow1992rules#fn2")["context_hash"]


def _stale_hash(pdir):
    t = json.loads((pdir / "targets.jsonl").read_text(encoding="utf-8"))
    t["context_hash"] = "feedfeedfeed"
    (pdir / "targets.jsonl").write_text(json.dumps(t) + "\n", encoding="utf-8")


def test_apply_keeps_map_entry_while_tex_carries_the_pincite(tmp_path):
    # stale target, but the footnote still cites 34: entry kept, tex is
    # the authority, and the report row says so
    pincited = BOOK_RAW.replace("} (1953)", "} 34 (1953)")
    pdir = _mk_book_placement(tmp_path, PAGES,
                              tex=BOOK_TEX.replace(BOOK_RAW, pincited))
    _stale_hash(pdir)
    (pdir / "pincites.json").write_text(json.dumps({"author1953book#fn1": "34"}),
                                        encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "34"}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "map entry kept — the footnote still cites 34" in report
    assert "pincite-withdrawn" not in report


def test_apply_withdraws_loudly_when_the_pincite_is_gone(tmp_path):
    # stale target and NO pincite in the footnote: entry withdrawn, and the
    # report says wrong/changed cite instead of silently scrubbing
    pdir = _mk_book_placement(tmp_path, PAGES)
    _stale_hash(pdir)
    (pdir / "pincites.json").write_text(json.dumps({"author1953book#fn1": "34"}),
                                        encoding="utf-8")
    r = _run_apply(tmp_path, pdir)
    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "**pincite-withdrawn**" in report
    assert "PINCITE WITHDRAWN (was no-locator-result)" in report
    assert "a previous run placed 34" in report


def test_formatter_reads_back_issue_paginated_at_form():
    # live fn98: the issue-paginated article form pincites as "at 115, 122",
    # and the read-back must survive the "no.\ 1, 2020," apparatus behind it
    # (format/extract/strip stay inverses — a pincite the module can write
    # but not read back is a one-way door)
    from pincite.formatter import (extract_pincite, format_pincite,
                                   strip_pincite)
    raw = ("Eleonora Alabrese \\& Bruno Casella, \\textit{The Blurring of "
           "Corporate Investor Nationality and Complex Ownership "
           "Structures}, 27 \\textsc{Transnat'l Corps.}, no.\\ 1, 2020, "
           "at 115 (finding over forty percent)")
    pin = format_pincite("bluebook", raw, "122")
    assert pin and "at 115, 122" in pin
    assert extract_pincite("bluebook", pin, work_type="article") == "122"
    assert strip_pincite("bluebook", pin, "article", "page") == raw
