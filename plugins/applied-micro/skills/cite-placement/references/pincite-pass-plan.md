# Pincite Pass (Phase 5.5) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an optional Phase 5.5 to footnote mode that acquires each cited article's PDF, locates the passage supporting each placement, derives the printed page deterministically, and rewrites footnotes with style-correct pincites, carried through Phase 6 short forms.

**Architecture:** Deterministic Python scripts do collection, acquisition, page mapping, quote→page derivation, insertion, and reporting; the only LLM step is the locator (orchestrator-dispatched Opus subagents that return verbatim quotes, never page numbers). Per-work artifacts cache in `.claude-local`; per-target results append to JSONL so every stage is resume-safe.

**Tech Stack:** Python 3.14, PyMuPDF (`fitz`), Playwright (persistent Chromium profile for institutional EZproxy/LibKey/HeinOnline), stdlib `urllib` for OA APIs, pytest.

**Spec:** `references/pincite-pass-design.md` (same directory tree; read it first — trust policy, verified endpoints, and compliance posture live there).

## Global Constraints

- Skill dir (`[skill-dir]`) = `~/.claude/skills/cite-placement`. **Not a git repo** — there are no commit steps; each task ends with its tests passing.
- Run tests from the skill dir: `python -m pytest tests/<file> -v`.
- Cache root: `~/.claude-local\cite-placement\fulltext\<cite_key>\` (override env `CITE_PLACEMENT_CACHE_ROOT`). Never write per-work artifacts into Dropbox.
- Run artifacts live in `<output_parent>/placement/pincite/` (`works.json`, `targets.jsonl`, `acquisition.json`, `quotes.jsonl`, `pincite_report.md`).
- Credentials: env vars `CITE_PLACEMENT_PROXY_USER` / `CITE_PLACEMENT_PROXY_PASS` (User scope, already set). `CITE_PLACEMENT_PROXY_USER` doubles as the Unpaywall `email` parameter.
- Verified constants (spec): LibKey library id **0**; EZproxy prefix `https://ezproxy.example.edu/login?url=`; HeinOnline `OneBoxCitation?cit_string=`; Hein PDF endpoint `HOL/PDFsearchable?handle=<h>&collection=journals&section=<div>&print=section&sectioncount=1&ext=.pdf`.
- Throttle: proxied downloads run serially with a 4 s sleep between works (AUP posture — spec §Compliance). OA-API downloads are unthrottled.
- LLM locator subagents are dispatched by the orchestrator per the phase doc, `model: "opus"`, single-batch.
- Insertion policy: insert **every** pincite that survives the mechanical quote match; confidence is report metadata only. No quote match / no PDF / unverified page map → general cite + report row.
- Page ranges in `.tex` use `--` (en dash). Deferred (do NOT build now): Codex cross-check of the report, `.docx`, inline mode, books/cases.

---

### Task 1: Pincite formatter + style JSON blocks

**Files:**
- Create: `scripts/pincite/__init__.py` (empty)
- Create: `scripts/pincite/formatter.py`
- Modify: `references/styles/bluebook.json`, `oscola.json`, `chicago.json`, `mcgill.json`, `apa.json` (add one `"pincite"` block each)
- Test: `tests/test_pincite_formatter.py`

**Interfaces:**
- Produces: `format_pages(style_id: str, pages: list[int]) -> str`; `format_pincite(style_id: str, raw: str, pages_str: str) -> str | None` (None = no insertion point found); `extract_pincite(style_id: str, raw: str) -> str | None` (inverse; used by Task 6).
- Style JSON gains: `"pincite": {"id_suffix": str, "supra_suffix": str}` with `{pages}` placeholder.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_pincite_formatter.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.formatter import format_pages, format_pincite, extract_pincite

BB = "Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, 42 \\textsc{Duke L.J.}\\ 557 (1992)"
BB_PAREN = "Jeffrey N. Gordon, \\textit{The Rise}, 59 \\textsc{Stan.\\ L.\\ Rev.}\\ 1465 (2007) (tracing the history)"
OSC = "Louis Kaplow, 'Rules Versus Standards' (1992) 42 Duke LJ 557"
MCG = "Louis Kaplow, \"Rules Versus Standards\" (1992) 42:3 Duke LJ 557"
APA = "Kaplow, L. (1992). Rules versus standards: An economic analysis. \\textit{Duke Law Journal, 42}(3), 557--629."
CHI = "Louis Kaplow, \"Rules Versus Standards: An Economic Analysis,\" \\textit{Duke Law Journal} 42 (1992): 557"


def test_format_pages_single_and_ranges():
    assert format_pages("bluebook", [568]) == "568"
    assert format_pages("bluebook", [568, 569]) == "568--69"
    assert format_pages("bluebook", [599, 600, 601]) == "599--601"
    assert format_pages("bluebook", [1465, 1466]) == "1465--66"
    assert format_pages("apa", [568, 569]) == "568--569"  # APA: no eliding


def test_bluebook_insert_before_year():
    out = format_pincite("bluebook", BB, "568")
    assert out == "Louis Kaplow, \\textit{Rules Versus Standards: An Economic Analysis}, 42 \\textsc{Duke L.J.}\\ 557, 568 (1992)"


def test_bluebook_insert_with_trailing_parenthetical():
    out = format_pincite("bluebook", BB_PAREN, "1478")
    assert ", 59 \\textsc{Stan.\\ L.\\ Rev.}\\ 1465, 1478 (2007) (tracing" in out


def test_oscola_appends_after_last_number():
    assert format_pincite("oscola", OSC, "568").endswith("557, 568")


def test_mcgill_uses_at():
    assert format_pincite("mcgill", MCG, "568").endswith("557 at 568")


def test_apa_appends_after_range():
    assert format_pincite("apa", APA, "568").endswith("557--629, p. 568.")


def test_chicago_insert_no_year_parens_falls_back_to_last_number():
    assert format_pincite("chicago", CHI, "568").endswith("557, 568")


def test_no_insertion_point_returns_none():
    assert format_pincite("bluebook", "Louis Kaplow, \\textit{Some Book}", "12") is None


def test_extract_roundtrip_all_styles():
    for style, raw in [("bluebook", BB), ("oscola", OSC), ("mcgill", MCG), ("apa", APA), ("chicago", CHI)]:
        pincited = format_pincite(style, raw, "568")
        assert extract_pincite(style, pincited) == "568", style
        assert extract_pincite(style, raw) is None, style


def test_extract_roundtrip_range():
    pincited = format_pincite("bluebook", BB, "568--69")
    assert extract_pincite("bluebook", pincited) == "568--69"
```

- [ ] **Step 2: Run tests, verify they fail** — `python -m pytest tests/test_pincite_formatter.py -v` → collection error (`No module named 'pincite'`).

- [ ] **Step 3: Implement `scripts/pincite/formatter.py`**

```python
"""Style-aware pincite insertion into formatted citation strings.

The LLM never touches these strings: pages come from quote matching
(quotes.py) and the mechanics here are pure string surgery, unit-tested
per style. extract_pincite() is the exact inverse of format_pincite()
and is what Phase 6 uses to carry pages into Id./supra forms.
"""
import re

_YEAR_PAT = re.compile(r"(\d{1,4})(\s*\((?:18|19|20)\d{2}\))")
_NUM_PAT = re.compile(r"\d{1,4}")
_RANGE_PAT = re.compile(r"\d{1,4}(?:--|[-\u2013])\d{1,4}")
_PAGES = r"\d{1,4}(?:--\d{1,4})?"

# mode: where the pincite goes. sep: what joins it to the start page.
STYLE_RULES = {
    "bluebook": {"mode": "before_year", "sep": ", ", "elide": True},
    # chicago notes puts the volume before the (year) — "42 (1992): 557" —
    # so before_year would pincite the volume; the start page is the LAST number.
    "chicago": {"mode": "after_last_number", "sep": ", ", "elide": True},
    "oscola": {"mode": "after_last_number", "sep": ", ", "elide": True},
    "mcgill": {"mode": "after_last_number", "sep": " at ", "elide": True},
    "apa": {"mode": "after_range", "sep": ", p. ", "elide": False},
}


def _elide(a: int, b: int) -> str:
    sa, sb = str(a), str(b)
    if len(sa) == len(sb) and len(sa) > 2 and sa[:-2] == sb[:-2]:
        return f"{sa}--{sb[-2:]}"
    return f"{sa}--{sb}"


def format_pages(style_id: str, pages: list[int]) -> str:
    pages = sorted(set(pages))
    if len(pages) == 1:
        return str(pages[0])
    a, b = pages[0], pages[-1]
    if STYLE_RULES[style_id]["elide"]:
        return _elide(a, b)
    return f"{a}--{b}"


def _last(pattern: re.Pattern, raw: str) -> re.Match | None:
    m = None
    for m_ in pattern.finditer(raw):
        m = m_
    return m


def format_pincite(style_id: str, raw: str, pages_str: str) -> str | None:
    rule = STYLE_RULES[style_id]
    ins = rule["sep"] + pages_str
    if rule["mode"] == "before_year":
        m = _last(_YEAR_PAT, raw)
        if m:
            return raw[: m.end(1)] + ins + raw[m.end(1):]
        m = _last(_NUM_PAT, raw)  # e.g. Chicago cite ending ": 557"
        return raw[: m.end()] + ins + raw[m.end():] if m else None
    if rule["mode"] == "after_range":
        m = _last(_RANGE_PAT, raw)
        if not m:
            return None
        # keep terminal punctuation after the range (e.g. trailing period)
        return raw[: m.end()] + ins + raw[m.end():]
    m = _last(_NUM_PAT, raw)  # after_last_number
    return raw[: m.end()] + ins + raw[m.end():] if m else None


_EXTRACT = {
    "bluebook": re.compile(r"\d{1,4}, (" + _PAGES + r")(?=\s*\((?:18|19|20)\d{2}\))"),
    "chicago": re.compile(r"\d{1,4}, (" + _PAGES + r")\s*\.?\s*$"),
    "oscola": re.compile(r"\d{1,4}, (" + _PAGES + r")\s*\.?\s*$"),
    "mcgill": re.compile(r" at (" + _PAGES + r")\s*\.?\s*$"),
    "apa": re.compile(r", p\. (" + _PAGES + r")"),
}


def extract_pincite(style_id: str, raw: str) -> str | None:
    m = _last(_EXTRACT[style_id], raw)
    return m.group(1) if m else None
```

- [ ] **Step 4: Run tests to green** — `python -m pytest tests/test_pincite_formatter.py -v`. Fix regexes until all pass (the Chicago fallback and APA terminal-period tests are the likely iterations).

- [ ] **Step 5: Add the `pincite` block to each style JSON**

Append inside the top-level object of each of the five style JSONs (values differ per style):

```jsonc
// bluebook.json
"pincite": {"id_suffix": " at {pages}", "supra_suffix": ", at {pages}"}
// oscola.json
"pincite": {"id_suffix": " {pages}", "supra_suffix": " {pages}"}
// chicago.json
"pincite": {"id_suffix": ", {pages}", "supra_suffix": ", {pages}"}
// mcgill.json
"pincite": {"id_suffix": " at {pages}", "supra_suffix": " at {pages}"}
// apa.json
"pincite": {"id_suffix": ", p. {pages}", "supra_suffix": ", p. {pages}"}
```

Verify each file still parses: `python -c "import json,glob; [json.load(open(p, encoding='utf-8')) for p in glob.glob('references/styles/*.json')]"`.

---

### Task 2: Quote normalization and quote→page derivation

**Files:**
- Create: `scripts/pincite/quotes.py`
- Test: `tests/test_pincite_quotes.py`

**Interfaces:**
- Consumes: page dicts shaped `{"pdf_page": int, "printed_page": int, "text": str}` (Task 3 produces them).
- Produces: `normalize(s: str) -> str`; `find_quote(quote: str, pages: list[dict]) -> dict | None` returning `{"printed_pages": list[int], "pdf_pages": list[int], "multiple": bool}`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_pincite_quotes.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.quotes import find_quote, normalize

PAGES = [
    {"pdf_page": 1, "printed_page": 557, "text": "RULES  VERSUS  STANDARDS\nThe  choice  between  rules  and  standards  affects  costs  of  promulgation."},
    {"pdf_page": 2, "printed_page": 558, "text": "Advance  determination  of  the  appro- priate  speed  on  expressways  is  a  rule."},
    {"pdf_page": 3, "printed_page": 559, "text": "A  standard  that  one  not  drive  at  excessive  speed  defers  the  determination."},
]


def test_normalize_collapses_ocr_artifacts():
    assert normalize("appro- priate  speed") == "appropriate speed"
    assert normalize("\u201ccurly\u201d and \u2018quotes\u2019") == '"curly" and \'quotes\''


def test_find_quote_single_page():
    r = find_quote("the choice between rules and standards affects costs of promulgation", PAGES)
    assert r == {"printed_pages": [557], "pdf_pages": [1], "multiple": False}


def test_find_quote_dehyphenated():
    r = find_quote("advance determination of the appropriate speed on expressways", PAGES)
    assert r["printed_pages"] == [558]


def test_find_quote_spanning_pages():
    q = "is a rule. A standard that one not drive"
    r = find_quote(q, PAGES)
    assert r["printed_pages"] == [558, 559]


def test_find_quote_absent_returns_none():
    assert find_quote("this sentence does not appear anywhere in the article", PAGES) is None


def test_find_quote_too_short_returns_none():
    assert find_quote("a rule", PAGES) is None


def test_find_quote_multiple_flag():
    pages = PAGES + [{"pdf_page": 4, "printed_page": 560, "text": PAGES[0]["text"]}]
    r = find_quote("the choice between rules and standards affects costs of promulgation", pages)
    assert r["multiple"] is True and r["printed_pages"] == [557]
```

- [ ] **Step 2: Run tests, verify failure** — `python -m pytest tests/test_pincite_quotes.py -v`.

- [ ] **Step 3: Implement `scripts/pincite/quotes.py`**

```python
"""Verbatim-quote matching against page-mapped article text.

The locator LLM returns a quote; this module finds it and yields the
printed page(s). If the quote is not found verbatim (post-normalization),
there is no pincite — that is the anti-hallucination invariant.
"""
import re

MIN_QUOTE_CHARS = 20


def normalize(s: str) -> str:
    s = s.replace("\u00ad", "")
    s = re.sub(r"-\s+", "", s)  # OCR line-break hyphenation: "appro- priate"
    s = s.replace("\u2018", "'").replace("\u2019", "'")
    s = s.replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def find_quote(quote: str, pages: list[dict]) -> dict | None:
    nq = normalize(quote)
    if len(nq) < MIN_QUOTE_CHARS:
        return None
    texts = [normalize(p["text"]) for p in pages]
    bounds, pos = [], 0
    for t in texts:
        bounds.append((pos, pos + len(t)))
        pos += len(t) + 1  # the " " joiner
    joined = " ".join(texts)
    first = joined.find(nq)
    if first < 0:
        return None
    s, e = first, first + len(nq) - 1
    idxs = [i for i, (a, b) in enumerate(bounds) if not (e < a or s >= b)]
    return {
        "printed_pages": [pages[i]["printed_page"] for i in idxs],
        "pdf_pages": [pages[i]["pdf_page"] for i in idxs],
        "multiple": joined.find(nq, first + 1) >= 0,
    }
```

- [ ] **Step 4: Run tests to green** — `python -m pytest tests/test_pincite_quotes.py -v`.

---

### Task 3: Page map builder

**Files:**
- Create: `scripts/pincite/page_map.py`
- Test: `tests/test_pincite_pagemap.py`

**Interfaces:**
- Produces: `build_page_map(pdf_path: str, start_page: int | None, end_page: int | None) -> dict` shaped `{"verified": bool, "reason": str, "cover_pages": int, "start_page": int | None, "pages": [{"pdf_page", "printed_page", "text"}, ...], "no_text_pages": list[int]}`. `pages` covers only article pages (cover excluded); Tasks 5 and 8 consume this dict verbatim (persisted as `pages.json`).
- Requires `pymupdf` (`import fitz`) — already installed system-wide; also listed in Task 7's requirements file.

- [ ] **Step 1: Write the failing tests** (fixture PDFs generated in-test with fitz)

```python
# tests/test_pincite_pagemap.py
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.page_map import build_page_map


def make_pdf(path, pages, cover=False):
    """pages: list of (header_number_or_None, body_text)."""
    doc = fitz.open()
    if cover:
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 100), "Content downloaded from heinonline.com | support@heinonline.com")
    for num, body in pages:
        p = doc.new_page(width=612, height=720)
        if num is not None:
            p.insert_text((520, 40), str(num))  # header band
        p.insert_text((72, 40), "DUKE LAW JOURNAL")
        p.insert_text((72, 200), body)
    doc.save(str(path))


def test_clean_pdf_verified(tmp_path):
    pdf = tmp_path / "a.pdf"
    make_pdf(pdf, [(557 + i, f"body text page {i}") for i in range(5)])
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True and m["cover_pages"] == 0
    assert [p["printed_page"] for p in m["pages"]] == [557, 558, 559, 560, 561]


def test_cover_page_detected_and_offset(tmp_path):
    pdf = tmp_path / "b.pdf"
    make_pdf(pdf, [(557 + i, f"page {i}") for i in range(5)], cover=True)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True and m["cover_pages"] == 1
    assert m["pages"][0]["pdf_page"] == 1 and m["pages"][0]["printed_page"] == 557


def test_sparse_headers_still_verified_with_span(tmp_path):
    pdf = tmp_path / "c.pdf"
    rows = [(557, "p0")] + [(None, f"p{i}") for i in range(1, 4)] + [(561, "p4")]
    make_pdf(pdf, rows)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True  # span matches + >=1 anchor, 0 mismatches


def test_anchor_mismatch_unverifies(tmp_path):
    pdf = tmp_path / "d.pdf"
    rows = [(557, "p0"), (559, "p1"), (None, "p2"), (None, "p3"), (None, "p4")]  # off by one
    make_pdf(pdf, rows)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is False and "mismatch" in m["reason"]


def test_span_length_mismatch_unverifies(tmp_path):
    pdf = tmp_path / "e.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(4)])  # 4 pages, span says 5
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is False and "span" in m["reason"]


def test_no_start_page_unverified(tmp_path):
    pdf = tmp_path / "f.pdf"
    make_pdf(pdf, [(1, "p")])
    m = build_page_map(str(pdf), None, None)
    assert m["verified"] is False


def test_no_text_pages_flagged(tmp_path):
    pdf = tmp_path / "g.pdf"
    doc = fitz.open()
    doc.new_page()  # image-only page: no text at all
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 5, 5)
    assert m["no_text_pages"] == [0]
```

- [ ] **Step 2: Run tests, verify failure.**

- [ ] **Step 3: Implement `scripts/pincite/page_map.py`**

```python
"""Build and verify {pdf_page -> printed_page} for an acquired article PDF.

Verification signals (spec: spike-validated on 42 Duke L.J. 557):
  1. cover detection (HeinOnline/SSRN slip sheets) adjusts the offset;
  2. span length must equal end-start+1 when the end page is known;
  3. every detectable header/footer page number must match the offset
     model — one mismatch kills verification (an off-by-one pincite is
     worse than none). Sparse anchors are normal (Hein OCR drops most).
"""
import re

import fitz

_COVER_MARKERS = ("heinonline.com", "electronic copy available at", "ssrn.com/abstract")
MIN_TEXT_CHARS = 50


def _is_cover(text: str) -> bool:
    t = text.lower()
    return any(m in t for m in _COVER_MARKERS)


def _band_number(page, lo: int, hi: int) -> int | None:
    """Standalone number in the top/bottom bbox band within [lo, hi]."""
    h = page.rect.height
    for b in page.get_text("dict")["blocks"]:
        if "lines" not in b:
            continue
        y0, y1 = b["bbox"][1], b["bbox"][3]
        if y0 < 0.13 * h or y1 > 0.85 * h:
            txt = " ".join(s["text"] for l in b["lines"] for s in l["spans"])
            for m in re.finditer(r"(?<![\d:.])(\d{1,4})(?![\d:.])", txt):
                n = int(m.group(1))
                if lo <= n <= hi:
                    return n
    return None


def build_page_map(pdf_path: str, start_page: int | None, end_page: int | None) -> dict:
    doc = fitz.open(pdf_path)
    texts = [doc[i].get_text() for i in range(doc.page_count)]
    cover = 0
    while cover < len(texts) and _is_cover(texts[cover]):
        cover += 1
    n = doc.page_count - cover
    pages = []
    no_text = [i for i, t in enumerate(texts) if len(t.strip()) < MIN_TEXT_CHARS and not (i < cover)]
    if start_page is None:
        return {"verified": False, "reason": "no start-page metadata", "cover_pages": cover,
                "start_page": None, "pages": [], "no_text_pages": no_text}
    ok = mismatch = 0
    for i in range(cover, doc.page_count):
        expected = start_page + (i - cover)
        found = _band_number(doc[i], start_page, start_page + n + 5)
        if found is None:
            continue
        if found == expected:
            ok += 1
        else:
            mismatch += 1
    span_ok = end_page is None or n == end_page - start_page + 1
    reasons = []
    if mismatch:
        reasons.append(f"{mismatch} header anchor mismatch(es)")
    if not span_ok:
        reasons.append(f"span length {n} != {end_page - start_page + 1} from metadata")
    # verified: zero mismatches AND (span confirmed with >=1 anchor, or >=3 anchors alone)
    verified = mismatch == 0 and ((span_ok and end_page is not None and ok >= 1) or ok >= 3)
    if not verified and not reasons:
        reasons.append(f"insufficient anchors (found {ok}, end page {'known' if end_page else 'unknown'})")
    for i in range(cover, doc.page_count):
        pages.append({"pdf_page": i, "printed_page": start_page + (i - cover), "text": texts[i]})
    return {"verified": verified, "reason": "; ".join(reasons) or "ok", "cover_pages": cover,
            "start_page": start_page, "pages": pages, "no_text_pages": no_text}
```

- [ ] **Step 4: Run tests to green** — `python -m pytest tests/test_pincite_pagemap.py -v`. Expect band-detection tuning (fitz `insert_text` y-coords vs the 13%/85% bands) as the iteration point; adjust the fixture coordinates, not the bands.

- [ ] **Step 5: Regression-check against the real spike PDF if present** — if `%TEMP%`-scratchpad `kaplow.pdf` still exists, run `build_page_map(<path>, 557, 629)` in a REPL and confirm `verified: True, cover_pages: 1`. Skip silently if the file is gone.

---

### Task 4: `collect` — enumerate pincite targets from the placed manuscript

**Files:**
- Create: `scripts/pincite_pass.py` (driver CLI; this task implements `collect` only — later tasks add subcommands to the same file)
- Test: `tests/test_pincite_collect.py`

**Interfaces:**
- Consumes: `run_config.json` (footnotes shape + new keys `pincites`, `pdf_folder`), `citations.json` records (fields: `cite_key`, `title`, `authors`, `year`, `journal`, `doi`, `url`), the placed output `.tex`; reuses `extract_footnotes` and `split_citations` from `scripts/short_form.py`.
- Produces: `placement/pincite/works.json` — `{cite_key: {"title", "authors", "year", "journal", "doi", "legal_cite", "start_page": null, "end_page": null}}`; `placement/pincite/targets.jsonl` — one JSON object per line: `{"occurrence_id": "<cite_key>#fn<footnote_number>", "cite_key", "footnote_number", "citation_raw", "context"}`.
- Produces (module-level, reused by Task 5): `norm_title(s) -> str`, `strip_footnote_bodies(tex) -> str`, `load_cfg(path) -> dict`, `pincite_dir(cfg) -> Path`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pincite_collect.py
import json
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]

TEX = r"""
\documentclass{article}
\begin{document}
Rules are costly to promulgate.\footnote{%CITE-PLACED
\textit{See} Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992).}

Standards defer content to adjudication.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557 (1992); Frank Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984).}
\end{document}
"""

CITATIONS = [
    {"cite_key": "kaplow1992rules", "title": "Rules Versus Standards: An Economic Analysis",
     "authors": "Louis Kaplow", "year": "1992", "journal": "Duke Law Journal",
     "doi": "10.2307/1372840"},
    {"cite_key": "easterbrook1984limits", "title": "The Limits of Antitrust",
     "authors": "Frank Easterbrook", "year": "1984", "journal": "Texas Law Review", "doi": ""},
]


def run_collect(tmp_path):
    out_tex = tmp_path / "ms_cited.tex"
    out_tex.write_text(TEX, encoding="utf-8")
    pdir = tmp_path / "placement"
    pdir.mkdir()
    (pdir / "citations.json").write_text(json.dumps(CITATIONS), encoding="utf-8")
    cfg = {"pipeline": "footnotes", "input_format": "tex", "output_tex": str(out_tex),
           "citation_style": "bluebook", "pincites": True, "pdf_folder": None,
           "input_tex": str(out_tex), "input_xlsx": "x.xlsx", "project_folder": None,
           "replan": False, "auto_approve": True, "citation_mode": "selective",
           "verify_citations": False}
    (pdir / "run_config.json").write_text(json.dumps(cfg), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SKILL / "scripts" / "pincite_pass.py"),
                        "collect", "--config", str(pdir / "run_config.json")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return pdir / "pincite"


def test_collect_targets_and_works(tmp_path):
    pdir = run_collect(tmp_path)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    assert set(works) == {"kaplow1992rules", "easterbrook1984limits"}
    assert works["kaplow1992rules"]["doi"] == "10.2307/1372840"
    assert works["kaplow1992rules"]["legal_cite"] == "42 Duke L.J. 557"
    rows = [json.loads(l) for l in (pdir / "targets.jsonl").read_text(encoding="utf-8").splitlines()]
    ids = {r["occurrence_id"] for r in rows}
    assert ids == {"kaplow1992rules#fn1", "kaplow1992rules#fn2", "easterbrook1984limits#fn2"}
    k1 = next(r for r in rows if r["occurrence_id"] == "kaplow1992rules#fn1")
    assert "42 \\textsc{Duke L.J.}" in k1["citation_raw"]
    assert "costly to promulgate" in k1["context"]
    assert "\\footnote" not in k1["context"]


def test_collect_idempotent(tmp_path):
    pdir = run_collect(tmp_path)
    before = (pdir / "targets.jsonl").read_text(encoding="utf-8")
    # second run overwrites deterministically, no duplicates
    run_collect(tmp_path)
    assert (pdir / "targets.jsonl").read_text(encoding="utf-8") == before
```

- [ ] **Step 2: Run test, verify failure** (no `pincite_pass.py`).

- [ ] **Step 3: Implement `scripts/pincite_pass.py` with `collect`**

```python
#!/usr/bin/env python3
"""Phase 5.5 pincite pass driver.

Subcommands (each resume-safe, all driven off placement/run_config.json):
  collect  -> works.json + targets.jsonl   (deterministic, no network)
  acquire  -> acquisition.json + cached PDFs  (Task 8)
  extract  -> per-work pages.json in the cache (Task 8)
  apply    -> pincited .tex + pincite_report.md (Task 5)
The LLM locator step between extract and apply is orchestrator-driven;
see references/phase-details-footnotes.md Phase 5.5.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from short_form import extract_footnotes, find_brace_content, split_citations  # noqa: E402

CACHE_ROOT = Path(os.environ.get("CITE_PLACEMENT_CACHE_ROOT",
                                 r"~/.claude-local\cite-placement")) / "fulltext"


def load_cfg(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pincite_dir(cfg: dict) -> Path:
    d = Path(cfg["output_tex"]).resolve().parent / "placement" / "pincite"
    d.mkdir(parents=True, exist_ok=True)
    return d


def norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def strip_footnote_bodies(tex: str) -> str:
    out, i = [], 0
    while True:
        j = tex.find("\\footnote{", i)
        if j < 0:
            out.append(tex[i:])
            break
        out.append(tex[i:j])
        r = find_brace_content(tex, j + len("\\footnote"))
        i = r[1] if r else j + len("\\footnote{")
    return "".join(out)


_LEGAL_CITE = re.compile(r"(\d{1,4})\s+\\textsc\{([^}]+)\}\\?\s+(\d{1,4})")


def extract_legal_cite(raw: str) -> str | None:
    m = _LEGAL_CITE.search(raw)
    if not m:
        return None
    abbrev = re.sub(r"\\.\s*", " ", m.group(2))          # "Duke L.J." from "Duke L.J."/"Stan.\ L.\ Rev."
    abbrev = re.sub(r"\s+", " ", abbrev.replace("\\", "")).strip()
    return f"{m.group(1)} {abbrev} {m.group(3)}"


def cmd_collect(cfg: dict) -> int:
    pdir = pincite_dir(cfg)
    placement = pdir.parent
    citations = json.loads((placement / "citations.json").read_text(encoding="utf-8"))
    tex = Path(cfg["output_tex"]).read_text(encoding="utf-8")
    footnotes = extract_footnotes(tex)

    works, targets = {}, []
    for rec in citations:
        key, title = rec["cite_key"], rec.get("title", "")
        if len(norm_title(title)) < 15:
            continue  # too short to match safely; reported implicitly (no targets)
        works[key] = {"title": title, "authors": rec.get("authors", ""),
                      "year": rec.get("year", ""), "journal": rec.get("journal", ""),
                      "doi": (rec.get("doi") or "").strip() or None,
                      "legal_cite": None, "start_page": None, "end_page": None}
    for fn in footnotes:
        content_norm = norm_title(fn.content)
        for key, w in works.items():
            if norm_title(w["title"]) not in content_norm:
                continue
            raw = next((c for c in split_citations(fn.content)
                        if norm_title(w["title"]) in norm_title(c)), None)
            if raw is None:
                continue
            if w["legal_cite"] is None:
                w["legal_cite"] = extract_legal_cite(raw)
            pre = strip_footnote_bodies(tex[: fn.start])[-1500:]
            paras = [p for p in pre.split("\n\n") if p.strip()]
            context = "\n\n".join(paras[-2:])[-1200:]
            targets.append({"occurrence_id": f"{key}#fn{fn.number}", "cite_key": key,
                            "footnote_number": fn.number, "citation_raw": raw.strip(),
                            "context": context})

    (pdir / "works.json").write_text(json.dumps(works, indent=2, ensure_ascii=False),
                                     encoding="utf-8")
    with open(pdir / "targets.jsonl", "w", encoding="utf-8") as f:
        for t in targets:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    print(f"collect: {len(works)} works, {len(targets)} targets -> {pdir}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["collect", "acquire", "extract", "apply"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--headed", action="store_true", help="acquire: open a visible browser for login/MFA")
    args = ap.parse_args()
    cfg = load_cfg(args.config)
    if args.command == "collect":
        return cmd_collect(cfg)
    from pincite import stages  # Tasks 5 and 8 fill these in
    return {"acquire": stages.cmd_acquire, "extract": stages.cmd_extract,
            "apply": stages.cmd_apply}[args.command](cfg, headed=args.headed)


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run tests to green** — `python -m pytest tests/test_pincite_collect.py -v`. Likely iterations: `split_citations` boundary behavior on the two-citation footnote and the `_LEGAL_CITE` regex against `\textsc{Duke L.J.}\ 557` (check `extract_footnotes`' exact `content` — marker stripped — before debugging blind).

- [ ] **Step 5: Confirm the other pincite tests still pass** — `python -m pytest tests/test_pincite_formatter.py tests/test_pincite_quotes.py -v`.

---

### Task 5: `apply` — derive pages, rewrite footnotes, write the report

**Files:**
- Create: `scripts/pincite/stages.py` (this task implements `cmd_apply`; Task 8 adds `cmd_acquire`/`cmd_extract` to the same file — define all three names now, with the two acquisition ones raising `NotImplementedError` until Task 8)
- Test: `tests/test_pincite_apply.py`

**Interfaces:**
- Consumes: `targets.jsonl`, `works.json` (Task 4); per-work `pages.json` at `CACHE_ROOT/<cite_key>/pages.json` (Task 3's dict, persisted by Task 8's `extract` — tests fabricate it); `quotes.jsonl` rows `{"occurrence_id": str, "quote": str | null, "confidence": "high"|"medium"|"low", "rationale": str}` (written by locator subagents); `format_pincite`/`format_pages` (Task 1); `find_quote` (Task 2).
- Produces: `cmd_apply(cfg: dict, headed: bool = False) -> int` — rewrites `cfg["output_tex"]` in place and writes `placement/pincite/pincite_report.md`. Report actions: `inserted`, `no-quote`, `quote-not-found`, `no-pdf`, `page-map-unverified`, `no-locator-result`, `format-failed`, `citation-drifted`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pincite_apply.py
import json
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from test_pincite_collect import CITATIONS, TEX, run_collect  # reuse fixture builders

PAGES_KAPLOW = {
    "verified": True, "reason": "ok", "cover_pages": 1, "start_page": 557, "no_text_pages": [],
    "pages": [
        {"pdf_page": 1, "printed_page": 557, "text": "Rules are promulgated in advance of conduct."},
        {"pdf_page": 12, "printed_page": 568, "text": "The choice between rules and standards affects the cost of promulgation borne ex ante."},
    ],
}


def test_apply_inserts_and_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "heinonline", "pdf": str(wdir / "article.pdf"), "reason": None},
        "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "no DOI, no OA hit"},
    }), encoding="utf-8")
    quotes = [
        {"occurrence_id": "kaplow1992rules#fn1",
         "quote": "The choice between rules and standards affects the cost of promulgation borne ex ante.",
         "confidence": "high", "rationale": "directly states promulgation cost"},
        {"occurrence_id": "kaplow1992rules#fn2", "quote": None,
         "confidence": "low", "rationale": "no single passage; cited for whole framework"},
    ]
    (pdir / "quotes.jsonl").write_text(
        "\n".join(json.dumps(q) for q in quotes) + "\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SKILL / "scripts" / "pincite_pass.py"),
                        "apply", "--config", str(pdir.parent / "run_config.json")],
                       capture_output=True, text=True,
                       env={**__import__("os").environ,
                            "CITE_PLACEMENT_CACHE_ROOT": str(tmp_path / "cache")})
    assert r.returncode == 0, r.stderr
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, 568 (1992)" in tex          # fn1 pincited
    assert tex.count("557, 568") == 1        # fn2's Kaplow cite untouched
    report = (pdir / "pincite_report.md").read_text(encoding="utf-8")
    assert "inserted" in report and "no-quote" in report and "no-pdf" in report
    assert "borne ex ante" in report          # quote evidence present
    assert "568" in report


def test_apply_quote_not_found_leaves_general_cite(tmp_path, monkeypatch):
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    pdir = run_collect(tmp_path)
    wdir = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    wdir.mkdir(parents=True)
    (wdir / "pages.json").write_text(json.dumps(PAGES_KAPLOW), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps(
        {"kaplow1992rules": {"status": "heinonline", "pdf": "x", "reason": None},
         "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "n/a"}}),
        encoding="utf-8")
    (pdir / "quotes.jsonl").write_text(json.dumps(
        {"occurrence_id": "kaplow1992rules#fn1",
         "quote": "this fabricated sentence is nowhere in the article at all",
         "confidence": "high", "rationale": "x"}) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, str(SKILL / "scripts" / "pincite_pass.py"),
                    "apply", "--config", str(pdir.parent / "run_config.json")],
                   capture_output=True, text=True,
                   env={**__import__("os").environ,
                        "CITE_PLACEMENT_CACHE_ROOT": str(tmp_path / "cache")})
    tex = (tmp_path / "ms_cited.tex").read_text(encoding="utf-8")
    assert "557, " not in tex  # nothing inserted
    assert "quote-not-found" in (pdir / "pincite_report.md").read_text(encoding="utf-8")
```

- [ ] **Step 2: Run test, verify failure.**

- [ ] **Step 3: Implement `cmd_apply` in `scripts/pincite/stages.py`**

```python
"""acquire / extract / apply stages of the pincite pass (Phase 5.5)."""
import json
from pathlib import Path

from pincite.formatter import format_pages, format_pincite
from pincite.quotes import find_quote


def _pdir(cfg):
    from pincite_pass import pincite_dir
    return pincite_dir(cfg)


def _cache_root():
    from pincite_pass import CACHE_ROOT
    return CACHE_ROOT


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def cmd_acquire(cfg: dict, headed: bool = False) -> int:
    raise NotImplementedError("Task 8")


def cmd_extract(cfg: dict, headed: bool = False) -> int:
    raise NotImplementedError("Task 8")


def cmd_apply(cfg: dict, headed: bool = False) -> int:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from short_form import extract_footnotes

    pdir = _pdir(cfg)
    style = cfg["citation_style"]
    targets = _read_jsonl(pdir / "targets.jsonl")
    quotes = {q["occurrence_id"]: q for q in _read_jsonl(pdir / "quotes.jsonl")}
    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    page_maps: dict[str, dict] = {}

    tex_path = Path(cfg["output_tex"])
    tex = tex_path.read_text(encoding="utf-8")
    footnotes = {fn.number: fn for fn in extract_footnotes(tex)}
    rows, edits = [], []

    for t in targets:
        oid, key = t["occurrence_id"], t["cite_key"]
        row = {"occurrence_id": oid, "footnote": t["footnote_number"], "cite_key": key,
               "action": None, "pages": None, "confidence": None, "quote": None, "reason": None}
        a = acq.get(key, {"status": "unacquired", "reason": "not in acquisition.json"})
        if a["status"] == "unacquired":
            row.update(action="no-pdf", reason=a.get("reason"))
            rows.append(row); continue
        if key not in page_maps:
            pj = _cache_root() / key / "pages.json"
            page_maps[key] = (json.loads(pj.read_text(encoding="utf-8"))
                              if pj.exists() else {"verified": False, "reason": "pages.json missing", "pages": []})
        pm = page_maps[key]
        if not pm["verified"]:
            row.update(action="page-map-unverified", reason=pm["reason"])
            rows.append(row); continue
        q = quotes.get(oid)
        if q is None:
            row.update(action="no-locator-result")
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
        pages_str = format_pages(style, hit["printed_pages"])
        new_raw = format_pincite(style, t["citation_raw"], pages_str)
        if new_raw is None:
            row.update(action="format-failed", pages=pages_str,
                       reason="no insertion point in citation string")
            rows.append(row); continue
        fn = footnotes.get(t["footnote_number"])
        idx = tex.find(t["citation_raw"], fn.start, fn.end) if fn else -1
        if idx < 0:
            row.update(action="citation-drifted", pages=pages_str,
                       reason="citation text not found in its footnote")
            rows.append(row); continue
        edits.append((idx, idx + len(t["citation_raw"]), new_raw))
        note = " [multiple matches — first used]" if hit["multiple"] else ""
        row.update(action="inserted", pages=pages_str,
                   reason=(q.get("rationale") or "") + note)
        rows.append(row)

    for s, e, repl in sorted(edits, key=lambda x: -x[0]):
        tex = tex[:s] + repl + tex[e:]
    tex_path.write_text(tex, encoding="utf-8")

    lines = ["# Pincite Report", "",
             f"{sum(r['action'] == 'inserted' for r in rows)} inserted / {len(rows)} targets.",
             "Review every row — pages were derived mechanically from the quoted passage,",
             "but whether the passage supports the proposition is the locator's judgment.", ""]
    for r in sorted(rows, key=lambda r: r["footnote"]):
        lines.append(f"## fn {r['footnote']} — `{r['cite_key']}` — **{r['action']}**"
                     + (f" at {r['pages']}" if r["pages"] else ""))
        if r["confidence"]:
            lines.append(f"- confidence: {r['confidence']}")
        if r["quote"]:
            lines.append(f"- quote: \u201c{r['quote'][:300]}\u201d")
        if r["reason"]:
            lines.append(f"- note: {r['reason']}")
        lines.append("")
    (pdir / "pincite_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"apply: {sum(r['action'] == 'inserted' for r in rows)}/{len(rows)} pincites inserted; "
          f"report -> {pdir / 'pincite_report.md'}")
    return 0
```

- [ ] **Step 4: Run tests to green** — `python -m pytest tests/test_pincite_apply.py -v`, then the full pincite suite: `python -m pytest tests/test_pincite_formatter.py tests/test_pincite_quotes.py tests/test_pincite_pagemap.py tests/test_pincite_collect.py tests/test_pincite_apply.py -v`.

---

### Task 6: Phase 6 carry-through — pincites in Id./supra

**Files:**
- Modify: `scripts/short_form.py` (the replacement-string composition inside `process()`, plus a small helper; read `process()` fully first — it spans lines ~670–975)
- Test: `tests/test_short_form_pincites.py`

**Interfaces:**
- Consumes: `extract_pincite(style_id, raw)` from Task 1; style JSON `"pincite"` blocks from Task 1 (defaults below when absent).
- Produces: behavior only — repeat citations whose raw carries a pincite render as `\textit{Id.} at 570` / `supra note 1, at 570` etc.; a repeat at the **same** pages as the immediately preceding citation renders bare `\textit{Id.}`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_short_form_pincites.py
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]

TEX = r"""
\documentclass{article}
\begin{document}
A.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 568 (1992).}
B.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 570 (1992).}
C.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 570 (1992).}
D.\footnote{%CITE-PLACED
Frank Easterbrook, \textit{The Limits of Antitrust}, 63 \textsc{Tex.\ L.\ Rev.}\ 1 (1984).}
E.\footnote{%CITE-PLACED
Louis Kaplow, \textit{Rules Versus Standards: An Economic Analysis}, 42 \textsc{Duke L.J.}\ 557, 601 (1992).}
\end{document}
"""


def test_bluebook_short_forms_carry_pincites(tmp_path):
    src = tmp_path / "ms.tex"
    src.write_text(TEX, encoding="utf-8")
    r = subprocess.run([sys.executable, str(SKILL / "scripts" / "short_form.py"),
                        "--input", str(src), "--output", str(src),
                        "--style", "bluebook", "--skill-dir", str(SKILL)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = src.read_text(encoding="utf-8")
    # fn2: same work, immediately preceding, DIFFERENT page -> Id. at 570
    assert "\\textit{Id.} at 570" in out
    # fn3: same work, same page as fn2 -> bare Id.
    assert out.count("\\textit{Id.} at 570") == 1
    # fn5: non-adjacent repeat with its own pincite -> supra ... , at 601
    assert "supra} note 1, at 601" in out
    # first occurrence keeps its full pincited citation
    assert "557, 568 (1992)" in out
```

- [ ] **Step 2: Run test, verify failure** — current `short_form.py` emits bare `Id.`/`supra note 1` (pincites in raws are simply carried inside full citations, dropped from short forms).

- [ ] **Step 3: Implement the carry-through**

In `scripts/short_form.py`:

(a) Import the formatter near the top (after existing imports):

```python
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pincite.formatter import extract_pincite
```

(b) Add module-level defaults and a helper:

```python
_DEFAULT_PINCITE = {"id_suffix": " at {pages}", "supra_suffix": ", at {pages}"}


def pincite_suffix(style: StyleConfig, raw: str, kind: str) -> str:
    """kind: 'id' or 'supra'. Returns '' when the raw has no pincite."""
    try:
        pages = extract_pincite(style.style_id, raw)
    except KeyError:
        return ""
    if not pages:
        return ""
    tmpl = getattr(style, "pincite", _DEFAULT_PINCITE).get(f"{kind}_suffix",
                                                           _DEFAULT_PINCITE[f"{kind}_suffix"])
    return tmpl.format(pages=pages)
```

(c) In `load_style()`, read the JSON's `"pincite"` block onto the config (add a `pincite: dict` field to `StyleConfig` defaulting to `_DEFAULT_PINCITE`).

(d) In `process()`, at the two composition points (read the function to locate them precisely):
  - where the **ibid** replacement (`short_forms["ibid_term"]`) is chosen: compare `extract_pincite(style.style_id, current.raw)` with the same for the immediately preceding citation; if equal (both None counts as equal) emit the bare ibid term, else emit `ibid_term + pincite_suffix(style, current.raw, "id")`.
  - where the **supra** template is filled: append `pincite_suffix(style, current.raw, "supra")` to the rendered supra string (before merge separators/end punctuation are applied).

(e) Do not change `_save_footnote_registry` — the registry's `full_citation_text` is the first occurrence's raw, which legitimately keeps its own pincite; `reorder_crossrefs.py` reverses to that full form and re-runs this same logic.

- [ ] **Step 4: Run tests to green** — `python -m pytest tests/test_short_form_pincites.py -v`.

- [ ] **Step 5: Run the existing short-form suite to catch regressions** — `python -m pytest tests/test_short_form_styles.py tests/test_merge_styles.py -v`. Pincite-free raws must produce byte-identical output to before the change (the helper returns `""` for them).

---

### Task 7: Proxy browser session

**Files:**
- Create: `scripts/pincite/proxy_session.py`
- Create: `requirements-pincite.txt`
- Test: selftest only (`python scripts/pincite/proxy_session.py --selftest` — no network, no creds needed); real login is exercised in Task 11.

**Interfaces:**
- Produces: `class ProxySession` — `start(headed: bool = False)`, `goto_and_settle(url: str, wait_s: float = 4.0) -> object` (returns the Playwright page after driving any login chain), `fetch_pdf(url: str) -> bytes | None` (None unless response is a PDF), `evaluate(js: str)`, `close()`; exception `MfaRequired`.
- Env: `CITE_PLACEMENT_PROXY_USER`, `CITE_PLACEMENT_PROXY_PASS`. Profile dir: `<CACHE_ROOT parent>/browser-profile`.

- [ ] **Step 1: Write `requirements-pincite.txt`**

```
pymupdf>=1.24
playwright>=1.45
```

Install: `pip install -r requirements-pincite.txt && python -m playwright install chromium`.

- [ ] **Step 2: Implement `scripts/pincite/proxy_session.py`**

```python
"""Authenticated institutional EZproxy browser session (persistent Chromium profile).

Login chain (spike-verified 2026-08-30, spec 'Spike-verified constants'):
proxy AUP page ('Staff Login') -> login.microsoftonline.com (email) ->
adfs.example.edu ADFS (password) -> 'Stay signed in?' Yes. No MFA fired on
the spike run; if one ever does, MfaRequired tells the caller to rerun
with --headed so the author can approve it once (profile persists after).
"""
import os
import time
from pathlib import Path

PROFILE_DIR = Path(os.environ.get("CITE_PLACEMENT_CACHE_ROOT",
                                  r"~/.claude-local\cite-placement")) / "browser-profile"
LOGIN_HOSTS = ("ezproxy.example.edu/login", "login.microsoftonline.com", "adfs.example.edu")


class MfaRequired(RuntimeError):
    pass


class ProxySession:
    def __init__(self):
        self._pw = self.context = self.page = None

    def start(self, headed: bool = False):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self.context = self._pw.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=not headed, accept_downloads=True)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self

    def _on_login(self) -> bool:
        return any(h in self.page.url for h in LOGIN_HOSTS)

    def _drive_login(self, timeout_s: float = 90.0):
        user = os.environ.get("CITE_PLACEMENT_PROXY_USER")
        pw = os.environ.get("CITE_PLACEMENT_PROXY_PASS")
        if not (user and pw):
            raise RuntimeError("CITE_PLACEMENT_PROXY_USER / CITE_PLACEMENT_PROXY_PASS env vars not set")
        deadline = time.time() + timeout_s
        while self._on_login():
            if time.time() > deadline:
                raise MfaRequired(f"login did not complete; stuck at {self.page.url} "
                                  "(possible MFA) — rerun acquire with --headed")
            url = self.page.url
            try:
                if "ezproxy.example.edu/login" in url:
                    self.page.get_by_role("button", name="Staff Login").click(timeout=8000)
                elif "login.microsoftonline.com" in url:
                    box = self.page.get_by_role("textbox").first
                    if box.is_visible(timeout=4000) and not box.input_value():
                        box.fill(user)
                        self.page.keyboard.press("Enter")
                    yes = self.page.get_by_role("button", name="Yes")
                    if yes.is_visible(timeout=2000):  # "Stay signed in?"
                        try:
                            self.page.get_by_role("checkbox").first.check(timeout=1500)
                        except Exception:
                            pass
                        yes.click()
                elif "adfs.example.edu" in url:
                    self.page.get_by_role("textbox", name="Password").fill(pw, timeout=8000)
                    self.page.keyboard.press("Enter")
            except Exception:
                pass  # page mid-transition; loop re-reads the URL
            time.sleep(2.0)

    def goto_and_settle(self, url: str, wait_s: float = 4.0):
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(wait_s)  # SPA render (LibKey) / redirect settle
        if self._on_login():
            self._drive_login()
            time.sleep(wait_s)
        return self.page

    def fetch_pdf(self, url: str) -> bytes | None:
        r = self.context.request.get(url, timeout=120000)
        body = r.body()
        if r.ok and body[:5] == b"%PDF-":
            return body
        return None

    def evaluate(self, js: str):
        return self.page.evaluate(js)

    def close(self):
        try:
            if self.context:
                self.context.close()
        finally:
            if self._pw:
                self._pw.stop()


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        assert os.environ.get("CITE_PLACEMENT_PROXY_USER"), "CITE_PLACEMENT_PROXY_USER not set"
        assert os.environ.get("CITE_PLACEMENT_PROXY_PASS"), "CITE_PLACEMENT_PROXY_PASS not set"
        s = ProxySession().start(headed=False)
        s.page.goto("about:blank")
        s.close()
        print("proxy_session selftest OK (browser launches, creds present)")
```

- [ ] **Step 3: Run the selftest** — `python scripts/pincite/proxy_session.py --selftest` → `proxy_session selftest OK`. (If Playwright's browser is missing it will name the install command; run it.)

---

### Task 8: Acquisition cascade + `acquire` / `extract` subcommands

**Files:**
- Create: `scripts/pincite/acquire.py`
- Modify: `scripts/pincite/stages.py` (replace the two `NotImplementedError` stubs)
- Test: `tests/test_pincite_acquire.py` (OA resolvers + cascade order, network monkeypatched; browser routes are Task 11's live check)

**Interfaces:**
- Consumes: `works.json` (Task 4), `ProxySession` (Task 7), `build_page_map` (Task 3), config keys `pdf_folder`.
- Produces in `acquire.py`: `http_json(url: str) -> dict | None`; `resolve_oa(doi: str, email: str) -> str | None`; `crossref_pages(doi: str) -> tuple[int | None, int | None]`; `download_pdf(url: str) -> bytes | None`; `acquire_work(key: str, work: dict, cfg: dict, session) -> dict` returning `{"status": "cached|manual|oa|libkey|heinonline|unacquired", "pdf": str | None, "reason": str | None}`; `LIBKEY_URL = "https://libkey.io/libraries/0/{doi}"`; `PROXY_PREFIX = "https://ezproxy.example.edu/login?url="`.
- Produces in `stages.py`: working `cmd_acquire` (writes `acquisition.json` + `CACHE_ROOT/<key>/article.pdf`, enriches `works.json` with `start_page`/`end_page`) and `cmd_extract` (writes `CACHE_ROOT/<key>/pages.json`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_pincite_acquire.py
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite import acquire


def test_crossref_pages_parses_range(monkeypatch):
    monkeypatch.setattr(acquire, "http_json",
                        lambda url: {"message": {"page": "557-629"}})
    assert acquire.crossref_pages("10.1/x") == (557, 629)


def test_crossref_pages_single_and_missing(monkeypatch):
    monkeypatch.setattr(acquire, "http_json", lambda url: {"message": {"page": "557"}})
    assert acquire.crossref_pages("10.1/x") == (557, None)
    monkeypatch.setattr(acquire, "http_json", lambda url: None)
    assert acquire.crossref_pages("10.1/x") == (None, None)


def test_resolve_oa_prefers_unpaywall_pdf(monkeypatch):
    def fake(url):
        if "unpaywall" in url:
            return {"best_oa_location": {"url_for_pdf": "https://x/a.pdf"}}
        return {"open_access": {"oa_url": "https://y/b.pdf"}}
    monkeypatch.setattr(acquire, "http_json", fake)
    assert acquire.resolve_oa("10.1/x", "e@x") == "https://x/a.pdf"


def test_resolve_oa_falls_back_to_openalex(monkeypatch):
    def fake(url):
        if "unpaywall" in url:
            return {"best_oa_location": None}
        return {"open_access": {"oa_url": "https://y/b.pdf"}}
    monkeypatch.setattr(acquire, "http_json", fake)
    assert acquire.resolve_oa("10.1/x", "e@x") == "https://y/b.pdf"


def test_acquire_work_cache_hit_short_circuits(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / key)
    d = tmp_path / "k"; d.mkdir()
    (d / "article.pdf").write_bytes(b"%PDF-1.4 x")
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": None}, {"pdf_folder": None}, None)
    assert r["status"] == "cached" and r["pdf"].endswith("article.pdf")


def test_acquire_work_manual_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    man = tmp_path / "manual"; man.mkdir()
    (man / "k.pdf").write_bytes(b"%PDF-1.4 x")
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": None},
                             {"pdf_folder": str(man)}, None)
    assert r["status"] == "manual"
    assert (tmp_path / "cache" / "k" / "article.pdf").exists()


def test_acquire_work_oa(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: "https://x/a.pdf")
    monkeypatch.setattr(acquire, "download_pdf", lambda url: b"%PDF-1.4 oa")
    r = acquire.acquire_work("k", {"doi": "10.1/x", "legal_cite": None},
                             {"pdf_folder": None}, None)
    assert r["status"] == "oa"


def test_acquire_work_unacquired_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": None},
                             {"pdf_folder": None}, None)  # no session either
    assert r["status"] == "unacquired" and r["reason"]
```

- [ ] **Step 2: Run tests, verify failure.**

- [ ] **Step 3: Implement `scripts/pincite/acquire.py`**

```python
"""Acquisition cascade: cache -> manual folder -> OA -> LibKey -> HeinOnline.

Proxied routes are serialized by the caller with a 4 s gap (AUP posture).
Publisher-PDF quirks are handled minimally: Wiley epdf viewer URLs are
rewritten to pdfdirect. Anything else that lands on an HTML page is
recorded needs-manual with the final URL so the RA can fetch it by hand.
ponytail: per-publisher rules grow here one at a time, as they bite.
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

LIBKEY_URL = "https://libkey.io/libraries/0/{doi}"
PROXY_PREFIX = "https://ezproxy.example.edu/login?url="
_UA = {"User-Agent": "cite-placement-pincite/1.0 (mailto:%s)" % os.environ.get("CITE_PLACEMENT_PROXY_USER", "unknown")}


def cache_dir(key: str) -> Path:
    root = Path(os.environ.get("CITE_PLACEMENT_CACHE_ROOT",
                               r"~/.claude-local\cite-placement")) / "fulltext"
    return root / key


def http_json(url: str) -> dict | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=30) as r:
            return json.load(r)
    except Exception:
        return None


def download_pdf(url: str) -> bytes | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=120) as r:
            body = r.read()
        return body if body[:5] == b"%PDF-" else None
    except Exception:
        return None


def resolve_oa(doi: str, email: str) -> str | None:
    j = http_json(f"https://api.unpaywall.org/v2/{doi}?email={urllib.parse.quote(email)}")
    loc = (j or {}).get("best_oa_location") or {}
    if loc.get("url_for_pdf"):
        return loc["url_for_pdf"]
    j = http_json(f"https://api.openalex.org/works/doi:{doi}")
    return ((j or {}).get("open_access") or {}).get("oa_url")


def crossref_pages(doi: str) -> tuple[int | None, int | None]:
    j = http_json(f"https://api.crossref.org/works/{urllib.parse.quote(doi)}")
    page = ((j or {}).get("message") or {}).get("page") or ""
    m = re.match(r"^(\d+)(?:\s*[-\u2013]\s*(\d+))?$", page.strip())
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


def _save(key: str, body: bytes) -> str:
    d = cache_dir(key)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "article.pdf"
    p.write_bytes(body)
    return str(p)


def _libkey_fetch(session, doi: str) -> bytes | None:
    page = session.goto_and_settle(LIBKEY_URL.format(doi=doi), wait_s=5.0)
    hrefs = page.eval_on_selector_all("a", "els => els.map(e => e.href)")
    target = next((h for h in hrefs if "/full-text-file" in h), None) \
        or next((h for h in hrefs if "pdfdirect" in h or h.endswith(".pdf")), None)
    if not target:
        return None
    if "/full-text-file" in target:
        session.goto_and_settle(target, wait_s=6.0)  # thirdiron -> proxy -> publisher
        final = page.url
        if "epdf" in final:  # Wiley viewer -> raw PDF endpoint (spike-verified)
            final = final.replace("/epdf/", "/pdfdirect/") + "?download=true"
        return session.fetch_pdf(final)
    return session.fetch_pdf(target) or download_pdf(target)


def _heinonline_fetch(session, legal_cite: str) -> bytes | None:
    url = PROXY_PREFIX + "https://heinonline.org/HOL/OneBoxCitation?cit_string=" \
        + urllib.parse.quote(legal_cite)
    page = session.goto_and_settle(url, wait_s=5.0)
    if "heinonline" not in page.url:
        return None
    handle = session.evaluate("() => window.handle || null")
    div = session.evaluate("() => window.div || null")
    if not (handle and div):
        return None
    base = page.url.split("/HOL/")[0]
    pdf_url = (f"{base}/HOL/PDFsearchable?handle={handle}&collection=journals"
               f"&section={div}&print=section&sectioncount=1&ext=.pdf&nocover=&display=0")
    return session.fetch_pdf(pdf_url)


def acquire_work(key: str, work: dict, cfg: dict, session) -> dict:
    cached = cache_dir(key) / "article.pdf"
    if cached.exists():
        return {"status": "cached", "pdf": str(cached), "reason": None}
    folder = cfg.get("pdf_folder")
    if folder:
        cand = Path(folder) / f"{key}.pdf"
        if cand.exists():
            return {"status": "manual", "pdf": _save(key, cand.read_bytes()), "reason": None}
    doi, reasons = work.get("doi"), []
    if doi:
        oa = resolve_oa(doi, os.environ.get("CITE_PLACEMENT_PROXY_USER", "unknown@example.invalid"))
        if oa:
            body = download_pdf(oa)
            if body:
                return {"status": "oa", "pdf": _save(key, body), "reason": None}
            reasons.append(f"OA url not a PDF: {oa}")
        else:
            reasons.append("no OA location")
    else:
        reasons.append("no DOI")
    if session is not None:
        if doi:
            body = _libkey_fetch(session, doi)
            if body:
                time.sleep(4)
                return {"status": "libkey", "pdf": _save(key, body), "reason": None}
            reasons.append("LibKey route failed")
            time.sleep(4)
        if work.get("legal_cite"):
            body = _heinonline_fetch(session, work["legal_cite"])
            if body:
                time.sleep(4)
                return {"status": "heinonline", "pdf": _save(key, body), "reason": None}
            reasons.append("HeinOnline route failed")
            time.sleep(4)
    else:
        reasons.append("no browser session")
    return {"status": "unacquired", "pdf": None, "reason": "; ".join(reasons)}
```

- [ ] **Step 4: Replace the stubs in `scripts/pincite/stages.py`**

```python
def cmd_acquire(cfg: dict, headed: bool = False) -> int:
    from pincite import acquire as aq
    pdir = _pdir(cfg)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    acq_path = pdir / "acquisition.json"
    acq = json.loads(acq_path.read_text(encoding="utf-8")) if acq_path.exists() else {}
    needs_browser = any(
        key not in acq or acq[key]["status"] == "unacquired"
        for key in works
        if not (aq.cache_dir(key) / "article.pdf").exists()
    )
    session = None
    try:
        if needs_browser:
            from pincite.proxy_session import ProxySession
            session = ProxySession().start(headed=headed)
        for key, w in works.items():
            if key in acq and acq[key]["status"] != "unacquired":
                continue  # resume-safe: keep prior successes
            if w.get("doi") and w.get("start_page") is None:
                w["start_page"], w["end_page"] = aq.crossref_pages(w["doi"])
            if w["start_page"] is None and w.get("legal_cite"):
                w["start_page"] = int(w["legal_cite"].rsplit(" ", 1)[-1])
            acq[key] = aq.acquire_work(key, w, cfg, session)
            acq_path.write_text(json.dumps(acq, indent=2), encoding="utf-8")
            print(f"acquire {key}: {acq[key]['status']}"
                  + (f" ({acq[key]['reason']})" if acq[key]["reason"] else ""))
    finally:
        if session:
            session.close()
    (pdir / "works.json").write_text(json.dumps(works, indent=2, ensure_ascii=False),
                                     encoding="utf-8")
    n_ok = sum(1 for a in acq.values() if a["status"] != "unacquired")
    print(f"acquire: {n_ok}/{len(works)} works acquired")
    return 0


def cmd_extract(cfg: dict, headed: bool = False) -> int:
    from pincite import acquire as aq
    from pincite.page_map import build_page_map
    pdir = _pdir(cfg)
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    n_ok = 0
    for key, a in acq.items():
        if a["status"] == "unacquired":
            continue
        out = aq.cache_dir(key) / "pages.json"
        if out.exists():
            n_ok += json.loads(out.read_text(encoding="utf-8"))["verified"]
            continue  # resume-safe
        w = works[key]
        pm = build_page_map(a["pdf"], w.get("start_page"), w.get("end_page"))
        out.write_text(json.dumps(pm, ensure_ascii=False), encoding="utf-8")
        n_ok += pm["verified"]
        status = "verified" if pm["verified"] else f"UNVERIFIED ({pm['reason']})"
        extra = f", {len(pm['no_text_pages'])} pages lack text (OCR needed)" if pm["no_text_pages"] else ""
        print(f"extract {key}: {status}{extra}")
    print(f"extract: {n_ok} verified page maps")
    return 0
```

- [ ] **Step 5: Run tests to green** — `python -m pytest tests/test_pincite_acquire.py -v`, then the whole pincite suite (`python -m pytest tests/ -k pincite -v`) to confirm `apply` still passes with the stubs replaced.

---

### Task 9: Launcher + config plumbing

**Files:**
- Modify: `scripts/launcher.py` — footnotes panel (near `verify_var`, see `on_run_placement` at `scripts/launcher.py:438-460`)
- Modify: `SKILL.md` — footnotes `run_config.json` shape

**Interfaces:**
- Produces: footnotes config gains `"pincites": bool` (default false) and `"pdf_folder": str | null`.

- [ ] **Step 1: Add the widgets.** In the footnote-placement options area (where `verify_var`'s checkbox is created), add:

```python
pincite_var = tk.BooleanVar(value=False)
tk.Checkbutton(place_frame, text="Insert pincites (downloads PDFs via OA/LibKey/EZproxy)",
               variable=pincite_var).grid(...)   # next free row, same sticky/padding as verify
pdf_folder_entry = tk.Entry(place_frame, width=48)
tk.Label(place_frame, text="Manual PDF folder (optional, <cite_key>.pdf):").grid(...)
pdf_folder_entry.grid(...)
```

Match the exact `grid` row/column/sticky conventions of the neighboring widgets when editing (read the surrounding block first).

- [ ] **Step 2: Thread into the config.** In `on_run_placement` (`scripts/launcher.py:445-457`), add to the dict:

```python
"pincites": pincite_var.get(),
"pdf_folder": pdf_folder_entry.get().strip() or None,
```

- [ ] **Step 3: Update `SKILL.md`.** In the `run_config.json shapes` block, extend the footnotes shape with `"pincites": false, "pdf_folder": null`.

- [ ] **Step 4: Manual smoke test** — `python scripts/launcher.py`, tick the box, run Footnote Placement with dummy files, confirm the printed config JSON contains both keys. (GUI; no automated test.)

---

### Task 10: Phase 5.5 documentation + locator prompt

**Files:**
- Modify: `references/phase-details-footnotes.md` — insert a `## Phase 5.5 — Pincites (optional)` section between Phase 5 and Phase 6
- Modify: `SKILL.md` — add Phase 5.5 to the footnote-mode phase overview; note the pass is gated on `pincites: true`

**Interfaces:**
- Consumes: every CLI and artifact name from Tasks 4–8 (they must match verbatim).

- [ ] **Step 1: Write the Phase 5.5 section.** Content (adapt formatting to the doc's conventions; keep every command and filename exactly as below):

````markdown
## Phase 5.5 — Pincites (optional)

Runs only when `config["pincites"]` is true, after Phase 5's merge step and
BEFORE Phase 6. `.tex` only. Spec: `references/pincite-pass-design.md`.

### Steps

1. `python "[skill-dir]/scripts/pincite_pass.py" collect --config placement/run_config.json`
2. `python "[skill-dir]/scripts/pincite_pass.py" acquire --config placement/run_config.json`
   — run via Bash `run_in_background` with a Monitor; it serializes proxied
   downloads with delays. On `MfaRequired` in the log, rerun with `--headed`
   and tell the user to complete the prompt in the browser window.
3. `python "[skill-dir]/scripts/pincite_pass.py" extract --config placement/run_config.json`
   — if it reports pages lacking text (scanned, no OCR layer), OCR those
   works' `article.pdf` with the dolphin or docling skill (GPU), replace the
   PDF in the cache, delete that work's `pages.json`, and rerun extract.
4. **Locator subagents.** Read `placement/pincite/targets.jsonl` and
   `quotes.jsonl` (if present); skip occurrence_ids already in quotes.jsonl.
   Group remaining targets by cite_key, keep only works whose
   `<cache>/fulltext/<cite_key>/pages.json` has `"verified": true`, and spawn
   ONE general-purpose subagent per work (`model: "opus"`, all in a single
   batch) with the prompt template below. Each agent appends one JSON line
   per target to `placement/pincite/quotes.jsonl`.
5. `python "[skill-dir]/scripts/pincite_pass.py" apply --config placement/run_config.json`
6. Print `placement/pincite/pincite_report.md`'s summary line to the user and
   continue to Phase 6 (short forms pick pincites up from the citation text
   automatically).

### Locator sub-agent prompt template

```
You are locating pincites for citations to one article.

Article: [AUTHORS], [TITLE], [JOURNAL] ([YEAR]).
Its full text, split by printed page, is the JSON file at:
[CACHE]/fulltext/[CITE_KEY]/pages.json  (read the "pages" array:
each element has "printed_page" and "text").

For EACH target below, find the passage in the article that most directly
supports the manuscript's proposition. Rules:
- The quote MUST be copied VERBATIM from the article text — copy/paste
  exactly, including any OCR spacing artifacts. Never retype from memory.
- 1–3 sentences; prefer the single most direct sentence.
- If no specific passage supports the proposition (the work is cited for
  its overall argument), return null for the quote and say why.
- confidence: high = passage states the proposition near-explicitly;
  medium = passage supports it with mild inference; low = best available
  but indirect.

Targets:
[FOR EACH TARGET:]
- occurrence_id: [OCCURRENCE_ID]
  manuscript context: [CONTEXT]
  citation as placed: [CITATION_RAW]

APPEND (do not overwrite) one JSON line per target to:
[PLACEMENT]/pincite/quotes.jsonl
Format: {"occurrence_id": "...", "quote": "..." or null,
         "confidence": "high|medium|low", "rationale": "one line"}
Before writing, re-read the file and skip any occurrence_id already present.
```

> 2026-09-02: this template copy is historical. The live template in
> `phase-details-footnotes.md` additionally BANS quoting the abstract and
> the introduction (announcements are not support); see
> `pincite-pass-design.md` "Front matter is not pincite support".

### Constraints

- Pincite pages are derived by code from the verbatim quote; a quote that
  cannot be re-found verbatim inserts nothing (reported `quote-not-found`).
- Every target ends in the report with an action; silent survival is a
  pipeline failure (same contract as `% CITE:` slots).
- Do not run Phase 6 before `apply` — short-form carry-through reads the
  pincite out of each full citation string.
````

- [ ] **Step 2: Update `SKILL.md`** — add one bullet to the Footnote Mode phase overview after Phase 5: `**Phase 5.5 — Pincites (optional, .tex, gated on pincites).** Acquire PDFs (OA → LibKey → HeinOnline/EZproxy), verify printed-page maps, locate verbatim supporting quotes via Opus subagents, derive pages mechanically, rewrite footnotes, write placement/pincite/pincite_report.md. See Phase 5.5 in references/phase-details-footnotes.md.`

- [ ] **Step 3: Cross-check names.** Grep the two docs for `pincite_pass.py`, `quotes.jsonl`, `targets.jsonl`, `pincite_report.md`, `pages.json` and confirm each matches the code from Tasks 4–8 exactly.

---

### Task 11: Live integration check (supervised)

**Files:** none created (run artifacts only). Needs network + `CITE_PLACEMENT_PROXY_*` env vars; tell the author before starting — the first proxied fetch may need his MFA if the spike session aged out.

- [ ] **Step 1: Build a live fixture.** In a scratch dir, fabricate `placement/run_config.json`, `citations.json`, and a 3-footnote `ms_cited.tex` covering the three acquisition classes: Fama & French 1992 (`10.1111/j.1540-6261.1992.tb04398.x`, OA via Unpaywall), Azarmsa & Shapiro (`10.1111/jofi.70078`, entitled Wiley via LibKey), Kaplow (no DOI in record; `legal_cite` extractable from the Bluebook citation → HeinOnline).
- [ ] **Step 2: Run `collect` → `acquire` → `extract`** (acquire backgrounded + monitored). Expected: 3/3 acquired with statuses `oa`, `libkey`, `heinonline`; extract reports Kaplow verified with `cover_pages: 1`; the two Wiley PDFs verified via CrossRef span.
- [ ] **Step 3: Run one real locator subagent** (`model: "opus"`) on the Kaplow targets per the Task 10 template, then `apply`. Expected: pincites in the `.tex` matching real Duke L.J. page numbers; report rows complete.
- [ ] **Step 4: Run `short_form.py`** on the result and confirm `Id. at`/`supra … at` render.
- [ ] **Step 5: Real-manuscript dry run (COPY ONLY).** The live test manuscript is
  `<the author's manuscript folder>\main.tex`.
  **Never write to that tree.** Copy `main.tex` (and, if present beside it, `placement/citations.json` + `placement/run_config.json`) into a scratch dir; point a fabricated `run_config.json`'s `output_tex` at the copy; run `collect` and inspect `targets.jsonl` for plausibility (works matched, contexts clean). Proceed to acquire/extract/apply on the copy only if the placement artifacts exist and the author's throttle budget allows.
- [ ] **Step 6: Record outcomes** in the spec's Open Items (EZproxy session longevity, any publisher quirk hit) and fix whatever broke, re-running the relevant task's tests.

---

## Deferred (explicitly not in this plan)

- **Codex cross-check** (the author 2026-08-30): a later robustness pass where Codex re-verifies each inserted pincite against the cached PDF. Ledger for a follow-up plan.
- `.docx` footnotes, inline mode (`\citep[p.~x]`), books, cases/legislation, pinciting hand-written citations.
