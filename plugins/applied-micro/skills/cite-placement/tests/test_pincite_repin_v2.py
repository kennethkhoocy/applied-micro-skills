"""repin v2: PermissionError retry on commits, pincite-aware citation
match (canonical identity), and --retire (the sanctioned un-place)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from test_pincite_collect import run_collect  # noqa: E402


def _run(pdir, occurrence, citation=None, retire=False):
    cmd = [sys.executable, str(SKILL / "scripts" / "pincite_pass.py"), "repin",
           "--config", str(pdir.parent / "run_config.json"), "--occurrence", occurrence]
    if citation is not None:
        cmd += ["--citation", citation]
    if retire:
        cmd += ["--retire"]
    return subprocess.run(cmd, capture_output=True, text=True)


def _target(pdir, oid):
    for l in (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines():
        if l.strip() and json.loads(l)["occurrence_id"] == oid:
            return json.loads(l)
    raise AssertionError(oid)


def _pincite_the_tex(pdir, oid, pages="568"):
    from pincite.formatter import format_pincite
    t = _target(pdir, oid)
    tex_path = Path(json.loads((pdir.parent / "run_config.json")
                               .read_text(encoding="utf-8"))["output_tex"])
    tex = tex_path.read_text(encoding="utf-8")
    pincited = format_pincite("bluebook", t["citation_raw"], pages)
    assert pincited and pincited != t["citation_raw"]
    assert tex.count(t["citation_raw"]) >= 1
    tex_path.write_text(tex.replace(t["citation_raw"], pincited, 1), encoding="utf-8")
    return t, tex_path, pincited


def test_replace_retry_outlasts_sharing_violations(tmp_path, monkeypatch):
    from pincite import stages as st
    real = st.os.replace
    fails = {"n": 0}

    def flaky(src, dst):
        if fails["n"] < 2:
            fails["n"] += 1
            raise PermissionError(32, "sharing violation")
        return real(src, dst)
    monkeypatch.setattr(st.os, "replace", flaky)
    monkeypatch.setattr(st.time, "sleep", lambda s: None)
    p = tmp_path / "f.json"
    st._write_atomic(p, b"{}")
    assert p.read_bytes() == b"{}" and fails["n"] == 2

    monkeypatch.setattr(st.os, "replace",
                        lambda a, b: (_ for _ in ()).throw(PermissionError(32, "x")))
    with pytest.raises(PermissionError):
        st._write_atomic(tmp_path / "g.json", b"{}")


def test_repin_recognizes_the_pincited_footnote(tmp_path):
    pdir = run_collect(tmp_path)
    oid = "kaplow1992rules#fn1"
    t, tex_path, pincited = _pincite_the_tex(pdir, oid)
    # stored citation is no longer verbatim in the footnote — the canonical
    # lookup must recognize its own pincited form and re-pin anyway
    r = _run(pdir, oid)
    assert r.returncode == 0, r.stdout + r.stderr
    t2 = _target(pdir, oid)
    assert t2["citation_raw"] == t["citation_raw"]  # canonical form kept
    # the pincite is invisible to the context hash BY DESIGN (number-only
    # edits are invisible): recognizing the pincited footnote must not move it
    assert t2["context_hash"] == t["context_hash"]
    assert pincited in tex_path.read_text(encoding="utf-8")  # tex untouched


def test_repin_retire_unplaces_the_occurrence(tmp_path):
    pdir = run_collect(tmp_path)
    oid = "kaplow1992rules#fn1"
    t, tex_path, pincited = _pincite_the_tex(pdir, oid)
    (pdir / "pincites.json").write_text(json.dumps({oid: "568"}), encoding="utf-8")
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": oid, "context_hash": t["context_hash"],
         "quote": "q", "confidence": "high"}) + "\n", encoding="utf-8")

    # pincite still in the footnote -> retire refuses (plain form required)
    r = _run(pdir, oid, retire=True)
    assert r.returncode == 1 and "not found verbatim" in r.stdout

    tex = tex_path.read_text(encoding="utf-8")
    tex_path.write_text(tex.replace(pincited, t["citation_raw"], 1), encoding="utf-8")
    r = _run(pdir, oid, retire=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RETIRED" in r.stdout
    assert oid not in json.loads((pdir / "pincites.json").read_text(encoding="utf-8"))
    qs = [json.loads(l) for l in
          (pdir / "quotes.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert not any(q["occurrence_id"] == oid for q in qs)


def test_repin_retire_composes_with_nothing(tmp_path):
    pdir = run_collect(tmp_path)
    r = _run(pdir, "kaplow1992rules#fn1", citation="x", retire=True)
    assert r.returncode == 1 and "composes" in r.stdout
