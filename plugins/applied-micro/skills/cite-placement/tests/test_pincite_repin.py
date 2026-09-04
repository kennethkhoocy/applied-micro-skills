"""repin: the sanctioned single-row targets.jsonl mutation after a manual
manuscript edit (fn31/fn12/fn193 precedents). One named occurrence is re-keyed
to the live context; everything else must survive byte-identically."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from pincite_pass import context_hash  # noqa: E402

from test_pincite_apply import fn_context  # noqa: E402
from test_pincite_collect import KAPLOW_RAW, run_collect  # noqa: E402


def _run_repin(pdir, occurrence, citation=None, key=None):
    cmd = [sys.executable, str(SKILL / "scripts" / "pincite_pass.py"), "repin",
           "--config", str(pdir.parent / "run_config.json"), "--occurrence", occurrence]
    if citation is not None:
        cmd += ["--citation", citation]
    if key is not None:
        cmd += ["--key", key]
    return subprocess.run(cmd, capture_output=True, text=True)


def _targets(pdir):
    return [json.loads(l) for l in
            (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def test_repin_rekeys_one_row_and_its_quote(tmp_path):
    pdir = run_collect(tmp_path)
    old = {t["occurrence_id"]: t for t in _targets(pdir)}
    # a located quote keyed to the pre-edit hash, as the locator left it
    (pdir / "quotes.jsonl").write_text(json.dumps({
        "occurrence_id": "kaplow1992rules#fn1",
        "context_hash": old["kaplow1992rules#fn1"]["context_hash"],
        "quote": "promulgation borne ex ante", "confidence": "high",
        "rationale": "r"}) + "\n", encoding="utf-8")
    # the author edits the prose the proposition lives in
    ms = tmp_path / "ms_cited.tex"
    tex = ms.read_text(encoding="utf-8")
    assert tex.count("Rules are costly to promulgate.") == 1
    tex = tex.replace("Rules are costly to promulgate.",
                      "Rules are notoriously costly to promulgate.")
    ms.write_text(tex, encoding="utf-8")

    r = _run_repin(pdir, "kaplow1992rules#fn1")
    assert r.returncode == 0, r.stdout + r.stderr

    new = {t["occurrence_id"]: t for t in _targets(pdir)}
    row = new["kaplow1992rules#fn1"]
    # re-keyed to exactly what apply will recompute from the live manuscript
    assert row["context_hash"] == context_hash(row["citation_raw"],
                                               fn_context(tex, 1))
    assert row["context_hash"] != old["kaplow1992rules#fn1"]["context_hash"]
    # the located quote survives the re-pin
    q = json.loads((pdir / "quotes.jsonl").read_text(encoding="utf-8"))
    assert q["context_hash"] == row["context_hash"]
    # every other row is untouched, byte-for-byte
    for oid, t in new.items():
        if oid != "kaplow1992rules#fn1":
            assert t == old[oid]


def test_repin_refuses_a_citation_absent_from_the_footnote(tmp_path):
    pdir = run_collect(tmp_path)
    before = (pdir / "targets.jsonl").read_bytes()
    r = _run_repin(pdir, "kaplow1992rules#fn1",
                   citation="Louis Kaplow, A Different Article, 1 J. 1 (1999)")
    assert r.returncode == 1
    assert "not found verbatim" in r.stdout
    assert (pdir / "targets.jsonl").read_bytes() == before


# --- --key: re-binding a row collect attributed to the wrong work ----------

def test_repin_key_rebinds_the_row_and_its_quote(tmp_path):
    """metadata-bleed remediation: fn1's proposition belongs to Easterbrook,
    and collect gave it to Kaplow. --key moves cite_key and occurrence_id
    together, --citation re-pins it to the other work's citation."""
    pdir = run_collect(tmp_path)
    old = {t["occurrence_id"]: t for t in _targets(pdir)}
    east_cit = old["easterbrook1984limits#fn2"]["citation_raw"]
    kap_cit = old["kaplow1992rules#fn1"]["citation_raw"]
    (pdir / "quotes.jsonl").write_text(json.dumps({
        "occurrence_id": "kaplow1992rules#fn1",
        "context_hash": old["kaplow1992rules#fn1"]["context_hash"],
        "quote": "antitrust limits", "confidence": "high",
        "rationale": "r"}) + "\n", encoding="utf-8")
    # the operator corrects the footnote: fn1 is the FIRST occurrence of the
    # Kaplow citation string, so a single replace lands there
    ms = tmp_path / "ms_cited.tex"
    tex = ms.read_text(encoding="utf-8")
    assert tex.index(kap_cit) < tex.index("Standards defer")
    tex = tex.replace(kap_cit, east_cit, 1)
    ms.write_text(tex, encoding="utf-8")

    r = _run_repin(pdir, "kaplow1992rules#fn1", citation=east_cit,
                   key="easterbrook1984limits")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "kaplow1992rules#fn1 -> easterbrook1984limits#fn1" in r.stdout

    new = {t["occurrence_id"]: t for t in _targets(pdir)}
    assert "kaplow1992rules#fn1" not in new
    row = new["easterbrook1984limits#fn1"]
    assert row["cite_key"] == "easterbrook1984limits"
    assert row["footnote_number"] == 1
    assert row["citation_raw"] == east_cit
    # re-pinned to exactly what apply will recompute from the live manuscript
    assert row["context_hash"] == context_hash(east_cit, fn_context(tex, 1))
    # the located quote follows the row: apply joins the two on the id
    q = json.loads((pdir / "quotes.jsonl").read_text(encoding="utf-8"))
    assert q["occurrence_id"] == "easterbrook1984limits#fn1"
    assert q["context_hash"] == row["context_hash"]
    # the siblings are untouched, byte-for-byte
    for oid in ("kaplow1992rules#fn2", "easterbrook1984limits#fn2"):
        assert new[oid] == old[oid]


def test_repin_key_refuses_a_key_absent_from_works(tmp_path):
    pdir = run_collect(tmp_path)
    before = (pdir / "targets.jsonl").read_bytes()
    r = _run_repin(pdir, "kaplow1992rules#fn1", key="posner1973economic")
    assert r.returncode == 1
    assert "works.json" in r.stdout
    assert (pdir / "targets.jsonl").read_bytes() == before


def test_repin_key_refuses_a_colliding_occurrence_id(tmp_path):
    """fn2 already carries both works: re-binding one onto the other's id
    would put two targets over one footnote span."""
    pdir = run_collect(tmp_path)
    before = (pdir / "targets.jsonl").read_bytes()
    r = _run_repin(pdir, "easterbrook1984limits#fn2", key="kaplow1992rules")
    assert r.returncode == 1
    assert "kaplow1992rules#fn2 is already a target" in r.stdout
    assert (pdir / "targets.jsonl").read_bytes() == before


# --- r1-M4: occurrence ordinals and the pincite map -----------------------

EAST_RAW = ("Frank Easterbrook, \\textit{The Limits of Antitrust}, "
            "63 \\textsc{Tex.\\ L.\\ Rev.}\\ 1 (1984)")

# fn1 cites one work twice, so its second occurrence carries the ".2" that
# says WHICH copy it is; fn2 gives the other work a works.json row to re-bind to
SIBLING_TEX = ("Two distinct points.\\footnote{%CITE-PLACED\n"
               + KAPLOW_RAW + "; " + KAPLOW_RAW + "}\n\n"
               "A third point.\\footnote{%CITE-PLACED\n" + EAST_RAW + ".}\n")


def _files(pdir):
    """Every artifact in the placement dir, by content.

    The commit lock is not one: it is an always-empty file whose BYTE RANGE
    a writer or a recovery holds, so it carries no state to compare and a
    directory a commit has ever run in keeps it.
    """
    from pincite import stages
    return {p.name: p.read_bytes() for p in sorted(pdir.iterdir())
            if p.is_file() and p.name != stages._COMMIT_LOCK}


def test_repin_key_refuses_a_rekey_with_same_footnote_siblings(tmp_path):
    """The ".2" suffix numbers a work's copies inside one footnote, and
    Phase 6 recomputes that number from the manuscript rather than from
    targets.jsonl. Moving one copy out changes what the remaining copy's
    number should be, and repin cannot know what Phase 6 will count."""
    pdir = run_collect(tmp_path, tex=SIBLING_TEX)
    assert {t["occurrence_id"] for t in _targets(pdir)} == {
        "kaplow1992rules#fn1", "kaplow1992rules#fn1.2",
        "easterbrook1984limits#fn2"}
    before = _files(pdir)
    r = _run_repin(pdir, "kaplow1992rules#fn1", key="easterbrook1984limits")
    assert r.returncode == 1, r.stdout
    assert "kaplow1992rules#fn1.2" in r.stdout
    assert _files(pdir) == before


def test_repin_key_refuses_moving_a_suffixed_occurrence(tmp_path):
    pdir = run_collect(tmp_path, tex=SIBLING_TEX)
    before = _files(pdir)
    r = _run_repin(pdir, "kaplow1992rules#fn1.2", key="easterbrook1984limits")
    assert r.returncode == 1, r.stdout
    assert _files(pdir) == before


def test_repin_key_refuses_a_numbered_occurrence_whose_siblings_are_gone(tmp_path):
    """The ".2" is a claim about a set. With the rest of the set no longer in
    the file the claim cannot be checked, and carrying it onto another key
    names an instance of that key nobody counted."""
    pdir = run_collect(tmp_path, tex=SIBLING_TEX)
    rows = [t for t in _targets(pdir)
            if t["occurrence_id"] != "kaplow1992rules#fn1"]
    (pdir / "targets.jsonl").write_text(
        "".join(json.dumps(t) + "\n" for t in rows), encoding="utf-8")
    before = _files(pdir)
    r = _run_repin(pdir, "kaplow1992rules#fn1.2", key="easterbrook1984limits")
    assert r.returncode == 1, r.stdout
    assert "numbered occurrence" in r.stdout
    assert _files(pdir) == before


def test_repin_key_migrates_the_pincite_map(tmp_path):
    """pincites.json is what Phase 6 turns into "Id. at N". Left behind under
    the old id it is a page for an occurrence that no longer exists, and the
    re-bound occurrence has none."""
    pdir = run_collect(tmp_path)
    (pdir / "pincites.json").write_text(json.dumps(
        {"kaplow1992rules#fn1": "560", "kaplow1992rules#fn2": "561"}),
        encoding="utf-8")
    r = _run_repin(pdir, "kaplow1992rules#fn1", key="easterbrook1984limits")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "easterbrook1984limits#fn1": "560", "kaplow1992rules#fn2": "561"}


def test_repin_key_refuses_a_colliding_quote_occurrence_id(tmp_path):
    """An orphan quote already keyed to the destination id plus the moved
    one make two rows for one occurrence, and apply uses the first."""
    pdir = run_collect(tmp_path)
    old = {t["occurrence_id"]: t for t in _targets(pdir)}
    (pdir / "quotes.jsonl").write_text(
        json.dumps({"occurrence_id": "easterbrook1984limits#fn1",
                    "context_hash": "stale00000ab", "quote": "orphan"}) + "\n"
        + json.dumps({"occurrence_id": "kaplow1992rules#fn1",
                      "context_hash": old["kaplow1992rules#fn1"]["context_hash"],
                      "quote": "the real one"}) + "\n", encoding="utf-8")
    before = _files(pdir)
    r = _run_repin(pdir, "kaplow1992rules#fn1", key="easterbrook1984limits")
    assert r.returncode == 1, r.stdout
    assert "quotes.jsonl" in r.stdout
    assert _files(pdir) == before


# --- r1-M5: one rekey is one commit ---------------------------------------

def _in_process_setup(tmp_path):
    pdir = run_collect(tmp_path)
    old = {t["occurrence_id"]: t for t in _targets(pdir)}
    (pdir / "quotes.jsonl").write_text(json.dumps({
        "occurrence_id": "kaplow1992rules#fn1",
        "context_hash": old["kaplow1992rules#fn1"]["context_hash"],
        "quote": "promulgation borne ex ante", "confidence": "high"}) + "\n",
        encoding="utf-8")
    (pdir / "pincites.json").write_text(
        json.dumps({"kaplow1992rules#fn1": "560"}), encoding="utf-8")
    cfg = json.loads((pdir.parent / "run_config.json").read_text(encoding="utf-8"))
    return pdir, cfg


def test_repin_writes_nothing_when_the_quotes_body_cannot_be_written(tmp_path,
                                                                     monkeypatch):
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    real = Path.write_bytes

    def boom(self, *a, **k):
        if self.name.startswith("quotes.jsonl"):
            raise OSError("simulated quotes write failure")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_bytes", boom)
    with pytest.raises(OSError):
        stages.cmd_repin(cfg, "kaplow1992rules#fn1", key="easterbrook1984limits")
    monkeypatch.undo()
    assert _files(pdir) == before


def test_repin_rolls_back_when_a_later_replace_fails(tmp_path, monkeypatch):
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    real = os.replace

    def boom(src, dst, *a, **k):
        if Path(dst).name == "quotes.jsonl":
            raise OSError("simulated replace failure")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        stages.cmd_repin(cfg, "kaplow1992rules#fn1", key="easterbrook1984limits")
    monkeypatch.undo()
    assert _files(pdir) == before


# --- r2-M7: rollback-on-exception is not crash atomicity ------------------

REPIN_CRASH_CHILD = '''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from pincite import stages
cfg = json.loads(open(sys.argv[2], encoding="utf-8").read())
COMMITTED = {"targets.jsonl", "quotes.jsonl", "pincites.json"}
real = os.replace
def crash(src, dst, *a, **k):
    real(src, dst, *a, **k)
    if os.path.basename(str(dst)) in COMMITTED:
        os._exit(93)
os.replace = crash
stages.cmd_repin(cfg, "kaplow1992rules#fn1", key="easterbrook1984limits")
'''


def test_repin_survives_a_crash_between_replacements(tmp_path):
    """A forced process exit mid-commit, then recovery at the next entry.

    _commit_all rolled back on an exception, but a process that dies between
    two os.replace calls raises nothing to catch: the auditor's child left
    targets.jsonl re-keyed while quotes.jsonl and pincites.json still carried
    the old occurrence id, with two staged temp files and nothing on disk
    saying a rekey was half-done (r2-M7).
    """
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    child = tmp_path / "repin_crash_child.py"
    child.write_text(REPIN_CRASH_CHILD, encoding="utf-8")

    r = subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                        str(cfg_path)], capture_output=True, text=True)
    assert r.returncode == 93, r.stdout + r.stderr
    # the transaction is torn, and the journal is what says so
    assert (pdir / "commit.journal.json").exists()
    assert _files(pdir) != before

    # any command that reads these files closes the transaction first
    assert stages.cmd_repin(cfg, "kaplow1992rules#fn1",
                            key="easterbrook1984limits") == 0
    assert not (pdir / "commit.journal.json").exists()
    assert not list(pdir.glob("*.repin-tmp"))
    assert not list(pdir.glob("*.repin-bak"))
    # the rekey the live call made, whole: all three files moved together
    assert {t["occurrence_id"] for t in _targets(pdir)} == {
        "easterbrook1984limits#fn1", "kaplow1992rules#fn2",
        "easterbrook1984limits#fn2"}
    q = json.loads((pdir / "quotes.jsonl").read_text(encoding="utf-8"))
    assert q["occurrence_id"] == "easterbrook1984limits#fn1"
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "easterbrook1984limits#fn1": "560"}


def test_recovery_rolls_a_torn_commit_back_to_the_state_before_it(tmp_path):
    # the recovery direction, asserted on its own: an interrupted rekey is
    # undone, never half-applied, so the operator's rerun starts from a whole
    # state exactly as it does after a caught exception
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    before = _files(pdir)
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    child = tmp_path / "repin_crash_child.py"
    child.write_text(REPIN_CRASH_CHILD, encoding="utf-8")
    assert subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                           str(cfg_path)],
                          capture_output=True, text=True).returncode == 93
    stages._recover_commit(pdir)
    assert _files(pdir) == before
    assert not (pdir / "commit.journal.json").exists()
    assert not list(pdir.glob("*.repin-tmp")) and not list(pdir.glob("*.repin-bak"))


# --- r3-M2: recovery belongs to the files, not to the command bodies ------

LAST_REPLACEMENT_CRASH_CHILD = '''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from pincite import stages
cfg = json.loads(open(sys.argv[2], encoding="utf-8").read())
COMMITTED = {"targets.jsonl", "quotes.jsonl", "pincites.json"}
done = set()
real = os.replace
def crash(src, dst, *a, **k):
    real(src, dst, *a, **k)
    name = os.path.basename(str(dst))
    if name in COMMITTED:
        done.add(name)
        # every replacement is on disk and the journal is still open: the
        # worst state for a reader, because nothing on the three files
        # themselves says the commit never closed
        if done == COMMITTED:
            os._exit(93)
os.replace = crash
stages.cmd_repin(cfg, "kaplow1992rules#fn1", key="easterbrook1984limits")
'''


def _crash_after_last_replacement(tmp_path, pdir, cfg):
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    child = tmp_path / "last_replacement_crash_child.py"
    child.write_text(LAST_REPLACEMENT_CRASH_CHILD, encoding="utf-8")
    r = subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                        str(cfg_path)], capture_output=True, text=True)
    assert r.returncode == 93, r.stdout + r.stderr
    assert (pdir / "commit.journal.json").exists()


def test_a_phase_6_pincite_read_never_observes_a_torn_commit(tmp_path):
    """short_form's PinciteIndex reads pincites.json through the same door.

    Recovery placed in the command bodies was recovery placed in the readers
    those bodies knew about, and Phase 6 is not one of them. The r3 probe
    crashed the child after the LAST replacement, so all three files held the
    new bodies while the journal still called the commit open; PinciteIndex
    read "easterbrook1984limits#fn1" out of that, and the next command's
    recovery then rolled the map back to "kaplow1992rules#fn1". Phase 6 had
    published a page for an occurrence the rollback erased (r3-M2).
    """
    pdir, cfg = _in_process_setup(tmp_path)
    from short_form import PinciteIndex
    before = _files(pdir)
    _crash_after_last_replacement(tmp_path, pdir, cfg)
    # what is ON DISK is the uncommitted body — the read must not be it
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "easterbrook1984limits#fn1": "560"}

    idx = PinciteIndex(pdir)

    assert idx.pages == {"kaplow1992rules#fn1": "560"}
    # and the state the index read is the one the other two files are in:
    # consistent, not a map from one side of the commit and rows from the
    # other
    assert _files(pdir) == before
    assert not (pdir / "commit.journal.json").exists()


def test_no_command_body_calls_recovery_directly(tmp_path):
    """The boundary is one function, not a line repeated per command.

    Every command reached the placement files through a recovery call of its
    own, which is why adding one to cmd_apply broke its protected AST and
    why Phase 6 — which is no command at all — had none (r3-M2).
    """
    import ast

    scripts = SKILL / "scripts"
    for path in (scripts / "pincite" / "stages.py", scripts / "pincite_pass.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) \
                    or not node.name.startswith("cmd_"):
                continue
            called = {c.func.id for c in ast.walk(node)
                      if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
            assert not called & {"_recover_commit", "recover_adopt"}, \
                f"{path.name}:{node.name}"


BASELINE_STAGES = Path(
    r"~/.claude-local\cite-placement\lane2-scratch\bak\stages.py")


def test_cmd_apply_is_ast_identical_to_the_pre_lane_2_baseline():
    """cmd_apply is protected: Lane 2 changed the commands around it, never
    it. The recovery call inserted at its head was a real change to it
    (r3-M2), and this is what would have said so."""
    import ast

    if not BASELINE_STAGES.is_file():
        pytest.skip(f"no Lane-2 baseline at {BASELINE_STAGES}")

    def body(src: str) -> str:
        fn = next(n for n in ast.parse(src).body
                  if isinstance(n, ast.FunctionDef) and n.name == "cmd_apply")
        # the docstring is prose and moves with the audit trail; the code is
        # what must not move
        stmts = fn.body[1:] if (isinstance(fn.body[0], ast.Expr)
                                and isinstance(fn.body[0].value, ast.Constant)
                                and isinstance(fn.body[0].value.value, str)) \
            else fn.body
        return "\n".join(ast.dump(s) for s in stmts)

    live = SKILL / "scripts" / "pincite" / "stages.py"
    assert body(live.read_text(encoding="utf-8")) == \
        body(BASELINE_STAGES.read_text(encoding="utf-8"))


def test_repin_commits_targets_quotes_and_pincites_together(tmp_path):
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    assert stages.cmd_repin(cfg, "kaplow1992rules#fn1",
                            key="easterbrook1984limits") == 0
    assert {t["occurrence_id"] for t in _targets(pdir)} == {
        "easterbrook1984limits#fn1", "kaplow1992rules#fn2",
        "easterbrook1984limits#fn2"}
    q = json.loads((pdir / "quotes.jsonl").read_text(encoding="utf-8"))
    assert q["occurrence_id"] == "easterbrook1984limits#fn1"
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "easterbrook1984limits#fn1": "560"}
    assert not list(pdir.glob("*.repin-tmp"))


# --- r4-M1: a commit and a recovery are ONE serialized transaction --------
#
# Sequential recovery was already right, and every test above pins it. What
# nothing held was the case where the two RUN AT ONCE: the boundary readers
# enter by and the writer that opens the journal shared no lock, so a
# reader's rollback could delete the journal, the backups and the staged
# bodies of a commit still using them.

WAIT = 30           # a thread that has not moved in this long is wedged
BLOCKED = 1.5       # long enough that "still waiting" is not just slowness


def test_a_recovering_reader_cannot_intrude_on_a_live_commit(tmp_path):
    """The auditor's overlap, run forwards: a reader arrives mid-commit.

    Held at its first os.replace, the writer has its journal open on disk
    and its originals in the backups the journal names. A PinciteIndex read
    started beside it found that journal, read it as a commit a crash had
    torn, and rolled it back — deleting the journal, the backups and the
    staged bodies the writer was about to use. The writer's next replacement
    then failed with nothing left to restore from, leaving targets.jsonl
    re-keyed while quotes.jsonl and pincites.json kept the old id and no
    journal remained to recover from: torn beyond recovery (r4-M1).
    """
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    from short_form import PinciteIndex

    at_replace, allow_replace = threading.Event(), threading.Event()
    reader_done = threading.Event()
    writer_result, reader_result = {}, {}
    real_replace = stages.os.replace
    first = [True]

    def paused_replace(src, dst, *a, **k):
        if first[0] and Path(dst).name == "targets.jsonl" \
                and str(src).endswith(".repin-tmp"):
            first[0] = False
            at_replace.set()      # journal open, backups on disk, nothing moved
            assert allow_replace.wait(WAIT)
        return real_replace(src, dst, *a, **k)

    def writer():
        try:
            writer_result["rc"] = stages.cmd_repin(
                cfg, "kaplow1992rules#fn1", key="easterbrook1984limits")
        except BaseException as exc:
            writer_result["exc"] = repr(exc)

    def reader():
        try:
            reader_result["pages"] = PinciteIndex(pdir).pages
        except BaseException as exc:
            reader_result["exc"] = repr(exc)
        finally:
            reader_done.set()

    stages.os.replace = paused_replace
    try:
        wt = threading.Thread(target=writer, name="commit-writer")
        wt.start()
        assert at_replace.wait(WAIT), "the writer never reached its replacement"
        assert (pdir / "commit.journal.json").exists()

        rt = threading.Thread(target=reader, name="recovering-reader")
        rt.start()
        assert not reader_done.wait(BLOCKED), \
            "the reader recovered a journal a running commit still owns"

        allow_replace.set()
        wt.join(WAIT)
        rt.join(WAIT)
        assert not wt.is_alive() and not rt.is_alive()
    finally:
        allow_replace.set()
        stages.os.replace = real_replace

    assert writer_result == {"rc": 0}, writer_result
    assert "exc" not in reader_result, reader_result
    # the reader waited and then read the WHOLE commit, not one side of it
    assert reader_result["pages"] == {"easterbrook1984limits#fn1": "560"}
    assert {t["occurrence_id"] for t in _targets(pdir)} == {
        "easterbrook1984limits#fn1", "kaplow1992rules#fn2",
        "easterbrook1984limits#fn2"}
    q = json.loads((pdir / "quotes.jsonl").read_text(encoding="utf-8"))
    assert q["occurrence_id"] == "easterbrook1984limits#fn1"
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "easterbrook1984limits#fn1": "560"}
    assert not (pdir / "commit.journal.json").exists()
    assert not list(pdir.glob("*.repin-tmp")) and not list(pdir.glob("*.repin-bak"))


def test_a_commit_cannot_start_inside_a_live_recovery(tmp_path):
    """The same overlap backwards: a rollback is running when a rekey starts.

    A recovery half-done is the state a commit must never open on top of —
    the backups it is copying back are the bodies the new commit would take
    for the originals it saves. The writer waits at the boundary instead,
    and the rekey it then runs is one the restored state produced.
    """
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    child = tmp_path / "repin_crash_child.py"
    child.write_text(REPIN_CRASH_CHILD, encoding="utf-8")
    assert subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                           str(cfg_path)],
                          capture_output=True, text=True).returncode == 93
    assert (pdir / "commit.journal.json").exists()

    in_undo, allow_undo = threading.Event(), threading.Event()
    writer_done = threading.Event()
    writer_result, reader_result = {}, {}
    real_undo = stages._undo_commit

    def paused_undo(entries):
        if threading.current_thread().name == "recovering-reader":
            in_undo.set()
            assert allow_undo.wait(WAIT)
        return real_undo(entries)

    def reader():
        try:
            reader_result["recovered"] = stages._recover_commit(pdir)
        except BaseException as exc:
            reader_result["exc"] = repr(exc)

    def writer():
        try:
            writer_result["rc"] = stages.cmd_repin(
                cfg, "kaplow1992rules#fn1", key="easterbrook1984limits")
        except BaseException as exc:
            writer_result["exc"] = repr(exc)
        finally:
            writer_done.set()

    stages._undo_commit = paused_undo
    try:
        rt = threading.Thread(target=reader, name="recovering-reader")
        rt.start()
        assert in_undo.wait(WAIT), "the recovery never reached its rollback"
        # what the torn commit left staged, which the rollback is clearing
        torn = {p.name: p.read_bytes() for p in pdir.glob("*" + stages._COMMIT_TMP)}
        assert torn, "the crash left no staged bodies to be confused about"

        wt = threading.Thread(target=writer, name="commit-writer")
        wt.start()
        assert not writer_done.wait(BLOCKED), \
            "a rekey opened on top of a rollback still running"
        # and it has staged nothing of its own either: it is waiting at the
        # boundary, not writing beside the rollback
        assert {p.name: p.read_bytes()
                for p in pdir.glob("*" + stages._COMMIT_TMP)} == torn

        allow_undo.set()
        rt.join(WAIT)
        wt.join(WAIT)
        assert not rt.is_alive() and not wt.is_alive()
    finally:
        allow_undo.set()
        stages._undo_commit = real_undo

    assert reader_result == {"recovered": True}, reader_result
    assert writer_result == {"rc": 0}, writer_result
    assert {t["occurrence_id"] for t in _targets(pdir)} == {
        "easterbrook1984limits#fn1", "kaplow1992rules#fn2",
        "easterbrook1984limits#fn2"}
    q = json.loads((pdir / "quotes.jsonl").read_text(encoding="utf-8"))
    assert q["occurrence_id"] == "easterbrook1984limits#fn1"
    assert json.loads((pdir / "pincites.json").read_text(encoding="utf-8")) == {
        "easterbrook1984limits#fn1": "560"}
    assert not (pdir / "commit.journal.json").exists()
    assert not list(pdir.glob("*.repin-tmp")) and not list(pdir.glob("*.repin-bak"))


LOCK_CRASH_CHILD = '''
import os, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from pincite import stages
held = stages._dir_lock(Path(sys.argv[2]) / stages._COMMIT_LOCK)
held.__enter__()
print("held", flush=True)
os._exit(93)
'''


def test_a_lock_the_holder_died_holding_does_not_wedge_the_next_command(tmp_path):
    """A crash mid-commit must not leave a lock nobody can clear.

    The state this guards IS the state a crash leaves, so a lock whose
    existence as a FILE is the lock would wedge the recovery it exists to
    protect. A byte range on a file is held by the open handle, and the
    kernel closes every handle of a process that dies.
    """
    pdir, cfg = _in_process_setup(tmp_path)
    from pincite import stages
    child = tmp_path / "lock_crash_child.py"
    child.write_text(LOCK_CRASH_CHILD, encoding="utf-8")

    r = subprocess.run([sys.executable, str(child), str(SKILL / "scripts"),
                        str(pdir)], capture_output=True, text=True)
    assert r.returncode == 93 and "held" in r.stdout, r.stdout + r.stderr

    started = time.monotonic()
    assert stages.cmd_repin(cfg, "kaplow1992rules#fn1",
                            key="easterbrook1984limits") == 0
    assert time.monotonic() - started < 10, "the dead holder's lock outlived it"
    assert {t["occurrence_id"] for t in _targets(pdir)} == {
        "easterbrook1984limits#fn1", "kaplow1992rules#fn2",
        "easterbrook1984limits#fn2"}
