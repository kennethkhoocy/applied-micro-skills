"""Round-2 adversarial-audit findings against scripts/pincite/stages.py.

Each defect is reproduced here as it was found, before the fix:

R2-1   every existence probe on a recovery or commit path went through
       Path.exists(), which is os.path.exists() and swallows EVERY OSError:
       a journal, a backup or a live placement file the sync client held
       read as ABSENT, so recovery skipped the restore, deleted the
       evidence and reported success;
R2-6   reconciliation counted the map entries under it rather than the
       stored TARGETS of the citation, so two stored occupancies with one
       entry under ".2" and one live citation retained ".2" as
       authoritative;
R2-7   and the same count refused every valid repeat mapping on a rerun:
       two occurrences of one citation, both placed, both still in the
       footnote, were withdrawn together;
R2-8   the keep path skipped the main loop's number-only drift guard, so a
       span apply had just reported citation-drifted survived into
       pincites.json anyway;
R2-9   a successful repin left the occurrence's map entry pointing at the
       page the manuscript no longer carried;
R2-10  incoming citations were canonicalized with unit="page" alone, so a
       case pinpointed by paragraph ("at [14]") was neither recognized in
       its own footnote nor stored canonically.
"""
import json
import os
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from pincite.page_map import PAGE_MAP_VERSION  # noqa: E402
from pincite_pass import context_hash  # noqa: E402

from test_pincite_apply import (BOOK_RAW, _mk_book_placement,  # noqa: E402
                                _run_apply, fn_context)
from test_pincite_audit_r1_stages import (BOOK_PAGES,  # noqa: E402
                                          _fake_adopt_txn,
                                          _mk_repeat_placement, _tear_a_commit)
from test_pincite_collect import run_collect  # noqa: E402
from test_pincite_repin import _files, _in_process_setup  # noqa: E402
from test_pincite_repin_v2 import _pincite_the_tex, _run, _target  # noqa: E402


def _flaky_stat(monkeypatch, target: Path, times: int = 2) -> dict:
    """Make the next `times` stats of `target` a transient sharing violation,
    and answer Path.exists() on it the way Windows does.

    Both layers, because they are what the finding is about. A locked file
    raises PermissionError from stat; Path.exists() is os.path.exists(),
    which swallows the error and answers False — on this platform through
    nt._path_exists, so patching os.stat alone never reaches it. The pair
    reproduces the real behaviour: the probe says "absent", the retried stat
    says "locked, then here".
    """
    from pincite import stages
    real_stat, real_exists = os.stat, os.path.exists
    hits = {"n": 0}

    def flaky(path, *a, **k):
        if str(path) == str(target) and hits["n"] < times:
            hits["n"] += 1
            raise PermissionError(32, "sharing violation")
        return real_stat(path, *a, **k)

    def exists(path, *a, **k):
        try:
            flaky(path)
        except OSError:
            return False          # what os.path.exists answers, always
        return real_exists(path, *a, **k)

    monkeypatch.setattr(stages.time, "sleep", lambda s: None)
    monkeypatch.setattr(os, "stat", flaky)
    monkeypatch.setattr(os.path, "exists", exists)
    return hits


# --- R2-1: a locked path is not an absent one -----------------------------

def test_recovery_restores_a_backup_whose_stat_is_transiently_locked(
        tmp_path, monkeypatch):
    """One sharing violation on the backup's stat and the rollback skipped
    it: targets.jsonl kept the NEW body beside quotes.jsonl's OLD one, and
    the recovery then deleted the journal and every backup — the mixed state
    preserved permanently, with success reported."""
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    _tear_a_commit(tmp_path, pdir, cfg)
    assert _files(pdir) != before

    bak = pdir / ("targets.jsonl" + stages._COMMIT_BAK)
    assert bak.is_file()
    hits = _flaky_stat(monkeypatch, bak)
    assert stages._recover_commit(pdir) is True
    monkeypatch.undo()

    assert hits["n"], "the backup probe never met the injected lock"
    assert _files(pdir) == before
    assert not (pdir / stages._COMMIT_JOURNAL).exists()


def test_a_commit_backs_up_a_live_file_whose_stat_is_locked(tmp_path,
                                                            monkeypatch):
    """The probe that decides whether a backup is taken: read as absent, the
    journal records "unlink on undo" and the rollback DELETES the original
    instead of restoring it."""
    from pincite import stages
    p = tmp_path / "targets.jsonl"
    stages._write_durable(p, b"OLD")
    hits = _flaky_stat(monkeypatch, p)
    real_replace = os.replace

    def boom(src, dst, *a, **k):
        if Path(dst).name == "targets.jsonl":
            raise OSError("simulated replace failure")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        stages._commit_all([(p, "NEW")])
    monkeypatch.undo()

    assert hits["n"], "the backup probe never met the injected lock"
    assert p.is_file(), "the rollback deleted the original it never backed up"
    assert p.read_bytes() == b"OLD"


def test_adopt_recovery_restores_a_backup_whose_stat_is_locked(tmp_path,
                                                               monkeypatch):
    """The same probe in the adopt journal: the NEW pdf stayed in the cache
    dir while the transaction was closed and its backups deleted."""
    from pincite import stages
    root, d, txn = _fake_adopt_txn(tmp_path)
    hits = _flaky_stat(monkeypatch, txn / "old-article.pdf")
    assert stages.recover_adopt(root) == ["kaplow1992rules"]
    monkeypatch.undo()

    assert hits["n"], "the backup probe never met the injected lock"
    assert (d / "article.pdf").read_bytes() == b"%PDF-OLD"


def test_a_locked_placement_file_is_never_read_as_an_empty_one(tmp_path,
                                                               monkeypatch):
    """_read_json's own probe: pincites.json read as absent is a map wiped
    of every occurrence this run did not touch."""
    from pincite import stages
    p = tmp_path / "pincites.json"
    stages._write_durable(p, json.dumps({"a#fn1": "34"}).encode("utf-8"))
    _flaky_stat(monkeypatch, p, times=10 ** 6)   # held for good
    with pytest.raises(PermissionError):
        stages._read_json(p, {})
    monkeypatch.undo()
    assert stages._read_json(p, {}) == {"a#fn1": "34"}
    assert stages._read_json(tmp_path / "gone.json", {"d": 1}) == {"d": 1}


# --- R2-6 / R2-7: the group is the stored TARGETS, matched by rank --------

def test_reconciliation_counts_stored_targets_not_map_entries(tmp_path):
    """Two stored occurrences of one citation, one map entry under ".2", one
    live citation: the entry was kept as authoritative because the group was
    counted by its map entries, and Phase 6 published copy 1's page under
    copy 2's proposition."""
    pdir, oids = _mk_repeat_placement(tmp_path, live_copies=1)
    (pdir / "pincites.json").write_text(
        json.dumps({"author1953book#fn1.2": "34"}), encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "**pincite-withdrawn**" in report
    assert "2 stored occurrences share this citation" in report


def _mk_two_page_repeat(tmp_path):
    """One footnote citing one book twice, at two different pages, exactly as
    a first apply left it — and stored as collect stores it, the second
    occurrence carrying the sentence period the footnote put after it."""
    p34 = BOOK_RAW.replace("} (1953)", "} 34 (1953)")
    p57 = BOOK_RAW.replace("} (1953)", "} 57 (1953)")
    tex = "Text here.\\footnote{" + p34 + "; " + p57 + ".}\n"
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES, tex=tex)
    rows = [{"occurrence_id": "author1953book#fn1", "cite_key": "author1953book",
             "footnote_number": 1, "citation_raw": BOOK_RAW,
             "context": "stale context", "context_hash": "feedfeedfeed"},
            {"occurrence_id": "author1953book#fn1.2", "cite_key": "author1953book",
             "footnote_number": 1, "citation_raw": BOOK_RAW + ".",
             "context": "stale context", "context_hash": "feedfeedfeed"}]
    (pdir / "targets.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps(
        {"author1953book#fn1": "34", "author1953book#fn1.2": "57"}),
        encoding="utf-8")
    return pdir


def test_a_rerun_keeps_both_repeat_entries_at_their_own_pages(tmp_path):
    """The routine rerun: both occurrences placed, both still in the
    footnote, and the two stored citations differing only in the period the
    manuscript put after the second. Both entries were withdrawn — pages 34
    and 57 lost — and Phase 6 then emitted the second supra form with no
    page at all."""
    pdir = _mk_two_page_repeat(tmp_path)

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "34", "author1953book#fn1.2": "57"}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "map entry kept — the footnote still cites 34" in report
    assert "map entry kept — the footnote still cites 57" in report
    assert "pincite-withdrawn" not in report


def test_a_repeat_group_still_withdraws_when_a_copy_is_gone(tmp_path):
    """The count is what refuses: two stored occurrences and one surviving
    pincite cannot be told apart, whichever of them the map has entries for."""
    pdir = _mk_two_page_repeat(tmp_path)
    tex_path = tmp_path / "ms.tex"
    p57 = BOOK_RAW.replace("} (1953)", "} 57 (1953)")
    tex = tex_path.read_text(encoding="utf-8")
    tex_path.write_text(tex.replace("; " + p57, ""), encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}
    assert "2 stored occurrences share this citation" in \
        (pdir / "pincite_report.md").read_text(encoding="utf-8")


# --- R2-8: the keep path applies the main loop's drift guard --------------

ART_RAW = ("Louis Kaplow, \\textit{Rules Versus Standards: An Economic "
           "Analysis}, 42 \\textsc{Duke L.J.}\\\\ 557 (1992)")
# the author corrected the citation's OWN start page and pincited it by hand:
# invisible to the context hash and to canonicalization alike, which is why
# the main loop compares what a pincite leaves alone
ART_LIVE = ART_RAW.replace("557 (1992)", "558, 568 (1992)")
ART_PAGES = [{"pdf_page": 0, "printed_page": 568,
              "text": "a quoted passage about promulgation"}]


def _mk_article_placement(tmp_path, tex, raw, pmap):
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({"kaplow1992rules": {
        "title": "Rules Versus Standards: An Economic Analysis",
        "type": "article", "start_page": 557, "end_page": 629}}),
        encoding="utf-8")
    (pdir / "targets.jsonl").write_text(json.dumps(
        {"occurrence_id": "kaplow1992rules#fn1", "cite_key": "kaplow1992rules",
         "footnote_number": 1, "citation_raw": raw, "context": context,
         "context_hash": context_hash(raw, context)}) + "\n", encoding="utf-8")
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "kaplow1992rules#fn1",
         "context_hash": context_hash(raw, context),
         "quote": ART_PAGES[0]["text"], "confidence": "high",
         "rationale": "states the proposition"}) + "\n", encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "manual", "pdf": "x", "reason": None}}),
        encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps(pmap), encoding="utf-8")
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(
        {"verified": True, "reason": "ok", "cover_pages": 0,
         "start_page": 557, "no_text_pages": [], "pages": ART_PAGES,
         "map_version": PAGE_MAP_VERSION}), encoding="utf-8")
    return pdir


def test_reconciliation_refuses_a_span_the_main_loop_called_drifted(tmp_path):
    """apply reported citation-drifted for this very span — stored start page
    557 against a live 558 — and reconciliation then wrote its 568 into
    pincites.json as authoritative."""
    pdir = _mk_article_placement(
        tmp_path, "Text here.\\footnote{" + ART_LIVE + ".}\n", ART_RAW,
        {"kaplow1992rules#fn1": "560"})

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "PINCITE WITHDRAWN (was citation-drifted)" in report
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}


def test_reconciliation_still_keeps_an_undrifted_hand_pincited_citation(
        tmp_path):
    """The guard must not over-refuse: the same footnote with the start page
    left alone is this target's citation carrying a page, and the tex is
    authoritative."""
    live = ART_RAW.replace("557 (1992)", "557, 568 (1992)")
    pdir = _mk_article_placement(
        tmp_path, "Text here.\\footnote{" + live + ".}\n", ART_RAW,
        {"kaplow1992rules#fn1": "560"})

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "kaplow1992rules#fn1": "568"}


# --- R2-9: a successful repin synchronizes the map entry ------------------

def test_repin_syncs_the_map_entry_to_the_live_pincite(tmp_path):
    """The occurrence's page was edited in the manuscript from 560 to 568.
    repin resolved the live citation, reported success — and left
    pincites.json (and so every Id./supra form Phase 6 writes) on 560."""
    pdir = run_collect(tmp_path)
    oid = "kaplow1992rules#fn1"
    _t, tex_path, pincited = _pincite_the_tex(pdir, oid, pages="568")
    (pdir / "pincites.json").write_text(json.dumps({oid: "560"}),
                                        encoding="utf-8")

    r = _run(pdir, oid)

    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        oid: "568"}
    assert "560" in r.stdout and "568" in r.stdout
    assert pincited in tex_path.read_text(encoding="utf-8")


def test_repin_leaves_the_map_alone_when_the_footnote_carries_no_pincite(
        tmp_path):
    """A citation with no pincite says nothing about the page a previous run
    published, so the entry is not touched (withdrawing it is --retire's job,
    and reconciliation's)."""
    pdir = run_collect(tmp_path)
    oid = "kaplow1992rules#fn1"
    (pdir / "pincites.json").write_text(json.dumps({oid: "560"}),
                                        encoding="utf-8")

    r = _run(pdir, oid)

    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        oid: "560"}


# --- R2-10: paragraph pinpoints are a unit, not a stray number ------------

CASE_RAW = "\\textit{Kwek Kee Seng v Chua Say Tiong} [2007] SGCA 37"
CASE_LIVE = CASE_RAW + " at [14]"


def _mk_case_placement(tmp_path, tex):
    (tmp_path / "ms.tex").write_text(tex, encoding="utf-8")
    context = fn_context(tex)
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir.parent / "run_config.json").write_text(json.dumps(
        {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}),
        encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({"kwek2007sgca": {
        "title": "Kwek Kee Seng v Chua Say Tiong", "type": "case",
        "start_page": None, "end_page": None}}), encoding="utf-8")
    (pdir / "targets.jsonl").write_text(json.dumps(
        {"occurrence_id": "kwek2007sgca#fn1", "cite_key": "kwek2007sgca",
         "footnote_number": 1, "citation_raw": CASE_RAW, "context": context,
         "context_hash": context_hash(CASE_RAW, context)}) + "\n",
        encoding="utf-8")
    return pdir


def test_repin_recognizes_a_paragraph_pincited_case(tmp_path):
    """The judgment is pinpointed by paragraph, which is what this pass wrote
    into it. Comparing what a pincite leaves alone under unit="page" alone
    left "at [14]" in both bare forms, so repin could not recognize its own
    insertion and refused the occurrence outright."""
    pdir = _mk_case_placement(
        tmp_path, "Text here.\\footnote{" + CASE_LIVE + ".}\n")
    before = (tmp_path / "ms.tex").read_text(encoding="utf-8")

    r = _run(pdir, "kwek2007sgca#fn1")

    assert r.returncode == 0, r.stdout + r.stderr
    t = _target(pdir, "kwek2007sgca#fn1")
    assert t["citation_raw"] == CASE_RAW
    assert (tmp_path / "ms.tex").read_text(encoding="utf-8") == before


def test_repin_stores_a_paragraph_pincite_canonically(tmp_path):
    """--citation given the live pincited form stores the canonical one, for
    paragraph pinpoints exactly as for pages (r1-F5): citation_raw is what
    makes a citation comparable across this pass's own edits."""
    from pincite.formatter import extract_pincite
    pdir = _mk_case_placement(
        tmp_path, "Text here.\\footnote{" + CASE_LIVE + ".}\n")

    r = _run(pdir, "kwek2007sgca#fn1", citation=CASE_LIVE)

    assert r.returncode == 0, r.stdout + r.stderr
    assert "carried a pincite" in r.stdout
    stored = _target(pdir, "kwek2007sgca#fn1")["citation_raw"]
    assert stored == CASE_RAW
    assert extract_pincite("bluebook", stored, work_type="case") is None
    # and the stored hash is the pincite-blind one, so a later apply reads the
    # target as current rather than stale
    assert _target(pdir, "kwek2007sgca#fn1")["context_hash"] == context_hash(
        CASE_RAW, fn_context("Text here.\\footnote{" + CASE_LIVE + ".}\n"))


# --- round-3 findings ---------------------------------------------------


def test_reconciliation_requires_contiguous_ordinals(tmp_path):
    """r3-1: the ordinal gate accepted any sorted unique sequence, so stored
    #fn1/#fn1.3 (a family whose .2 is gone) against two live copies kept both
    entries and handed the SECOND copy's rank to ".3" — a silent
    wrong-occurrence mapping. Well-formed means exactly 1..len(family):
    with a member missing, which live copy belongs to ".3" is the guess
    reconciliation must refuse, for the whole family."""
    pincited = BOOK_RAW.replace("} (1953)", "} 34 (1953)")
    tex = "Text here.\\footnote{" + pincited + "; " + pincited + ".}\n"
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES, tex=tex)
    oids = ("author1953book#fn1", "author1953book#fn1.3")
    (pdir / "targets.jsonl").write_text("".join(
        json.dumps({"occurrence_id": o, "cite_key": "author1953book",
                    "footnote_number": 1, "citation_raw": BOOK_RAW,
                    "context": "stale context", "context_hash": "feedfeedfeed"})
        + "\n" for o in oids), encoding="utf-8")
    (pdir / "pincites.json").write_text(
        json.dumps({o: "34" for o in oids}), encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "**pincite-withdrawn**" in report
    assert "2 stored occurrences share this citation" in report
