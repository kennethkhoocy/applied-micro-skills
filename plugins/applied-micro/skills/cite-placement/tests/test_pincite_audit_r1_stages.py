"""Round-1 adversarial-audit findings against scripts/pincite/stages.py.

Five defects, each reproduced here before it was fixed:

F1  a transient PermissionError reading a commit journal read as "no journal",
    after which recovery deleted the journal and every backup;
F2  adopt's cleanup blind-rmtree'd a staging area that still held a live
    journal, so a partial removal left the journal without its backups;
F4  repin matched its citation by unmasked substring and without instance
    ordinals, so retiring `#fn1.2` operated on instance 1 (and a citation
    living only in a LaTeX comment counted as present);
F5  `--citation` stored a live PINCITED string as the canonical citation_raw;
F6  apply's map reconciliation resolved each stored occurrence independently,
    so two occurrences sharing one footnote citation both took one page.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from test_pincite_apply import (BOOK_RAW, _mk_book_placement,  # noqa: E402
                                _run_apply)
from test_pincite_collect import KAPLOW_RAW, run_collect  # noqa: E402
from test_pincite_repin import (REPIN_CRASH_CHILD, SIBLING_TEX,  # noqa: E402
                                _files, _in_process_setup)
from test_pincite_repin_v2 import _pincite_the_tex, _run, _target  # noqa: E402

BOOK_PAGES = [{"pdf_page": 0, "printed_page": 34, "text": "a quoted passage"}]


def _tex_path(pdir):
    cfg = json.loads((pdir.parent / "run_config.json").read_text(encoding="utf-8"))
    return Path(cfg["output_tex"])


def _tear_a_commit(tmp_path, pdir, cfg):
    """Leave a real torn commit on disk: journal open, backups beside it."""
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    child = tmp_path / "repin_crash_child.py"
    child.write_text(REPIN_CRASH_CHILD, encoding="utf-8")
    r = subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                        str(cfg_path)], capture_output=True, text=True)
    assert r.returncode == 93, r.stdout + r.stderr
    assert (pdir / "commit.journal.json").exists()
    assert list(pdir.glob("*.repin-bak"))


# --- F1: a locked journal is not an absent one ----------------------------

def test_a_transient_lock_on_the_journal_does_not_destroy_the_recovery(
        tmp_path, monkeypatch):
    """One WinError 32 on the journal read left NEW-A/OLD-B on disk with the
    journal and every backup deleted — recovery destroyed permanently."""
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    _tear_a_commit(tmp_path, pdir, cfg)
    assert _files(pdir) != before

    monkeypatch.setattr(stages.time, "sleep", lambda s: None)
    real_text, real_bytes = Path.read_text, Path.read_bytes
    hits = {"n": 0}

    def flaky(real):
        def read(self, *a, **k):
            if self.name == stages._COMMIT_JOURNAL and hits["n"] < 2:
                hits["n"] += 1
                raise PermissionError(32, "sharing violation")
            return real(self, *a, **k)
        return read

    monkeypatch.setattr(Path, "read_text", flaky(real_text))
    monkeypatch.setattr(Path, "read_bytes", flaky(real_bytes))
    assert stages._recover_commit(pdir) is True
    monkeypatch.undo()

    assert hits["n"] == 2, "the journal read never met the injected lock"
    assert _files(pdir) == before
    assert not (pdir / stages._COMMIT_JOURNAL).exists()
    assert not list(pdir.glob("*.repin-bak"))


def test_a_journal_that_cannot_be_read_raises_and_keeps_every_backup(
        tmp_path, monkeypatch):
    """A read that still fails after the retries is loud: PermissionError is
    never equivalent to "nothing to recover"."""
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    _tear_a_commit(tmp_path, pdir, cfg)
    torn = _files(pdir)

    monkeypatch.setattr(stages.time, "sleep", lambda s: None)
    real_text, real_bytes = Path.read_text, Path.read_bytes

    def locked(real):
        def read(self, *a, **k):
            if self.name == stages._COMMIT_JOURNAL:
                raise PermissionError(32, "sharing violation")
            return real(self, *a, **k)
        return read

    monkeypatch.setattr(Path, "read_text", locked(real_text))
    monkeypatch.setattr(Path, "read_bytes", locked(real_bytes))
    with pytest.raises(PermissionError):
        stages._recover_commit(pdir)
    monkeypatch.undo()

    # nothing was thrown away, so the recovery still has everything it needs
    assert _files(pdir) == torn
    assert stages._recover_commit(pdir) is True
    assert _files(pdir) == before


def test_recovery_cleanup_outlasts_a_transient_lock_on_its_own_debris(
        tmp_path, monkeypatch):
    """The cleanup unlinks are placement-file operations like any other: a
    Dropbox lock on a .repin-bak must not abort a rollback that succeeded."""
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    _tear_a_commit(tmp_path, pdir, cfg)

    monkeypatch.setattr(stages.time, "sleep", lambda s: None)
    real_unlink = Path.unlink
    seen: dict[str, int] = {}

    def flaky_unlink(self, *a, **k):
        if self.name.endswith(stages._COMMIT_BAK) \
                or self.name == stages._COMMIT_JOURNAL:
            seen[self.name] = seen.get(self.name, 0) + 1
            if seen[self.name] <= 2:
                raise PermissionError(32, "sharing violation")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    assert stages._recover_commit(pdir) is True
    monkeypatch.undo()

    assert seen, "the cleanup never met the injected lock"
    assert _files(pdir) == before
    assert not (pdir / stages._COMMIT_JOURNAL).exists()
    assert not list(pdir.glob("*" + stages._COMMIT_BAK))


# --- F2: adopt cleanup never strands a journal without its backups --------

def _fake_adopt_txn(tmp_path):
    """A cache dir the instant an adoption commits: the new artifact in place,
    the journal and its backups still in the staging area."""
    from pincite import stages
    root = tmp_path / "cache" / "fulltext"
    d = root / "kaplow1992rules"
    txn = d / stages._ADOPT_TXN
    txn.mkdir(parents=True)
    (d / "article.pdf").write_bytes(b"%PDF-NEW")
    (txn / "old-article.pdf").write_bytes(b"%PDF-OLD")
    (txn / "old-pages.json").write_text(
        json.dumps({"verified": True, "pages": ["the superseded map"]}),
        encoding="utf-8")
    (txn / stages._ADOPT_JOURNAL).write_text(json.dumps({
        "key": "kaplow1992rules", "cache_dir": str(d), "quarantine": [],
        "steps": [
            {"op": "unlink", "path": str(d / "pages.json"),
             "backup": str(txn / "old-pages.json")},
            {"op": "replace", "path": str(d / "article.pdf"),
             "staged": str(txn / "new-article.pdf"),
             "backup": str(txn / "old-article.pdf")}]}, indent=2),
        encoding="utf-8")
    return root, d, txn


def test_adopt_cleanup_closes_the_journal_before_the_backups(tmp_path,
                                                             monkeypatch):
    """rmtree(ignore_errors=True) over a live journal: one held file was all
    it took to leave the journal standing with its backups gone, and the next
    recovery then paired the NEW pdf with the OLD page map."""
    from pincite import stages
    root, d, txn = _fake_adopt_txn(tmp_path)
    stages._acquire_lock(stages._adopt_lock(txn))

    def partial_rmtree(path, *a, **k):
        # the sync client still holds the journal and the map backup; the pdf
        # backup is free and goes
        p = Path(path) / "old-article.pdf"
        if p.exists():
            p.unlink()

    monkeypatch.setattr(stages.shutil, "rmtree", partial_rmtree)
    stages._close_adopt_txn(txn)
    monkeypatch.undo()

    # the transaction is CLOSED: there is nothing for a recovery to roll back
    assert not (txn / stages._ADOPT_JOURNAL).exists()
    assert stages.recover_adopt(root) == []
    assert (d / "article.pdf").read_bytes() == b"%PDF-NEW"
    assert not (d / "pages.json").exists(), \
        "the superseded page map came back beside the new pdf"


def test_adopt_cleanup_keeps_the_backups_when_the_journal_cannot_go(
        tmp_path, monkeypatch):
    """The journal is removed FIRST and fatally: if it cannot go, the backups
    it names must stay, and the whole adoption is still recoverable."""
    from pincite import stages
    root, d, txn = _fake_adopt_txn(tmp_path)
    stages._acquire_lock(stages._adopt_lock(txn))
    monkeypatch.setattr(stages.time, "sleep", lambda s: None)
    real_unlink = Path.unlink

    def locked(self, *a, **k):
        if self.name == stages._ADOPT_JOURNAL:
            raise PermissionError(32, "sharing violation")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(PermissionError):
        stages._close_adopt_txn(txn)
    monkeypatch.undo()

    assert (txn / "old-article.pdf").exists() and (txn / "old-pages.json").exists()
    # the key is free even though the close failed, so the recovery can run
    assert stages._lock_key(stages._adopt_lock(txn)) not in stages._LOCK_HELD
    assert stages.recover_adopt(root) == ["kaplow1992rules"]
    assert (d / "article.pdf").read_bytes() == b"%PDF-OLD"
    assert json.loads((d / "pages.json").read_text(encoding="utf-8"))["pages"] \
        == ["the superseded map"]


# --- F4: repin matches by masked span and by instance ordinal -------------

def _pincite_instance(tex_path, raw, n, pages="568"):
    """Rewrite the n-th live copy of `raw` as apply's insertion would."""
    from pincite.formatter import format_pincite
    tex = tex_path.read_text(encoding="utf-8")
    pincited = format_pincite("bluebook", raw, pages)
    assert pincited and pincited != raw
    i = -1
    for _ in range(n):
        i = tex.index(raw, i + 1)
    tex_path.write_text(tex[:i] + pincited + tex[i + len(raw):],
                        encoding="utf-8")
    return pincited


def _seed_repeat_state(pdir):
    """A placed page and a located quote for each copy in fn1."""
    oids = ("kaplow1992rules#fn1", "kaplow1992rules#fn1.2")
    (pdir / "pincites.json").write_text(
        json.dumps({oids[0]: "560", oids[1]: "568"}), encoding="utf-8")
    (pdir / "quotes.jsonl").write_text("".join(
        json.dumps({"occurrence_id": o,
                    "context_hash": _target(pdir, o)["context_hash"],
                    "quote": "q-" + o, "confidence": "high"}) + "\n"
        for o in oids), encoding="utf-8")


def test_retire_refuses_when_the_addressed_instance_is_still_pincited(tmp_path):
    """fn1 cites one work twice: instance 1 plain, instance 2 pincited.
    Retiring `.2` matched instance 1's plain copy, deleted `.2`'s quote and
    map entry, and left `.2`'s live pincite standing."""
    pdir = run_collect(tmp_path, tex=SIBLING_TEX)
    tex_path = _tex_path(pdir)
    assert _target(pdir, "kaplow1992rules#fn1.2")["citation_raw"] == KAPLOW_RAW
    pincited = _pincite_instance(tex_path, KAPLOW_RAW, 2)
    _seed_repeat_state(pdir)
    before = _files(pdir)

    r = _run(pdir, "kaplow1992rules#fn1.2", retire=True)

    assert r.returncode == 1, r.stdout + r.stderr
    assert _files(pdir) == before
    assert pincited in tex_path.read_text(encoding="utf-8")


def test_retire_unplaces_the_plain_instance_beside_a_pincited_one(tmp_path):
    """The ordinal must not over-refuse: instance 1 is plain and is its own
    occurrence, whatever instance 2 now carries."""
    pdir = run_collect(tmp_path, tex=SIBLING_TEX)
    tex_path = _tex_path(pdir)
    pincited = _pincite_instance(tex_path, KAPLOW_RAW, 2)
    _seed_repeat_state(pdir)

    r = _run(pdir, "kaplow1992rules#fn1", retire=True)

    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "kaplow1992rules#fn1.2": "568"}
    qs = [json.loads(l) for l in
          (pdir / "quotes.jsonl").read_text(encoding="utf-8").splitlines()
          if l.strip()]
    assert [q["occurrence_id"] for q in qs] == ["kaplow1992rules#fn1.2"]
    assert pincited in tex_path.read_text(encoding="utf-8")


def test_repin_refuses_a_citation_that_lives_only_in_a_comment(tmp_path):
    """An unescaped %% comments the rest of its line out of the manuscript, so
    a citation sitting in one is not in the footnote at all."""
    pdir = run_collect(tmp_path)
    tex_path = _tex_path(pdir)
    oid = "kaplow1992rules#fn1"
    raw = _target(pdir, oid)["citation_raw"]
    other = ("Frank Easterbrook, \\textit{The Limits of Antitrust}, "
             "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984).")
    tex = tex_path.read_text(encoding="utf-8")
    assert tex.count(raw) == 1
    tex_path.write_text(tex.replace(raw, "%" + raw + "\n" + other, 1),
                        encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps({oid: "560"}),
                                        encoding="utf-8")
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": oid, "context_hash": _target(pdir, oid)["context_hash"],
         "quote": "q", "confidence": "high"}) + "\n", encoding="utf-8")
    before = _files(pdir)

    r = _run(pdir, oid, retire=True)

    assert r.returncode == 1, r.stdout + r.stderr
    assert _files(pdir) == before


# --- F5: --citation is stored canonically ---------------------------------

def test_repin_stores_the_citation_without_its_pincite(tmp_path):
    """A live pincited string passed to --citation was stored verbatim as
    citation_raw, and a later --retire then accepted that stored form and
    un-placed the occurrence while the manuscript kept its pincite."""
    from pincite.formatter import extract_pincite
    pdir = run_collect(tmp_path)
    oid = "kaplow1992rules#fn1"
    t, tex_path, pincited = _pincite_the_tex(pdir, oid)

    r = _run(pdir, oid, citation=pincited)
    assert r.returncode == 0, r.stdout + r.stderr
    stored = _target(pdir, oid)["citation_raw"]
    assert stored == t["citation_raw"]
    assert extract_pincite("bluebook", stored, work_type="article") is None

    # and the manuscript-map invariant holds through the retirement that
    # followed it: the footnote still carries the pincite, so nothing is
    # un-placed
    (pdir / "pincites.json").write_text(json.dumps({oid: "568"}),
                                        encoding="utf-8")
    r2 = _run(pdir, oid, retire=True)
    assert r2.returncode == 1, r2.stdout + r2.stderr
    assert "not found verbatim" in r2.stdout
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) \
        == {oid: "568"}
    assert pincited in tex_path.read_text(encoding="utf-8")


# --- F6: reconciliation keeps repeat cardinality --------------------------

def _mk_repeat_placement(tmp_path, live_copies):
    """Two stored occurrences of one book in fn1, both stale and both mapped,
    against a footnote carrying `live_copies` pincited copies of it."""
    pincited = BOOK_RAW.replace("} (1953)", "} 34 (1953)")
    body = "; ".join([pincited] * live_copies)
    tex = "Text here.\\footnote{" + body + ".}\n"
    pdir = _mk_book_placement(tmp_path, BOOK_PAGES, tex=tex)
    oids = ("author1953book#fn1", "author1953book#fn1.2")
    (pdir / "targets.jsonl").write_text("".join(
        json.dumps({"occurrence_id": o, "cite_key": "author1953book",
                    "footnote_number": 1, "citation_raw": BOOK_RAW,
                    "context": "stale context", "context_hash": "feedfeedfeed"})
        + "\n" for o in oids), encoding="utf-8")
    (pdir / "pincites.json").write_text(
        json.dumps({o: "34" for o in oids}), encoding="utf-8")
    return pdir, oids


def test_apply_withdraws_both_when_two_occurrences_share_one_live_pincite(
        tmp_path):
    """One surviving pincited citation cannot be two occurrences' page: the
    map read fn1=34 and fn1.2=34, and Phase 6 would publish one occurrence's
    page for the other's proposition."""
    pdir, oids = _mk_repeat_placement(tmp_path, live_copies=1)

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("**pincite-withdrawn**") == 2
    assert "2 stored occurrences share this citation" in report


def test_apply_keeps_both_copies_at_their_own_ordinal_pages(tmp_path):
    """Two stored occurrences and two live pincited copies: each entry keeps
    the page of the copy at its OWN ordinal rank.

    SUPERSEDES this test's r1 form, which withdrew both here on the ground
    that the copies could not be told apart (audit r2-7, adjudicated
    2026-09-01). Document-order rank is the instance semantics the rest of
    the pipeline already resolves a repeated citation by — repin, --retire
    and the audit round all address "copy N of this citation in footnote M"
    that way — and the 1-stored/1-live keep rule it replaces withdrew every
    valid repeat mapping on a routine rerun. Keeping cannot publish one
    occurrence's page under another's proposition: each entry takes the page
    printed on the copy it is ranked to.

    What is still refused is a COUNT mismatch — two stored occurrences
    against one surviving pincite, the test above — where which copy is
    which genuinely cannot be told.
    """
    pdir, oids = _mk_repeat_placement(tmp_path, live_copies=2)

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        o: "34" for o in oids}
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert report.count("map entry kept — the footnote still cites 34") == 2
    assert "refusing to guess which survives" not in report
    assert "pincite-withdrawn" not in report


def test_apply_still_keeps_a_lone_occurrences_entry(tmp_path):
    """The keep path survives: one stored occurrence, one live pincite."""
    pincited = BOOK_RAW.replace("} (1953)", "} 34 (1953)")
    pdir = _mk_book_placement(
        tmp_path, BOOK_PAGES,
        tex="Text here.\\footnote{" + pincited + ".}\n")
    row = json.loads((pdir / "targets.jsonl").read_text(encoding="utf-8"))
    row["context_hash"] = "feedfeedfeed"
    (pdir / "targets.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    (pdir / "pincites.json").write_text(
        json.dumps({"author1953book#fn1": "34"}), encoding="utf-8")

    r = _run_apply(tmp_path, pdir)

    assert r.returncode == 0, r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "author1953book#fn1": "34"}
    assert "map entry kept — the footnote still cites 34" in \
        (pdir / "pincite_report.md").read_text(encoding="utf-8")
