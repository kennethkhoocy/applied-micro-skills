# tests/test_pincite_adopt.py
"""`pincite_pass.py adopt`: one hand-acquired PDF into the cache.

The subcommand replaces the ad-hoc integrate scripts written per remediation
batch, so what is pinned here is what those scripts kept getting wrong: the
derived page map must not survive a replaced artifact, and the artifact it
replaces must not be destroyed.
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import fitz
import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))


def make_pdf(path, folios):
    """A PDF whose pages carry `folios` as header page numbers."""
    doc = fitz.open()
    for num in folios:
        p = doc.new_page(width=612, height=720)
        p.insert_text((520, 40), str(num))
        p.insert_text((72, 40), "DUKE LAW JOURNAL")
        p.insert_text((72, 200), f"body text of page {num}")
    doc.save(str(path))
    doc.close()


WORK = {"type": "article", "title": "Rules Versus Standards: An Economic Analysis",
        "authors": "Louis Kaplow", "year": "1992", "journal": "Duke L.J.",
        "doi": None, "legal_cite": "42 Duke L.J. 557", "case_cite": None,
        "start_page": 557, "end_page": None}


def setup_run(tmp_path, works=None):
    """A run dir with works.json, plus the cache root adopt writes into."""
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    cfg_path = tmp_path / "placement" / "run_config.json"
    cfg = {"output_tex": str(tmp_path / "ms_cited.tex"),
           "citation_style": "bluebook", "pincites": True, "pdf_folder": None}
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    (pdir / "works.json").write_text(
        json.dumps({"kaplow1992rules": WORK} if works is None else works),
        encoding="utf-8")
    return cfg_path, pdir, tmp_path / "cache"


def run_adopt(cfg_path, cache, key, pdf):
    return subprocess.run(
        [sys.executable, str(SKILL / "scripts" / "pincite_pass.py"), "adopt",
         "--config", str(cfg_path), "--key", key, "--pdf", str(pdf)],
        capture_output=True, text=True,
        env=dict(os.environ, CITE_PLACEMENT_CACHE_ROOT=str(cache)))


def cached(cache, key, name="article.pdf"):
    return cache / "fulltext" / key / name


def test_adopt_caches_the_pdf_and_records_a_manual_row(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    src = tmp_path / "hand.pdf"
    make_pdf(src, [557, 558, 559])
    r = run_adopt(cfg_path, cache, "kaplow1992rules", src)
    assert r.returncode == 0, r.stderr
    dest = cached(cache, "kaplow1992rules")
    assert dest.read_bytes() == src.read_bytes()
    # meta.json is what _cache_is_this_work reads: without it the dir is a
    # torn cache and acquire re-downloads over the operator's own PDF
    meta = json.loads(cached(cache, "kaplow1992rules", "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta["title"] == WORK["title"]
    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    assert acq == {"kaplow1992rules": {"status": "manual", "pdf": str(dest),
                                       "reason": None}}
    assert "3 pages" in r.stdout and "no prior copy" in r.stdout


def test_adopt_keeps_other_acquisition_rows(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    (pdir / "acquisition.json").write_text(json.dumps(
        {"other": {"status": "oa", "pdf": "x.pdf", "reason": None}}),
        encoding="utf-8")
    src = tmp_path / "hand.pdf"
    make_pdf(src, [557])
    assert run_adopt(cfg_path, cache, "kaplow1992rules", src).returncode == 0
    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    assert set(acq) == {"other", "kaplow1992rules"}
    assert acq["other"]["status"] == "oa"


def test_adopt_quarantines_a_superseded_copy(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    first, second = tmp_path / "one.pdf", tmp_path / "two.pdf"
    make_pdf(first, [557, 558, 559, 560, 561])
    make_pdf(second, [557, 558, 559])
    assert run_adopt(cfg_path, cache, "kaplow1992rules", first).returncode == 0
    r = run_adopt(cfg_path, cache, "kaplow1992rules", second)
    assert r.returncode == 0, r.stderr
    dest = cached(cache, "kaplow1992rules")
    assert dest.read_bytes() == second.read_bytes()
    # a hand-acquired PDF is not reproducible on demand: the superseded copy
    # is moved out of the way, never deleted
    quarantined = sorted((cache / "quarantine").glob("kaplow1992rules-*.pdf"))
    assert len(quarantined) == 1
    assert quarantined[0].read_bytes() == first.read_bytes()
    assert "quarantined" in r.stdout


def test_adopt_quarantines_nothing_when_the_pdf_is_the_cached_one(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    src = tmp_path / "hand.pdf"
    make_pdf(src, [557, 558])
    assert run_adopt(cfg_path, cache, "kaplow1992rules", src).returncode == 0
    r = run_adopt(cfg_path, cache, "kaplow1992rules", src)
    assert r.returncode == 0
    assert not (cache / "quarantine").exists()
    assert "identical copy" in r.stdout


def test_adopt_leaves_no_page_map_from_the_replaced_pdf(tmp_path, monkeypatch):
    """The whole point of the subcommand: a map is DERIVED from the artifact.

    Both guards are exercised — the map is dropped with the artifact it
    described, and a copy restored beside the new PDF is still not trusted,
    because the size+mtime signature it was written under is gone.
    """
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    from pincite import stages
    cfg_path, pdir, cache = setup_run(tmp_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    first, second = tmp_path / "one.pdf", tmp_path / "two.pdf"
    make_pdf(first, [557, 558, 559, 560, 561])
    make_pdf(second, [557, 558, 559])

    assert run_adopt(cfg_path, cache, "kaplow1992rules", first).returncode == 0
    assert stages.cmd_extract(cfg) == 0
    pj = cached(cache, "kaplow1992rules", "pages.json")
    old_map = json.loads(pj.read_text(encoding="utf-8"))
    assert old_map["verified"] is True and len(old_map["pages"]) == 5

    assert run_adopt(cfg_path, cache, "kaplow1992rules", second).returncode == 0
    assert not pj.exists()

    # even restored by hand, the stale map is rebuilt rather than resumed
    pj.write_text(json.dumps(old_map), encoding="utf-8")
    assert stages.cmd_extract(cfg) == 0
    new_map = json.loads(pj.read_text(encoding="utf-8"))
    assert new_map["verified"] is True and len(new_map["pages"]) == 3
    assert new_map["src_sig"] != old_map["src_sig"]


def test_adopt_refuses_an_unknown_key(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    src = tmp_path / "hand.pdf"
    make_pdf(src, [1])
    r = run_adopt(cfg_path, cache, "nobody-cites-this", src)
    assert r.returncode == 1
    assert "no work 'nobody-cites-this'" in r.stdout
    assert not (cache / "fulltext" / "nobody-cites-this").exists()


def test_adopt_refuses_a_missing_pdf(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    r = run_adopt(cfg_path, cache, "kaplow1992rules", tmp_path / "gone.pdf")
    assert r.returncode == 1 and "no such PDF" in r.stdout
    assert not cached(cache, "kaplow1992rules").exists()


def test_adopt_refuses_a_file_that_is_not_a_pdf(tmp_path):
    # the live failure this catches: a saved publisher error page named .pdf.
    # fitz opens HTML happily and reports a page count, so the header check
    # is what refuses it — the same one acquire applies to a fetched body.
    cfg_path, pdir, cache = setup_run(tmp_path)
    fake = tmp_path / "hand.pdf"
    fake.write_text("<html>Access denied</html>", encoding="utf-8")
    r = run_adopt(cfg_path, cache, "kaplow1992rules", fake)
    assert r.returncode == 1 and "not a PDF" in r.stdout
    assert not cached(cache, "kaplow1992rules").exists()
    assert not (pdir / "acquisition.json").exists()


def test_adopt_does_not_replace_a_good_copy_with_an_unreadable_one(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    good = tmp_path / "good.pdf"
    make_pdf(good, [557, 558])
    assert run_adopt(cfg_path, cache, "kaplow1992rules", good).returncode == 0
    fake = tmp_path / "bad.pdf"
    fake.write_bytes(b"%PDF-1.4 truncated")
    assert run_adopt(cfg_path, cache, "kaplow1992rules", fake).returncode == 1
    assert cached(cache, "kaplow1992rules").read_bytes() == good.read_bytes()
    assert not (cache / "quarantine").exists()


def test_adopt_refuses_before_collect_has_run(tmp_path):
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    cfg_path = tmp_path / "placement" / "run_config.json"
    cfg_path.write_text(json.dumps({"output_tex": str(tmp_path / "ms.tex"),
                                    "citation_style": "bluebook"}),
                        encoding="utf-8")
    src = tmp_path / "hand.pdf"
    make_pdf(src, [1])
    r = run_adopt(cfg_path, tmp_path / "cache", "kaplow1992rules", src)
    assert r.returncode == 1 and "no works.json" in r.stdout


def test_adopt_requires_key_and_pdf(tmp_path):
    cfg_path, pdir, cache = setup_run(tmp_path)
    r = subprocess.run(
        [sys.executable, str(SKILL / "scripts" / "pincite_pass.py"), "adopt",
         "--config", str(cfg_path)], capture_output=True, text=True,
        env=dict(os.environ, CITE_PLACEMENT_CACHE_ROOT=str(cache)))
    assert r.returncode == 2 and "requires --key and --pdf" in r.stderr


# --- r2-M5/M6: either artifact is quarantined, and adopt is a transaction --

CASE_WORK = {"type": "case", "title": "Roe v. Wade", "authors": "",
             "year": "1973", "journal": "", "doi": None, "legal_cite": None,
             "case_cite": "410 U.S. 113", "start_page": 113, "end_page": None}


def _in_process(tmp_path, monkeypatch, works=None):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg_path, pdir, cache = setup_run(tmp_path, works=works)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    return cfg, pdir, cache


def test_adopt_quarantines_a_superseded_opinion(tmp_path, monkeypatch):
    # a case's cached opinion.json is an active artifact exactly as
    # article.pdf is, and it is no more reproducible: routing the replacement
    # through _save DELETED it, quarantining nothing (r2-M5)
    cfg, pdir, cache = _in_process(tmp_path, monkeypatch,
                                   works={"roe1973": CASE_WORK})
    from pincite import acquire, stages
    d = acquire.cache_dir("roe1973")
    d.mkdir(parents=True)
    opinion = json.dumps({"fmt": "text", "content": "the cached opinion",
                          "case_cite": "410 U.S. 113"})
    (d / "opinion.json").write_text(opinion, encoding="utf-8")
    (d / "pages.json").write_text("old map", encoding="utf-8")
    src = tmp_path / "hand.pdf"
    make_pdf(src, [113, 114])

    assert stages.cmd_adopt(cfg, "roe1973", str(src)) == 0
    assert (d / "article.pdf").read_bytes() == src.read_bytes()
    assert not (d / "opinion.json").exists()      # extract routes on presence
    assert not (d / "pages.json").exists()        # derived from the old one
    kept = sorted((cache / "quarantine").glob("roe1973-*.json"))
    body = [p for p in kept if not p.name.endswith(".identity.json")]
    assert len(body) == 1
    assert body[0].read_text(encoding="utf-8") == opinion
    ident = json.loads(body[0].with_suffix(".identity.json")
                       .read_text(encoding="utf-8"))
    assert ident["cite_key"] == "roe1973" and ident["artifact"] == "opinion.json"
    assert ident["title"] == "Roe v. Wade" and ident["case_cite"] == "410 U.S. 113"


def _state(cache, pdir, key):
    d = cache / "fulltext" / key
    return {"pdf": (d / "article.pdf").read_bytes() if (d / "article.pdf").exists() else None,
            "opinion": (d / "opinion.json").read_bytes() if (d / "opinion.json").exists() else None,
            "acq": (pdir / "acquisition.json").read_bytes() if (pdir / "acquisition.json").exists() else None}


def _seed_adopted(cfg, pdir, cache, tmp_path, folios):
    from pincite import stages
    first = tmp_path / f"seed{folios[0]}.pdf"
    make_pdf(first, folios)
    assert stages.cmd_adopt(cfg, "kaplow1992rules", str(first)) == 0
    return first


@pytest.mark.parametrize("where", ["stage", "commit"])
def test_adopt_leaves_the_old_state_complete_when_it_fails(tmp_path,
                                                           monkeypatch, where):
    # the r1 shape moved the active PDF BEFORE the new artifact and the
    # acquisition row were committed, so an injected failure left the cache
    # with no active article.pdf at all, one quarantined PDF and the old
    # acquisition row (r2-M6). Staged first and committed under a journal,
    # a failure leaves the whole old state — plus the quarantined copy
    cfg, pdir, cache = _in_process(tmp_path, monkeypatch)
    from pincite import stages
    first = _seed_adopted(cfg, pdir, cache, tmp_path, [557, 558, 559, 560, 561])
    before = _state(cache, pdir, "kaplow1992rules")
    second = tmp_path / "two.pdf"
    make_pdf(second, [557, 558, 559])

    real_write, real_replace = Path.write_bytes, os.replace
    if where == "stage":
        def boom(self, *a, **k):
            if self.parent.name == ".adopt-txn" and self.name.startswith("new-"):
                raise OSError("simulated staging failure")
            return real_write(self, *a, **k)
        monkeypatch.setattr(Path, "write_bytes", boom)
    else:
        # the SECOND replacement: article.pdf is already the new one when it
        # fails, so the rollback has real work to do — and it must not depend
        # on the very operation that just failed
        def boom(src, dst, *a, **k):
            if Path(dst).name == "meta.json":
                raise OSError("simulated commit failure")
            return real_replace(src, dst, *a, **k)
        monkeypatch.setattr(os, "replace", boom)

    assert stages.cmd_adopt(cfg, "kaplow1992rules", str(second)) == 1
    monkeypatch.undo()
    # the old state, complete: the active PDF, the acquisition row, and no
    # transaction left open
    assert _state(cache, pdir, "kaplow1992rules") == before
    assert before["pdf"] == first.read_bytes()
    assert not (cache / "fulltext" / "kaplow1992rules" / ".adopt-txn").exists()
    quarantined = sorted((cache / "quarantine").glob("kaplow1992rules-*.pdf"))
    if where == "stage":
        # nothing was superseded: the failure came before the transaction
        # touched the cache at all
        assert quarantined == []
    else:
        assert len(quarantined) == 1
        assert quarantined[0].read_bytes() == first.read_bytes()


CRASH_CHILD = '''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from pincite import stages
cfg = json.loads(open(sys.argv[2], encoding="utf-8").read())
real = os.replace
def crash(src, dst, *a, **k):
    real(src, dst, *a, **k)
    os._exit(93)
os.replace = crash
stages.cmd_adopt(cfg, "kaplow1992rules", sys.argv[3])
'''


def test_adopt_recovers_a_transaction_a_crash_tore(tmp_path, monkeypatch):
    # rollback-on-exception is not crash atomicity: the child dies between
    # replacements with no exception to catch, so the durable journal and a
    # recovery run at the next command's entry are what close the transaction
    cfg, pdir, cache = _in_process(tmp_path, monkeypatch)
    from pincite import stages
    first = _seed_adopted(cfg, pdir, cache, tmp_path, [557, 558, 559, 560, 561])
    before = _state(cache, pdir, "kaplow1992rules")
    second = tmp_path / "two.pdf"
    make_pdf(second, [557, 558, 559])
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    child = tmp_path / "crash_child.py"
    child.write_text(CRASH_CHILD, encoding="utf-8")

    r = subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                        str(cfg_path), str(second)],
                       capture_output=True, text=True,
                       env=dict(os.environ,
                                CITE_PLACEMENT_CACHE_ROOT=str(cache)))
    assert r.returncode == 93, r.stdout + r.stderr
    txn = cache / "fulltext" / "kaplow1992rules" / ".adopt-txn"
    assert (txn / "journal.json").exists(), "no journal to recover from"

    # any command that reads the cache recovers before it reads
    assert stages.cmd_adopt(cfg, "kaplow1992rules", str(first)) == 0
    assert not txn.exists()
    d = cache / "fulltext" / "kaplow1992rules"
    assert (d / "article.pdf").read_bytes() == first.read_bytes()
    assert json.loads((pdir / "acquisition.json").read_text(
        encoding="utf-8"))["kaplow1992rules"]["status"] == "manual"
    assert before["acq"] == _state(cache, pdir, "kaplow1992rules")["acq"]


# --- r1-M3: a cite key is a path component, and only that -----------------

UNSAFE_KEYS = [
    r"..\..\escaped-work",      # the audit's own: two levels above fulltext/
    "../../escaped-work",
    "sub/dir",                  # a separator alone already leaves the key's dir
    r"sub\dir",
    r"C:\temp\escaped-work",    # drive-qualified
    "/tmp/escaped-work",
    "..",
    ".",
]


@pytest.mark.parametrize("key", UNSAFE_KEYS)
def test_adopt_refuses_a_cite_key_that_is_a_path(tmp_path, key):
    # the key comes out of citations.json and is used verbatim as a path
    # component: adopt took "..\\..\\escaped-work" and wrote article.pdf
    # outside the configured cache root entirely
    cfg_path, pdir, cache = setup_run(tmp_path, works={key: WORK})
    src = tmp_path / "hand.pdf"
    make_pdf(src, [1])
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    r = run_adopt(cfg_path, cache, key, src)
    assert r.returncode == 1, r.stdout
    assert "cite key" in r.stdout
    assert not (cache / "fulltext").exists()
    # "..\\..\\escaped-work" resolves to a sibling of the cache root, so a
    # sandbox that gained nothing is the whole claim
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before


def test_adopt_still_accepts_an_ordinary_cite_key(tmp_path):
    # the guard must not reject the keys ingest actually writes: dots, dashes
    # and apostrophe-derived runs all appear in live cite keys
    key = "u-s-dep-t-of-the-treasury--foreign.portfolio_holdings"
    cfg_path, pdir, cache = setup_run(tmp_path, works={key: WORK})
    src = tmp_path / "hand.pdf"
    make_pdf(src, [557])
    r = run_adopt(cfg_path, cache, key, src)
    assert r.returncode == 0, r.stdout + r.stderr
    assert cached(cache, key).exists()


# --- r2-M4: Win32 canonicalization, devices and invalid characters --------

# Windows does not store the name it is given. It strips trailing dots and
# spaces, it resolves a reserved DOS basename to a device wherever it appears,
# and it treats a colon as an alternate-data-stream separator: each of those
# makes two syntactically different cite keys address one cache entry, or
# makes a key that passed the guard fail at the filesystem instead.
ALIASING_KEYS = [
    "paper.",                  # Win32 strips the trailing dot: aliases "paper"
    "paper..",
    "paper ",                  # and the trailing space
    " paper",
    "paper\t",
    "CON", "con", "NUL", "PRN.txt", "AUX", "COM1", "com9.pdf", "LPT9.pdf",
    "safe:name",               # alternate data stream
    'quote"key', "pipe|key", "star*key", "quest?key", "lt<key", "gt>key",
    "ctl\x01key",
]

# every shape the live corpus and the ingest step actually produce
LIVE_KEY_SHAPES = [
    "fox--fn3",
    "aggarwal-eldar--fn174",
    "also-agarwal-et-al--fn74",
    "avenda-no-santiso--are-sovereign-wealth-funds-investments-politically-biased",
    "u-s-dep-t-of-the-treasury--foreign-portfolio-holdings-of-u-s-securities",
    "united-states-steel-corp-current-report-form-8-k--fn12",
    "of-the-fed-rsrv-sys--financial-accounts-of-the-united-states",
    "u-s-dep-t-of-the-treasury--foreign.portfolio_holdings",
    "müller--über-corp.2024",
    "kahan-rock--systemic-stewardship-with-tradeoffs",
    "roe1973",
    "a.b_c-d",
]


@pytest.mark.parametrize("key", ALIASING_KEYS)
def test_cache_dir_refuses_a_win32_alias_or_device(key):
    from pincite import acquire
    assert acquire.unsafe_cite_key(key) is not None
    with pytest.raises(ValueError):
        acquire.cache_dir(key)


@pytest.mark.parametrize("key", LIVE_KEY_SHAPES)
def test_cache_dir_still_accepts_every_live_key_shape(key, tmp_path,
                                                      monkeypatch):
    from pincite import acquire
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    assert acquire.unsafe_cite_key(key) is None
    assert acquire.cache_dir(key).name == key


def test_two_keys_never_address_one_cache_directory(tmp_path, monkeypatch):
    # the concrete aliasing: `cache_dir("paper.") / "marker.txt"` READ the
    # marker written under `cache_dir("paper")`, so one work's artifact stood
    # in for another's and the meta.json identity check never saw a mismatch
    from pincite import acquire
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    d = acquire.cache_dir("paper")
    d.mkdir(parents=True)
    (d / "marker.txt").write_text("paper's own", encoding="utf-8")
    for alias in ("paper.", "paper ", "paper.."):
        with pytest.raises(ValueError):
            acquire.cache_dir(alias)


@pytest.mark.parametrize("key", ["CON", "paper.", "safe:name"])
def test_adopt_refuses_an_aliasing_cite_key(tmp_path, key):
    cfg_path, pdir, cache = setup_run(tmp_path, works={key: WORK})
    src = tmp_path / "hand.pdf"
    make_pdf(src, [1])
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    r = run_adopt(cfg_path, cache, key, src)
    assert r.returncode == 1, r.stdout
    assert "cite key" in r.stdout
    assert not (cache / "fulltext").exists()
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before


# --- r4-M1: the adopt journal has the same two writers, and one lock ------

WAIT = 30
BLOCKED = 1.5


def test_a_recovery_cannot_roll_back_an_adoption_still_running(tmp_path,
                                                               monkeypatch):
    """recover_adopt runs at EVERY command's entry, in whatever process the
    operator started next, and it decides from the journal alone.

    A journal is on disk for exactly as long as the commit it opened is
    running, so a recovery that reads one while the adoption still holds it
    rolls back a transaction nobody tore: it restores the old bodies under a
    writer mid-replacement and deletes the staging area that writer's own
    rollback would need. The same overlap the placement commit had (r4-M1),
    and the same lock closes it — per cite key, so an adoption of one work
    never delays the recovery of another.
    """
    cfg, pdir, cache = _in_process(tmp_path, monkeypatch)
    from pincite import stages
    _seed_adopted(cfg, pdir, cache, tmp_path, [557, 558, 559, 560, 561])
    second = tmp_path / "two.pdf"
    make_pdf(second, [557, 558, 559])
    txn = cache / "fulltext" / "kaplow1992rules" / ".adopt-txn"

    at_replace, allow_replace = threading.Event(), threading.Event()
    reader_done = threading.Event()
    writer_result, reader_result = {}, {}
    real_replace = stages.os.replace
    first = [True]

    def paused_replace(src, dst, *a, **k):
        if first[0] and Path(dst).name == "article.pdf":
            first[0] = False
            at_replace.set()       # journal open, backups staged, nothing moved
            assert allow_replace.wait(WAIT)
        return real_replace(src, dst, *a, **k)

    def writer():
        try:
            writer_result["rc"] = stages.cmd_adopt(cfg, "kaplow1992rules",
                                                   str(second))
        except BaseException as exc:
            writer_result["exc"] = repr(exc)

    def reader():
        try:
            reader_result["recovered"] = stages.recover_adopt()
        except BaseException as exc:
            reader_result["exc"] = repr(exc)
        finally:
            reader_done.set()

    stages.os.replace = paused_replace
    try:
        wt = threading.Thread(target=writer, name="adopt-writer")
        wt.start()
        assert at_replace.wait(WAIT), "the adoption never reached its commit"
        assert (txn / "journal.json").exists()

        rt = threading.Thread(target=reader, name="adopt-recoverer")
        rt.start()
        assert not reader_done.wait(BLOCKED), \
            "a recovery rolled back an adoption that was still running"

        allow_replace.set()
        wt.join(WAIT)
        rt.join(WAIT)
        assert not wt.is_alive() and not rt.is_alive()
    finally:
        allow_replace.set()
        stages.os.replace = real_replace

    assert writer_result == {"rc": 0}, writer_result
    # the journal was gone by the time the recovery could read it: a closed
    # transaction is nothing to recover, and it re-checks after it waits
    assert reader_result == {"recovered": []}, reader_result
    assert not txn.exists()
    assert cached(cache, "kaplow1992rules").read_bytes() == second.read_bytes()
    assert json.loads((pdir / "acquisition.json").read_text(
        encoding="utf-8"))["kaplow1992rules"]["status"] == "manual"
