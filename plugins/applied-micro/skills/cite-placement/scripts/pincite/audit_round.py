"""Parenthetical/support audit rounds — protocol v2 machinery.

Authority model (the author, 2026-09-01): the manuscript MAIN TEXT is
hand-reviewed and determinative; footnote text — the explanatory
parenthetical above all — is AI-generated and unreviewed, a prior to be
updated against the article. Audit rounds are REPORT-ONLY agent fan-outs
(see references/audit-round-PROMPT-template.md); this module is the
harvest side:

  collect --config CFG --round-dir DIR
      Integrity-gate the round's audit.shard-*.jsonl and write
      DIR/findings.json plus a human-readable DIR/REPORT.md of every
      proposed change. The gates are fatal, not advisory: parse, newline
      termination, per-field schema (a verdict is a JSON true/false/null,
      never the string "false"), one row per key (a second, differing row
      for one target is a contradiction, not a re-run), completeness
      against the round's shard-<i>.json manifests (every assigned target
      carries an accepted verdict), live context_hash, and replacement
      quotes verbatim in the work's artifact.

  apply --config CFG --round-dir DIR
      Journaled application. A finding is void once the manuscript it was
      judged against has moved, and staleness is measured against the LIVE
      TEX — the whole-footnote context re-extracted and re-hashed with the
      pipeline's own builder — not against targets.jsonl, which is a record
      of the manuscript and can lag it. Refused before anything is touched.
      Then, per occurrence and in this order:
      1. RETIRE (support_ok false on a PLACED target): the LIVE citation is
         de-pincited where it stands — never overwritten with the stored
         string, which would revert whatever else the author has corrected
         in it — and cmd_repin(retire=True) withdraws the pincite map entry
         and quote rows, the sanctioned un-place.
      2. REVISE (parenthetical_ok false): the revised clause is spliced
         into the citation's FINAL top-level parenthetical group — top
         level in parens AND in braces, so a paren inside \\url{} or any
         other LaTeX command belongs to that command, not to the citation
         (a final group ENDING in a year is the citation's court/date
         apparatus and is never spliced over). The splice is applied AT THE
         SPAN of the LIVE citation — which may still carry a correct
         pincite — and the canonical (un-pincited) string is re-pinned via
         cmd_repin --citation, whose pincite-aware match recognizes the
         pincited live form.
      Every live-tex search runs on a comment-masked copy confirmed against
      the real tex, and resolves the instance the occurrence_id NAMES
      ("fnN" is the first copy in footnote N, "fnN.2" the second); an
      ordinal it cannot place refuses out loud rather than editing whichever
      copy came first. Before either rewrite, the span it resolved must be
      the stored citation modulo the pincite this pass writes (repin's own
      guard), so a citation the author has otherwise edited is refused
      rather than reverted.
      3. QUOTE SWAP: replacement quotes land in quotes.jsonl under the
         fresh post-repin hash for every target that is not placed (after
         step 1, support-false targets no longer are), each re-verified
         verbatim against the artifact as it stands on disk NOW — the cache
         can be re-acquired between a round's collect and its apply.
      4. WITHDRAW (support_ok false, NO replacement, target not placed):
         the stored quote is set to null under the fresh hash, so the next
         pincite apply cannot place the refused passage the moment the
         work's map verifies; the citation stays generic until a later
         round finds body support (r13).
      Backups: <tex>.pre-<round>.tex and DIR/quotes.pre-<round>.jsonl;
      journal: DIR/applied.json. Tex is written before every cmd_repin
      call, which reads it from disk.

The quotes.jsonl rewrite here is an operator-level, backed-up batch edit
outside the stage lock machinery — run it only with no stage command in
flight (the same discipline as hand-editing map_hints.json).
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pincite import acquire as aq  # noqa: E402
from pincite.formatter import strip_pincite  # noqa: E402
from pincite.stages import (  # noqa: E402
    _bare_citation, _canon_key, _fold_key, _live_spans, _same_bare,
    _strip_pincite, _write_atomic, _write_durable, cmd_repin,
    open_pincite_dir,
)

# A final parenthetical whose text ENDS in a year is the citation's court /
# date apparatus, never an explanatory clause, and is never spliced over.
# Recognizing only bare 1900-2099 years and month-day forms left "(2d Cir.
# 2020)", "(1898)", "(Del. Ch. 2021)" and "(5th ed. 2019)" unprotected, and
# the splice deleted mandatory court and date information from live
# citations (r1-F9). Over-protection costs a loud skip; under-protection
# destroys the cite, so the guard is deliberately broad.
_FINAL_YEAR = re.compile(r"\b(?:1[5-9]\d{2}|20\d{2})\s*$")

_MISSING = object()
_TRIBOOL_FIELDS = ("support_ok", "parenthetical_ok")
_OPT_TEXT_FIELDS = ("replacement_quote", "revised_parenthetical", "rationale")
_CONFIDENCE = ("high", "medium", "low")

# "<cite_key>#fn<N>" is instance 1 of that work in that footnote; ".<n>" is
# the nth (pincite_pass.collect numbers them in part order)
_INSTANCE = re.compile(r"#fn\d+(?:\.(\d+))?$")


def _is_date_final(inner: str) -> bool:
    """Is this final parenthetical the citation's date apparatus?"""
    return bool(_FINAL_YEAR.search(inner.strip()))


def _pdir(cfg: dict) -> Path:
    """This run's placement directory, entered the sanctioned way.

    Reading targets.jsonl, quotes.jsonl or pincites.json without passing
    through open_pincite_dir reads whatever a torn commit left behind: this
    module consumed the tentative half of an interrupted repin, recorded an
    application against it, and the next ordinary stage's recovery rolled
    that state back — erasing a recorded quote with nothing on disk saying
    so (r1-F10). Recovery belongs to the files, not to each caller.
    """
    return open_pincite_dir(
        Path(cfg["output_tex"]).resolve().parent / "placement" / "pincite")


def _outside_braces(s: str) -> list:
    """True at every index of `s` that sits outside all LaTeX brace groups.

    A backslash escapes the character after it, so `\\{` is a literal brace
    and `\\\\` is the line-break command whose following `{` really does open
    a group.
    """
    mask = [False] * len(s)
    depth = i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            mask[i] = depth == 0
            i += 2                      # the escaped char is never a delimiter
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        else:
            mask[i] = depth == 0
        i += 1
    return mask


def last_paren_group(s: str):
    """(start, end) indices of the final TOP-LEVEL (...) group, or None.

    Top level means outside every brace group as well as every enclosing
    paren: parentheses inside a LaTeX command's argument belong to that
    command, not to the citation. Counting parens alone read the "(final)"
    in `\\url{https://example.org/report(final)}` as the explanatory
    parenthetical — the splice broke the URL, kept the real clause, and
    repin blessed the result (r2-5).
    """
    top = _outside_braces(s)
    depth = 0
    end = None
    for i in range(len(s) - 1, -1, -1):
        if not top[i]:
            continue
        c = s[i]
        if c == ")":
            if depth == 0:
                end = i
            depth += 1
        elif c == "(":
            depth -= 1
            if depth == 0 and end is not None:
                return i, end
    return None


_ART_CACHE: dict = {}


def _artifact_text(key: str, acq_map: dict, fresh: bool = False) -> str:
    """The work's cached artifact text AS IT STANDS ON DISK.

    Memoized on the source file's identity, never on the cite key alone: the
    cache is re-acquired between a round's collect and its apply, and a
    key-only memo answered apply with the text collect had authenticated
    against — a quote verified in artifact A written into quotes.jsonl under
    artifact B (r2-4). `fresh` skips the memo outright for that re-check, so
    it cannot turn on a timestamp's resolution either.
    """
    pj = aq.cache_dir(key) / "pages.json"
    if pj.exists():
        src, paged = pj, True
    else:
        op = (acq_map.get(key) or {}).get("opinion")
        if not op:
            return ""
        src, paged = Path(op), False
    try:
        st = src.stat()
    except OSError:
        return ""
    sig = (str(src), st.st_size, st.st_mtime_ns)
    hit = _ART_CACHE.get(key)
    if not fresh and hit is not None and hit[0] == sig:
        return hit[1]
    d = json.loads(src.read_text(encoding="utf-8"))
    t = ("\n".join(p.get("text") or "" for p in d["pages"]) if paged
         else d["content"])
    _ART_CACHE[key] = (sig, t)
    return t


def _quote_is_verbatim(q: str, key: str, acq_map: dict,
                       fresh: bool = False) -> bool:
    """The verbatim test, in one place: collect and apply must not differ in
    what they accept, or the second gate is a different gate (r2-4)."""
    return q in _artifact_text(key, acq_map, fresh=fresh)


def _read_targets(pdir: Path) -> dict:
    return {t["occurrence_id"]: t for t in
            (json.loads(l) for l in
             open(pdir / "targets.jsonl", encoding="utf-8") if l.strip())}


def _check_row(r, where: str) -> None:
    """Every field of one shard row, typed, before anything reads a verdict.

    An LLM writes these lines, so a wrong TYPE is a wrong verdict:
    `"support_ok": "false"` is a truthy string that `is False` reads as no
    finding at all, and a missing verdict field reads the same way — a
    silent bypass of the audit rather than a loud one (r1-F8). Nothing here
    is advisory: a malformed row stops the round.
    """
    if not isinstance(r, dict):
        raise AssertionError(f"{where}: row is a {type(r).__name__}, not an object")
    oid = r.get("occurrence_id")
    if isinstance(oid, str) and oid:
        where = f"{where} [{oid}]"
    for f in ("occurrence_id", "context_hash"):
        v = r.get(f, _MISSING)
        if v is _MISSING:
            raise AssertionError(f"{where}: required field {f!r} is missing")
        if not isinstance(v, str) or not v.strip():
            raise AssertionError(
                f"{where}: {f!r} is {v!r} — a non-empty string is required")
    for f in _TRIBOOL_FIELDS:
        v = r.get(f, _MISSING)
        if v is _MISSING:
            raise AssertionError(
                f"{where}: verdict {f!r} is missing — every target gets an answer")
        if not (v is None or isinstance(v, bool)):
            raise AssertionError(
                f"{where}: {f!r} is {v!r} ({type(v).__name__}) — the verdict must be "
                "a JSON true, false or null, never a string or a number")
    for f in _OPT_TEXT_FIELDS:
        v = r.get(f)
        if not (v is None or isinstance(v, str)):
            raise AssertionError(
                f"{where}: {f!r} is {v!r} ({type(v).__name__}) — a string or null "
                "is required")
    if r.get("confidence") not in _CONFIDENCE:
        raise AssertionError(
            f"{where}: confidence is {r.get('confidence')!r} — one of "
            f"{', '.join(_CONFIDENCE)} is required")


def _assignments(round_dir: Path) -> dict:
    """occurrence_id -> manifest file, for every target this round handed out.

    The manifest is what makes "complete" checkable. Without it a shard that
    answered two of its three targets is indistinguishable from a shard that
    had two, and the round's own summary confirms the count it was given
    (r1-F8). One target belongs to exactly one shard.
    """
    assigned: dict = {}
    files = sorted(glob.glob(str(round_dir / "shard-*.json")))
    if not files:
        raise AssertionError(
            f"{round_dir}: no shard-*.json manifest here — collect cannot verify "
            "that every assigned target was answered. Write the round's shard "
            "manifests (one per audit.shard-*.jsonl) and re-run.")
    for mf in files:
        name = Path(mf).name
        recs = json.loads(Path(mf).read_text(encoding="utf-8"))
        for w in recs:
            for t in (w.get("targets") or []):
                oid = t.get("occurrence_id")
                if not isinstance(oid, str) or not oid:
                    raise AssertionError(f"{name}: a target carries no occurrence_id")
                if oid in assigned:
                    raise AssertionError(
                        f"{name}: {oid} is also assigned by {assigned[oid]} — one "
                        "target, one shard")
                assigned[oid] = name
    return assigned


def _shard_pairs(round_dir: Path) -> list:
    """The round's audit.shard-<i>.jsonl files, each with its manifest present.

    A result file with no manifest is unverifiable and a manifest with no
    result file is an agent that never reported; both are fatal.
    """
    results = sorted(glob.glob(str(round_dir / "audit.shard-*.jsonl")))
    manifests = {Path(m).name for m in glob.glob(str(round_dir / "shard-*.json"))}
    for f in results:
        want = Path(f).name[len("audit."):].replace(".jsonl", ".json")
        if want not in manifests:
            raise AssertionError(
                f"{Path(f).name}: no {want} beside it — the shard's assignment is "
                "unknown, so its completeness cannot be checked")
    have = {Path(f).name for f in results}
    for m in sorted(manifests):
        want = "audit." + Path(m).stem + ".jsonl"
        if want not in have:
            raise AssertionError(
                f"{m}: no {want} — the shard reported nothing")
    return results


def collect(cfg: dict, round_dir: Path) -> dict:
    pdir = _pdir(cfg)
    targets = _read_targets(pdir)
    acq_map = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    assigned = _assignments(round_dir)
    accepted: dict = {}
    lines: dict = {}                 # occurrence_id -> the row's raw line
    skipped = 0
    for f in _shard_pairs(round_dir):
        raw = open(f, encoding="utf-8").read()
        if not raw.endswith("\n"):
            raise AssertionError(f"{f}: not newline-terminated (torn tail?)")
        for no, ln in enumerate(raw.splitlines(), 1):
            if not ln.strip():
                continue
            where = f"{Path(f).name}:{no}"
            r = json.loads(ln)
            _check_row(r, where)
            oid = r["occurrence_id"]
            prior = lines.get(oid)
            if prior is not None:
                # the resume protocol re-appends, so an identical repeat is
                # the same verdict written twice; anything else is two
                # verdicts for one target, of which taking the first is a
                # silent choice between contradictory findings (r1-F8)
                if prior.strip() != ln.strip():
                    raise AssertionError(
                        f"{where}: a second, different row for {oid} — "
                        f"contradictory verdicts for one target ({prior.strip()[:160]} "
                        f"vs {ln.strip()[:160]})")
                continue
            lines[oid] = ln
            t = targets.get(oid)
            if t is None:
                print(f"WARN skip {Path(f).name}: unknown occurrence {oid}")
                skipped += 1
                continue
            if oid not in assigned:
                print(f"WARN skip {Path(f).name}: {oid} was not assigned to this "
                      "round — findings are limited to the manifest")
                skipped += 1
                continue
            if r.get("context_hash") != t["context_hash"]:
                print(f"WARN skip {Path(f).name}: stale hash for {oid}")
                skipped += 1
                continue
            q = r.get("replacement_quote")
            if q and not _quote_is_verbatim(q, t["cite_key"], acq_map):
                raise AssertionError(
                    f"{f}: replacement_quote for {oid} is NOT "
                    f"verbatim in {t['cite_key']}")
            accepted[oid] = r
    missing = sorted(oid for oid in assigned if oid not in accepted)
    if missing:
        shown = ", ".join(missing[:20]) + (" ..." if len(missing) > 20 else "")
        raise AssertionError(
            f"{round_dir.name}: {len(missing)} assigned target(s) carry no accepted "
            f"verdict — {shown}. Either the shard never answered them or a gate "
            "above dropped the row (unknown occurrence, stale hash); re-run the "
            "shard against a fresh manifest.")
    uniq = list(accepted.values())
    _write_durable(round_dir / "findings.json",
                   json.dumps({"rows": uniq}, ensure_ascii=False,
                              indent=1).encode("utf-8"))

    rep = ["# Parenthetical/support audit — proposed changes\n\n"]
    for r in uniq:
        flagged = (r.get("parenthetical_ok") is False
                   or r.get("support_ok") is False
                   or (r.get("support_ok") is None and r.get("replacement_quote")))
        if not flagged:
            continue
        t = targets[r["occurrence_id"]]
        rep.append(f"## {r['occurrence_id']}  (conf: {r.get('confidence')})\n"
                   f"- rationale: {r.get('rationale')}\n")
        if r.get("parenthetical_ok") is False:
            rep.append(f"- OLD cite: `{t['citation_raw'][:300]}`\n"
                       f"- REVISED parenthetical: ({r.get('revised_parenthetical')})\n")
        if r.get("support_ok") is False:
            rep.append("- located quote judged OFF the main-text proposition\n")
        if r.get("replacement_quote"):
            rep.append(f"- replacement quote: "
                       f"{json.dumps(r['replacement_quote'][:200], ensure_ascii=False)}\n")
        rep.append("\n")
    _write_durable(round_dir / "REPORT.md", "".join(rep).encode("utf-8"))

    def n(pred):
        return sum(1 for r in uniq if pred(r))
    summary = {
        "rows": len(uniq), "skipped": skipped,
        "support_false": n(lambda r: r.get("support_ok") is False),
        "parenthetical_false": n(lambda r: r.get("parenthetical_ok") is False),
        "revisions": n(lambda r: bool(r.get("revised_parenthetical"))),
        "replacement_quotes": n(lambda r: bool(r.get("replacement_quote"))),
    }
    print("collect:", json.dumps(summary))
    return summary


def _instance_ordinal(oid: str):
    """The instance an occurrence_id names: "…#fn25" is 1, "…#fn25.2" is 2.
    None when the id names none, which is a refusal, not a default."""
    m = _INSTANCE.search(oid or "")
    if m is None:
        return None
    return int(m.group(1)) if m.group(1) else 1


def _instance_rank(targets: dict, t: dict, style: str):
    """(rank, total) of this target among the targets a live-tex search
    cannot tell apart from it: same footnote, same work, same citation once
    the pincite this pass writes is elided.

    collect numbers instances per WORK per footnote in part order, which is
    the order the live search walks, so the nth target of a group is the nth
    copy in the footnote. Grouping by the CANONICAL key rather than by the
    stored string keeps one work cited twice at two different pages — the
    case the ".<n>" suffix exists for — one group of two rather than two
    groups of one that the search then finds two copies of.
    """
    # FOLDED key: _live_spans tolerates whitespace-run width where a
    # blanked comment accounts for it, so two stored raws one space
    # apart are the SAME family to the live search — grouping them
    # strictly made singleton families whose tolerant probes could
    # satisfy each other's cardinality gates (MAT-A's twin, 2026-09-01)
    want = _fold_key(style, t.get("citation_raw") or "")

    def same(x) -> bool:
        if (x.get("footnote_number") != t.get("footnote_number")
                or x.get("cite_key") != t.get("cite_key")):
            return False
        if want:
            return _fold_key(style, x.get("citation_raw") or "") == want
        return x.get("citation_raw") == t.get("citation_raw")

    sibs = []
    for x in targets.values():
        if not same(x):
            continue
        n = _instance_ordinal(x.get("occurrence_id"))
        if n is None:
            return None
        sibs.append((n, x["occurrence_id"]))
    sibs.sort()
    ids = [oid for _, oid in sibs]
    if t.get("occurrence_id") not in ids:
        return None
    return ids.index(t["occurrence_id"]) + 1, len(ids)


def _exact_spans(tex: str, masked: str, fn, raw: str) -> list:
    """Every live copy of `raw` inside this footnote, comments excluded."""
    out, i = [], masked.find(raw, fn.start, fn.end)
    while i != -1:
        j = i + len(raw)
        if tex[i:j] == masked[i:j]:
            out.append((i, j))
        i = masked.find(raw, i + 1, fn.end)
    return out


def _work_type(pdir: Path, cite_key: str) -> str:
    """The work's type, which is what tells strip_pincite which numbers in a
    citation are its pages. Absent works.json, the collection's default."""
    wp = pdir / "works.json"
    if not wp.exists():
        return "article"
    try:
        works = json.loads(wp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "article"
    return ((works.get(cite_key) or {}).get("type") or "article")


def _write_manuscript(tex_path: Path, tex: str) -> None:
    """Write the manuscript in ITS OWN newline convention. read_text
    normalizes every terminator to \n on the way in and the byte write
    never restored it, so retire/revise silently flipped a CRLF manuscript
    to LF (a whole-file diff for a one-footnote edit, 2026-09-01)."""
    from short_form import detect_newline
    _write_durable(tex_path,
                   tex.replace("\n", detect_newline(tex_path)).encode("utf-8"))


def _live_span(tex: str, masked: str, footnotes: dict, targets: dict,
               t: dict, style: str, wtype: str = "article"):
    """(fn, (start, end), why) of THIS occurrence's live citation.

    Every search runs on the comment-masked copy (comment-tolerant: a
    blanked comment inside the span licenses its whitespace run, and only
    that), so a canonical copy sitting entirely in a LaTeX comment is
    never taken for the citation; and the copy chosen is
    the one the occurrence_id NAMES rather than the first one found. An
    unmasked, unordinalled search retired instance `.2` by editing instance
    1 — it withdrew `.2`'s map entry and quote and left `.2`'s pincite
    standing in the manuscript, and a commented-out canonical copy diverted
    a splice into the comment (r1-F4). Ambiguity refuses out loud.

    IDENTITY. Canonical resolution elides the whole page apparatus — the
    pincite AND the start page in front of it — so a live citation whose
    start page the author has corrected still answers to the stored one, and
    neither the canonical form nor the context hash shows it. Before this
    module rewrites a live span it applies repin's own guard (r2-11): the
    two must differ in nothing but the pincite this pass writes. Without it a
    stored "113" against an author-corrected live "114, 116" retired by
    restoring 113, and repin — reading the tex the retire had just made
    agree with the stored string — blessed it (r2-3).
    """
    fn = footnotes.get(t["footnote_number"])
    if fn is None:
        return None, None, f"footnote {t['footnote_number']} is not in the live tex"
    rank = _instance_rank(targets, t, style)
    if rank is None:
        return fn, None, (f"{t.get('occurrence_id')!r} does not name an instance of "
                          "its citation — refusing to guess which copy it is")
    k, total = rank
    raw = t["citation_raw"]
    # the pass's own notion of "this citation" (its pincite elided) enumerates
    # every instance whether or not it has been placed; the verbatim search is
    # the fallback for a stored string canonicalization cannot key
    # comment-tolerant: a %CITE-PLACED marker INSIDE a stored citation
    # widens a whitespace run in the masked copy and nothing else; the
    # strict tex==masked filter made such a citation — and, via the
    # cardinality gate below, every clean sibling copy in the same
    # footnote — unresolvable ("holds 0 live copy/copies", 2026-09-01).
    # stages._live_spans keeps r1-F4 (comment-only copies yield no span:
    # boundaries must be real text) and is byte-exact absent a comment.
    fkey = _fold_key(style, raw)
    variants = {raw}
    if fkey:
        variants |= {x.get("citation_raw") or "" for x in targets.values()
                     if x.get("footnote_number") == t.get("footnote_number")
                     and x.get("cite_key") == t.get("cite_key")
                     and _fold_key(style, x.get("citation_raw") or "") == fkey}
    spans = set()
    for v in variants:
        spans.update(_live_spans(tex, masked, v, fn, style))
    cands = sorted(spans)
    if not cands:
        cands = _exact_spans(tex, masked, fn, raw)
    if len(cands) != total:
        return fn, None, (
            f"footnote {t['footnote_number']} holds {len(cands)} live copy/copies of "
            f"this citation, targets.jsonl holds {total} instance(s) of it — "
            "refusing to guess which is which")
    span = cands[k - 1]
    live_masked = masked[span[0]:span[1]]
    commented = live_masked != tex[span[0]:span[1]]
    if not _same_bare(style, live_masked, raw, wtype, "page", commented):
        live_bare = _bare_citation(style, live_masked, wtype, "page")
        return fn, None, (
            "the live citation differs from the stored one in MORE than its "
            f"pincite ({live_bare!r} vs "
            f"{_bare_citation(style, raw, wtype, 'page')!r}) — an edit this "
            "round did not make and must not undo; re-collect, or repin "
            "--citation onto the live form first")
    return fn, span, ""


def _strip_marker_lines(live: str, seg_rel: list) -> str:
    """`live` with each %CITE-PLACED comment segment removed — and, when the
    marker starts its own line (modulo indentation), that indentation and
    the newline the marker owned go with it, so the cleaned text is the
    stored citation's shape byte for byte. A `\\s*`-greedy sub ate the NEXT
    line's indentation (Codex round-1); keeping the marker's OWN leading
    indent broke the same way (Codex round-2)."""
    out, prev = [], 0
    for a, b in seg_rel:
        if a < prev:
            continue
        ls = live.rfind("\n", 0, a) + 1
        if ls >= prev and not live[ls:a].strip(" \t"):
            a = ls
        out.append(live[prev:a])
        prev = b + 1 if live[b:b + 1] == "\n" else b
    out.append(live[prev:])
    return "".join(out)


def _fresh(tex_path: Path, pdir: Path, oid: str, style: str):
    """(tex, target, span, live_raw, why) read from disk right now.

    Every earlier iteration moved both sides — a splice rewrote the tex, a
    repin rewrote targets.jsonl — so the span is located again from disk per
    occurrence rather than carried across an edit. A non-empty `why` is a
    refusal to touch this occurrence.
    """
    from pincite_pass import mask_tex_comments
    from short_form import extract_footnotes, iter_comments

    tex = tex_path.read_text(encoding="utf-8")
    targets = _read_targets(pdir)
    t = targets.get(oid)
    if t is None:
        return tex, None, None, None, "not in targets"
    masked = mask_tex_comments(tex)
    footnotes = {fn.number: fn for fn in extract_footnotes(tex)}
    wtype = _work_type(pdir, t.get("cite_key") or "")
    _fn, span, why = _live_span(tex, masked, footnotes, targets, t, style,
                                wtype)
    if span is None:
        return tex, t, None, None, why or "citation not resolvable in its footnote"
    live = tex[span[0]:span[1]]
    if masked[span[0]:span[1]] != live:
        # A %CITE-PLACED marker is a placement-pipeline artifact with no
        # pincite semantics (the author, 2026-09-02): when every comment the
        # span crosses is one, the rewrite proceeds on the marker-stripped
        # text and deletes the marker line. Any OTHER comment is the
        # author's and still refuses loudly.
        seg_rel = sorted((max(a, span[0]) - span[0], min(b, span[1]) - span[0])
                         for a, b in iter_comments(tex)
                         if a < span[1] and b > span[0])
        if all(re.fullmatch(r"%CITE-PLACED[ \t]*", live[a:b])
               for a, b in seg_rel):
            cleaned = _strip_marker_lines(live, seg_rel)
            # pre-write guard (Codex round-2): the whitespace tolerance was
            # licensed by the comment and dies with it — the stripped text
            # must differ from the stored citation in nothing but the
            # pincite, strictly. A mismatch refuses HERE, before any tex
            # write; splicing first left repin to fail after (a partially
            # committed edit: tex rewritten, registry stale).
            if not _same_bare(style, cleaned, t["citation_raw"], wtype,
                              "page", False):
                return tex, t, None, None, (
                    "marker-stripped citation does not match the stored one "
                    "beyond its pincite — refusing before any write; "
                    "re-collect, or fix the citation by hand")
            return tex, t, span, cleaned, ""
        return tex, t, None, None, (
            "the live citation spans a LaTeX comment other than a "
            "%CITE-PLACED marker — a rewrite here would edit the comment; "
            "move it out of the citation first")
    return tex, t, span, live, ""


def _live_hashes(tex_path: Path, targets: dict, style: str) -> dict:
    """occurrence_id -> the hash the LIVE manuscript gives that target now.

    cmd_apply's stale-target gate, reused rather than reimplemented: the
    STORED citation_raw against the LIVE whole-footnote context, so the one
    edit that is not a change of subject — the pincite this pass writes — is
    the one edit invisible here. An occurrence whose footnote has left the
    tex has no live hash at all and is absent from the result.
    """
    from pincite_pass import context_hash, footnote_context, mask_tex_comments
    from short_form import extract_footnotes

    tex = tex_path.read_text(encoding="utf-8")
    masked = mask_tex_comments(tex)
    fns = {fn.number: fn for fn in extract_footnotes(tex)}
    out = {}
    for oid, t in targets.items():
        fn = fns.get(t.get("footnote_number"))
        if fn is None:
            continue
        out[oid] = context_hash(t.get("citation_raw") or "",
                                footnote_context(masked, fn.start, fn.end, style))
    return out


def _proposes(r: dict) -> bool:
    """Does this finding ask for anything at all?"""
    return (bool(r.get("revised_parenthetical")) or r.get("support_ok") is False
            or bool(r.get("replacement_quote")))


def apply_round(cfg: dict, round_dir: Path) -> dict:
    pdir = _pdir(cfg)
    style = cfg["citation_style"]
    label = round_dir.name
    findings = json.loads((round_dir / "findings.json").read_text(encoding="utf-8"))["rows"]
    tex_path = Path(cfg["output_tex"])
    backup = tex_path.with_name(tex_path.stem + f".pre-{label}.tex")
    if not backup.exists():
        _write_durable(backup, tex_path.read_bytes())
    qpath = pdir / "quotes.jsonl"
    qback = round_dir / f"quotes.pre-{label}.jsonl"
    if qpath.exists() and not qback.exists():
        _write_durable(qback, qpath.read_bytes())

    def placed_set() -> set:
        pj = pdir / "pincites.json"
        return set(json.loads(pj.read_text(encoding="utf-8"))) if pj.exists() else set()

    journal: dict = {"revised": [], "retired": [], "skipped": [],
                     "quote_replaced": [], "quote_withdrawn": [],
                     "needs_retire": []}

    def skip(oid, why: str) -> None:
        journal["skipped"].append({"oid": oid, "why": why})
        print(f"skip        {oid} | {why}", flush=True)

    # ---- a finding is a verdict about the manuscript AS IT STOOD AT COLLECT.
    # If the hash has moved since, the main text the verdict was reached
    # against is gone and the verdict is void: an old finding was applied to a
    # rewritten proposition and repin stamped it with the new hash, and a
    # replacement quote landed on a hash nobody had judged it against (r1-F7).
    # The hash is recomputed FROM THE LIVE TEX, not read out of targets.jsonl:
    # the manuscript is what is authoritative and targets.jsonl is a record of
    # it, so an edited proposition with an unrefreshed record agreed with the
    # finding at every step and the round applied straight through (r2-2).
    # Both must agree — a stored row that has moved is a stale finding too.
    # Checked once, here, against the state this run starts from; the hashes
    # this run's own repins move afterwards are its own.
    pre = _read_targets(pdir)
    asked = {r.get("occurrence_id") for r in findings if _proposes(r)}
    live_hash = _live_hashes(
        tex_path, {o: t for o, t in pre.items() if o in asked}, style)
    fresh_findings: set = set()
    for r in findings:
        oid = r.get("occurrence_id")
        if not _proposes(r):
            continue
        t0 = pre.get(oid)
        if t0 is None:
            skip(oid, "not in targets")
            continue
        if r.get("context_hash") != t0.get("context_hash"):
            skip(oid, "stale finding (manuscript changed since collect) — re-collect")
            continue
        lh = live_hash.get(oid)
        if lh is None:
            skip(oid, f"footnote {t0.get('footnote_number')} is not in the live "
                      "tex — re-collect")
            continue
        if lh != r.get("context_hash"):
            skip(oid, "stale finding (manuscript changed since collect) — "
                      f"re-collect (the live footnote hashes to {lh}, the "
                      f"finding was judged against {r.get('context_hash')})")
            continue
        fresh_findings.add(oid)

    for r in findings:
        oid = r["occurrence_id"]
        if oid not in fresh_findings:
            continue
        wants_revision = (r.get("parenthetical_ok") is False
                          and bool(r.get("revised_parenthetical")))
        wants_retire = r.get("support_ok") is False and oid in placed_set()
        if not (wants_revision or wants_retire):
            continue

        # fresh state every iteration: earlier repins rewrote targets.jsonl
        # and earlier splices rewrote the tex
        tex, t, span, live_raw, why = _fresh(tex_path, pdir, oid, style)
        if why:
            skip(oid, why)
            continue

        if wants_retire:
            # de-pincite the LIVE citation rather than write the STORED
            # string over it: _live_span has established that the two differ
            # in nothing but the pincite, and everything else the live span
            # carries — an author-corrected start page, the manuscript's own
            # sentence punctuation — is the manuscript's, not this round's
            # to revert (r2-3).
            # ... in every unit the (style, work type) can carry, exactly as
            # repin's own canonicalization: unit="page" alone left a
            # paragraph pinpoint ("at [14]") in place — a no-op de-pincite
            # the follow-on repin then refused (r3-2)
            plain = _strip_pincite(style, live_raw,
                                   _work_type(pdir, t.get("cite_key") or ""))
            if plain != live_raw:
                tex = tex[:span[0]] + plain + tex[span[1]:]
                _write_manuscript(tex_path, tex)
            try:
                ok = cmd_repin(cfg, occurrence=oid, retire=True) == 0
                err = ""
            except Exception as ex:
                ok, err = False, f"{type(ex).__name__}: {ex}"
            journal["retired"].append({"oid": oid, "repin_ok": ok, "err": err})
            print(("retire OK   " if ok else "retire FAIL ") + oid + (" | " + err if err else ""))
            if not ok:
                continue
            if wants_revision:
                # the retire rewrote the tex under the span just located
                tex, t, span, live_raw, why = _fresh(tex_path, pdir, oid, style)
                if why:
                    skip(oid, why)
                    continue

        if wants_revision:
            old_raw = t["citation_raw"]
            span_g = last_paren_group(old_raw)
            if span_g is None:
                skip(oid, "no parenthetical group")
                continue
            i, j = span_g
            inner = old_raw[i + 1:j].strip()
            if _is_date_final(inner):
                skip(oid, f"final group is the date ({inner!r})")
                continue
            old_paren = old_raw[i:j + 1]
            new_paren = "(" + r["revised_parenthetical"].strip() + ")"
            new_raw = old_raw[:i] + new_paren + old_raw[j + 1:]
            # the live citation may carry a (correct) pincite: splice the
            # same clause swap into IT, keeping the pincite in place
            if live_raw.count(old_paren) != 1:
                skip(oid, f"old parenthetical occurs {live_raw.count(old_paren)}x "
                          "in the live citation")
                continue
            # AT THE SPAN, never by a tex-wide replace: the string identifies
            # the citation only where it is unique, and a footnote may hold
            # the same citation twice (r1-F4). _live_span has already settled
            # which copy this occurrence is.
            new_live = live_raw.replace(old_paren, new_paren, 1)
            tex = tex[:span[0]] + new_live + tex[span[1]:]
            _write_manuscript(tex_path, tex)
            try:
                ok = cmd_repin(cfg, occurrence=oid, citation=new_raw) == 0
                err = ""
            except Exception as ex:
                ok, err = False, f"{type(ex).__name__}: {ex}"
            journal["revised"].append({"oid": oid, "old": old_raw, "new": new_raw,
                                       "repin_ok": ok, "err": err})
            print(("repin OK   " if ok else "repin FAIL ") + oid + (" | " + err if err else ""))

    # ---- replacement quotes, under fresh hashes, for unplaced targets ----
    fresh = _read_targets(pdir)
    placed = placed_set()
    apath = pdir / "acquisition.json"
    acq_map = json.loads(apath.read_text(encoding="utf-8")) if apath.exists() else {}
    qrows = [json.loads(l) for l in open(qpath, encoding="utf-8") if l.strip()] \
        if qpath.exists() else []
    for r in findings:
        q = r.get("replacement_quote")
        if r.get("support_ok") is True:
            continue
        oid = r["occurrence_id"]
        if oid not in fresh_findings:   # stale or unknown: already refused above
            continue
        if oid in placed:
            # still placed after the retire pass: a retire that failed, or a
            # support verdict the operator has to see — never overwrite the
            # published page silently
            if q:
                journal["needs_retire"].append(oid)
            continue
        t = fresh.get(oid)
        if t is None:
            skip(oid, "gone after repin")
            continue
        if not q:
            # support_ok False with NO replacement on an UNPLACED target: the
            # audit found the stored quote is front matter (or off the point)
            # and the body never makes the point. Left in place, that quote
            # is exactly what the next pincite apply would place once the
            # work's map verifies — the banned passage dressed as a pincite
            # (r13: eight round-8 first-page quotes became placeable under a
            # rebuilt map). The verdict withdraws the quote; the citation
            # stays generic until a later round finds body support.
            if r.get("support_ok") is False and any(
                    x["occurrence_id"] == oid and x.get("quote") for x in qrows):
                qrows = [x for x in qrows if x["occurrence_id"] != oid]
                qrows.append({"occurrence_id": oid, "context_hash": t["context_hash"],
                              "quote": None, "confidence": r.get("confidence"),
                              "rationale": f"{label}: withdrawn, no body support — "
                                           + (r.get("rationale") or "")})
                journal["quote_withdrawn"].append(oid)
            continue
        # collect authenticated this quote against the artifact THEN on disk.
        # The cache is re-acquired between a round's collect and its apply —
        # a re-scraped opinion, a replaced PDF — and a quote verbatim in an
        # artifact that is no longer there is not verbatim in the work
        # (r2-4). Re-read from disk, immediately before the write.
        ck = t.get("cite_key") or ""
        if not _quote_is_verbatim(q, ck, acq_map, fresh=True):
            skip(oid, f"replacement quote is NOT verbatim in the {ck!r} artifact "
                      "as it now stands on disk (re-acquired since collect?) — "
                      "re-collect against the current artifact")
            continue
        qrows = [x for x in qrows if x["occurrence_id"] != oid]
        qrows.append({"occurrence_id": oid, "context_hash": t["context_hash"], "quote": q,
                      "confidence": r.get("confidence"),
                      "rationale": f"{label}: " + (r.get("rationale") or "")})
        journal["quote_replaced"].append(oid)
    _write_atomic(qpath, "".join(json.dumps(x, ensure_ascii=False) + "\n"
                                 for x in qrows).encode("utf-8"))

    _write_durable(round_dir / "applied.json",
                   json.dumps(journal, ensure_ascii=False, indent=1).encode("utf-8"))
    print(f"apply: revised {len(journal['revised'])}, retired {len(journal['retired'])}, "
          f"quote_withdrawn {len(journal['quote_withdrawn'])}, "
          f"skipped {len(journal['skipped'])}, quotes replaced {len(journal['quote_replaced'])}, "
          f"needs_retire {len(journal['needs_retire'])}")
    return journal


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["collect", "apply"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--round-dir", required=True)
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    rd = Path(args.round_dir)
    if args.cmd == "collect":
        collect(cfg, rd)
    else:
        apply_round(cfg, rd)


if __name__ == "__main__":
    main()
