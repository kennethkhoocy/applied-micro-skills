"""acquire / extract / apply stages of the pincite pass (Phase 5.5)."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from pincite.formatter import (extract_pincite, format_pages, format_pincite,
                               settled_article_number, strip_pincite)
from pincite.quotes import find_quote


def _settle_page_slot(w: dict, crossref: tuple | None = None,
                      article_number: int | None = None) -> None:
    """Fill in what this work's journal cite puts where a first folio goes.

    One reading for every stage that needs it, because they must agree: the
    number is an input to the page map (acquire and extract both derive it,
    and the map's signature is judged on it) and to the pincite the formatter
    writes. `crossref` is the (start, end) pair fetched for this work, tried
    ahead of the manuscript's own cite exactly as acquire always tried it;
    `article_number` is CrossRef's own article-number field, which is explicit
    metadata and settles the slot before any of the rest is consulted.

    A SETTLED article number empties the page slot: with no start page the
    work is mapped from its own folios, which is how every other self-numbered
    PDF is mapped. Nothing else here is conditional on width. A number too
    wide to be a folio is recorded as a CANDIDATE and otherwise treated
    exactly as a start page, because a wide first folio is real (IEEE Access
    126951-126964) and only the artifact tells the two apart — cmd_extract
    settles the candidate against the page map (r13-M2). Deriving the start
    page anyway is what keeps the CrossRef range and the anchored map attempt
    alive for the folio case.
    """
    from pincite_pass import legal_cite_page, note_article_number
    if article_number is not None:
        note_article_number(w, article_number, explicit=True)
    if _article_number(w) is not None:
        # settled — by collect's explicit metadata, by CrossRef's, or by a
        # page map an earlier extract adopted from. VALIDATED first, and by
        # the reader every other stage uses: a field holding something no
        # stage would format on ("103754" as a string, a legacy hand edit)
        # emptied the page slot here while the formatter went on writing an
        # ordinary pincite, so a valid CrossRef range was lost to a value
        # nothing else in the pass believed (r13 MINOR). An unreadable field
        # settles nothing; cmd_extract refuses it out loud, by name.
        w["start_page"] = w["end_page"] = None
        return
    if w.get("start_page") is None and crossref is not None:
        w["start_page"], w["end_page"] = crossref
    if w.get("start_page") is None and w.get("legal_cite"):
        w["start_page"] = legal_cite_page(w["legal_cite"])
    note_article_number(w, w.get("start_page"))


def _article_number(*sources):
    """The article number these records SETTLE this work as carrying, or None.

    Presence answers, never width: the fact was established by evidence
    upstream — explicit metadata at collect or acquire, or a page map that
    could not find the number among the artifact's own folios — and a stage
    that re-derived it from the number's size would undo that (r13-M2/M3).
    A field holding no valid article number is no witness at all: a
    hand-edited works.json is an input like any other, and what counts as
    valid is `settled_article_number`'s answer and nobody else's, so the
    stage that empties the page slot and the formatter that writes ", at 6"
    can never disagree about a record.

    The answer is an int for a counted article number (103754) and a STRING
    for an eLocator ("e0241292"); both occupy the journal cite's page slot
    and neither is a page, so callers treat them alike.
    """
    for src in sources:
        v = settled_article_number((src or {}).get("article_number"))
        if v is not None:
            return v
    return None


def _article_numbered(*sources) -> bool:
    """Whether this work's citation puts an article number where a journal
    cite normally puts a first folio — the fact that makes its pincite read
    "103754, at 6" rather than "103754, 6".

    Collect records it from explicit metadata; extract adopts what the page
    map settled and writes it back to the work. Either witness answers, and
    the two are reconciled nowhere else: a run whose works.json predates
    collect's own detection still pincites correctly from the map.
    """
    return _article_number(*sources) is not None


def _check_article_numbers(works: dict) -> None:
    """Refuse an unreadable article-number field, loudly and by name.

    Every stage reads the field through `settled_article_number`, so a value
    it cannot read settles nothing — the work keeps its page range and its
    ordinary pincite. That is the safe answer but a SILENT one, and the field
    is operator-facing: a run whose works.json says `"article_number":
    "103754"` was meant to pincite "103754, at 6" and would instead print
    "103754, 6" with nobody told. Checked here, before any map is built, so
    the refusal names the work rather than surfacing as a wrong page later.
    """
    for key in sorted(works):
        w = works[key]
        if not isinstance(w, dict):
            continue
        raw = w.get("article_number")
        if raw is None or settled_article_number(raw) is not None:
            continue
        raise ValueError(
            f"works.json[{key!r}]: article_number {raw!r} is not an article "
            "number — a positive integer (103754) or an eLocator string "
            "(\"e0241292\"). Fix the value or set it to null; nothing "
            "downstream can read this one, and a work it cannot read is "
            "pincited as an ordinary article")


def _crossref_article_number(aq, doi: str):
    """CrossRef's own `article-number` field for this DOI, or None.

    A journal that numbers its articles rather than paginating them records
    the number in a FIELD OF ITS OWN, which is the publisher saying the slot
    holds an ID: explicit metadata, so it settles the question at any width,
    where Scientific Reports' five-digit 16724 reads as an ordinary folio.

    Asked only when CrossRef reported no page range, which is the shape such
    a record has — an Elsevier record prints the article number in `page`
    instead, and that number goes down the candidate path like any other.

    PLOS and eLife record an eLocator there ("e0241292"), which is the same
    fact in a different type, so the value is normalized rather than typed:
    every numeric form becomes the int the work record stores and an eLocator
    keeps its letters (r13-M6).
    """
    import urllib.parse
    from pincite.formatter import article_number_from_metadata
    j = aq.http_json("https://api.crossref.org/works/"
                     + urllib.parse.quote(doi))
    return article_number_from_metadata(
        ((j or {}).get("message") or {}).get("article-number"))


def _pdir(cfg):
    """This run's placement directory, with every torn transaction closed.

    The one call each stage command makes before it reads anything, so no
    command body carries a recovery step of its own: one did, and adding it
    changed a protected AST (r3-M2). The cache side rides here because only
    the stages read the artifacts — Phase 6 reads the placement files alone,
    and enters through open_pincite_dir directly.
    """
    from pincite_pass import pincite_dir
    recover_adopt()
    return open_pincite_dir(pincite_dir(cfg))


def _cache_root():
    from pincite_pass import CACHE_ROOT
    return CACHE_ROOT


def _exists(path: Path) -> bool:
    """Whether `path` is there — never "absent" because it could not be read.

    Path.exists() is os.path.exists(), which answers False for EVERY error it
    meets, so the transient Dropbox lock _read_journal, _write_durable and
    _replace_retry all outlast turns a journal, a backup or a live placement
    file into a missing one. Every caller then takes the branch for "there is
    nothing there": recovery skipped the restore of a backup it could not
    stat, deleted the journal and the backups after it, and reported success
    — leaving the NEW body of one file beside the OLD body of another with
    nothing on disk to recover from (r2-1). A commit that probes the same way
    records no backup at all, and its rollback then DELETES the original it
    was supposed to put back.

    So the probe gives the same three-way answer _read_journal gives: a
    PermissionError is retried on the same 9-try backoff and raised if it
    still will not answer, and only a genuine FileNotFoundError — or a parent
    that is not a directory — means absent. os.stat is what is retried
    because Path.exists() cannot report the difference: it swallows the
    error, and on Windows it does not even reach os.stat (nt._path_exists).
    """
    for i in range(9):
        try:
            os.stat(path)
            return True
        except (FileNotFoundError, NotADirectoryError):
            return False
        except PermissionError:
            if i == 8:
                raise
            time.sleep(0.25 * (1.5 ** i))


def _read_jsonl(path: Path) -> list[dict]:
    if not _exists(path):
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _read_json(path: Path, default):
    """JSON at `path`, or `default` when the stage that writes it had nothing
    to write (an all-unmatched run produces no acquisition.json)."""
    if not _exists(path):
        return default
    return json.loads(path.read_text(encoding="utf-8"))


_FOOTNOTE_OPEN = "\\footnote{"


def _fn_parts(hay: str, fn, raw: str | None = None) -> list[tuple[int, int]]:
    """Spans of the citation parts of a footnote body, trimmed of surrounding
    whitespace exactly as collect trims the citations it stores.

    `hay` is the comment-masked tex; `raw`, when given, the live tex at the
    same offsets, and the split then also ends a part at every comment that
    owns its line (the %CITE-PLACED marker above a placed citation, an
    author's own-line note) — the split collect stores citations by (r14).
    Without `raw` it is the `;`-only split collect used before that rule.
    """
    from pincite_pass import part_spans
    cstart, cend = fn.start + len(_FOOTNOTE_OPEN), max(fn.start, fn.end - 1)
    live = None if raw is None else raw[cstart:cend]
    return [(cstart + a, cstart + b)
            for a, b in part_spans(hay[cstart:cend], raw=live)]


def _canon_key(style: str, part: str) -> str:
    """A citation part reduced to what identifies it across this pass's edits.

    The pincite goes (canonical_citation), and so does the sentence
    punctuation the manuscript put after the citation rather than the
    citation itself — "X" and "X." are one citation, and collect stores
    whichever of the two the footnote happened to hold.
    """
    from pincite_pass import canonical_citation
    return canonical_citation(style, part).rstrip(" \t\r\n.,;:")


def _canonical_spans(hay: str, raw: str, fn, style: str) -> list[tuple[int, int]]:
    """Spans of the live citations in this footnote that ARE the stored `raw`
    once the region this pass rewrites is set aside.

    A pincite is the only thing the pass writes into a citation, so a live
    part whose canonical form equals the stored one is that same citation
    carrying a different page — this pass's own insertion on a rerun, or a
    page the author moved by hand. Anything else is a different citation.

    Identity, not containment: the anchor this replaced was the run through
    the first title command, which two citations sharing a leading
    "\\textit{See}" both answered to, and the first hit's page was published
    under the other work (r4-M3).
    """
    want = _canon_key(style, raw)
    if not want:                     # nothing to be identified by
        return []
    return [(a, b) for a, b in _fn_parts(hay, fn)
            if _canon_key(style, hay[a:b]) == want]


_WS_RUN = re.compile(r"(\s+)")


def _ws_same(x: str, y: str) -> bool:
    """Two strings alike in everything but the WIDTH of their whitespace runs.

    mask_tex_comments blanks a comment to spaces where the live tex holds
    text, so a comment inside a citation widens the whitespace run it sits
    in and moves nothing else. The non-whitespace tokens must therefore
    still match one for one, and a run must still be a run where the other
    string has one — only the characters inside it are free.
    """
    xs, ys = _WS_RUN.split(x), _WS_RUN.split(y)
    return len(xs) == len(ys) and all(a == b for a, b in zip(xs[::2], ys[::2]))


def _fold_ws(s: str) -> str:
    """`s` with every whitespace RUN collapsed to one space: _ws_same's own
    relation as a key. Two strings fold alike exactly when _ws_same holds of
    them — the same tokens in the same order, the same number of runs between
    them, the widths free — so a set grouped by this fold is the set the
    comment-tolerant matcher cannot tell apart.

    The fold goes ONLY where a grouping already stands, never into the match
    itself: it decides which stored occurrences compete for a live span, and
    _live_spans still decides what a span is (a width difference no blanked
    comment accounts for is still a different citation).
    """
    return _WS_RUN.sub(" ", s)


def _fold_key(style: str, part: str) -> str:
    """The canonical key with every whitespace RUN collapsed to one space —
    the equivalence class _live_spans actually resolves a stored citation to,
    and therefore the key every STORED-side grouping has to use.

    _canon_key decides which live parts ARE one citation; the tolerance below
    then folds the width of the whitespace runs inside them wherever a
    blanked comment accounts for the difference. Grouping the stored side by
    the strict key while matching the live side by the tolerant one put two
    stored occurrences whose citation_raw differed by one space into families
    of ONE, each of which a single marker-bearing copy satisfied on its own:
    reconciliation handed copy 2's page to copy 1 and deleted copy 2's entry,
    and a bare repin of copy 1 resolved against copy 2 (audit r1 MAT-A).
    Collapsing runs is exactly _ws_same's relation — same tokens, same number
    of runs, widths free — so the family is the set of stored occurrences the
    live spans genuinely cannot be told apart between, and the cardinality
    and ordinal-rank rules run over the whole of it.

    Widths only, and only over a grouping that was canonical already. Where
    a grouping is by the citation as STORED — apply's repeat cardinality,
    which the byte-identical search shares — the raw string keeps its own
    distinctions and takes _fold_ws alone: two rows a pincite apart are one
    canonical citation but two different targets, and collapsing those there
    withdrew an edit the pass was making correctly (the overlapping-edit
    case, where a live citation and the form an earlier run left both name
    one span).
    """
    return _fold_ws(_canon_key(style, part))


def _live_spans(tex: str, masked: str, raw: str, fn, style: str) -> list[tuple[int, int]]:
    """The spans of the LIVE footnote that ARE this stored citation — the one
    matcher repin, retire, apply and its map reconciliation all locate a
    citation with.

    _canonical_spans decides identity; this decides what the comment mask is
    allowed to do to it, and replaces the `tex[a:b] == masked[a:b]` test each
    caller used to apply for itself with two rules.

    BOUNDARIES ARE REAL TEXT. A span may never open or close inside a
    comment, so nothing anchored in text the manuscript does not carry can be
    edited, counted, or read a pincite out of. A citation living ONLY inside a
    comment is all blanks in the masked copy and is no part at all, so it
    still yields no span (r1-F4) — the refusal this preserves.

    THE INTERIOR MAY CARRY ONE. The manuscript writes a `%CITE-PLACED` marker
    line before each placed citation, and a footnote revised afterwards puts
    one INSIDE a citation collect stored without it: the masked copy then
    holds a wider whitespace run exactly where the marker sits, and nothing
    else moves. Byte-for-byte matching made a bare repin on such a citation
    impossible — "not found verbatim" on 14 of 27 live repins, 2026-09-01 —
    so a part whose canonical form differs from the stored one in nothing but
    the width of its whitespace runs is that citation, and only where a
    blanked comment is inside the span to account for the difference. With no
    comment in the span this is exactly the byte-for-byte test it replaces.

    TWO SPLITS, BOTH READ. collect now ends a part at a comment that owns
    its line as well as at a `;` (r14), and a citation it stores is one part
    of THAT split. A stored citation collected before the rule — a whole
    prose-and-marker-and-citation part — is no part of it, and would have
    stopped matching outright; so the `;`-only split is read as well, and
    matches exactly what it always did (the interior tolerance above). The
    union, not finer-then-fallback: a footnote holding one clean copy and one
    copy a marker crosses answers to the finer split with the clean copy
    alone, and a fallback taken only on an empty answer would have lost the
    other and refused both on cardinality (test_pincite_auditround r4). The
    two splits disagree only where an own-line comment sits inside a
    `;`-part, and there a stored string is a part of one split or of the
    other, never of both — so the union never names one citation twice.
    """
    want = _canon_key(style, raw)
    if not want:                     # nothing to be identified by
        return []

    def scan(parts: list[tuple[int, int]]) -> list[tuple[int, int]]:
        out = []
        for a, b in parts:
            if masked[a] != tex[a] or masked[b - 1] != tex[b - 1]:
                continue             # opens or closes inside a comment
            got = _canon_key(style, masked[a:b])
            if got == want or (masked[a:b] != tex[a:b] and _ws_same(got, want)):
                out.append((a, b))
        return out

    out: list[tuple[int, int]] = []
    for s in sorted(set(scan(_fn_parts(masked, fn, raw=tex)))
                    | set(scan(_fn_parts(masked, fn)))):
        # two spans that overlap are one live citation read by both splits
        # (a marker line between the citation and its terminal period makes
        # the `;`-part "citation [blank] ." canonically the citation too);
        # the first in (start, end) order — the finer, comment-free one at
        # the same start — is kept and the other dropped (r14r1A ledger)
        if not any(s[0] < o[1] and o[0] < s[1] for o in out):
            out.append(s)
    return out


def _same_bare(style: str, live: str, stored: str, wtype: str, unit: str,
               commented: bool) -> bool:
    """Whether the live citation differs from the stored one in nothing but
    the pincite this pass writes (r2-11).

    `live` is the COMMENT-MASKED slice, which is the citation as the document
    carries it; `commented` says a blanked comment sits inside it, and is the
    only thing that licenses the whitespace tolerance _live_spans matched the
    span on. Without one this is the byte comparison it replaces, so a
    number-only edit to the citation's own start page is still seen.
    """
    a = _bare_citation(style, live, wtype, unit)
    b = _bare_citation(style, stored, wtype, unit)
    return a == b or (commented and _ws_same(a, b))


def _src_sig(src: str, start_page, end_page, hints: dict | None = None,
             article_number=None) -> str:
    """Everything a page map is BUILT FROM, in one comparable string (r2-5).

    A map is derived output, so a cached one is resume-safe only while its
    inputs are the ones still on disk. The map_version guard alone asks
    whether the LOGIC moved; this asks whether the SOURCE did — the live run
    replaced an article.pdf in place under an unchanged cite key, and a
    re-scraped opinion.json or a re-collected page range moves the printed
    numbers just as silently. Size plus mtime identifies the artifact; the
    start/end pages are the rest of the input (they set the offset the map
    is nothing but), and so are the operator's map hints, which move printed
    numbers exactly as a page range does. An unhinted work signs EXACTLY as
    it did before the hint slot existed — the digest is appended only when
    hints are present — so adding the slot invalidates nothing by itself
    (audit r1-M3: hashing the empty dict unconditionally broke that
    byte-identity and invalidated every cached map once).

    A SETTLED article number signs too, on the same appended-only terms. It is
    not an input to the offset — the work has no start page once it is settled
    — but it is a KEY the stored map carries, and a cached map written before
    the work was settled matches on every other input and would be served with
    that key absent (r13 MINOR). Signing it rebuilds the map instead.
    """
    st = os.stat(src)
    base = f"{st.st_size}:{st.st_mtime_ns}:{start_page}:{end_page}"
    if hints:
        hs = hashlib.sha256(
            json.dumps(hints, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        base = f"{base}:{hs}"
    return base if article_number is None else f"{base}:art{article_number}"


def load_map_hints(pdir: Path, works: dict) -> dict:
    """The operator-owned `map_hints.json`, validated before anything is built.

    Every refusal here is loud and up front, before a single map is written: a
    hint that is silently dropped — a mistyped key, a mistyped cite key —
    leaves the work mapped by the very detection the operator was correcting,
    which means a WRONG printed number rather than a missing one. The file is
    optional and no stage ever writes it.
    """
    from pincite.page_map import check_hints
    raw = _read_json(pdir / "map_hints.json", {})
    if not isinstance(raw, dict):
        raise ValueError("map_hints.json must be an object of "
                         "{cite_key: {hint: value}}")
    out = {}
    for key, hints in raw.items():
        if key not in works:
            raise ValueError(f"map_hints.json: no work {key!r} in works.json "
                             "(mistyped cite key?)")
        if not isinstance(hints, dict):
            raise ValueError(f"map_hints.json[{key!r}]: hints must be an object, "
                             f"got {hints!r}")
        out[key] = check_hints(hints, where=f"map_hints.json[{key!r}]")
    return out


def _preflight_hints(works: dict, acq: dict, map_hints: dict) -> None:
    """Artifact-dependent hint validation, BEFORE any map is written.

    load_map_hints checks the file's shape; these checks also need the
    acquisition row and the PDF itself. Performed inside the build loop they
    were loud but LATE — a valid work earlier in the loop had its pages.json
    written before a later work's hint refused (audit r1-m4) — so every
    hinted, acquired work is checked here and the loop starts writing only
    once all of them pass. The in-loop raises stay as a second line.
    """
    import fitz
    for key, hints in map_hints.items():
        a = acq.get(key)
        if not a or a["status"] == "unacquired" or not hints:
            continue
        w = works[key]
        if a.get("opinion"):
            raise ValueError(f"map_hints.json[{key!r}]: hints describe a PDF's "
                             "front matter and span; this work is mapped from "
                             "an opinion, where they cannot apply")
        # the same reading extract builds the map from, so a hint is judged
        # against the start page the build will actually use — an article
        # number included, which is no start page at all
        _settle_page_slot(w)
        start = w.get("start_page")
        if hints.get("end_page") is not None and start is None:
            raise ValueError(
                f"map_hints.json[{key!r}]: end_page needs a start page — "
                "this work has none, so it is mapped from its own folios "
                "and no span is checked")
        pdf = a.get("pdf")
        if pdf and Path(pdf).exists():
            # ANY hint against an unreadable PDF cannot be judged, and
            # skipping it would let the loop write earlier works' maps before
            # the build failed loudly (audit r2-m1; widened from cover-only,
            # audit r3-m1)
            try:
                with fitz.open(pdf) as doc:
                    n = doc.page_count
            except Exception as exc:
                raise ValueError(f"map_hints.json[{key!r}]: hints cannot be "
                                 f"judged, PDF unreadable ({exc})") from exc
            cover = hints.get("cover_pages")
            if cover is not None and cover >= n:
                raise ValueError(f"map_hints.json[{key!r}]: cover_pages hint "
                                 f"{cover} leaves no pages in a {n}-page "
                                 "document")
            # trailing_pages exhausts a document exactly as cover_pages does,
            # and the two together exhaust it sooner than either alone. Both
            # were checked only inside the builder, so an invalid hint on a
            # LATER work refused after the earlier works' maps were already
            # written (r13 MINOR) — the very lateness _preflight_hints exists
            # to remove. Where cover_pages is not hinted its detected count
            # can only be higher than the zero assumed here, so a refusal on
            # this arithmetic is sound and the in-loop raise still catches
            # the rest.
            trailing = hints.get("trailing_pages")
            if trailing and (cover or 0) + trailing >= n:
                raise ValueError(
                    f"map_hints.json[{key!r}]: trailing_pages hint {trailing}"
                    + (f" with cover_pages {cover}" if cover else "")
                    + f" leaves no pages in a {n}-page document")


def _pincite_units(style: str, work_type: str, unit: str) -> tuple[str, ...]:
    """The units a work of this type can carry a pinpoint in, `unit` first.

    A Commonwealth judgment pinpoints by PARAGRAPH — "[2007] SGCA 37 at [14]"
    — as readily as by page, and which one a citation carries is a property
    of the citation, not of the caller. Asking the formatter which pairs have
    a paragraph rule keeps that knowledge in the one module that owns it.
    """
    from pincite.formatter import PARA_RULES
    units = [unit]
    if (style, work_type) in PARA_RULES and "para" not in units:
        units.append("para")
    if "page" not in units:
        units.append("page")
    return tuple(units)


def _strip_pincite(style: str, raw: str, work_type: str,
                   unit: str = "page") -> str:
    """`raw` with the pincite taken out, whichever unit it is written in.

    strip_pincite reads one unit per call and returns the string unchanged
    when the citation carries no pincite in it, which is the same answer as
    "there is no pincite here": under unit="page" alone a paragraph-pinpointed
    case kept its "at [14]" through every comparison and through repin's own
    canonical storage, so the pass could neither recognize its own insertion
    nor store citation_raw canonically (r2-10). The first unit that shortens
    the string is the one it was written in; a citation none of them touches
    comes back unchanged, exactly as before.

    The article-numbered form of an article's pincite is one more shape to
    try, for the same reason and on the same terms. It is tried LAST, so a
    citation the ordinary form already accounts for is answered exactly as it
    always was, and it is tried at all because the callers here compare
    citations for IDENTITY: a "103754, at 6" this pass wrote must come off
    both sides of that comparison whether or not the caller happens to hold
    the work record that says the slot is an article number. Nothing is
    guessed by trying — strip_pincite only shortens a string its own
    re-insertion reproduces byte for byte.
    """
    for u in _pincite_units(style, work_type, unit):
        for artnum in ((False, True) if work_type == "article" else (False,)):
            out = strip_pincite(style, raw, work_type=work_type, unit=u,
                                article_numbered=artnum)
            if out != raw:
                return out
    return raw


def _bare_citation(style: str, raw: str, work_type: str, unit: str) -> str:
    """A citation with the region this pass writes taken out, for comparison.

    strip_pincite removes the pincite and nothing else, so two citations with
    the same bare form differ in nothing but the page this pass inserts —
    which is exactly what apply has to be able to assume before it edits a
    citation it resolved by canonical identity (r2-11). The trailing
    punctuation goes with it: the manuscript's sentence period belongs to the
    footnote rather than to the citation, and collect stores whichever of the
    two forms the footnote happened to hold.
    """
    return _strip_pincite(style, raw, work_type=work_type,
                          unit=unit).rstrip(" \t\r\n.,;:")


def _resume_row_is_this_work(aq, key: str, w: dict, row: dict) -> bool:
    """Whether a prior acquisition row still describes THIS work's cache.

    The cache is global and keyed by cite_key alone, which is unique only
    within one project: another project that acquired the same key replaced the
    artifact, its meta.json and (through _reset_cache_dir) its page map. A
    resume that trusted `status` alone would then pincite from that project's
    PDF, so the row is kept only while the artifact still passes the identity
    test acquire applies to a fresh cache hit.

    An artifact that is merely GONE is not a mismatch — acquire grandfathers
    what it cannot check, and the row's own status stays the record — but a dir
    that now holds the OTHER artifact belongs to another route and re-acquires.
    """
    d = aq.cache_dir(key)
    pdf, opinion = d / "article.pdf", d / "opinion.json"
    if row.get("opinion"):
        if not opinion.exists():
            return not pdf.exists()
        try:
            cached = json.loads(opinion.read_text(encoding="utf-8")).get("case_cite")
        except Exception:
            return False
        # legacy opinions carry no case_cite; _acquire_case trusts those too
        return cached is None or aq._norm(cached) == aq._norm(w.get("case_cite"))
    if not pdf.exists():
        return not opinion.exists()
    return aq._cache_is_this_work(key, w)


def cmd_acquire(cfg: dict, headed: bool = False) -> int:
    from pincite import acquire as aq
    # _pdir is where an adoption or a rekey a crash tore is closed, before
    # anything READS the cache or the placement files (r2-M6, r2-M7, r3-M2)
    pdir = _pdir(cfg)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    acq_path = pdir / "acquisition.json"
    acq = _read_json(acq_path, {})
    pending = [key for key, w in works.items()
               if key not in acq or acq[key]["status"] == "unacquired"
               or not _resume_row_is_this_work(aq, key, w, acq[key])]
    pending_set = set(pending)
    for key in works:
        if key not in pending_set:
            # A SKIPPED row still needs its page slot settled. This stage is
            # the only one that fetches a CrossRef range, and it fetches none
            # for a row it does not re-acquire, so a resumed work left
            # untouched here reached extract with whatever collect wrote —
            # which cost a re-collected work its stored range and turned a
            # verified 126951-126964 map into a positional one (r13-M4).
            # Settling from the record restores the range collect carried
            # forward and, failing that, the legal cite's own start page.
            _settle_page_slot(works[key])
    needs_browser = any(
        works[key].get("type", "article") != "case"  # cases use the generic search, no proxy
        # a cached PDF only counts when it is THIS work's: acquire_work applies
        # the same identity test, and a mismatched cache re-downloads
        and not ((aq.cache_dir(key) / "article.pdf").exists()
                 and aq._cache_is_this_work(key, works[key]))
        for key in pending
    )
    session = None
    try:
        # PINCITE_NO_BROWSER=1: never start the scripted Playwright session —
        # pdf_folder pickups and plain-HTTP OA fetches only, every proxied
        # route reports "no browser session". the author 2026-08-30: browser
        # work goes through the Claude-in-Chrome plugin, not a scripted
        # Chromium, so the live run sources by plugin and picks up here.
        if needs_browser and not os.environ.get("PINCITE_NO_BROWSER"):
            from pincite.proxy_session import ProxySession
            session = ProxySession().start(headed=headed)
        for key in pending:  # resume-safe: prior successes are already excluded
            w = works[key]
            # books have no CrossRef page range (whole volume); cases got their
            # start_page from case_cite in collect. A work whose article
            # number is already SETTLED is not asked either — it has no page
            # range to fetch — while a mere candidate is asked exactly as an
            # ordinary article is, because that range is the evidence a wide
            # first folio is real
            crossref = artnum = None
            if (w.get("type", "article") != "book" and w.get("doi")
                    and w.get("start_page") is None
                    and w.get("article_number") is None):
                crossref = aq.crossref_pages(w["doi"])
                if crossref == (None, None):
                    # no page range at all is the shape an article-numbered
                    # record has; its number lives in a field of its own
                    artnum = _crossref_article_number(aq, w["doi"])
            _settle_page_slot(w, crossref, article_number=artnum)
            try:
                acq[key] = aq.acquire_work(key, w, cfg, session)
            except aq.MfaRequired:
                raise  # session-level: the operator has to act, so the run stops
            except Exception as e:  # one work's dead host or timeout must not
                # kill the pass: it lands as its own loud unacquired row
                # (live: an SSRN redirect to a non-resolving autopapers host)
                acq[key] = {"status": "unacquired", "pdf": None,
                            "reason": f"fetch error: {type(e).__name__}: {e}"[:300]}
            acq_path.write_text(json.dumps(acq, indent=2), encoding="utf-8")
            print(f"acquire {key}: {acq[key]['status']}"
                  + (f" ({acq[key]['reason']})" if acq[key]["reason"] else ""), flush=True)
    finally:
        if session:
            session.close()
    (pdir / "works.json").write_text(json.dumps(works, indent=2, ensure_ascii=False),
                                     encoding="utf-8")
    n_ok = sum(1 for a in acq.values() if a["status"] != "unacquired")
    print(f"acquire: {n_ok}/{len(works)} works acquired", flush=True)
    return 0


# --- one exclusive lock per transaction, held by the process that has it --
#
# Both journal protocols below have TWO writers: the command that opens the
# journal, and the recovery that closes one it finds open. Each is correct
# after the other; neither survives the other running at the same time. A
# recovery started beside a live commit reads that commit's own journal as
# the trace of a crash and rolls it back — restoring the old bodies under a
# writer mid-replacement and deleting the backups its rollback would need,
# which leaves a state neither of them can recover (r4-M1). So the two are
# serialized: the journal is written, replayed and removed under one lock.
_LOCK_TIMEOUT = 60.0
_LOCK_POLL = 0.01
_LOCK_BOOK = threading.Lock()       # guards the registry, never held while waiting
_LOCK_HELD: dict[str, dict] = {}    # lock file -> {"thread", "depth", "fd"}

try:                                # the platform this runs on
    import msvcrt
except ImportError:                 # pragma: no cover - POSIX
    msvcrt = None
try:
    import fcntl
except ImportError:                 # pragma: no cover - Windows
    fcntl = None


def _take_os_lock(fd) -> bool:
    """Lock byte 0 through `fd`, or return False because someone holds it.

    A BYTE RANGE on a file, not a lock file whose existence is the lock: the
    kernel drops it when the handle closes, and closing every handle is what
    happens to a process that dies. The state these locks guard is exactly
    the state a crash leaves, so a lock a crash could not release would wedge
    the recovery it exists to protect. The range is byte 0 of a file that
    stays EMPTY — Win32 locks regions past the end of a file, and a lock
    file that never changes size or content is invisible to the byte-for-byte
    comparisons the placement artifacts are checked with.
    """
    try:
        if msvcrt is not None:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        elif fcntl is not None:     # pragma: no cover - POSIX
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _drop_os_lock(fd) -> None:
    try:
        if msvcrt is not None:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        elif fcntl is not None:     # pragma: no cover - POSIX
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _lock_key(lock_path: Path) -> str:
    """One registry key per lock FILE, whatever spelling names it.

    The OS lock is on the file itself and settles the question between
    processes whatever each of them calls it; this is the in-process book,
    where two spellings of one path recorded apart would have a thread
    waiting on a lock it already holds."""
    return os.path.normcase(os.path.abspath(str(lock_path)))


def _acquire_lock(lock_path: Path, timeout: float = _LOCK_TIMEOUT) -> None:
    """Hold `lock_path` exclusively, waiting for whoever has it.

    Exclusive against other PROCESSES, which is the case that matters — the
    operator running a second command while the first is committing — and
    against other THREADS, because the OS refuses a second handle's lock even
    inside one process. Re-entrant in the one thread that already holds it,
    so a nested call cannot deadlock against itself.
    """
    key = _lock_key(lock_path)
    me = threading.get_ident()
    with _LOCK_BOOK:
        held = _LOCK_HELD.get(key)
        if held is not None and held["thread"] == me:
            held["depth"] += 1
            return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT)
    deadline = time.monotonic() + timeout
    try:
        while not _take_os_lock(fd):
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"waited {timeout:g}s for {lock_path}: something else is "
                    "committing to or recovering this directory. The lock "
                    "goes when its holder exits, so one really is running — "
                    "deleting the file clears nothing")
            time.sleep(_LOCK_POLL)
    except BaseException:
        os.close(fd)
        raise
    with _LOCK_BOOK:
        _LOCK_HELD[key] = {"thread": me, "depth": 1, "fd": fd}


def _release_lock(lock_path: Path) -> None:
    """Give up one level of this thread's hold. A no-op if it holds none."""
    key = _lock_key(lock_path)
    me = threading.get_ident()
    with _LOCK_BOOK:
        held = _LOCK_HELD.get(key)
        if held is None or held["thread"] != me:
            return
        held["depth"] -= 1
        if held["depth"] > 0:
            return
        del _LOCK_HELD[key]
    _drop_os_lock(held["fd"])
    os.close(held["fd"])


@contextlib.contextmanager
def _dir_lock(lock_path: Path, timeout: float = _LOCK_TIMEOUT):
    """`_acquire_lock` for a block that ends where the transaction does."""
    _acquire_lock(lock_path, timeout)
    try:
        yield
    finally:
        _release_lock(lock_path)


_ADOPT_TXN = ".adopt-txn"
_ADOPT_JOURNAL = "journal.json"
_ADOPT_LOCK = ".adopt.lock"
# what a NEW artifact in a cache dir supersedes (an active artifact, kept) and
# what it merely invalidates (derived, rebuilt by extract)
_ACTIVE_ARTIFACTS = ("article.pdf", "opinion.json")
_DERIVED_ARTIFACTS = ("pages.json",)


def _fsync(path: Path) -> None:
    """Force `path`'s bytes out of the OS cache, so a crash cannot lose them.

    Directory entries are not fsync'd: Windows refuses a directory handle for
    it, and every step that matters is either an os.replace (atomic on
    NTFS) or replayed from the journal.
    """
    try:
        with open(path, "rb") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def _write_durable(path: Path, body: bytes) -> None:
    # same transient Dropbox lock _replace_retry outlasts: a backup write
    # onto a .repin-bak the sync client still holds died here (2026-09-01)
    for i in range(9):
        try:
            path.write_bytes(body)
            break
        except PermissionError:
            if i == 8:
                raise
            time.sleep(0.25 * (1.5 ** i))
    _fsync(path)


def _unlink_retry(path: Path, fatal: bool = True) -> None:
    """unlink that outlasts a transient sharing violation.

    fatal=True re-raises after the retries (the journal MUST go, or the
    next recovery rolls back a durable commit as if it had crashed);
    fatal=False warns and moves on (a leftover .repin-bak is debris the
    next recovery sweeps).
    """
    for i in range(9):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.25 * (1.5 ** i))
    if fatal:
        path.unlink(missing_ok=True)
    else:
        print(f"repin: could not remove {path.name} (held by another "
              "process) — harmless debris, swept on next recovery",
              flush=True)


def _replace_retry(src, dst) -> None:
    """os.replace that outlasts a transient sharing violation.

    Dropbox re-syncs a placement file moments after a commit and briefly
    holds it open; three consecutive repins died on targets.jsonl with
    WinError 32/5 (live 2026-09-01). PermissionError only — anything else
    is a real failure and raises immediately. Worst case ~9 tries / ~9s.
    """
    for i in range(9):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == 8:
                raise
            time.sleep(0.25 * (1.5 ** i))


def _write_atomic(path: Path, body: bytes) -> None:
    """Replace `path` with `body` in one step, durably: a reader sees the old
    file or the new one, never a half-written journal."""
    tmp = path.with_name(path.name + ".tmp")
    _write_durable(tmp, body)
    _replace_retry(tmp, path)


def _read_journal(path: Path):
    """The journal at `path`, or None because there is no journal there.

    A journal is the only thing that says replacements may have begun and
    that every original beside it is recoverable, so a read that FAILS is not
    the answer a read that finds nothing gives. Both were caught together:
    one transient sharing violation — the same Dropbox lock _replace_retry
    and _write_durable outlast — read as "no journal", after which recovery
    deleted the journal, the backups and the staged bodies and left the files
    half-replaced with nothing on disk to recover from (r1-F1).

    So PermissionError is retried on the same 9-try backoff and, if it still
    will not read, raised. Only FileNotFoundError means nothing to recover.
    A body that will not PARSE is a third answer again, and belongs to the
    caller: the journal is written atomically, so an unparsable one proves no
    replacement ran.
    """
    body = None
    for i in range(9):
        try:
            body = path.read_bytes()
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            if i == 8:
                raise
            time.sleep(0.25 * (1.5 ** i))
    return json.loads(body.decode("utf-8"))


def _quarantine(key: str, d: Path, work: dict, name: str) -> Path:
    """Copy the superseded artifact `name` out of `d`, with the identity of
    the work it belonged to beside it.

    A hand-acquired PDF and a fetched opinion are alike unreproducible, and
    telling a wrong edition from a right one usually needs both in hand — so
    the superseded copy is preserved, never deleted (r2-M5). It is COPIED
    rather than moved: until the transaction commits, the cache dir still
    holds the complete old state, and the copy survives a rollback either
    way.
    """
    qdir = d.parent.parent / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    suffix = Path(name).suffix
    stamp = time.strftime("%Y%m%dT%H%M%S")
    out, n = qdir / f"{key}-{stamp}{suffix}", 2
    while _exists(out):                   # two adoptions in one second
        out = qdir / f"{key}-{stamp}-{n}{suffix}"
        n += 1
    body = (d / name).read_bytes()
    _write_durable(out, body)
    _write_durable(out.with_suffix(".identity.json"), json.dumps({
        "cite_key": key, "artifact": name, "from": str(d / name),
        "quarantined": stamp, "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "title": work.get("title"), "doi": work.get("doi"),
        "case_cite": work.get("case_cite"), "type": work.get("type"),
    }, indent=2).encode("utf-8"))
    return out


def _run_adopt_journal(journal: dict) -> None:
    """Undo whatever of a torn adopt did happen, in reverse order.

    Rollback rather than roll-forward, because that is what an interrupted
    adopt means to the operator: the command reports failure and is rerun,
    exactly as an exception mid-commit has always left it. Every step names
    a durable backup taken before the transaction opened, so the old state is
    reconstructible whichever step the crash fell in, and the backup is
    COPIED back rather than moved, so an undo that dies part way is simply
    repeated. The quarantined copy is NOT undone: it is the superseded
    artifact, and the audit's whole point is that it survives either outcome.
    """
    for step in reversed(journal["steps"]):
        path, backup = Path(step["path"]), step["backup"]
        if backup is None:
            path.unlink(missing_ok=True)
        elif _exists(Path(backup)):
            _write_durable(path, Path(backup).read_bytes())


def _adopt_lock(txn: Path) -> Path:
    """The lock one cite key's adoption is serialized on.

    A SIBLING of the cache dir, not a file inside it: what is in that dir is
    what extract routes on and what the audit checks name by name. Inside the
    staging area it could not live either — the transaction ends by removing
    that directory, which a Win32 handle open on a file in it forbids, and
    releasing the lock first would open the very window this closes. Per key,
    so an adoption of one work never delays the recovery of another's.
    """
    d = txn.parent                      # the key's cache dir, <root>/<key>
    return d.parent / (d.name + _ADOPT_LOCK)


def _clear_adopt_txn(txn: Path) -> None:
    """Remove one adoption's staging area, THE JOURNAL FIRST.

    A recursive delete that skips whatever it cannot remove is free to take
    the backups and leave the journal standing, and rmtree(ignore_errors=True)
    over a file the sync client still held did exactly that: recovery then
    read a journal whose backups were half gone, restored only the steps whose
    backups survived, and left the NEW pdf beside the OLD page map — a live
    artifact paired with a map of its predecessor, which is a wrong printed
    number rather than a missing one (r1-F2).

    The journal goes first and fatally, because its absence is what closes the
    transaction: once it is gone there is nothing for a recovery to read and
    everything left in the directory is debris. If it cannot go, nothing else
    goes either — the raise is loud and leaves the whole transaction, backups
    included, for the next recovery.
    """
    _unlink_retry(txn / _ADOPT_JOURNAL)
    shutil.rmtree(txn, ignore_errors=True)


def _open_adopt_txn(txn: Path) -> None:
    """Begin one adoption: hold the key's lock, then clear its staging area.

    In that order, because clearing it is already a write another adoption of
    the same key would lose its journal to. A clearing that cannot finish
    gives the lock back rather than holding a key nothing can adopt.
    """
    _acquire_lock(_adopt_lock(txn))
    try:
        _clear_adopt_txn(txn)
    except BaseException:
        _release_lock(_adopt_lock(txn))
        raise


def _close_adopt_txn(txn: Path) -> None:
    """End it: the journal goes, the staging area it named after it, and only
    then is the key free for the next command to recover or adopt.

    The lock is released whatever the directory does, so a journal that
    cannot be removed leaves the transaction open for a recovery that can
    still take the key rather than one that would wait out its timeout on it.
    """
    try:
        _clear_adopt_txn(txn)
    finally:
        _release_lock(_adopt_lock(txn))


def _leave_adopt_txn(txn: Path) -> None:
    """End it KEEPING the journal, for the one failure that cannot be undone
    here: recover_adopt finishes it at the next command's entry."""
    _release_lock(_adopt_lock(txn))


def recover_adopt(root: Path | None = None) -> list[str]:
    """Close any adopt transaction a crash left open, BEFORE anything reads
    the cache. Returns the cite keys recovered.

    Under the key's lock, because a journal on disk means one of two things —
    a transaction a crash tore, or one that is still running — and only the
    lock tells them apart. Rolling back the second restores the old bodies
    under a writer mid-replacement and deletes the staging area that writer's
    own rollback needs (r4-M1).
    """
    from pincite import acquire as aq
    root = root or aq.cache_root()
    done = []
    if not _exists(root):
        return done
    for jpath in sorted(root.glob(f"*/{_ADOPT_TXN}/{_ADOPT_JOURNAL}")):
        with _dir_lock(_adopt_lock(jpath.parent)):
            # the glob is a snapshot from BEFORE the wait: an adoption that
            # finished while this call waited took its journal with it, and
            # a closed transaction is nothing to roll back
            if not _exists(jpath):
                continue
            try:
                journal = _read_journal(jpath)
            except ValueError:
                # the journal is written atomically, so an UNPARSABLE one means
                # no replacement ran; the staged files are simply abandoned. A
                # journal that could not be READ is the opposite answer and
                # raises out of _read_journal rather than reaching here (r1-F1)
                _clear_adopt_txn(jpath.parent)
                continue
            if journal is None:      # taken by whoever closed the transaction
                continue
            _run_adopt_journal(journal)
            _clear_adopt_txn(jpath.parent)
            done.append(journal.get("key", jpath.parent.parent.name))
        print(f"adopt: rolled back an interrupted adoption of "
              f"{done[-1]!r} — the cache holds the state it had before it, "
              "and the superseded copy is still in quarantine", flush=True)
    return done


def cmd_adopt(cfg: dict, key: str, pdf: str) -> int:
    """Integrate a PDF the operator acquired by hand, exactly as acquire would.

    The sanctioned replacement for the scratchpad "integrate" scripts, each of
    which re-implemented this and got the invalidation only half right. A new
    artifact under an EXISTING cite key has to reset what was derived from its
    predecessor — pages.json above all, which extract skips rebuilding when it
    is already there — and record whose PDF now stands in the dir, or the pass
    keeps pinciting the old edition's folios.

    Both ACTIVE artifacts count. extract routes on which of article.pdf and
    opinion.json is present, so a case's cached opinion is superseded by an
    adopted PDF exactly as an older PDF is, and it is quarantined rather than
    deleted for exactly the same reason: routing the replacement through
    acquire's _save deleted the opinion outright (r2-M5). Only the DERIVED
    map is invalidated.

    The whole replacement is one transaction. Everything new — the PDF, its
    meta.json, the acquisition row — is staged and validated first, the
    superseded artifacts are copied to quarantine, and only then does a
    durable journal open the commit. A failure at any point therefore leaves
    the complete old state or the complete new one, with the superseded copy
    in quarantine either way: the r1 shape moved the active PDF out first, so
    an injected write failure left the cache with no active PDF at all
    (r2-M6). A crash, which no except clause can catch, is closed by
    recover_adopt at the next command's entry.

    Every refusal is loud and leaves the cache untouched: an unknown cite key
    (nothing cites the work, so acquiring it would pincite nothing), a missing
    file, a file without a %PDF- header (the saved "Access denied" page named
    .pdf, which fitz opens as happily as a PDF), and a file fitz cannot read.
    Any of them, adopted, would sit in the cache and fail much later as a map
    nothing could verify.
    """
    from pincite import acquire as aq
    pdir = _pdir(cfg)
    wpath = pdir / "works.json"
    if not _exists(wpath):
        print(f"adopt: no works.json in {pdir} — run collect first")
        return 1
    works = json.loads(wpath.read_text(encoding="utf-8"))
    if key not in works:
        print(f"adopt: no work {key!r} in works.json — nothing cites it, so "
              "an adopted PDF would pincite nothing")
        return 1
    # before any directory is created or any file moved: a cite key is one
    # path component, and this one addressed a directory outside the cache
    # root entirely (r1-M3)
    why = aq.unsafe_cite_key(key)
    if why:
        print(f"adopt: {why} — refusing to write outside the cache root")
        return 1
    src = Path(pdf)
    if not src.is_file():
        print(f"adopt: no such PDF: {src}")
        return 1
    body = src.read_bytes()
    # the header check acquire's download_pdf applies to every fetched body.
    # fitz alone does not settle it: it renders HTML too, so a saved
    # "Access denied" page named .pdf opens cleanly and reports a page count
    if body[:5] != b"%PDF-":
        print(f"adopt: {src} is not a PDF (no %PDF- header) — a saved error "
              "page or an HTML download?")
        return 1
    try:
        import fitz
        with fitz.open(str(src)) as doc:
            n_pages = doc.page_count
    except Exception as exc:
        print(f"adopt: cannot read {src} as a PDF ({type(exc).__name__}: {exc})")
        return 1
    if n_pages < 1:
        print(f"adopt: {src} has no pages")
        return 1

    d = aq.cache_dir(key)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / "article.pdf"
    prior = _exists(dest)
    same = prior and dest.read_bytes() == body
    acq_path = pdir / "acquisition.json"
    acq = _read_json(acq_path, {})
    # the shape acquire writes for a pdf_folder pickup, which this is a
    # hand-driven form of; any "opinion" the row carried goes with the
    # opinion.json this adoption supersedes
    acq[key] = {"status": "manual", "pdf": str(dest), "reason": None}
    new = {"article.pdf": body,
           # meta.json is what _cache_is_this_work reads: the cache is global
           # but keyed by cite_key alone, which is unique only in one project
           "meta.json": json.dumps({"title": works[key].get("title") or "",
                                    "doi": works[key].get("doi")}
                                   ).encode("utf-8"),
           str(acq_path): json.dumps(acq, indent=2).encode("utf-8")}

    txn = d / _ADOPT_TXN
    _open_adopt_txn(txn)
    quarantined: list[Path] = []
    try:
        txn.mkdir(parents=True)
        # STAGE: every new body written and forced to disk, and read back —
        # a full disk or a read-only tree fails here, where nothing has moved
        staged = {}
        for name, content in new.items():
            p = txn / ("new-" + Path(name).name)
            _write_durable(p, content)
            if p.read_bytes() != content:
                raise OSError(f"staged {p} did not read back as written")
            staged[name] = p
        with fitz.open(str(staged["article.pdf"])) as doc:
            if doc.page_count != n_pages:
                raise OSError("the staged PDF does not read as the source did")
        # QUARANTINE: a copy, so the cache dir still holds the old state
        for name in _ACTIVE_ARTIFACTS:
            if not _exists(d / name):
                continue
            if name == "article.pdf" and same:
                continue          # nothing superseded: the same bytes return
            quarantined.append(_quarantine(key, d, works[key], name))
        # BACK UP everything the commit touches, then open the journal
        steps = []
        for name in (_DERIVED_ARTIFACTS
                     + tuple(n for n in _ACTIVE_ARTIFACTS
                             if n != "article.pdf")):
            steps.append({"op": "unlink", "path": str(d / name),
                          "backup": None})
        for name in new:
            steps.append({"op": "replace", "path": str(Path(name))
                          if Path(name).is_absolute() else str(d / name),
                          "staged": str(staged[name]), "backup": None})
        for step in steps:
            live = Path(step["path"])
            if _exists(live):
                bak = txn / ("old-" + live.name)
                _write_durable(bak, live.read_bytes())
                step["backup"] = str(bak)
        journal = {"key": key, "cache_dir": str(d), "steps": steps,
                   "quarantine": [str(p) for p in quarantined]}
        _write_atomic(txn / _ADOPT_JOURNAL,
                      json.dumps(journal, indent=2).encode("utf-8"))
    except BaseException as exc:
        # nothing has been replaced: abandoning the staging area IS the
        # rollback, and the quarantined copy stays, as the audit requires
        _close_adopt_txn(txn)
        if isinstance(exc, Exception):
            print(f"adopt: could not stage the adoption of {key!r} "
                  f"({type(exc).__name__}: {exc}) — the cache is untouched"
                  + (f"; a copy of the superseded artifact is at "
                     f"{quarantined[0]}" if quarantined else ""))
            return 1
        raise
    try:
        # COMMIT: derived map first, then the artifact this one supersedes,
        # then the new artifact — a stale map must never outlive the PDF it
        # described, and extract must never see two artifacts at once
        for step in steps:
            live = Path(step["path"])
            if step["op"] == "unlink":
                live.unlink(missing_ok=True)
                if _exists(live):
                    raise OSError(f"{live} could not be removed")
            else:
                _replace_retry(Path(step["staged"]), live)
                _fsync(live)
    except BaseException as exc:
        try:
            _run_adopt_journal(journal)
        except OSError as undo:
            # the rollback itself could not run — a file lock, most likely.
            # The journal STAYS: recover_adopt retries it at the next
            # command's entry, which is the only way back to a whole state,
            # so this is the one exit that frees the key without closing the
            # transaction
            _leave_adopt_txn(txn)
            print(f"adopt: the adoption of {key!r} failed "
                  f"({type(exc).__name__}: {exc}) AND could not be rolled "
                  f"back ({undo}) — close whatever holds the file and rerun; "
                  f"the journal at {txn / _ADOPT_JOURNAL} will finish it",
                  flush=True)
            if isinstance(exc, Exception):
                return 1
            raise
        _close_adopt_txn(txn)
        if isinstance(exc, Exception):
            print(f"adopt: could not commit the adoption of {key!r} "
                  f"({type(exc).__name__}: {exc}) — rolled back to the state "
                  "before it"
                  + (f"; a copy of the superseded artifact is at "
                     f"{quarantined[0]}" if quarantined else ""))
            return 1
        raise
    _close_adopt_txn(txn)
    where = ("no prior copy" if not (prior or quarantined) else
             "identical copy re-adopted, nothing quarantined" if not quarantined
             else "superseded copy quarantined at "
                  + ", ".join(str(p) for p in quarantined))
    print(f"adopt {key}: {n_pages} pages -> {dest} ({where})")
    return 0


def cmd_extract(cfg: dict, headed: bool = False) -> int:
    from pincite import acquire as aq
    from pincite.page_map import PAGE_MAP_VERSION, build_page_map
    pdir = _pdir(cfg)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    acq = _read_json(pdir / "acquisition.json", {})
    _check_article_numbers(works)
    map_hints = load_map_hints(pdir, works)
    _preflight_hints(works, acq, map_hints)
    n_ok = 0
    # this stage is where an article-number CANDIDATE is settled, and the
    # answer belongs on the work record: apply, repin and Phase 6 all read the
    # fact from works.json, and Phase 6 has no page map to read it off
    works_settled: list[str] = []
    for key, a in acq.items():
        if a["status"] == "unacquired":
            continue
        w = works.get(key)
        if w is None:
            # a re-collect that dropped this work leaves its acquisition row
            # behind: with no metadata there is nothing to map it against, and
            # no target can reference it either
            continue
        wtype = w.get("type", "article")
        # a re-collect regenerates works.json and loses the start_page acquire
        # filled for already-acquired rows (live 2026-08-30: 62 verified-able
        # maps built unanchored); the legal cite's last element is the start
        # page, so extract derives it the same way acquire does. Derived BEFORE
        # the cache-trust check because the start page is an input to the map,
        # so the cached map's signature cannot be judged without it (r2-5).
        # A wide number in that slot stays the start page here: this stage is
        # where the anchored map either finds it among the artifact's folios
        # (a genuine wide first folio, IEEE Access 126951) or cannot, which is
        # what settles it as an article number instead (r13-M2).
        _settle_page_slot(w)
        hints = map_hints.get(key, {})
        if hints and a.get("opinion"):
            # a case map is built from the opinion's star pagination or its
            # paragraph numbers: it has no cover sheets, no end sheet and no
            # metadata span, so every hint would be silently inert
            raise ValueError(f"map_hints.json[{key!r}]: hints describe a PDF's "
                             "front matter and span; this work is mapped from "
                             "an opinion, where they cannot apply")
        # an operator end page is metadata the map is judged against, so it
        # replaces the collected one everywhere — in the builder AND in the
        # signature — rather than only inside the builder
        if hints.get("end_page") is not None:
            if w.get("start_page") is None:
                # with no start page the work is mapped from its own folios,
                # where there is no span to check: the hint would be inert,
                # and an inert hint leaves the map the operator was correcting
                raise ValueError(
                    f"map_hints.json[{key!r}]: end_page needs a start page — "
                    "this work has none, so it is mapped from its own folios "
                    "and no span is checked"
                    + (f" (its cite's page slot holds article number "
                       f"{w['article_number']}, which is no first folio)"
                       if w.get("article_number") is not None else ""))
            w["end_page"] = hints["end_page"]
        out = aq.cache_dir(key) / "pages.json"
        src = a.get("opinion") or a.get("pdf")
        src_ok = bool(src) and Path(src).exists()
        sig = _src_sig(src, w.get("start_page"), w.get("end_page"), hints,
                       w.get("article_number")) if src_ok else None
        if out.exists():
            cached = json.loads(out.read_text(encoding="utf-8"))
            # resume-safe only while the cache matches the current mapping
            # logic: a map built by an older version bypasses every detector
            # fix and its printed numbers can contradict the current code
            # (r1-M6), so a version-stale map is rebuilt from the artifact.
            # The same holds when the SOURCE moved under a version-current map
            # — a replaced article.pdf, a re-scraped opinion, a re-collected
            # page range (r2-5) — which the signature is what detects.
            if src_ok and cached.get("map_version") == PAGE_MAP_VERSION \
                    and cached.get("src_sig") == sig:
                n_ok += cached["verified"]
                continue
            if not src_ok:
                # a page map is DERIVED from the artifact: with the artifact
                # gone (a partially-reset cache dir, r5) the surviving map can
                # only describe the replaced work — deleted, never trusted
                out.unlink()
        if not src_ok:
            pm = {"verified": False, "pages": [], "no_text_pages": [],
                  "reason": "cached artifact missing (partial cache reset) — re-run acquire"}
        elif a.get("opinion"):  # case: star pages when the text carries them, else paras
            from pincite.case_pages import build_case_pages, build_para_map
            op = json.loads(Path(a["opinion"]).read_text(encoding="utf-8"))
            pm = (build_case_pages(op["content"], op["fmt"], w["start_page"])
                  if w.get("start_page") is not None else None)
            if pm is None or not pm["verified"]:
                # Commonwealth judgments pinpoint by paragraph; a scraped US
                # opinion whose text lacks *N markers falls through here too
                para = build_para_map(op["content"])
                if pm is None or para["verified"]:
                    pm = para
                else:
                    pm["reason"] = "no star pagination or paragraph numbering"
        elif w.get("start_page") is None:
            # no page-range metadata exists for a book, and none for a
            # working paper / report cited without a page range (live
            # 2026-08-30: 30+ SSRN and agency PDFs sat "no start-page
            # metadata"), and none for an article-numbered journal, whose
            # cite prints an article ID where the first folio would be and
            # whose PDF is numbered from 1 like any other self-numbered copy:
            # infer the offset from the folio anchors themselves —
            # a self-numbered paper is pincited by its own printed numbers
            # (unanchored pages map to None, so a mis-numbered PDF cannot
            # mis-map; an anchorless one stays unverified)
            from pincite.page_map import build_book_page_map
            # positional fallback only for works that are neither books nor
            # chapters: those two start mid-volume, so position never equals
            # the printed number (the author 2026-08-31: an SSRN paper running
            # pages 1-14 is cited by exactly those numbers)
            pm = build_book_page_map(a["pdf"],
                                     positional_ok=wtype not in ("book", "chapter"),
                                     hints=hints)
        else:
            # a case/chapter that arrived as a PDF still goes through the
            # anchored map: slip-opinion or Westlaw printouts lack reporter
            # folios, so they fail verification instead of mis-mapping
            pm = build_page_map(a["pdf"], w.get("start_page"), w.get("end_page"),
                                hints=hints)
        out.parent.mkdir(parents=True, exist_ok=True)
        # every writer stamps the logic version (r1-M6) and the inputs it built
        # from (r2-5). A COPY is stamped: the builders may hand back a dict the
        # caller still owns, and mutating it writes this run's provenance into
        # somebody else's object (in tests, a shared fixture, which made the
        # suite order-dependent)
        # WHAT THE ARTIFACT SETTLED. A wide page slot reached the builder as a
        # start page; the builder tried the ordinary anchored map on it first
        # and reports an article_number only where that map could not be built
        # at all — the number is nowhere in this PDF's folios. Adopted here,
        # the fact leaves the candidate behind and becomes the work's, which
        # is what empties the page slot and re-signs the map (r13-M2).
        # read through the shared reader, so a map field this stage cannot
        # make sense of settles nothing rather than landing in works.json for
        # the NEXT run's preflight to refuse
        settled = settled_article_number(pm.get("article_number"))
        if settled is not None and w.get("article_number") is None:
            w["article_number"] = settled
            w["article_number_candidate"] = None
            w["start_page"] = w["end_page"] = None
            works_settled.append(key)
        # what the WORK knows about its own page slot travels with the map, so
        # apply can read the fact from either file. The work record is the
        # source of truth where it has one — explicit metadata outranks every
        # reading — and a map that settled it on its own is the other witness.
        if w.get("article_number") is not None:
            pm = dict(pm, article_number=w["article_number"],
                      article_number_evidence=(
                          pm.get("article_number_evidence")
                          or "explicit metadata: the citation record or "
                             "CrossRef names an article number, which settles "
                             "the page slot at any width"))
            # re-signed from the SETTLED record, or the next run — which starts
            # from that record — would compute a different signature and
            # rebuild a map nothing about the artifact has invalidated
            sig = _src_sig(src, w.get("start_page"), w.get("end_page"), hints,
                           w["article_number"]) if src_ok else None
        pm = dict(pm, map_version=PAGE_MAP_VERSION, src_sig=sig)
        out.write_text(json.dumps(pm, ensure_ascii=False), encoding="utf-8")
        n_ok += pm["verified"]
        status = "verified" if pm["verified"] else f"UNVERIFIED ({pm['reason']})"
        extra = f", {len(pm['no_text_pages'])} pages lack text (OCR needed)" if pm["no_text_pages"] else ""
        if pm.get("article_number") is not None:
            # the map's printed numbers are the article's own folios and look
            # nothing like the number the citation prints; say so, or the
            # operator reads a 1..20 map against a cite that says 103754
            extra += f", article-numbered ({pm['article_number']})"
            if pm.get("article_number_evidence"):
                extra += f" — {pm['article_number_evidence']}"
        print(f"extract {key}: {status}{extra}", flush=True)
    if works_settled:
        # one write for the whole stage: the settlement is not the map's to
        # own, and a per-work write would leave works.json torn if a later
        # work's build raised
        _write_atomic(pdir / "works.json", json.dumps(
            works, indent=2, ensure_ascii=False).encode("utf-8"))
        print("extract: settled as article-numbered and recorded on the work: "
              + ", ".join(sorted(works_settled)), flush=True)
    print(f"extract: {n_ok} verified page maps", flush=True)
    return 0


def cmd_apply(cfg: dict, headed: bool = False) -> int:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pincite.page_map import PAGE_MAP_VERSION
    from pincite_pass import context_hash, footnote_context, mask_tex_comments
    from short_form import detect_newline, extract_footnotes

    pdir = _pdir(cfg)
    style = cfg["citation_style"]
    targets = _read_jsonl(pdir / "targets.jsonl")
    quotes: dict[str, dict] = {}
    dup_quotes: list[str] = []
    for q in _read_jsonl(pdir / "quotes.jsonl"):
        oid = q.get("occurrence_id")
        # a re-run locator that appended instead of skipping leaves two rows
        # for one occurrence; the first is the one the RA saw, and a silent
        # last-wins would move the page without saying so
        if oid in quotes:
            dup_quotes.append(oid)
            continue
        quotes[oid] = q
    acq = _read_json(pdir / "acquisition.json", {})
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    page_maps: dict[str, dict] = {}

    tex_path = Path(cfg["output_tex"])
    tex = tex_path.read_text(encoding="utf-8")
    masked = mask_tex_comments(tex)  # offsets match tex; comments never match
    footnotes = {fn.number: fn for fn in extract_footnotes(tex)}
    rows, edits = [], []

    # which copy of an identical citation string inside one footnote each
    # target is (targets.jsonl is in document order), and how many there are
    #
    # TWICE, because the two ways a copy is located count different sets. The
    # byte-identical search below is answered only by a part that IS the
    # stored string, so the copies it competes with are the ones stored under
    # that same string. The canonical search tolerates the width of a
    # whitespace run a blanked comment accounts for, so its cardinality has
    # to count the stored rows that fold together under exactly that
    # tolerance: two occurrences one space apart were counted as sets of one,
    # and a single marker-bearing live copy then satisfied both (r1 MAT-A).
    # The fold is of the RAW string, which is what these two counts are of —
    # a canonical fold here would make two rows a pincite apart one target
    # and drop an edit the pass makes correctly.
    raw_instance: list[int] = []
    raw_total: dict[tuple, int] = {}
    fold_instance: list[int] = []
    fold_total: dict[tuple, int] = {}
    fold_raws: dict[tuple, list[str]] = {}
    for t in targets:
        k = (t["footnote_number"], t["citation_raw"])
        raw_total[k] = raw_total.get(k, 0) + 1
        raw_instance.append(raw_total[k])
        fk = (t["footnote_number"], _fold_ws(t["citation_raw"]))
        fold_total[fk] = fold_total.get(fk, 0) + 1
        fold_instance.append(fold_total[fk])
        # the width variants the family is stored under, in document order:
        # the tolerance is licensed by a comment INSIDE the span, so a copy
        # written as one sibling stored it is found by that sibling's string
        # and by no other, and the canonical search below probes with all of
        # them. A family of one probes with its own string alone, which is
        # the search exactly as it was.
        if t["citation_raw"] not in fold_raws.setdefault(fk, []):
            fold_raws[fk].append(t["citation_raw"])

    for i, t in enumerate(targets):
        oid, key = t["occurrence_id"], t["cite_key"]
        row = {"occurrence_id": oid, "footnote": t["footnote_number"], "cite_key": key,
               "action": None, "pages": None, "confidence": None, "quote": None, "reason": None}
        fn = footnotes.get(t["footnote_number"])
        # the target is only about the proposition it was collected against:
        # rehash the STORED citation against the LIVE context, so an edited
        # proposition (citation kept) can never inherit the old page. The
        # stored citation is used deliberately — on a stale-target rerun the
        # tex already carries the pincited form, which is not staleness.
        live_hash = (context_hash(t["citation_raw"],
                                  footnote_context(masked, fn.start, fn.end,
                                                   style))
                     if fn is not None else None)
        if not t.get("context_hash") or live_hash != t["context_hash"]:
            row.update(action="no-locator-result",
                       reason="stale target (manuscript changed since collect)")
            rows.append(row); continue
        a = acq.get(key, {"status": "unacquired", "reason": "not in acquisition.json"})
        if a["status"] == "unacquired":
            row.update(action="no-pdf", reason=a.get("reason"))
            rows.append(row); continue
        if key not in page_maps:
            pj = _cache_root() / key / "pages.json"
            if not pj.exists():
                loaded = {"verified": False, "reason": "pages.json missing",
                          "pages": []}
            else:
                loaded = json.loads(pj.read_text(encoding="utf-8"))
                # apply reads the cache directly, so extract's version guard
                # protects nothing here: an unversioned or version-stale map
                # left by an older run would feed insertions whose printed
                # numbers the current mapping logic contradicts (r2-5). Only
                # extract may re-verify it.
                if loaded.get("map_version") != PAGE_MAP_VERSION:
                    loaded = {"verified": False, "pages": [],
                              "reason": "page map built by outdated logic — "
                                        "re-run extract"}
            page_maps[key] = loaded
        pm = page_maps[key]
        if not pm["verified"]:
            row.update(action="page-map-unverified", reason=pm["reason"])
            rows.append(row); continue
        q = quotes.get(oid)
        if q is None:
            row.update(action="no-locator-result")
            rows.append(row); continue
        if q.get("context_hash") != t["context_hash"]:
            # occurrence_id alone is not stable across a manuscript revision:
            # renumbered footnotes would hand this quote to another proposition
            row.update(action="no-locator-result",
                       reason="stale locator result (context changed)")
            rows.append(row); continue
        row["confidence"] = q.get("confidence")
        if not q.get("quote"):
            row.update(action="no-quote", reason=q.get("rationale"))
            rows.append(row); continue
        row["quote"] = q["quote"]
        hit = find_quote(q["quote"], pm["pages"])
        if hit is None:
            row.update(action="quote-not-found", reason="verbatim quote not in extracted text")
            rows.append(row); continue
        if any(p is None for p in hit["printed_pages"]):
            # book maps carry printed_page None outside the anchor envelope
            row.update(action="page-unmapped",
                       reason="quote sits on a page outside the verified anchor envelope")
            rows.append(row); continue
        wtype = works.get(key, {}).get("type", "article")
        unit = pm.get("unit", "page")  # "para" for paragraph-numbered judgments
        # an article-numbered cite hangs its pages off the article number
        # with ", at " — "103754, at 6" — because a bare comma after it reads
        # as a second page of the volume
        artnum = _article_numbered(works.get(key), pm)
        pages_str = format_pages(style, hit["printed_pages"], unit=unit)
        # WHERE this citation now sits, and WHAT IT NOW SAYS, both come from
        # the live tex and never from the stored string: a page read out of
        # targets.jsonl can name a pincite the manuscript no longer carries,
        # and a bare stored raw can hide one the manuscript does carry.
        # One footnote can also carry the same citation string twice — same
        # work, two propositions, two pages — and each target edits its OWN
        # copy. With fewer copies left than targets (a half-pincited rerun)
        # which copy is which is a guess, so nothing is edited.
        inst = raw_instance[i]
        total = raw_total[(t["footnote_number"], t["citation_raw"])]
        f_inst = fold_instance[i]
        f_key = (t["footnote_number"], _fold_ws(t["citation_raw"]))
        f_total = fold_total[f_key]
        # collect only ever stores a whole `;` part, so the live citation is a
        # whole part too. A plain substring search instead found the stored
        # text INSIDE a longer sibling — with "X; see also X" it pincited the
        # see-also citation and published that page under the plain one
        # (r4-M4) — so only a span that IS a part counts.
        # and a part the mask left alone: a span carrying a comment is spliced
        # over by the edit below, so it goes the canonical route with every
        # other comment-bearing span and is judged there
        spans = [a for a, b in _fn_parts(masked, fn, raw=tex)
                 if masked[a:b] == t["citation_raw"] and tex[a:b] == masked[a:b]]
        if total == 1:
            idx = spans[0] if spans else -1
        else:
            idx = spans[inst - 1] if len(spans) >= total else -1
        live_raw, verbatim, hits = t["citation_raw"], True, []
        live_masked = live_raw
        if idx < 0 and not spans:
            # the collect-time string is gone from the footnote. A pincite only
            # ever rewrites the locator region, so the citation is looked up by
            # what a pincite leaves alone — everything else in it — and read
            # back whole. This is how a rerun recognizes its own insertion, and
            # how an author's hand-edited page is respected rather than
            # overwritten or pruned out of pincites.json.
            hits = sorted({s for probe in fold_raws[f_key]
                           for s in _live_spans(tex, masked, probe, fn, style)})
            # only an unambiguous mapping may be resolved: exactly one live
            # citation for a single-instance target, exactly as many as were
            # collected for a repeat. Two live citations that answer to one
            # stored string are indistinguishable, and picking the first
            # published one work's page under another's (r4-M3).
            #
            # Counted over the FOLDED family, which is the set of stored
            # occurrences these same live spans answer to: counted over the
            # exact-string family instead, a sibling stored one space apart
            # was invisible, and its marker-bearing copy satisfied this
            # target's cardinality on its own (r1 MAT-A).
            pick = None
            if f_total == 1 and len(hits) == 1:
                pick = hits[0]
            elif f_total > 1 and len(hits) == f_total:
                pick = hits[f_inst - 1]
            if pick:
                idx, live_raw, verbatim = pick[0], tex[pick[0]:pick[1]], False
                live_masked = masked[pick[0]:pick[1]]
        if idx < 0:
            present = len(spans) or len(hits)   # exact copies, else live ones
            # against the count the search that failed was judged by: the
            # stored copies of this exact string, or the folded family the
            # canonical search competes over
            expected = total if spans else f_total
            if expected > 1:
                detail = f" ({present} copies present, {expected} expected)"
            elif len(hits) > 1:
                detail = f" ({len(hits)} live citations answer to it)"
            else:
                detail = ""
            row.update(action="citation-drifted", pages=pages_str,
                       reason="citation text not found in its footnote" + detail)
            rows.append(row); continue
        if not verbatim and not _same_bare(style, live_masked,
                                           t["citation_raw"], wtype, unit,
                                           live_masked != live_raw):
            # a citation resolved by canonical identity is only THIS target's
            # while a pincite is all that separates it from the stored string.
            # Canonicalization is number-blind — it elides the page apparatus
            # whole — so an author's edit to the citation's OWN start page
            # (410 U.S. 113 -> 114) moves neither the context hash nor the
            # canonical form: apply took the corrected citation for the one it
            # had a page for and pincited it anyway, "410 U.S. 114, 116 (1973)"
            # (r2-11). Comparing what a pincite leaves alone sees the edit.
            row.update(action="citation-drifted", pages=pages_str,
                       reason="citation changed beyond its pincite "
                              "(number-only edits are invisible to the context hash)")
            rows.append(row); continue
        existing = extract_pincite(style, live_masked, work_type=wtype,
                                   article_numbered=artnum)
        if existing:
            # a rerun over an already-pincited manuscript is a no-op. The
            # published pages are the ones the TEX carries, not the ones this
            # pass computed: Phase 6 copies them into Id./supra forms, and a
            # map that contradicts the manuscript is the whole failure class.
            if verbatim:
                reason = (f"citation already cites {existing}; "
                          f"this pass computed {pages_str}")
            elif existing == pages_str:
                reason = "footnote already carries this pincite"
            else:
                stored = extract_pincite(style, t["citation_raw"],
                                         work_type=wtype,
                                         article_numbered=artnum)
                reason = (f"the tex now cites {existing} where collect saw "
                          f"{stored or 'no pincite'}; this pass computed {pages_str}")
            row.update(action="already-pincited", pages=existing, reason=reason)
            rows.append(row); continue
        if live_masked != live_raw:
            # a `%` opens inside the citation. The insertion point is computed
            # from the string as written, so an anchor behind the comment puts
            # the page where nothing renders it — which is why collect refuses
            # a target for a comment-spanning citation outright. Only the EDIT
            # is refused here: the span is found, so the report says what is in
            # the way and reconciliation still reads the footnote's own pincite
            # off it rather than withdrawing a page the manuscript carries.
            row.update(action="citation-commented", pages=pages_str,
                       reason="citation spans a LaTeX comment — a pincite "
                              "inserted here could land behind the % and "
                              "never render; re-run collect if the comment "
                              "owns its line (collect now ends a citation "
                              "there and carries the located quote across), "
                              "otherwise edit the comment out first")
            rows.append(row); continue
        printed_range = None
        if unit == "page" and pm.get("start_page") is None:
            # a self-numbered copy (folio-inferred or positional map): let
            # the formatter refuse anchors that paginate a different edition
            _pp = [p["printed_page"] for p in pm["pages"]
                   if p["printed_page"] is not None]
            if _pp:
                printed_range = (min(_pp), max(_pp))
        new_raw = format_pincite(style, live_raw, pages_str,
                                 work_type=wtype, unit=unit,
                                 printed_range=printed_range,
                                 article_numbered=artnum)
        if new_raw is None:
            row.update(action="format-failed", pages=pages_str,
                       reason="no insertion point in citation string")
            rows.append(row); continue
        edits.append({"start": idx, "end": idx + len(live_raw),
                      "repl": new_raw, "oid": oid, "row": row})
        note = " [multiple matches — first used]" if hit["multiple"] else ""
        row.update(action="inserted", pages=pages_str,
                   reason=(q.get("rationale") or "") + note)
        rows.append(row)

    # two edits over one span (two works whose titles both sit inside the same
    # citation) would splice each other's output; neither is applied
    order = sorted(range(len(edits)), key=lambda i: edits[i]["start"])
    clash: dict[int, set[str]] = {}
    for pos, i in enumerate(order):
        for j in order[pos + 1:]:
            if edits[j]["start"] >= edits[i]["end"]:
                break  # sorted by start: no later edit can overlap this one
            clash.setdefault(i, set()).add(edits[j]["oid"])
            clash.setdefault(j, set()).add(edits[i]["oid"])
    for i, others in clash.items():
        edits[i]["row"].update(action="edit-conflict",
                               reason="overlaps the edit for " + ", ".join(sorted(others)))
    for e in sorted((e for i, e in enumerate(edits) if i not in clash),
                    key=lambda e: -e["start"]):
        tex = tex[:e["start"]] + e["repl"] + tex[e["end"]:]
    # in the terminator the manuscript already uses. read_text translated
    # every CRLF to LF on the way in, so encoding the buffer as it stands
    # rewrote every line of a CRLF manuscript — which is what an editor on
    # this platform writes — as a silent whole-file diff around a two-line
    # edit. Detected from the BYTES, which is the only place the answer is.
    _write_durable(tex_path,
                   tex.replace("\n", detect_newline(tex_path)).encode("utf-8"))

    # authoritative pincite map for Phase 6: short_form prefers this over
    # pattern extraction (book titles ending in a number would false-match).
    # Reconciled, not merely accumulated: an occurrence this run could not
    # place has no pincite in the tex, so any entry it left behind would make
    # Phase 6 emit "Id. at <stale page>". Occurrences this run never touched
    # keep theirs (a partial rerun must not drop them).
    pj_path = pdir / "pincites.json"
    pmap = _read_json(pj_path, {})
    placed = {r["occurrence_id"]: r["pages"] for r in rows
              if r["action"] in ("inserted", "already-pincited") and r["pages"]}
    processed = {r["occurrence_id"] for r in rows}
    # an entry this run could not place is NOT silently pruned (that hid 7
    # live withdrawals, 2026-09-01). The manuscript is the authority: a
    # pincite still in the footnote keeps its entry — its page read from
    # the tex — and only a footnote that carries none loses it, with the
    # report row saying so either way.
    masked2 = mask_tex_comments(tex)
    fns2 = {f.number: f for f in extract_footnotes(tex)}
    t_by = {t["occurrence_id"]: t for t in targets}
    row_by = {r["occurrence_id"]: r for r in rows}
    # BY (footnote, canonical citation), never one entry at a time: one
    # footnote can hold two occurrences of one citation, and resolving each
    # against the live footnote on its own handed BOTH the single surviving
    # pincite — fn1 and fn1.2 published at the same page, which is one
    # occurrence's page under another's proposition (r1-F6).
    #
    # The family is every STORED TARGET of that citation, not the map entries
    # this loop happens to hold: counting the entries let two stored
    # occurrences with one entry under ".2" keep it against a single live
    # citation (r2-6), and refused a rerun's two perfectly good pages because
    # the group held two of them (r2-7). So the rule is a cardinality and a
    # rank. As many live pincited copies as stored occurrences, and each
    # occurrence takes the page of the copy at its OWN ordinal rank — the
    # instance-rank semantics _live_citation_span already resolves repins by.
    # Any other count is the guess this refuses, loudly and for the whole
    # family. The canonical key collapses the sentence punctuation the
    # manuscript put after a citation, so "X" and "X." are one family and
    # match by rank like any other repeat; the fold collapses the WIDTH of
    # its whitespace runs on top of that, because that is the rest of what
    # the live matcher cannot tell apart — two stored occurrences one space
    # apart were families of one, and the single marker-bearing live copy
    # was kept as authoritative for the first while the second's entry was
    # deleted (r1 MAT-A).
    fam_key = {t2["occurrence_id"]:
               (t2["footnote_number"], _fold_key(style, t2["citation_raw"]))
               for t2 in targets}
    families: dict[tuple, list[dict]] = {}
    for t2 in targets:                     # targets.jsonl is document order
        families.setdefault(fam_key[t2["occurrence_id"]], []).append(t2)
    groups: dict[tuple, list[str]] = {}
    for k in [k for k in pmap if k in processed and k not in placed]:
        groups.setdefault(fam_key.get(k, (None, k)), []).append(k)
    for gk, ks in groups.items():
        fam = families.get(gk, [])
        t2 = t_by.get(ks[0])
        keep: dict[str, str] = {}
        drifted: set[str] = set()
        live: list[tuple[int, int, str]] = []
        f2 = fns2.get(t2["footnote_number"]) if t2 else None
        if f2 is not None:
            wtype2 = works.get(t2["cite_key"], {}).get("type", "article")
            unit2 = page_maps.get(t2["cite_key"], {}).get("unit", "page")
            art2 = _article_numbered(works.get(t2["cite_key"]),
                                     page_maps.get(t2["cite_key"]))
            # every member's own string is a probe: a family folded across a
            # whitespace-run width holds citations only some of which a
            # given live copy is byte-identical to, and the tolerance that
            # covers the rest needs a comment in the span to license it. One
            # member's string as the sole probe would therefore have missed
            # a copy stored under another's (r1 MAT-A). Sorted, because the
            # rank below is document order.
            cand = sorted({s for probe in ([o["citation_raw"] for o in fam]
                                           or [t2["citation_raw"]])
                           for s in _live_spans(tex, masked2, probe, f2,
                                                style)})
            # a copy carrying no pincite publishes no page, so it is not one
            # of the copies an entry can be kept against — and a pincite
            # inside a comment is not one the footnote publishes, so the
            # read-back runs on the masked copy
            live = [(a, b, extract_pincite(style, masked2[a:b],
                                           work_type=wtype2,
                                           article_numbered=art2))
                    for a, b in cand]
            live = [(a, b, p) for a, b, p in live if p]
        ords = [_instance_ordinal(o["occurrence_id"]) for o in fam]
        # well-formed = exactly 1..len(family): any sorted unique sequence
        # let #fn1/#fn1.3 (a family whose .2 is gone) keep both entries and
        # hand rank 2's page to ".3" — with a member missing, which live
        # copy is whose is the guess this refuses (r3-1)
        if fam and len(fam) == len(live) \
                and ords == list(range(1, len(fam) + 1)):
            for k in ks:
                a, b, pin = live[fam.index(t_by[k])]
                # the guard the main loop applies before it edits a citation
                # it resolved by canonical identity: canonicalization is
                # number-blind, so an edit to the citation's own start page
                # moves neither the context hash nor the canonical form. A
                # span apply has just reported citation-drifted must not come
                # back into the map through this door (r2-8).
                if not _same_bare(style, masked2[a:b],
                                  t_by[k]["citation_raw"], wtype2, unit2,
                                  masked2[a:b] != tex[a:b]):
                    drifted.add(k)
                else:
                    keep[k] = pin
        for k in ks:
            r2 = row_by[k]
            pin = keep.get(k)
            if pin:
                note = f"map entry kept — the footnote still cites {pin}"
                if str(pin) != str(pmap[k]):
                    note += f" (map carried {pmap[k]}; the tex is authoritative)"
                    pmap[k] = pin
            else:
                if k in drifted:
                    why = ("the copy of it in the footnote now reads a "
                           "different citation (a number-only edit, which the "
                           "context hash and the canonical form cannot see)")
                elif len(fam) > 1:
                    why = (f"{len(fam)} stored occurrences share this citation "
                           f"but the footnote carries {len(live)} unambiguous "
                           "pincite(s); refusing to guess which survives")
                else:
                    why = ("the footnote no longer carries an unambiguous "
                           "pincite for this citation (wrong, changed, or "
                           "ambiguous cite)")
                note = (f"PINCITE WITHDRAWN (was {r2['action']}) — a previous "
                        f"run placed {pmap[k]}, and {why}")
                r2["action"] = "pincite-withdrawn"
                del pmap[k]
            r2["reason"] = (r2["reason"] + "; " + note) if r2.get("reason") \
                else note
    pmap.update(placed)
    _write_durable(pj_path, json.dumps(pmap, indent=2).encode("utf-8"))

    lines = ["# Pincite Report", "",
             f"{sum(r['action'] == 'inserted' for r in rows)} inserted / {len(rows)} targets.",
             "Review every row — pages were derived mechanically from the quoted passage,",
             "but whether the passage supports the proposition is the locator's judgment.", ""]
    if dup_quotes:
        lines += ["**quotes.jsonl carried duplicate rows** for "
                  + ", ".join(f"`{o}`" for o in sorted(set(dup_quotes)))
                  + " — the first row of each was used; check the rest.", ""]
    for r in sorted(rows, key=lambda r: r["footnote"]):
        lines.append(f"## fn {r['footnote']} — `{r['cite_key']}` — **{r['action']}**"
                     + (f" at {r['pages']}" if r["pages"] else ""))
        if r["confidence"]:
            lines.append(f"- confidence: {r['confidence']}")
        if r["quote"]:
            lines.append(f"- quote: “{r['quote'][:300]}”")
        if r["reason"]:
            lines.append(f"- note: {r['reason']}")
        lines.append("")
    unmatched = _read_json(pdir / "unmatched.json", [])
    if unmatched:
        # screened works collect never placed a target for: no PDF was fetched
        # for them and no pincite can exist, so they end here rather than
        # nowhere. Rows carrying a footnote number are single citations collect
        # declined in that footnote (an ambiguous title, a comment-spanning
        # span, two works sharing one part, a title that was only part of
        # another work's).
        lines += ["## Unmatched works", "",
                  "Screened records and citations with no pincite target:", ""]
        lines += [f"- `{u['cite_key']}`"
                  + (f" (fn {u['footnote']})" if u.get("footnote") else "")
                  + f" — {u['reason']}" for u in unmatched]
        lines.append("")
    _write_durable(pdir / "pincite_report.md", "\n".join(lines).encode("utf-8"))
    if dup_quotes:
        print(f"apply: WARNING duplicate quotes.jsonl rows for "
              f"{len(set(dup_quotes))} occurrence(s); first row used", flush=True)
    print(f"apply: {sum(r['action'] == 'inserted' for r in rows)}/{len(rows)} pincites inserted; "
          f"report -> {pdir / 'pincite_report.md'}", flush=True)
    return 0


_COMMIT_JOURNAL = "commit.journal.json"
_COMMIT_TMP = ".repin-tmp"
_COMMIT_BAK = ".repin-bak"
_COMMIT_LOCK = ".commit.lock"


def _commit_strays(pdir: Path) -> list[Path]:
    """The temps and backups a commit leaves beside the files it replaces."""
    return list(pdir.glob("*" + _COMMIT_TMP)) + list(pdir.glob("*" + _COMMIT_BAK))


def _undo_commit(entries: list[dict]) -> None:
    """Put every file an interrupted commit touched back as it was.

    The backup is COPIED back rather than moved, so the undo is idempotent:
    an undo that itself dies part way leaves every backup where the journal
    says it is, and the next recovery repeats it from the start.
    """
    for e in reversed(entries):
        path, bak = Path(e["path"]), e["backup"]
        if bak is None:
            path.unlink(missing_ok=True)
        elif _exists(Path(bak)):
            _write_durable(path, Path(bak).read_bytes())


def _recover_commit(pdir: Path) -> bool:
    """Close a multi-file commit a crash interrupted, BEFORE anything reads
    the files. True when there was one.

    Rolled BACK, not forward: an interrupted rekey means the same thing to
    the operator as one that raised — the command failed and is rerun — and
    that is the state every other failure path already leaves. The journal is
    written atomically after the backups are durable, so its presence proves
    both that replacements may have begun and that every original is
    recoverable; its absence proves none did, and any temp or backup beside
    it is the debris of a run that died earlier.

    All of which is true of a journal NO ONE IS USING. A commit still running
    holds the directory's lock, so every deletion here happens under it and
    on a journal re-read AFTER the wait: a writer that finished meanwhile has
    taken its journal with it and leaves nothing to roll back, and one still
    going is never read at all. The stray sweep needs the lock for the same
    reason — the temps and backups a live commit stages are indistinguishable
    from the debris of a dead one (r4-M1). The unlocked test before the lock
    decides one thing only, that there is nothing here to do.
    """
    if not pdir.is_dir():           # nothing written here yet, so nothing torn
        return False
    if not _exists(pdir / _COMMIT_JOURNAL) and not _commit_strays(pdir):
        # No journal and no debris: there is nothing to undo and nothing to
        # sweep, so this call will not write to the directory at all — and a
        # call that writes nothing needs no lock, which is what keeps a
        # PLAIN READ of a placement directory a plain read. Checking without
        # the lock is safe because the only conclusion it can reach is "do
        # nothing": every state that leads to a deletion below is re-read
        # under the lock.
        return False
    with _dir_lock(pdir / _COMMIT_LOCK):
        journal = pdir / _COMMIT_JOURNAL
        if not _exists(journal):
            for stray in _commit_strays(pdir):
                _unlink_retry(stray, fatal=False)
            return False
        try:
            data = _read_journal(journal)
        except ValueError:
            # written atomically, so a body that will not parse means no
            # replacement ran. A journal that could not be READ never reaches
            # here: _read_journal retries the transient lock and then raises,
            # because deleting the backups over one is what destroyed the
            # recovery this function exists to be (r1-F1).
            data = None
        entries = data["files"] if isinstance(data, dict) \
            and "files" in data else []
        _undo_commit(entries)
        # the debris is placement files like any other, and a sharing
        # violation on one of them must not abort a rollback that worked: the
        # journal MUST go (fatal) or the next recovery undoes a durable
        # commit; a backup left behind is swept by that next recovery
        for e in entries:
            for k in ("staged", "backup"):
                if e.get(k):
                    _unlink_retry(Path(e[k]), fatal=False)
        _unlink_retry(journal)
        for stray in _commit_strays(pdir):
            _unlink_retry(stray, fatal=False)
    print(f"repin: rolled back a commit interrupted before it finished — "
          f"{', '.join(Path(e['path']).name for e in entries)} hold what they "
          "held before it; rerun the command", flush=True)
    return True


def open_pincite_dir(pdir: Path) -> Path:
    """The one door every reader of targets.jsonl, quotes.jsonl and
    pincites.json goes through, and where a commit a crash tore is closed.

    Recovery written into the command bodies was recovery placed in the
    readers those bodies knew about, which is two failures at once. It
    changed cmd_apply, whose AST this lane protects. And it missed Phase 6:
    short_form's PinciteIndex opens pincites.json itself, and a crash after
    the LAST replacement leaves all three files holding bodies the journal
    still calls uncommitted. The index read `new-key#fn1` out of exactly that
    state and the next command's recovery restored `old-key#fn1`, so Phase 6
    published a page for an occurrence the rollback had erased (r3-M2).

    A boundary the files own rather than each caller is what makes "before
    anything reads them" true of readers nobody enumerated.
    """
    pdir = Path(pdir)
    _recover_commit(pdir)
    return pdir


def _commit_all(writes: list[tuple[Path, str]]) -> None:
    """Replace several files as ONE commit, or leave every one of them as it
    was — through a crash as well as through an exception.

    A rekey moves one occurrence across targets.jsonl, quotes.jsonl and
    pincites.json. Committed one file at a time, a failure on the second left
    a target bound to `new#fn1` whose located quote was still keyed
    `old#fn1` (r1-M5) — a dangling row apply reads as an unlocated
    occurrence, with nothing on disk saying that a rekey was half-done.

    Rolling back from the originals held in MEMORY answered the exception and
    nothing else: a process that dies between two os.replace calls raises
    nothing to catch, and the memory holding the originals dies with it
    (r2-M7). So the originals are held on DISK instead. Every new body is
    staged to a sibling temp and fsync'd; every original is copied to a
    sibling backup and fsync'd; and only then is a journal naming all three
    pairs written atomically, which is what makes the replacements
    recoverable rather than merely reversible. The journal is removed once
    every replacement is durable, and the backups after it — so a crash at
    any point leaves either no journal and no replacement, or a journal and
    every original beside it.

    Recoverable BY THE NEXT COMMAND, which is why the whole of it — the
    staging as much as the journal — runs under the directory's commit lock.
    A recovery that arrives mid-commit finds the journal of a transaction
    that is still running and, reading it as the trace of a crash, deletes
    the journal, the backups and the staged bodies this call is using; a
    recovery that arrives before the journal exists sweeps the same staged
    files away as the debris of a dead run. Either way the next replacement
    fails with its originals gone and no journal left to recover from
    (r4-M1). The lock is a byte range, so a crash releases it.
    """
    pdir = writes[0][0].parent
    assert all(p.parent == pdir for p, _ in writes), "one commit, one directory"
    with _dir_lock(pdir / _COMMIT_LOCK):
        journal = pdir / _COMMIT_JOURNAL
        entries: list[dict] = []
        try:
            for p, body in writes:
                tmp = p.with_name(p.name + _COMMIT_TMP)
                _write_durable(tmp, body.encode("utf-8"))
                _fsync(tmp)
                entries.append({"path": str(p), "staged": str(tmp),
                                "backup": None})
            for e in entries:
                p = Path(e["path"])
                if _exists(p):
                    bak = p.with_name(p.name + _COMMIT_BAK)
                    _write_durable(bak, p.read_bytes())
                    e["backup"] = str(bak)
        except BaseException:
            for e in entries:
                for k in ("staged", "backup"):
                    if e.get(k):
                        Path(e[k]).unlink(missing_ok=True)
            raise
        _write_atomic(journal, json.dumps({"files": entries},
                                          indent=2).encode("utf-8"))
        try:
            for e in entries:
                _replace_retry(Path(e["staged"]), Path(e["path"]))
                _fsync(Path(e["path"]))
        except BaseException:
            try:
                _undo_commit(entries)
            except OSError as exc:  # nothing left to try: say so loudly
                print(f"repin: ROLLBACK FAILED ({exc}) — the journal at "
                      f"{journal} names every original; rerun and it will be "
                      "finished first", flush=True)
                raise
            journal.unlink(missing_ok=True)
            for e in entries:
                for k in ("staged", "backup"):
                    if e.get(k):
                        Path(e[k]).unlink(missing_ok=True)
            raise
        _unlink_retry(journal)  # every replacement is durable now
        for e in entries:
            if e["backup"]:
                _unlink_retry(Path(e["backup"]), fatal=False)


def _same_footnote_siblings(targets: list[dict], t: dict, key: str) -> list[str]:
    """Occurrences whose instance number a rekey of `t` would put in doubt.

    The ".<n>" suffix numbers a work's copies INSIDE one footnote, and Phase
    6 recomputes that number from the manuscript — short_form counts the
    parts whose title resolves to the work — rather than reading it out of
    targets.jsonl. Moving one copy to another key changes what the remaining
    copies should be numbered, and whether Phase 6 will agree depends on
    which work its own title matching assigns the moved part to, which repin
    cannot know without re-running collect's matching. Live, rebinding
    `old#fn1` while `old#fn1.2` remained left the survivor misnumbered and
    Phase 6 read the wrong page for it (r1-M4).

    Both sides are in doubt for the same reason, and so is an occurrence that
    already carries a suffix: renumbering is the part nobody can prove, so
    the rekey is refused and a collect re-run is the sanctioned fix.
    """
    fn, old = t["footnote_number"], t["cite_key"]
    return sorted({o["occurrence_id"] for o in targets if o is not t
                   and o["footnote_number"] == fn
                   and o["cite_key"] in (old, key)})


_OCCURRENCE_TAIL = re.compile(r"#fn\d+(?:\.(\d+))?$")


def _instance_ordinal(occurrence_id: str) -> int | None:
    """WHICH copy of its work's citation inside one footnote an occurrence is.

    "<key>#fn7" is the first copy, "<key>#fn7.3" the third — the ".<n>" suffix
    collect writes when one footnote cites one work more than once. None where
    the id does not carry the shape at all, which is not a number to guess.
    """
    m = _OCCURRENCE_TAIL.search(occurrence_id)
    if m is None:
        return None
    return int(m.group(1)) if m.group(1) else 1


def _live_citation_span(tex: str, masked: str, fn, targets: list[dict],
                        t: dict, raw: str, style: str, wtype: str,
                        retire: bool, article_numbered: bool = False):
    """The span in the live footnote that IS this occurrence's citation, as
    (span, ""), or (None, why) because nothing there can be said to be it.

    Three things the substring test this replaces got wrong, each of which
    silently operated on a citation the operator had not addressed (r1-F4):

    COMMENTS. `raw in tex[fn.start:fn.end]` answered yes to a canonical
    citation that survived only inside a `%` comment, which is not in the
    manuscript at all. The search runs on the comment-masked copy, under the
    boundary-and-interior discipline _live_spans states — the pattern
    cmd_apply and its reconciliation share.

    ORDINALS. One footnote can cite one work twice, and the ".<n>" suffix is
    which copy this occurrence is. A substring search found the FIRST copy
    whatever the suffix said: retiring `#fn1.2` while copy 1 was plain and
    copy 2 still carried its pincite matched copy 1, dropped `.2`'s quote and
    map entry, and left `.2`'s pincite standing in the manuscript.

    CARDINALITY. An ordinal means nothing except against the set it numbers,
    so the live copies have to be as many as the stored occurrences claim.
    Fewer or more and which is which is a guess, which is refused.

    The copy is picked by this row's place among the STORED occurrences of
    the same citation in the same footnote rather than by the ".<n>" it
    carries: the two agree wherever a work's copies share a citation string,
    which is the only way more than one canonical span for it can exist, and
    where they do not — a work cited twice under two different strings — the
    suffix numbers copies this citation does not have.
    """
    # the family is folded, and so are the copies it is counted against: the
    # matcher tolerates a whitespace-run width a blanked comment accounts
    # for, so a sibling stored one space apart is a member of this family and
    # its live copy competes for these spans. Grouped by the strict key
    # instead, a bare repin of copy 1 resolved against copy 2's
    # marker-bearing citation and synced copy 1's map entry to copy 2's page
    # (r1 MAT-A).
    want = _fold_key(style, raw)
    family = [o for o in targets
              if o["footnote_number"] == t["footnote_number"]
              and o["cite_key"] == t["cite_key"]
              and _instance_ordinal(o["occurrence_id"]) is not None
              and _fold_key(style, raw if o is t else o["citation_raw"]) == want]
    if _instance_ordinal(t["occurrence_id"]) is None or t not in family:
        return None, (f"repin: {t['occurrence_id']} does not carry the "
                      "\"#fn<N>\" shape collect numbers occurrences by — "
                      "refusing to guess which copy of the citation it names")
    ords = [_instance_ordinal(o["occurrence_id"]) for o in family]
    if ords != sorted(set(ords)):
        return None, ("repin: the stored occurrences of this citation in "
                      f"footnote {t['footnote_number']} are not in document "
                      f"order ({', '.join(o['occurrence_id'] for o in family)})"
                      " — which copy each names cannot be told. Re-run "
                      "collect instead.")
    # each member's own string is a probe, for the reason reconciliation
    # unions its candidates: the tolerance is licensed by a comment in the
    # span, so a copy stored under a sibling's string is found by that
    # sibling's probe and by no other. Sorted into document order, which is
    # what the rank below indexes.
    live = sorted({s for o in family
                   for s in _live_spans(tex, masked,
                                        raw if o is t else o["citation_raw"],
                                        fn, style)})
    if not live:
        return None, ("repin: citation not found verbatim in the live "
                      "footnote — edit the tex first, or pass the exact "
                      "--citation")
    if len(live) != len(family):
        return None, (f"repin: footnote {t['footnote_number']} carries "
                      f"{len(live)} live cop(y/ies) of this citation against "
                      f"{len(family)} stored occurrence(s) "
                      f"({', '.join(o['occurrence_id'] for o in family)}) — "
                      "which copy is which cannot be told, so nothing is "
                      "re-pinned. Re-run collect instead.")
    a, b = live[family.index(t)]
    # the citation as the DOCUMENT carries it: a marker line inside the span
    # is blanked here, so it neither breaks the comparison below nor lends a
    # pincite of its own to the retire guard
    span = masked[a:b]
    if not _same_bare(style, span, raw, wtype, "page", span != tex[a:b]):
        # the copy this occurrence names differs from the stored citation in
        # more than the pincite (r2-11: a corrected start page is invisible to
        # both the context hash and the canonical form)
        return None, ("repin: citation not found verbatim in the live "
                      "footnote — edit the tex first, or pass the exact "
                      "--citation")
    pin = extract_pincite(style, span, work_type=wtype,
                          article_numbered=article_numbered)
    if retire and pin:
        return None, ("repin: citation not found verbatim in the live "
                      f"footnote — copy {family.index(t) + 1} in footnote "
                      f"{t['footnote_number']} still cites {pin}. Retiring is "
                      "the record of a pincite already edited OUT of the "
                      "manuscript; edit it out first.")
    return (a, b), ""


def cmd_repin(cfg: dict, occurrence: str, citation: str | None = None,
              key: str | None = None, headed: bool = False,
              retire: bool = False) -> int:
    """Re-pin ONE target after a sanctioned manual edit to its citation or
    surrounding prose. This is the only sanctioned targets.jsonl mutation:
    a single named row, never a regeneration. The live context is recomputed
    exactly as apply computes it, the (possibly new) citation must be found
    verbatim in the live footnote, and quotes.jsonl rows keyed to the old
    hash are re-keyed so located quotes survive the re-pin.

    `--key` additionally RE-BINDS the row to a different works.json key: the
    metadata-bleed remediation, where collect attributed a footnote's
    proposition to the wrong co-cited work and every folio afterwards was
    verified against the wrong article's expectations. Re-binding is a
    targets.jsonl edit for the same reason re-pinning is: the alternative
    is a collect re-run, which regenerates every row. The cite_key and the
    occurrence_id both move (the id is "<cite_key>#fn<N>", plus ".<n>" for a
    second occurrence of one work in one footnote — the suffix is carried
    across verbatim so a re-bound repeat keeps its instance), and the
    occurrence's quotes.jsonl rows move with it, since apply joins them on
    the id. It composes with --citation because the re-bound row almost
    always has to be re-pinned to the OTHER work's citation string in the
    same call, and that citation still has to be in the live footnote.

    Every re-bind refusal is loud and leaves every file untouched: a key
    absent from works.json (acquire downloads what works.json lists, so the
    row would be bound to something no stage will ever fetch), an
    occurrence_id already taken (two targets over one footnote span collide
    when apply edits the tex, which is the collision collect's own ".<n>"
    suffix exists to prevent), a quotes.jsonl row already keyed to the
    destination (two rows for one occurrence, of which apply uses the first,
    r1-m4), and a footnote where either key has a second occurrence
    (_same_footnote_siblings).

    What moves, moves together. targets.jsonl, quotes.jsonl and the
    pincites.json map Phase 6 turns into "Id. at N" are one commit
    (_commit_all): a map left under the old id is a page for an occurrence
    that no longer exists, and the re-bound occurrence would have none
    (r1-M4).
    """
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pincite_pass import context_hash, footnote_context, mask_tex_comments
    from short_form import extract_footnotes

    # before any of the three files is READ: _pdir closes a commit a crash
    # tore, so a rerun starts from a whole state (r2-M7)
    pdir = _pdir(cfg)
    style = cfg["citation_style"]
    tpath = pdir / "targets.jsonl"
    targets = _read_jsonl(tpath)
    hits = [t for t in targets if t["occurrence_id"] == occurrence]
    if not hits:
        print(f"repin: no target with occurrence_id {occurrence}")
        return 1
    if retire and (citation is not None or key is not None):
        print("repin: --retire composes with neither --citation nor --key — "
              "un-place first, then re-pin in a second call")
        return 1
    t = hits[0]
    qpath = pdir / "quotes.jsonl"
    qs = _read_jsonl(qpath) if _exists(qpath) else None
    pj_path = pdir / "pincites.json"
    pmap = _read_json(pj_path, None)
    new_occurrence = occurrence
    if key is not None:
        works = _read_json(pdir / "works.json", {})
        if key not in works:
            print(f"repin: no work {key!r} in works.json — re-binding to a key "
                  "nothing collected would leave the row unacquirable")
            return 1
        suffix = occurrence[len(t["cite_key"]):]
        if not occurrence.startswith(t["cite_key"]) or not suffix.startswith("#"):
            print(f"repin: occurrence_id {occurrence} does not start with its "
                  f"own cite_key {t['cite_key']!r} — refusing to guess where "
                  "the key ends and the footnote suffix begins")
            return 1
        new_occurrence = key + suffix
        # `o is not t`: re-binding to the key the row already carries is a
        # no-op rename, not a collision with itself
        if any(o["occurrence_id"] == new_occurrence for o in targets if o is not t):
            print(f"repin: {new_occurrence} is already a target — re-binding "
                  "would collide with an existing row")
            return 1
        siblings = _same_footnote_siblings(targets, t, key)
        # the suffix says this row is one of a numbered set, whether or not
        # the rest of that set is still in the file: carried across verbatim
        # onto a key that has a different count in this footnote it names an
        # instance nobody can check
        numbered = bool(re.fullmatch(r"#fn\d+\.\d+", suffix))
        if (siblings or numbered) and new_occurrence != occurrence:
            says = (", ".join(siblings) if siblings
                    else f"{occurrence} is itself a numbered occurrence")
            print(f"repin: footnote {t['footnote_number']} — {says}. "
                  "Re-binding one occurrence of a work cited more than once "
                  "in a single footnote changes what the others should be "
                  "numbered, and Phase 6 recomputes that number from the "
                  "manuscript rather than from targets.jsonl. Re-run collect "
                  "instead.")
            return 1
        if qs and any(q.get("occurrence_id") == new_occurrence for q in qs):
            print(f"repin: quotes.jsonl already carries a row for "
                  f"{new_occurrence} — moving this occurrence's quote onto it "
                  "would leave two rows for one occurrence, of which apply "
                  "uses the first")
            return 1
        if pmap is not None and new_occurrence in pmap:
            print(f"repin: pincites.json already carries a page for "
                  f"{new_occurrence} — it belongs to no target, and migrating "
                  "this occurrence's page onto it would overwrite it silently")
            return 1
    tex = Path(cfg["output_tex"]).read_text(encoding="utf-8")
    masked = mask_tex_comments(tex)
    footnotes = {fn.number: fn for fn in extract_footnotes(tex)}
    fn = footnotes.get(t["footnote_number"])
    if fn is None:
        print(f"repin: footnote {t['footnote_number']} not found in the tex")
        return 1
    # the type of the work the citation belongs to AFTER this call, which is
    # the destination key's whenever --key re-binds the row — and, on the
    # same record, whether its cite's page slot holds an article number,
    # which is what tells "103754, at 6" apart from the citation's own
    # apparatus when the pincite is read back out of the footnote
    wrec = _read_json(pdir / "works.json", {}).get(key or t["cite_key"], {})
    wtype = wrec.get("type", "article")
    art = _article_numbered(wrec, _read_json(
        _cache_root() / (key or t["cite_key"]) / "pages.json", {}))
    new_cit = citation if citation is not None else t["citation_raw"]
    if citation is not None:
        # citation_raw is the canonical, UN-PINCITED string, which is what
        # makes it comparable across this pass's own edits. A live pincited
        # form stored as it stands broke that: a later --retire accepted the
        # stored form, deleted the occurrence's quote and map entry, and left
        # the manuscript's pincite standing (r1-F5). strip_pincite is what
        # knows which numbers are the citation's own — the issue-paginated
        # form whose FIRST page is "at 115" included — so nothing here
        # second-guesses it. Every unit the work type can be pinpointed in is
        # tried, or a judgment's "at [14]" is stored as part of the citation
        # (r2-10) and the whole comparison this canonicalization exists for
        # stops working for cases.
        bare = _strip_pincite(style, new_cit, work_type=wtype)
        if bare != new_cit:
            print("repin: --citation carried a pincite; storing the canonical "
                  f"form ({new_cit!r} -> {bare!r})")
            new_cit = bare
    # WHICH live copy of the citation this occurrence is, comment-masked and
    # instance-ordinal-aware. The footnote may carry the PINCITED form —
    # apply's own insertion, recognized by canonical identity under the same
    # guards apply uses (r4-M3, r2-11) — but --retire never may: retiring is
    # the record of a pincite already edited out of the manuscript.
    live_span, why = _live_citation_span(tex, masked, fn, targets, t, new_cit,
                                         style, wtype, retire,
                                         article_numbered=art)
    if live_span is None:
        print(why)
        return 1
    new_ctx = footnote_context(masked, fn.start, fn.end, style)
    old_hash = t["context_hash"]
    new_hash = context_hash(new_cit, new_ctx)
    t["citation_raw"], t["context"], t["context_hash"] = new_cit, new_ctx, new_hash
    # the context hash covers the WHOLE footnote, so editing one citation
    # stales every sibling target in it. Refresh them here — repin is the
    # one sanctioned context edit — or the next apply reads them as "stale
    # target", skips them, and reconciliation withdraws their placed
    # pincites while the tex still carries them (live 2026-09-01: round-8
    # revisions in fn20/39/74 stranded 5 placed siblings).
    sib_rekey = {}
    for o in targets:
        if o is t or o["footnote_number"] != t["footnote_number"]:
            continue
        oh = context_hash(o["citation_raw"], new_ctx)
        if oh != o["context_hash"]:
            sib_rekey[(o["occurrence_id"], o["context_hash"])] = oh
            o["context"], o["context_hash"] = new_ctx, oh
    if key is not None:
        # assignment, not a rebuilt dict: the row keeps its field order, so an
        # untouched-rows byte diff stays readable
        t["cite_key"], t["occurrence_id"] = key, new_occurrence
    writes = [(tpath, "".join(json.dumps(r, ensure_ascii=False) + "\n"
                              for r in targets))]
    n_q = 0
    if retire and qs is not None:
        kept = [q for q in qs if q.get("occurrence_id") != occurrence]
        n_q = len(qs) - len(kept)
        qs = kept
    elif qs is not None:
        for q in qs:
            if q.get("occurrence_id") != occurrence:
                continue
            moved = False
            if q.get("context_hash") == old_hash:
                q["context_hash"] = new_hash
                moved = True
            if new_occurrence != occurrence:
                # apply joins quotes to targets on the id, so a re-bound row
                # whose quote stayed behind reads as an unlocated occurrence
                q["occurrence_id"] = new_occurrence
                moved = True
            n_q += moved
    n_s = 0
    if qs is not None:
        for q in qs:
            nh = sib_rekey.get((q.get("occurrence_id"), q.get("context_hash")))
            if nh is not None:
                q["context_hash"] = nh
                n_s += 1
        if n_q or n_s:
            writes.append((qpath, "".join(json.dumps(q, ensure_ascii=False) + "\n"
                                          for q in qs)))
    n_p, synced = 0, None
    if retire and pmap is not None and occurrence in pmap:
        # un-place: the page this pass published for the occurrence is
        # withdrawn with its quote, so a fresh locate/apply can redo both
        pmap.pop(occurrence)
        n_p = 1
    elif not retire and pmap is not None:
        if new_occurrence != occurrence and occurrence in pmap:
            # the page Phase 6 publishes for this occurrence moves with it:
            # left under the old id it is a page for an occurrence that no
            # longer exists, and the re-bound one would have none (r1-M4)
            pmap[new_occurrence] = pmap.pop(occurrence)
            n_p = 1
        # and it says what the MANUSCRIPT says. The live citation this call
        # resolved is the occurrence's own copy, so a pincite in it is the
        # page the footnote publishes; leaving the map on the page a previous
        # run wrote made repin report success over a contradiction Phase 6
        # then copied into every Id./supra form (r2-9). A citation carrying
        # no pincite says nothing about that page — withdrawing it is
        # --retire's job, and reconciliation's — and an occurrence with no
        # entry gets none here.
        live_pin = extract_pincite(style, masked[live_span[0]:live_span[1]],
                                   work_type=wtype, article_numbered=art)
        if live_pin and new_occurrence in pmap \
                and str(pmap[new_occurrence]) != str(live_pin):
            synced = (pmap[new_occurrence], live_pin)
            pmap[new_occurrence] = live_pin
    if n_p or synced:
        writes.append((pj_path, json.dumps(pmap, indent=2)))
    _commit_all(writes)
    if synced:
        print(f"repin {new_occurrence}: map entry synced to the pincite the "
              f"footnote carries ({synced[0]} -> {synced[1]})")
    rebound = "" if new_occurrence == occurrence else f" -> {new_occurrence}"
    if retire:
        rebound = " RETIRED"
    sib = f", {n_s} sibling hash(es) refreshed" if n_s else ""
    print(f"repin {occurrence}{rebound}: {old_hash} -> {new_hash}, "
          f"{n_q} quote row(s) re-keyed, {n_p} pincite map entr(y/ies) moved{sib}")
    return 0
