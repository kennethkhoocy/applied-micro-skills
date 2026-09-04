"""audit_round: splicer/date guards, collect gates, journaled v2 apply
(auto-retire -> splice-on-live -> repin)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite import audit_round as ar  # noqa: E402


def test_last_paren_group_and_date_guard():
    c1 = "see also A, T, 34 Mgmt. Sci. 509 (1988) (a study of (nested) indices)."
    i, j = ar.last_paren_group(c1)
    assert c1[i + 1:j] == "a study of (nested) indices"
    assert not ar._is_date_final(c1[i + 1:j])
    c2 = "W. Deming, T, 11 Annals Math. Stat. 427 (1940)."
    i, j = ar.last_paren_group(c2)
    assert ar._is_date_final(c2[i + 1:j])
    c3 = "Press Release, Bd. of Governors (Oct. 2, 2023)."
    i, j = ar.last_paren_group(c3)
    assert ar._is_date_final(c3[i + 1:j])
    assert ar.last_paren_group("no parens here") is None


@pytest.mark.parametrize("inner", [
    "1988", "Oct. 2, 2023", "2d Cir. 2020", "1898", "S.D.N.Y. 2019",
    "Del. Ch. 2021", "5th ed. 2019", "3d ed. 1898", "Sept. 4, 1897",
    "9th Cir. 1978", "2020",
])
def test_date_final_inners_are_protected(inner):
    # F9: whatever precedes it, a final group ENDING in a 1500-2099 year is
    # mandatory court/date information and is never spliced over
    assert ar._is_date_final(inner)


@pytest.mark.parametrize("inner", [
    "finding that X", "arguing that the 1988 study understates it",
    "citing 12 U.S.C. 1831o", "surveying 12345", "reporting a 3% gain",
])
def test_explanatory_inners_stay_spliceable(inner):
    assert not ar._is_date_final(inner)


def _real_hash(tex_text, style, footnote_number, citation_raw):
    """The hash the PIPELINE gives this target against this tex — stored
    citation against the live whole-footnote context, exactly as cmd_apply's
    stale-target gate computes it. Fixtures that made hashes up could not
    tell a manuscript that had moved from one that had not (r2-2)."""
    from pincite_pass import context_hash, footnote_context, mask_tex_comments
    from short_form import extract_footnotes
    masked = mask_tex_comments(tex_text)
    fn = {f.number: f for f in extract_footnotes(tex_text)}.get(footnote_number)
    if fn is None:
        return None
    return context_hash(citation_raw,
                        footnote_context(masked, fn.start, fn.end, style))


def _mk_round(tmp_path, monkeypatch, citation_raw, quote_in_artifact="the finding",
              targets=None, body=None):
    """A minimal placement dir + round dir. `targets` overrides the single
    default target; the round always carries the shard manifest collect
    gates completeness against. Every target whose footnote is in the tex is
    stamped with the hash the live manuscript actually gives it."""
    tex = tmp_path / "main.tex"
    tex.write_text(body if body is not None
                   else "Main text.\\footnote{" + citation_raw + "}\n",
                   encoding="utf-8")
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    if targets is None:
        targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                    "footnote_number": 1, "citation_raw": citation_raw,
                    "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    live = tex.read_text(encoding="utf-8")
    for t in targets:
        h = _real_hash(live, "bluebook", t.get("footnote_number"),
                       t.get("citation_raw") or "")
        if h:
            t["context_hash"] = h
    (pdir / "targets.jsonl").write_text(
        "".join(json.dumps(t) + "\n" for t in targets), encoding="utf-8")
    (pdir / "acquisition.json").write_text("{}", encoding="utf-8")
    cache = tmp_path / "cache" / "w--k"
    cache.mkdir(parents=True)
    (cache / "pages.json").write_text(json.dumps(
        {"pages": [{"printed_page": 509, "text": "Intro. " + quote_in_artifact + " End."}]}),
        encoding="utf-8")
    monkeypatch.setattr(ar.aq, "cache_dir", lambda k: tmp_path / "cache" / k)
    rd = tmp_path / "round-x"
    rd.mkdir()
    _manifest(rd, targets)
    cfg = {"output_tex": str(tex), "citation_style": "bluebook"}
    return cfg, rd, pdir, tex


def _manifest(round_dir, targets, shard=1):
    """The round's shard-<i>.json — the work records the agent was handed."""
    recs = [{"cite_key": t["cite_key"], "work": {}, "artifact": None,
             "targets": [{"occurrence_id": t["occurrence_id"],
                          "context_hash": t["context_hash"],
                          "context": t.get("context", ""),
                          "citation_raw": t["citation_raw"], "located": None}]}
            for t in targets]
    (round_dir / f"shard-{shard}.json").write_text(
        json.dumps(recs), encoding="utf-8")


def _sync(pdir, rows):
    """Rows re-keyed to the hash their target actually carries: an audit row
    is a verdict about the manuscript it was collected against, so a fixture
    row and its target agree unless the test is about their disagreeing."""
    stored = {t["occurrence_id"]: t["context_hash"] for t in
              (json.loads(l) for l in
               open(pdir / "targets.jsonl", encoding="utf-8") if l.strip())}
    out = []
    for r in rows:
        r = dict(r)
        if r.get("occurrence_id") in stored:
            r["context_hash"] = stored[r["occurrence_id"]]
        out.append(r)
    return out


def _shard(round_dir, rows, shard=1, pdir=None):
    if pdir is not None:
        rows = _sync(pdir, rows)
    (round_dir / f"audit.shard-{shard}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _findings(round_dir, rows, pdir=None):
    (round_dir / "findings.json").write_text(
        json.dumps({"rows": _sync(pdir, rows) if pdir is not None else list(rows)}),
        encoding="utf-8")


def _row(oid="w--k#fn1", **kw):
    r = {"occurrence_id": oid, "context_hash": "aaaaaaaaaaaa",
         "support_ok": True, "replacement_quote": None,
         "parenthetical_ok": True, "revised_parenthetical": None,
         "confidence": "high", "rationale": "r"}
    r.update(kw)
    return r


CIT = "see D. Leech, T, 34 Mgmt. Sci. 509 (1988) (an old wrong parenthetical)."
FULL = _row(support_ok=False, replacement_quote="the finding",
            parenthetical_ok=False, revised_parenthetical="finding that X")


def test_collect_gates(tmp_path, monkeypatch):
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [FULL, _row(oid="ghost#fn9", confidence="low",
                           rationale="unknown occurrence")], pdir=pdir)
    s = ar.collect(cfg, rd)
    assert s["rows"] == 1 and s["skipped"] == 1
    assert (rd / "findings.json").exists() and (rd / "REPORT.md").exists()
    assert "REVISED parenthetical: (finding that X)" in (rd / "REPORT.md").read_text(encoding="utf-8")

    (rd / "audit.shard-1.jsonl").write_text(json.dumps(FULL), encoding="utf-8")
    with pytest.raises(AssertionError):
        ar.collect(cfg, rd)  # torn tail refused

    _shard(rd, [dict(FULL, replacement_quote="never in artifact")], pdir=pdir)
    with pytest.raises(AssertionError):
        ar.collect(cfg, rd)  # non-verbatim replacement refused

    _shard(rd, [dict(FULL, context_hash="STALEHASH000")])
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)  # stale hash skips -> the target has NO verdict
    assert "w--k#fn1" in str(e.value)


# ---------------------------------------------------------------- F8 gates

def test_f8_incomplete_shard_is_fatal(tmp_path, monkeypatch):
    """A manifest that assigns two targets is not answered by one row."""
    t1 = {"occurrence_id": "w--k#fn1", "cite_key": "w--k", "footnote_number": 1,
          "citation_raw": CIT, "context": "Main text.",
          "context_hash": "aaaaaaaaaaaa"}
    t2 = dict(t1, occurrence_id="w--k#fn2", footnote_number=2,
              context_hash="bbbbbbbbbbbb")
    body = "Main text.\\footnote{" + CIT + "}\nMore.\\footnote{" + CIT + "}\n"
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT,
                                 targets=[t1, t2], body=body)
    _shard(rd, [FULL], pdir=pdir)            # only fn1 answered
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert "w--k#fn2" in str(e.value)


def test_f8_missing_manifest_is_fatal(tmp_path, monkeypatch):
    """No manifest at all, and a result file whose own manifest is absent:
    neither can be checked for completeness."""
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    (rd / "shard-1.json").unlink()
    _shard(rd, [FULL], pdir=pdir)
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert "no shard-*.json manifest" in str(e.value)

    _manifest(rd, [], shard=9)            # some manifest exists, not this one
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert "shard-1.json" in str(e.value)


def test_f8_silent_shard_is_fatal(tmp_path, monkeypatch):
    """A manifest whose agent never reported is not a complete round."""
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [FULL], pdir=pdir)
    _manifest(rd, [{"occurrence_id": "w--k#fn2", "cite_key": "w--k",
                    "citation_raw": CIT, "context_hash": "cccccccccccc"}],
              shard=2)
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert "audit.shard-2.jsonl" in str(e.value)


def test_f8_contradictory_duplicate_is_fatal(tmp_path, monkeypatch):
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [FULL, _row()], pdir=pdir)    # same key, opposite verdicts
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert "w--k#fn1" in str(e.value)


def test_f8_identical_duplicate_is_accepted_once(tmp_path, monkeypatch):
    """The resume protocol re-appends; a byte-identical repeat is not a
    contradiction."""
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [FULL, dict(FULL)], pdir=pdir)
    s = ar.collect(cfg, rd)
    assert s["rows"] == 1


@pytest.mark.parametrize("bad", [
    {"support_ok": "false"}, {"parenthetical_ok": "true"},
    {"support_ok": 0}, {"parenthetical_ok": 1},
    {"replacement_quote": 12}, {"revised_parenthetical": ["a"]},
    {"confidence": "quite sure"},
])
def test_f8_schema_violations_are_fatal(tmp_path, monkeypatch, bad):
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [dict(FULL, **bad)])
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert "w--k#fn1" in str(e.value)


@pytest.mark.parametrize("field", ["support_ok", "parenthetical_ok",
                                   "occurrence_id", "context_hash"])
def test_f8_missing_required_field_is_fatal(tmp_path, monkeypatch, field):
    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    r = dict(FULL)
    r.pop(field)
    _shard(rd, [r])
    with pytest.raises(AssertionError) as e:
        ar.collect(cfg, rd)
    assert field in str(e.value)


# ---------------------------------------------------------------- apply

def _stub(monkeypatch, calls, pdir=None):
    def stub(c, occurrence, citation=None, retire=False):
        calls.append((occurrence, citation, retire))
        if retire and pdir is not None:   # the real cmd_repin withdraws the map
            pj = pdir / "pincites.json"
            m = json.loads(pj.read_text(encoding="utf-8"))
            m.pop(occurrence, None)
            pj.write_text(json.dumps(m), encoding="utf-8")
        return 0
    monkeypatch.setattr(ar, "cmd_repin", stub)
    return calls


def test_apply_revises_and_repins(tmp_path, monkeypatch):
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _findings(rd, [FULL], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert "(finding that X)." in out and "old wrong parenthetical" not in out
    assert calls == [("w--k#fn1", CIT.replace("an old wrong parenthetical",
                                              "finding that X"), False)]
    assert tex.with_name("main.pre-round-x.tex").exists()
    # unplaced support-false target gets its quote swapped in
    assert j["quote_replaced"] == ["w--k#fn1"] and not j["needs_retire"]
    q = [json.loads(l) for l in open(pdir / "quotes.jsonl", encoding="utf-8")]
    assert q[0]["quote"] == "the finding"
    assert (rd / "applied.json").exists()


def test_apply_withdraws_an_unplaced_quote_refused_without_replacement(
        tmp_path, monkeypatch):
    # unplaced + support-false + NO replacement: the stored quote is the
    # front-matter passage the audit refused, and the next pincite apply
    # would place it the moment the map verifies. The verdict withdraws it.
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    # the stored round-8 quote: front matter, still under the live hash
    th = json.loads((pdir / "targets.jsonl").read_text(encoding="utf-8"))["context_hash"]
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "w--k#fn1", "context_hash": th, "quote": "the abstract",
         "confidence": "high", "rationale": "abstract, p. 1"}) + "\n", encoding="utf-8")
    _findings(rd, [_row(support_ok=False, replacement_quote=None,
                        rationale="abstract only; the body never makes the point")],
              pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["quote_withdrawn"] == ["w--k#fn1"]
    assert j["quote_replaced"] == [] and j["needs_retire"] == [] and calls == []
    q = [json.loads(l) for l in open(pdir / "quotes.jsonl", encoding="utf-8")]
    assert [x["occurrence_id"] for x in q] == ["w--k#fn1"]
    assert q[0]["quote"] is None and "withdrawn" in q[0]["rationale"]
    assert tex.read_text(encoding="utf-8").count(CIT) == 1


def test_apply_leaves_an_unplaced_quote_alone_without_a_support_verdict(
        tmp_path, monkeypatch):
    # support_ok null (no verdict) or true: nothing is withdrawn
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    # the stored round-8 quote: front matter, still under the live hash
    th = json.loads((pdir / "targets.jsonl").read_text(encoding="utf-8"))["context_hash"]
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "w--k#fn1", "context_hash": th, "quote": "the abstract",
         "confidence": "high", "rationale": "abstract, p. 1"}) + "\n", encoding="utf-8")
    before = (pdir / "quotes.jsonl").read_text(encoding="utf-8")
    _findings(rd, [_row(support_ok=None, replacement_quote=None)], pdir)
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["quote_withdrawn"] == [] and j["quote_replaced"] == []
    assert (pdir / "quotes.jsonl").read_text(encoding="utf-8") == before


def test_apply_auto_retires_placed_support_false(tmp_path, monkeypatch):
    # placed + support-false -> retire (pincite entry withdrawn by repin),
    # THEN the replacement quote lands; date-final citation is never spliced
    cit = "W. Deming, T, 11 Annals Math. Stat. 427 (1940)."
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, cit)
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "509"}), encoding="utf-8")
    _findings(rd, [FULL], pdir)
    _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    assert [e["oid"] for e in j["retired"]] == ["w--k#fn1"]
    assert j["needs_retire"] == []
    assert j["quote_replaced"] == ["w--k#fn1"]
    assert any("date" in s["why"] for s in j["skipped"])  # revision blocked
    assert tex.read_text(encoding="utf-8").count(cit) == 1  # citation intact


def test_apply_splices_the_live_pincited_citation(tmp_path, monkeypatch):
    # paren-only revision on an already-pincited citation: the splice lands
    # in the LIVE string (pincite preserved); repin gets the canonical raw
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    pincited = CIT.replace("509 (1988)", "509, 512 (1988)")
    tex.write_text(tex.read_text(encoding="utf-8").replace(CIT, pincited, 1),
                   encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "512"}), encoding="utf-8")
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert "509, 512 (1988) (finding that X)." in out  # pincite survived
    assert calls[0][1] == CIT.replace("an old wrong parenthetical", "finding that X")
    assert j["revised"] and j["revised"][0]["repin_ok"]


# ------------------------------------------------- F4: instance ordinals

LE = "see D. Leech, T, 34 Mgmt. Sci. 509 (1988) (an old wrong parenthetical)"
LE_PIN = LE.replace("509 (1988)", "509, 512 (1988)")


def _twin_targets():
    t1 = {"occurrence_id": "w--k#fn1", "cite_key": "w--k", "footnote_number": 1,
          "citation_raw": LE, "context": "Main text.",
          "context_hash": "aaaaaaaaaaaa"}
    return [t1, dict(t1, occurrence_id="w--k#fn1.2")]


def test_f4_retire_targets_the_named_instance(tmp_path, monkeypatch):
    """One footnote, the same citation twice: instance 1 plain, instance 2
    pincited. Retiring .2 must un-place INSTANCE 2, never instance 1."""
    body = "Main text.\\footnote{" + LE + "; " + LE_PIN + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, LE,
                                   targets=_twin_targets(), body=body)
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1.2": "512"}),
                                        encoding="utf-8")
    _findings(rd, [_row(oid="w--k#fn1.2", support_ok=False,
                        replacement_quote="the finding")], pdir)
    _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["retired"]] == ["w--k#fn1.2"]
    assert "509, 512" not in out          # .2's live pincite is gone
    assert out.count(LE) == 2             # both instances plain, intact


def test_f4_two_pages_of_one_work_are_separate_instances(tmp_path, monkeypatch):
    """The case the ".2" suffix exists for: one work cited twice in one
    footnote at two different pages. The revision lands on the named one."""
    a = LE.replace("509 (1988)", "509, 512 (1988)")
    b = LE.replace("509 (1988)", "509, 530 (1988)")
    t1 = {"occurrence_id": "w--k#fn1", "cite_key": "w--k", "footnote_number": 1,
          "citation_raw": a, "context": "Main text.",
          "context_hash": "aaaaaaaaaaaa"}
    t2 = dict(t1, occurrence_id="w--k#fn1.2", citation_raw=b)
    body = "Main text.\\footnote{" + a + "; " + b + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, a,
                                   targets=[t1, t2], body=body)
    _findings(rd, [_row(oid="w--k#fn1.2", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert j["skipped"] == [] and j["revised"]
    assert a in out                                   # instance 1 untouched
    assert "509, 530 (1988) (finding that X)" in out  # instance 2 revised
    assert calls[0][1] == b.replace("an old wrong parenthetical", "finding that X")


def test_f4_ordinal_out_of_range_skips_loudly(tmp_path, monkeypatch, capsys):
    """targets.jsonl claims two instances; the tex holds one."""
    body = "Main text.\\footnote{" + LE + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, LE,
                                   targets=_twin_targets(), body=body)
    _findings(rd, [_row(oid="w--k#fn1.2", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert calls == []
    assert tex.read_text(encoding="utf-8") == body
    why = " ".join(s["why"] for s in j["skipped"])
    assert "instance" in why
    assert "w--k#fn1.2" in capsys.readouterr().out


def test_f4_commented_copy_is_never_edited(tmp_path, monkeypatch):
    """A canonical copy of the citation inside a LaTeX comment must not be
    mistaken for the live one."""
    body = ("Main text.\\footnote{% " + LE + "\n" + LE_PIN + "}\n")
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, LE, body=body)
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "512"}),
                                        encoding="utf-8")
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    _stub(monkeypatch, [])
    ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    commented, live = out.split("\n")[0], out.split("\n")[1]
    assert "% " + LE == commented[commented.index("% "):]   # comment untouched
    assert "509, 512 (1988) (finding that X)" in live       # live one revised


# ------------------------------------------------------- F7: stale findings

def test_f7_stale_finding_is_refused(tmp_path, monkeypatch, capsys):
    """The proposition moved after collect: the finding is void, and nothing
    may be spliced, retired, re-pinned, or laundered onto the new hash."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _findings(rd, [FULL], pdir)            # judged against the OLD proposition
    t = json.loads((pdir / "targets.jsonl").read_text(encoding="utf-8"))
    t["context"] = "Main text, rewritten."
    t["context_hash"] = "ffffffffffff"     # what the live manuscript hashes to
    (pdir / "targets.jsonl").write_text(json.dumps(t) + "\n", encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "509"}),
                                        encoding="utf-8")
    calls = _stub(monkeypatch, [], pdir)
    before = tex.read_text(encoding="utf-8")
    j = ar.apply_round(cfg, rd)
    assert calls == []
    assert tex.read_text(encoding="utf-8") == before
    assert j["revised"] == [] and j["retired"] == [] and j["quote_replaced"] == []
    assert any("stale finding" in s["why"] for s in j["skipped"])
    q = [json.loads(l) for l in
         open(pdir / "quotes.jsonl", encoding="utf-8") if l.strip()]
    assert q == []                          # no quote laundered onto the hash
    assert "stale" in capsys.readouterr().out


# --------------------------------------------------------- F9: date guard

@pytest.mark.parametrize("cit", [
    "Smith v. Jones, 900 F.3d 100 (2d Cir. 2020).",
    "Allgeyer v. Louisiana, 165 U.S. 578 (1897).",
    "In re Appraisal of Panera, 250 A.3d 1029 (Del. Ch. 2021).",
    "R. Posner, Economic Analysis of Law 220 (5th ed. 2019).",
])
def test_f9_court_and_date_finals_are_never_spliced(tmp_path, monkeypatch, cit):
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, cit)
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="holding that X")], pdir)
    calls = _stub(monkeypatch, [])
    before = tex.read_text(encoding="utf-8")
    j = ar.apply_round(cfg, rd)
    assert calls == []
    assert tex.read_text(encoding="utf-8") == before   # court/date intact
    assert any("date" in s["why"] for s in j["skipped"])


# ------------------------------------------- F10: the sanctioned entrance

def test_f10_both_paths_enter_through_open_pincite_dir(tmp_path, monkeypatch):
    """Journal recovery runs before this module reads any placement file —
    otherwise it consumes the tentative half of an interrupted repin and the
    next stage's recovery rolls that state back under it."""
    from pincite import stages
    assert ar.open_pincite_dir is stages.open_pincite_dir

    cfg, rd, pdir, _ = _mk_round(tmp_path, monkeypatch, CIT)
    seen = []

    def spy(p):
        seen.append(Path(p).resolve())
        return stages.open_pincite_dir(p)
    monkeypatch.setattr(ar, "open_pincite_dir", spy)

    _shard(rd, [FULL], pdir=pdir)
    ar.collect(cfg, rd)
    assert seen == [pdir.resolve()]

    _stub(monkeypatch, [])
    ar.apply_round(cfg, rd)
    assert seen == [pdir.resolve(), pdir.resolve()]


# ------------------------------------------ r2-2: staleness vs the LIVE tex

def test_r2_2_live_main_text_change_is_stale(tmp_path, monkeypatch, capsys):
    """The finding still agrees with targets.jsonl — and the MAIN TEXT it was
    judged against has been rewritten since. Only hashing the live manuscript
    sees that, and the main text is what is authoritative."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _findings(rd, [FULL], pdir)            # finding == stored target
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "509"}),
                                        encoding="utf-8")
    tex.write_text(tex.read_text(encoding="utf-8").replace(
        "Main text.", "Main text, wholly rewritten since collect.", 1),
        encoding="utf-8")
    before = tex.read_text(encoding="utf-8")
    calls = _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    assert calls == []                             # nothing re-pinned
    assert tex.read_text(encoding="utf-8") == before
    assert j["revised"] == [] and j["retired"] == [] and j["quote_replaced"] == []
    assert any("stale finding" in s["why"] for s in j["skipped"])
    q = [json.loads(l) for l in
         open(pdir / "quotes.jsonl", encoding="utf-8") if l.strip()]
    assert q == []                                 # no quote laundered
    assert "stale" in capsys.readouterr().out


def test_r2_2_a_footnote_that_left_the_tex_is_stale(tmp_path, monkeypatch):
    """The occurrence's footnote is gone from the manuscript entirely."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _findings(rd, [FULL], pdir)
    tex.write_text("Main text, footnote deleted.\n", encoding="utf-8")
    calls = _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    assert calls == [] and j["revised"] == [] and j["quote_replaced"] == []
    assert any("not in the live tex" in s["why"] for s in j["skipped"])


def test_r2_2_an_unmoved_manuscript_still_applies(tmp_path, monkeypatch):
    """The gate refuses a moved manuscript, not every manuscript."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _findings(rd, [FULL], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["skipped"] == [] and j["revised"] and calls
    assert "(finding that X)." in tex.read_text(encoding="utf-8")


# --------------------------------- r2-3: the live span's own identity/pincite

ST_113 = "see D. Leech, T, 34 Mgmt. Sci. 113 (1988) (an old wrong parenthetical)."
LIVE_114 = "see D. Leech, T, 34 Mgmt. Sci. 114, 116 (1988) (an old wrong parenthetical)."


def test_r2_3_author_corrected_start_page_survives_retire(tmp_path, monkeypatch):
    """The author fixed the start page 113 -> 114 by hand. Canonicalization
    elides the page apparatus, so the live 114 answers to the stored 113 —
    and de-pinciting by writing the STORED string back restored 113 under an
    author correction, which repin then blessed."""
    body = "Main text.\\footnote{" + LIVE_114 + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, ST_113, body=body)
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "116"}),
                                        encoding="utf-8")
    _findings(rd, [_row(support_ok=False, replacement_quote="the finding")], pdir)
    calls = _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert out == body                             # the correction stands
    assert "113" not in out
    assert calls == [] and j["retired"] == [] and j["quote_replaced"] == []
    assert any("than its pincite" in s["why"] for s in j["skipped"])


def test_r2_3_splice_refuses_a_differing_live_citation(tmp_path, monkeypatch):
    """The same guard on the revision path: no clause is spliced into a live
    citation that is not the stored one modulo its pincite."""
    body = "Main text.\\footnote{" + LIVE_114 + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, ST_113, body=body)
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert calls == [] and j["revised"] == []
    assert tex.read_text(encoding="utf-8") == body
    assert any("than its pincite" in s["why"] for s in j["skipped"])


def test_r2_3_retire_depincites_the_live_string(tmp_path, monkeypatch):
    """A live pincite the pass itself wrote still comes out — derived from
    the LIVE citation, so the manuscript's own punctuation and start page
    survive the un-place."""
    live = CIT.replace("509 (1988)", "509, 512 (1988)")
    body = "Main text.\\footnote{" + live + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT, body=body)
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "512"}),
                                        encoding="utf-8")
    _findings(rd, [_row(support_ok=False, replacement_quote="the finding")], pdir)
    calls = _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert "509, 512" not in out and CIT in out
    assert [e["oid"] for e in j["retired"]] == ["w--k#fn1"]
    assert calls == [("w--k#fn1", None, True)]
    assert j["quote_replaced"] == ["w--k#fn1"]


def test_r2_3_retire_then_revise_passes_both_guards(tmp_path, monkeypatch):
    """The full v2 order on one occurrence: un-place, then splice the revised
    clause into the citation the retire has just de-pincited."""
    live = CIT.replace("509 (1988)", "509, 512 (1988)")
    body = "Main text.\\footnote{" + live + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT, body=body)
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "512"}),
                                        encoding="utf-8")
    _findings(rd, [FULL], pdir)
    calls = _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert "509, 512" not in out                       # un-placed
    assert "(finding that X)." in out and "an old wrong parenthetical" not in out
    assert [e["oid"] for e in j["retired"]] == ["w--k#fn1"] and j["revised"]
    assert calls[0] == ("w--k#fn1", None, True)
    assert j["quote_replaced"] == ["w--k#fn1"] and j["skipped"] == []


def test_r2_3_work_type_comes_from_works_json(tmp_path, monkeypatch):
    """A book pincites as a bare page where an article's would be its start
    page: reading the type is what makes the de-pincite and the identity
    guard agree with the rest of the pass (the same citation read as an
    article strips nothing and the guard refuses it)."""
    plain = "R. Posner, Economic Analysis of Law (5th ed. 2019)."
    live = "R. Posner, Economic Analysis of Law 220 (5th ed. 2019)."
    body = "Main text.\\footnote{" + live + "}\n"
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, plain, body=body)
    (pdir / "works.json").write_text(json.dumps({"w--k": {"type": "book"}}),
                                     encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps({"w--k#fn1": "220"}),
                                        encoding="utf-8")
    _findings(rd, [_row(support_ok=False, replacement_quote="the finding")], pdir)
    calls = _stub(monkeypatch, [], pdir)
    j = ar.apply_round(cfg, rd)
    assert tex.read_text(encoding="utf-8") == "Main text.\\footnote{" + plain + "}\n"
    assert [e["oid"] for e in j["retired"]] == ["w--k#fn1"]
    assert calls == [("w--k#fn1", None, True)]
    assert j["skipped"] == []


# ------------------------- r2-4: quotes re-verified against the CURRENT cache

def test_r2_4_replacement_quote_reverified_at_apply(tmp_path, monkeypatch, capsys):
    """collect authenticated the quote against the artifact then on disk; the
    cache was re-acquired before apply. A quote verbatim in nothing that is
    still there may not be written into quotes.jsonl."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [_row(support_ok=False, replacement_quote="the finding")],
           pdir=pdir)
    ar.collect(cfg, rd)                            # verbatim in artifact A
    (tmp_path / "cache" / "w--k" / "pages.json").write_text(json.dumps(
        {"pages": [{"printed_page": 509,
                    "text": "A wholly different artifact, re-acquired."}]}),
        encoding="utf-8")
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    qp = pdir / "quotes.jsonl"
    q = [json.loads(l) for l in open(qp, encoding="utf-8") if l.strip()] \
        if qp.exists() else []
    assert q == [] and j["quote_replaced"] == []
    assert any("verbatim" in s["why"] and "w--k" in s["why"]
               for s in j["skipped"])
    assert "w--k" in capsys.readouterr().out


def test_r2_4_opinion_route_is_reverified_too(tmp_path, monkeypatch):
    """The cases route caches an opinion.json rather than a pages.json; the
    re-check follows the artifact there and sees a re-scraped one."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    (tmp_path / "cache" / "w--k" / "pages.json").unlink()
    op = tmp_path / "opinion.json"
    op.write_text(json.dumps({"content": "Intro. the finding End."}),
                  encoding="utf-8")
    (pdir / "acquisition.json").write_text(
        json.dumps({"w--k": {"opinion": str(op)}}), encoding="utf-8")
    _shard(rd, [_row(support_ok=False, replacement_quote="the finding")],
           pdir=pdir)
    ar.collect(cfg, rd)                            # verbatim in the opinion
    op.write_text(json.dumps({"content": "A wholly different opinion."}),
                  encoding="utf-8")
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["quote_replaced"] == []
    assert any("verbatim" in s["why"] for s in j["skipped"])


def test_r2_4_artifact_cache_follows_the_file_not_the_key(tmp_path, monkeypatch):
    """The memo is keyed on the artifact's identity: a re-acquired cache under
    an unchanged cite key is a different artifact, not a cache hit."""
    d = tmp_path / "cache" / "w--k"
    d.mkdir(parents=True)
    monkeypatch.setattr(ar.aq, "cache_dir", lambda k: tmp_path / "cache" / k)
    (d / "pages.json").write_text(
        json.dumps({"pages": [{"text": "the first artifact"}]}), encoding="utf-8")
    assert ar._artifact_text("w--k", {}) == "the first artifact"
    (d / "pages.json").write_text(
        json.dumps({"pages": [{"text": "the second, re-acquired artifact"}]}),
        encoding="utf-8")
    assert ar._artifact_text("w--k", {}) == "the second, re-acquired artifact"


def test_r2_4_quote_still_in_the_artifact_is_written(tmp_path, monkeypatch):
    """The re-check refuses a changed artifact, not an unchanged one."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    _shard(rd, [_row(support_ok=False, replacement_quote="the finding")],
           pdir=pdir)
    ar.collect(cfg, rd)
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["quote_replaced"] == ["w--k#fn1"] and j["skipped"] == []
    q = [json.loads(l) for l in
         open(pdir / "quotes.jsonl", encoding="utf-8") if l.strip()]
    assert q[0]["quote"] == "the finding"


# ------------------------------ r2-5: the parenthetical is a TOP-LEVEL group

URL_CIT = ("see D. Leech, T, 34 Mgmt. Sci. 509 (1988) (an old wrong parenthetical), "
           "\\url{https://example.org/report(final)}.")


def test_r2_5_parens_inside_a_latex_command_are_not_the_parenthetical():
    i, j = ar.last_paren_group(URL_CIT)
    assert URL_CIT[i + 1:j] == "an old wrong parenthetical"


@pytest.mark.parametrize("s,inner", [
    (URL_CIT, "an old wrong parenthetical"),
    ("A v. B, 1 F.3d 1 (2d Cir. 2020), \\url{http://x.org/a(b)}.", "2d Cir. 2020"),
    ("A, \\textit{T (2d ed.)}, 1 J. 2 (1999) (finding X).", "finding X"),
    ("A, \\href{http://x.org/(a)}{T (b)}, 1 J. 2 (1999).", "1999"),
])
def test_r2_5_top_level_groups_only(s, inner):
    g = ar.last_paren_group(s)
    assert g is not None and s[g[0] + 1:g[1]] == inner


def test_r2_5_no_top_level_group_is_none():
    assert ar.last_paren_group("A, \\url{http://x.org/report(final)}.") is None


def test_r2_5_splice_never_lands_inside_a_latex_command(tmp_path, monkeypatch):
    """The URL's own "(final)" is not an explanatory parenthetical: rewriting
    it broke the link and left the real clause standing."""
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, URL_CIT)
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert "\\url{https://example.org/report(final)}" in out   # link intact
    assert "(finding that X)" in out
    assert "an old wrong parenthetical" not in out
    assert j["revised"] and j["skipped"] == []
    assert calls[0][1] == URL_CIT.replace("an old wrong parenthetical",
                                          "finding that X")


def test_r2_5_url_only_citation_skips_loudly(tmp_path, monkeypatch):
    """No top-level group at all: a loud skip, never the URL's parens."""
    cit = "see D. Leech, T, \\url{https://example.org/report(final)}."
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, cit)
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    before = tex.read_text(encoding="utf-8")
    j = ar.apply_round(cfg, rd)
    assert calls == [] and tex.read_text(encoding="utf-8") == before
    assert any("no parenthetical group" in s["why"] for s in j["skipped"])


def test_dense_body_stays_out_of_deep_zone(tmp_path):
    # (ocr_layer geometry test lives in test_pincite_ocrlayer.py; kept here
    # as a guard that audit_round never grows tex-wide side effects)
    assert not hasattr(ar, "inject")


# --- round-3 findings ---------------------------------------------------


def test_r3_2_retire_depincites_a_paragraph_pinpointed_case(tmp_path,
                                                            monkeypatch):
    """r3-2: retirement stripped with unit="page" alone, so a judgment the
    pass pinpointed by paragraph kept its "at [14]" — the de-pincite was a
    no-op and repin then refused the still-pincited copy (loud, but a valid
    paragraph retirement could never complete). The strip must try every
    unit the (style, work type) can carry, exactly as repin's own
    canonicalization does."""
    case_raw = "\\textit{Kwek Kee Seng v Chua Say Tiong} [2007] SGCA 37"
    live = case_raw + " at [14]"
    body = "Main text.\\footnote{" + live + ".}\n"
    tgt = {"occurrence_id": "kwek#fn1", "cite_key": "kwek",
           "footnote_number": 1, "citation_raw": case_raw,
           "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, case_raw,
                                   targets=[tgt], body=body)
    (pdir / "works.json").write_text(json.dumps({"kwek": {"type": "case"}}),
                                     encoding="utf-8")
    (pdir / "pincites.json").write_text(json.dumps({"kwek#fn1": "[14]"}),
                                        encoding="utf-8")
    _findings(rd, [_row(oid="kwek#fn1", support_ok=False)], pdir)
    calls = _stub(monkeypatch, [], pdir)

    j = ar.apply_round(cfg, rd)

    out = tex.read_text(encoding="utf-8")
    assert "at [14]" not in out and case_raw in out
    assert [e["oid"] for e in j["retired"]] == ["kwek#fn1"]
    assert [e["repin_ok"] for e in j["retired"]] == [True]
    assert calls == [("kwek#fn1", None, True)]


# ---- r4 port: comment-tolerant _live_span (stages caveat-1 hand-off) -------
# A %CITE-PLACED marker INSIDE a stored citation (footnote revised after
# placement) made the strict tex==masked filter drop that span, and the
# cardinality gate then refused EVERY copy in the footnote ("holds 0 live
# copy/copies"). Matching is comment-tolerant via stages._live_spans; a
# marker-crossing rewrite proceeds and DELETES the marker (a placement
# artifact with no pincite semantics, the author 2026-09-02), while any
# other comment inside the span still refuses the rewrite loudly.

MARKED = ("see D. Leech, T, 34\n%CITE-PLACED\n"
          "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")
UNMARKED = ("see D. Leech, T, 34\n"
            "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")


def _two_copy_round(tmp_path, monkeypatch):
    """Footnote 1 holds two copies of one citation: copy 1 crosses a marker,
    copy 2 is clean. Stored raws carry no marker (collected pre-placement)."""
    body = "Main text.\\footnote{" + MARKED + "; " + UNMARKED + "}\n"
    targets = [
        {"occurrence_id": "w--k#fn1", "cite_key": "w--k", "footnote_number": 1,
         "citation_raw": UNMARKED, "context": "Main text.",
         "context_hash": "aaaaaaaaaaaa"},
        {"occurrence_id": "w--k#fn1.2", "cite_key": "w--k", "footnote_number": 1,
         "citation_raw": UNMARKED, "context": "Main text.",
         "context_hash": "aaaaaaaaaaaa"},
    ]
    return _mk_round(tmp_path, monkeypatch, UNMARKED, targets=targets, body=body)


def test_r4_sibling_of_a_marker_crossing_copy_is_still_editable(
        tmp_path, monkeypatch):
    # pre-port: copy 1's span is dropped, cands(1) != total(2), BOTH refused
    cfg, rd, pdir, tex = _two_copy_round(tmp_path, monkeypatch)
    _findings(rd, [_row(oid="w--k#fn1.2", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["revised"]] == ["w--k#fn1.2"]
    assert "(finding that X)" in out
    assert MARKED in out                     # copy 1 + its marker untouched
    assert out.count("%CITE-PLACED") == 1
    assert calls and calls[0][0] == "w--k#fn1.2" and calls[0][2] is False


def test_r4_marker_crossing_span_rewrites_and_deletes_the_marker(
        tmp_path, monkeypatch):
    # the marker is a placement artifact with no pincite semantics: the
    # rewrite crosses it and deletes it; the clean sibling is untouched
    cfg, rd, pdir, tex = _two_copy_round(tmp_path, monkeypatch)
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["revised"]] == ["w--k#fn1"]
    assert "%CITE-PLACED" not in out          # the marker line is gone
    assert "(finding that X)" in out
    assert out.count(UNMARKED) == 1           # copy 2 untouched
    assert calls and calls[0][0] == "w--k#fn1" and calls[0][2] is False


def test_r4_single_marker_crossing_copy_is_matched_not_miscounted(
        tmp_path, monkeypatch):
    # one copy only, marker inside it: the span RESOLVES (no "holds 0 live
    # copy/copies") and the rewrite proceeds, deleting the marker
    body = "Main text.\\footnote{" + MARKED + "}\n"
    targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                "footnote_number": 1, "citation_raw": UNMARKED,
                "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, UNMARKED,
                                   targets=targets, body=body)
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["revised"]] == ["w--k#fn1"]
    assert j["skipped"] == []
    assert "%CITE-PLACED" not in out
    assert "(finding that X)" in out


def test_r4_marker_strip_preserves_indentation_and_blank_lines(
        tmp_path, monkeypatch):
    # Codex round-1 MATERIAL: a \s*-greedy strip ate the continuation
    # line's indentation and blank lines, so the cleaned text stopped
    # matching the stored citation and repin failed AFTER the splice.
    # The strip removes each marker comment plus its owned newline and
    # NOTHING else — the whole rewritten footnote body is byte-identical
    # to the stored citation modulo the paren swap.
    stored = ("see D. Leech, T, 34\n"
              "    Mgmt. Sci. 509\n\n"
              "(1988) (an old wrong parenthetical).")
    marked = ("see D. Leech, T, 34\n%CITE-PLACED\n"
              "    Mgmt. Sci. 509\n\n"
              "(1988) (an old wrong parenthetical).")
    body = "Main text.\\footnote{" + marked + "}\n"
    targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                "footnote_number": 1, "citation_raw": stored,
                "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, stored,
                                   targets=targets, body=body)
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["revised"]] == ["w--k#fn1"]
    expected = stored.replace("(an old wrong parenthetical)",
                              "(finding that X)")
    assert out == "Main text.\\footnote{" + expected + "}\n"


def test_r4_indented_marker_line_strips_with_its_indentation(
        tmp_path, monkeypatch):
    # Codex round-2 MATERIAL: a marker line carrying LEADING indentation
    # passed the license (the comment segment starts at %) but the strip
    # kept those spaces, diverging from the stored shape. The marker's own
    # line goes whole: indentation, marker, owned newline.
    stored = ("see D. Leech, T, 34\n"
              "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")
    marked = ("see D. Leech, T, 34\n    %CITE-PLACED\n"
              "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")
    body = "Main text.\\footnote{" + marked + "}\n"
    targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                "footnote_number": 1, "citation_raw": stored,
                "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, stored,
                                   targets=targets, body=body)
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["revised"]] == ["w--k#fn1"]
    expected = stored.replace("(an old wrong parenthetical)",
                              "(finding that X)")
    assert out == "Main text.\\footnote{" + expected + "}\n"


def test_r4_marker_strip_shape_mismatch_refuses_before_any_write(
        tmp_path, monkeypatch):
    # the pre-write guard: when the marker-stripped text differs from the
    # stored citation beyond its pincite (a mid-line marker whose removal
    # joins lines the stored shape keeps apart), the target refuses LOUDLY
    # with the tex untouched — never a splice whose repin fails after.
    stored = ("see D. Leech, T, 34\n"
              "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")
    marked = ("see D. Leech, T, 34 %CITE-PLACED\n"
              "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")
    body = "Main text.\\footnote{" + marked + "}\n"
    targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                "footnote_number": 1, "citation_raw": stored,
                "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, stored,
                                   targets=targets, body=body)
    before = tex.read_text(encoding="utf-8")
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["revised"] == [] and calls == []
    skips = {s["oid"]: s["why"] for s in j["skipped"]}
    assert "marker-stripped citation" in skips["w--k#fn1"]
    assert tex.read_text(encoding="utf-8") == before


def test_r4_non_marker_comment_still_refuses(tmp_path, monkeypatch):
    # an author's own comment inside the span is not a marker: the rewrite
    # still refuses loudly and the tex is untouched
    noted = MARKED.replace("%CITE-PLACED", "% author note: keep this")
    body = "Main text.\\footnote{" + noted + "}\n"
    targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                "footnote_number": 1, "citation_raw": UNMARKED,
                "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, UNMARKED,
                                   targets=targets, body=body)
    before = tex.read_text(encoding="utf-8")
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["revised"] == [] and calls == []
    skips = {s["oid"]: s["why"] for s in j["skipped"]}
    assert "comment other than" in skips["w--k#fn1"]
    assert tex.read_text(encoding="utf-8") == before


def test_r4_comment_only_copy_still_yields_no_span(tmp_path, monkeypatch):
    # r1-F4 survives the port: a citation living ONLY in a comment is not a
    # live copy, so the finding is refused and nothing moves
    body = ("Main text.\\footnote{% " + UNMARKED.replace("\n", " ") + "\n"
            "Unrelated text, no citation.}\n")
    targets = [{"occurrence_id": "w--k#fn1", "cite_key": "w--k",
                "footnote_number": 1, "citation_raw": UNMARKED,
                "context": "Main text.", "context_hash": "aaaaaaaaaaaa"}]
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, UNMARKED,
                                   targets=targets, body=body)
    before = tex.read_text(encoding="utf-8")
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["revised"] == [] and calls == []
    assert tex.read_text(encoding="utf-8") == before


def test_r4_apply_preserves_a_crlf_manuscript(tmp_path, monkeypatch):
    # audit_round read the tex with read_text (universal newlines) and wrote
    # it back as raw LF bytes, so a CRLF manuscript was silently flipped to
    # LF by retire/revise — a whole-file diff for a one-footnote edit.
    cfg, rd, pdir, tex = _mk_round(tmp_path, monkeypatch, CIT)
    body = tex.read_text(encoding="utf-8")
    tex.write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
    _findings(rd, [_row(parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_bytes()
    assert j["revised"], "the revision should have applied"
    assert b"(finding that X)" in out
    assert b"\r\n" in out
    assert out.count(b"\n") == out.count(b"\r\n"), \
        "apply flipped the CRLF manuscript to LF"


# ---- r5: MAT-A's twin in audit_round (strict family vs tolerant probe) -----
# _instance_rank grouped siblings by the STRICT canonical key while
# _live_span resolves with the whitespace-tolerant stages._live_spans and
# probes only the target's own raw. A width-variant sibling (one vs two
# spaces) forms a singleton family, and its tolerant probe can land on the
# SIBLING's marker-bearing live copy — passing the cardinality gate and the
# commented-tolerant identity guard, then silently editing the wrong copy.

W1 = ("see D. Leech, T, 34\n"
      "Mgmt. Sci. 509 (1988) (an old wrong parenthetical).")      # one space
W2 = W1.replace("T, 34", "T,  34")                                # two spaces
W2_MARKED = W2.replace("T,  34", "T, %CITE-PLACED\n 34")


def _width_family(tmp_path, monkeypatch, body, raws):
    targets = []
    for i, raw in enumerate(raws):
        oid = "w--k#fn1" if i == 0 else f"w--k#fn1.{i + 1}"
        targets.append({"occurrence_id": oid, "cite_key": "w--k",
                        "footnote_number": 1, "citation_raw": raw,
                        "context": "Main text.",
                        "context_hash": "aaaaaaaaaaaa"})
    return _mk_round(tmp_path, monkeypatch, raws[0], targets=targets,
                     body=body)


def test_r5_width_variant_family_cannot_edit_the_siblings_copy(
        tmp_path, monkeypatch):
    # live footnote holds ONLY the sibling's marker-bearing two-space copy;
    # the finding names the one-space target. Pre-fix: its singleton family
    # (total=1) plus the tolerant probe resolved the SIBLING's copy and
    # revised it. Post-fix: the folded family has 2 instances, 1 live copy
    # -> loud cardinality refusal, tex untouched.
    body = "Main text.\\footnote{" + W2_MARKED + "}\n"
    cfg, rd, pdir, tex = _width_family(tmp_path, monkeypatch, body, [W1, W2])
    before = tex.read_text(encoding="utf-8")
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    assert j["revised"] == [] and calls == []
    assert tex.read_text(encoding="utf-8") == before
    skips = {s["oid"]: s["why"] for s in j["skipped"]}
    assert "2 instance(s)" in skips["w--k#fn1"]


def test_r5_folded_family_still_edits_its_own_clean_copy(
        tmp_path, monkeypatch):
    # both copies live (rank 1 clean one-space, rank 2 marker-bearing
    # two-space): the rank-1 finding edits ITS copy; the sibling's copy and
    # marker are byte-identical afterwards.
    body = ("Main text.\\footnote{" + W1 + "; " + W2_MARKED + "}\n")
    cfg, rd, pdir, tex = _width_family(tmp_path, monkeypatch, body, [W1, W2])
    _findings(rd, [_row(oid="w--k#fn1", parenthetical_ok=False,
                        revised_parenthetical="finding that X")], pdir)
    calls = _stub(monkeypatch, [])
    j = ar.apply_round(cfg, rd)
    out = tex.read_text(encoding="utf-8")
    assert [e["oid"] for e in j["revised"]] == ["w--k#fn1"]
    assert "(finding that X)" in out
    assert W2_MARKED in out                  # sibling + marker untouched
    assert out.count("%CITE-PLACED") == 1
    assert calls and calls[0][0] == "w--k#fn1"
