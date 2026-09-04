# Pincite Pass (Phase 5.5) — Architecture

Adds **pinpoint page citations** to the footnotes of an already-placed
manuscript: for each footnote citation, find the exact printed page(s) of the
source that support the proposition, and rewrite the citation string to carry
them (`557` → `557, 568`). Runs as optional Phase 5.5 of the footnote-placement
pipeline (gated on `pincites: true` in `run_config.json`); Phase 6
(`short_form.py`) then carries the pages into Id./supra short forms.

The prime directive is **anti-hallucination**: a pincite exists only when a
verbatim quote from the actual source text lands on a verified page map. No
quote match → no pincite. An unpincited citation is a designed outcome, never
an error.

## Data flow

```
                         .tex manuscript (placed footnotes)
                                      |
                              [1] collect                (deterministic, no network)
                                      |
              works.json  +  targets.jsonl  (one row per citation occurrence)
                                      |
                              [2] acquire                (per-work cascade, parallel)
        cache -> pdf_folder -> OA -> LibKey -> HeinOnline/EZproxy   (articles)
        cache -> pdf_folder -> OA -> Exa entitled-platform search   (books)
        Exa discovery -> plain fetch (Firecrawl scrape on bot-walls) (cases)
                  |                                   |
           cached PDFs + acquisition.json      unacquired / needs-manual
                  |                                   |
                  |            operator lane: Claude-in-Chrome fetch -> [2b] adopt
                  |                                   |
                  +----------------+------------------+
                                   |
                              [3] extract               (per-work pages.json)
        PDF text layer (fitz) + page_map folio verification;
        scanned/junk-layer PDFs first re-layered by ocr_layer.py
        (pdf skill LightOnOCR body + easyocr folio bands, invisible text);
        cases: star pagination / paragraph numbers ARE the map (case_pages)
                                   |
                              [4] locate                (LLM fan-out, orchestrator-driven)
        Opus subagents (cap 8) read pages.json + targets.jsonl,
        return verbatim supporting quotes  ->  quotes.jsonl
                                   |
                              [5] apply                 (deterministic)
        quotes.py re-verifies each quote verbatim against the page map,
        derives printed page(s) mechanically; formatter.py splices the
        pincite into the citation string (style x work-type rules);
        journaled multi-file commit
                                   |
        pincited .tex  +  pincites.json  +  pincite_report.md
                                   |
                          Phase 6 short_form.py         (Id./supra carry pages
                                                         via extract_pincite)
```

Maintenance loops sit beside the main flow:

- **repin / retire** (`pincite_pass.py repin`) — the ONLY sanctioned mutation
  of `targets.jsonl` after a manual manuscript edit: re-keys one occurrence
  (fresh context hash, siblings refreshed, quote rows re-keyed) or un-places it
  (`--retire`), syncing the occurrence's `pincites.json` entry to the pincite
  the footnote actually carries in the same commit. Page and Commonwealth
  paragraph pinpoints (`at [14]`) are handled alike. Everything else treats
  targets.jsonl as append-only truth.
- **audit rounds** (`audit_round.py collect|apply`) — protocol-v2
  parenthetical/support audits: report-only agent fan-outs whose shard output
  is integrity-gated (schema, completeness, context-hash match, verbatim
  quotes), then applied per-occurrence (retire support-false placements,
  splice revised parentheticals, quote-swap) under the same journal. At apply
  time every finding is revalidated against the LIVE manuscript (context hash
  recomputed from the tex) and every replacement quote re-verified against
  the current cached artifact; splices touch only top-level paren groups, so
  `\url{...}` interiors are never edited.

## Stages

| # | Command | Module | In → Out | Nature |
|---|---|---|---|---|
| 1 | `pincite_pass.py collect` | pincite_pass.py (+ `short_form.part_spans`) | .tex → `works.json`, `targets.jsonl` (+ re-keys `quotes.jsonl`) | Deterministic, no network. Parses footnotes, classifies work type (article/book/chapter/case), builds one target per citation occurrence with its whole-footnote context. A citation part ends at a top-level `;`, and at a comment that owns its line (the `%CITE-PLACED` marker, an author's own-line note) when both sides agree: the text before it ends a sentence (`.;?!`) and the text after it opens a citation or a sentence (a capital, a LaTeX command, a quotation mark, or a signal word). A comment trailing live text, or inside a brace group, is no boundary; that span is refused loudly. A located quote follows a target whose citation only narrowed (see Identity and invariants); a quote whose target vanished is reported. |
| 2 | `pincite_pass.py acquire` | acquire.py, proxy_session.py | works → `acquisition.json` + cached PDFs | Cascade per work type (see diagram). Discovery = Exa API (`EXA_API_KEY`): books search for the title on an entitled platform (EZproxy then fetches), cases run Exa → top-5 plain HTTP fetches with an identity check (party names + citation digits), `firecrawl scrape` as the bot-wall fallback (≤2 tries). Scripted browser = persistent EZproxy Chromium profile (`proxy_session.py`); proxied routes serialized 4 s apart. No site-specific case integrations, ever — an unacquired case is a designed outcome. Failures are recorded with the final URL for the operator lane. |
| 2b | `pincite_pass.py adopt` | stages.py | one hand-fetched PDF → cache + acquisition row | Operator lane: PDFs fetched via Claude-in-Chrome (logged-in real browser) or dropped in `pdf_folder`. Journaled transaction. |
| 3 | `pincite_pass.py extract` | stages.py, page_map.py, case_pages.py, ocr_layer.py | PDFs → per-work `pages.json` (`{printed_page: text}`) | Text layer via fitz. `page_map` verifies the pdf→printed offset against folio anchors (one mismatch kills the map — an off-by-one pincite is worse than none). Books infer the offset from folios alone. Scans are OCR-re-layered first. |
| 4 | *(orchestrator)* | — | targets + pages → `quotes.jsonl` | LLM locator fan-out (Opus subagents, ≤8 concurrent). Prompted per occurrence; returns a verbatim quote or null. |
| 5 | `pincite_pass.py apply` | stages.py, quotes.py, formatter.py | quotes → pincited .tex, `pincites.json`, `pincite_report.md` | Quote re-verified verbatim (normalized) against the page map; page derived mechanically; `format_pincite` does pure string surgery per (style, work type). Live citations are matched on the comment-aware split first and the `;`-only split second, so a target stored whole before the boundary rule still matches and is reported `citation-commented` (re-run collect), never `citation-drifted`. Map reconciliation is loud: entries the tex no longer backs are withdrawn as `pincite-withdrawn`, never silently pruned. |

## GPU OCR fallback (scanned / junk-layer PDFs)

The normal extract path never OCRs — it reads the PDF's text layer. The GPU
route engages only when extract reports "OCR needed" or a page map sits at
zero folio anchors (repository watermark layer, folio-less hybrid OCR):

1. **Probe first** (pdf skill `probe_pdf.py`): `scanned`/near-zero layer →
   full re-layer (body + bands); a hybrid with a rich text layer whose only
   defect is zero anchors → bands-only, body untouched.
2. **Body layer** — pdf skill's LightOnOCR runner (`lightonocr_run.py <pdf>
   --per-page-dir <dir>`, GPU ~3 GB VRAM): one strict `page_NNNN.md` per
   true page (stray names are fatal), quality text for the locator. The dir
   is **bound to its source PDF**: it must cover exactly pages
   `1..page_count` (`--allow-partial-body` is the operator-explicit escape
   for a deliberate partial OCR) and carries a `manifest.json` with the
   PDF's sha256, auto-written on first use — a reused dir from another
   document dies on the digest, never injects.
3. **Band layer** — easyocr (GPU word boxes; LightOnOCR emits none) over the
   top/bottom margin strips only, rows at TRUE positions so printed folios
   land inside the bands `page_map` scans (conf ≥ 0.4; live folios read 0.9+).
4. **Re-layering** (`ocr_layer.py <in> <out> --body-dir <dir>`): both layers
   injected as invisible text (render_mode 3). Geometry fence: body text goes
   into y ∈ [0.20h, 0.68h] — outside both folio bands (0.16h/0.82h) and the
   deep-relief zone (0.70h), so an injected body number can never read as a
   folio anchor; the constants mirror `page_map._band_candidates` and are
   pinned by `test_pincite_ocrlayer.py`. `--drop-pages` physically removes
   repository trailer sheets so the artifact matches published pagination.
5. **Verify before installing**: the candidate PDF must pass `build_page_map`
   (verified, or an explained residual) before it replaces the cache copy;
   the original is backed up, `pages.json` deleted, extract re-run, and the
   snapshot diff accepted gains-only.

Both consumers (extract's `get_text`, page_map's band scan) read the PDF
itself, which is why OCR output must land back inside the PDF — a
Markdown-only OCR pass feeds neither. Everything here is permanent skill
machinery: `ocr_layer.py` + its tests in this package, the operator recipe in
`references/pincite-pass-design.md` ("Scan OCR re-layering"), and the
LightOnOCR runner in the pdf skill (cross-skill dependency).

## Artifacts (all under `<output_parent>/placement/pincite/`, cache under `~/.claude-local/cite-placement/fulltext/`)

| File | Owner stage | Contents |
|---|---|---|
| `works.json` | collect | Unique works: cite_key, type, metadata (title/DOI/start-end pages). |
| `targets.jsonl` | collect (+ repin only) | One row per citation occurrence: `occurrence_id` (`cite_key#fnN`, `.M` suffix for repeat instances), `citation_raw` (canonical, un-pincited; one part of the comment-aware split), whole-footnote `context`, `context_hash` (computed over the `;`-only split, so a comment line moves no hash). |
| `acquisition.json` | acquire/adopt | Per-work acquisition outcome + provenance (route, URL, meta checks). |
| `<cache>/<cite_key>/pages.json` + `meta.json` | extract | Verified printed-page text map; meta guards the globally-shared cache against cite_key collisions. |
| `quotes.jsonl` | locate (+ repin and collect re-key) | Locator verdicts; rows join targets on `(occurrence_id, context_hash)`. Collect re-keys a row across a licensed narrowing and drops a stale row when a fresh one already carries the new hash. |
| `pincites.json` | apply | Authoritative occurrence→page map for Phase 6; must never contradict the manuscript. |
| `pincite_report.md` | apply | Human-readable outcome per target, buckets + reasons, loud withdrawals. |

## Identity and invariants

- **`occurrence_id`** = `cite_key#fnN` (instance `.M` for a footnote citing the
  same work twice). **`context_hash`** = `sha256(citation_raw + "\0" +
  whole-footnote context)[:12]` — pincite-blind (page-number edits don't stale
  it) but parenthetical-sensitive; editing one citation stales every sibling
  target in the footnote, which is why `repin` refreshes siblings atomically.
- **`citation_raw` stays canonical** (un-pincited) even when the tex carries
  the pincited form — in every unit the (style, work type) can carry, page
  ranges and paragraph pinpoints alike; `strip_pincite`/`extract_pincite`/
  `format_pincite` are exact inverses (formatter.py) and are the only
  page-string mechanics (reading accepts `-`, `--`, and en-dash ranges;
  writing stays canonical `--`). Since round 14 (2026-09-03) the inverse is
  enforced at the write: `format_pincite` returns only a string that
  `extract_pincite` reads back as the pages written and `strip_pincite`
  returns to the input, else it declines as format-failed. The read-back
  considers page groups at the citation's own base parenthesis depth, so a
  citation wrapped whole in parentheses still reads its pincite while a
  nested "(citing ...)" citation's page is never taken for the outer work's.
- **A comment line is a boundary, not text** (2026-09-03): collect, apply's
  matcher and the Phase 6 instance numbering all split a footnote with
  `short_form.part_spans`, which cuts at a top-level `;` and at an own-line
  comment whose two sides agree (sentence-final punctuation before it, a
  citation or sentence opener after it). The context hash is still computed
  over the `;`-only split, so the rule moves no stored hash. A located quote
  is carried across such a narrowing (`carry_narrowed_quotes`) only when its
  occurrence id persists, its (footnote, work) family is the same size, its
  context is unchanged once blank lines are folded away, every comment in
  the footnote's region owns its line, the prior context has no trailing
  whitespace after text, and the new `citation_raw` is a substring of the
  old; every refusal is printed.
- **Two more citation shapes are read, not guessed** (2026-09-03): an
  institutional author in small caps before a title command is skipped as
  the author only when that group opens the citation (report shape), and a
  Bluebook article designator in the journal slot ("no. 2, art. 8", with any
  comma-led issue apparatus before it) anchors the pincite as ", at 28" only
  for a work whose record names the article number; Chicago and OSCOLA
  decline that shape loudly.
- **Abstract and introduction are banned as support** (2026-09-02): both
  announce the paper's claims rather than developing them, so locator and
  audit prompts draw quotes from the body part that develops the point
  (conclusions allowed); a claim only ever announced loses its pincite
  and the citation stays generic.
- **Page maps are evidence-gated, hints are evidence too** (2026-09-02): a
  verified map must be monotone and collision-free; a page inside the
  work's own folio series is never a cover sheet; two overlapping folio
  series are refused until `cover_pages` / `trailing_pages` (the new twin
  hint, dropped from the end) removes the reproduction; a preprint whose
  own folios contradict the cite gets a `version_mismatch` reason (acquire
  or re-cite, never a hint). PAGE_MAP_VERSION 18.
- **Article numbers are settled by evidence, never by size** (2026-09-02):
  explicit metadata wins at any width; a page slot past the folio range is
  only a candidate until the anchored map (ceiling widened by digit count)
  fails and the folio map verifies; the settled flag then renders
  `<article number>, at <page>` and reaches every formatter call site,
  Phase 6 included.
- **Verbatim or nothing** (quotes.py): the locator's quote must be found in
  the page-mapped text post-normalization; otherwise no pincite.
- **The tex is authoritative**: apply's reconciliation works per family (all
  stored targets sharing a footnote + canonical citation) and keeps entries
  only when live unambiguous pincited copies match the family one-to-one by
  ordinal rank (`fnN`/`fnN.M` ↔ document order, contiguously numbered), each
  entry taking its OWN copy's page; any mismatch withdraws the whole family
  loudly. Ambiguity refuses, never guesses.
- **Journaled commits + Dropbox lock retry** (stages.py): every multi-file
  write is staged → backed up → journaled → replaced; every commit-path file
  op retries transient `PermissionError` (Dropbox sync locks); recovery rolls
  back, and a locked journal — or any recovery-critical path whose existence
  cannot be probed — is an error, never "absent". All placement reads enter
  through `open_pincite_dir` so recovery runs first.
- **Adversarially audited**: two Codex audit loops, each run to the
  complex-class cap of four rounds — the mechanisms above (2026-09-01, 25
  material defects) and the comment-boundary split with the two formatter
  shapes (2026-09-03, 18 material defects across two seams) — every fix
  pinned by a reproduction test and verified by a later round. One crafted
  class stays open on the ledger: a plain-text title ending in a number, cut
  by a comment line before a capitalised journal name. The hardening recipes
  and the ledger live in the design doc.

## Search and fetch tiers

- **Exa** (REST API, `EXA_API_KEY` from the user env) is the only discovery
  engine: book entitled-platform search and the generic case route. No
  Exa key → those routes report themselves skipped rather than guessing.
- **Firecrawl CLI** is the detail/fallback fetch: case candidates whose plain
  HTTP fetch comes back short (bot wall, JS shell) get up to 2 `firecrawl
  scrape` retries. Absent CLI degrades gracefully to the plain fetch.
- Direct HTTP is reserved for public documents (judgments, OA PDFs) and
  documented APIs; everything entitled goes through the EZproxy session.

## Browser strategy (two lanes)

1. **Scripted lane** — `proxy_session.py`: persistent Chromium profile through
   institutional EZproxy (LibKey, HeinOnline, publisher PDFs). Headless, serialized,
   AUP-polite. On MFA it stops and asks for one `--headed` approval.
2. **Operator lane** — Claude-in-Chrome in the author's real logged-in browser,
   for MFA walls, bot-blocked hosts, and **SSRN (never fetched scripted — it
   bot-blocks)**; fetched PDFs enter via `adopt` or `pdf_folder`. No
   credentials are ever typed by the pipeline; paywalled content is never
   purchased — those works go to the manual-review ledger as unacquired.

## Module map

| Module | Role |
|---|---|
| `pincite_pass.py` (parent dir) | CLI driver + collect stage + shared helpers (`context_hash`, `carry_narrowed_quotes`, `comments_own_their_lines`); rejects flags foreign to a subcommand before touching any placement file. |
| `short_form.py` (parent dir) | Phase 6 short forms; owns the comment-aware `part_spans` split that collect, apply's matcher and the Phase 6 instance numbering share. |
| `stages.py` | acquire/adopt/extract/apply orchestration, repin/retire, journaled transactions, reconciliation. |
| `acquire.py` | Acquisition cascade per work type; per-publisher quirks grow one at a time. |
| `proxy_session.py` | Authenticated EZproxy browser session (spike-verified login chain). |
| `page_map.py` | `{pdf_page → printed_page}` build + folio falsification (articles + folio-inferred books). |
| `case_pages.py` | Star-pagination / paragraph-number maps for judgments (same output shape as page_map). |
| `ocr_layer.py` | Invisible OCR re-layering of scanned PDFs (LightOnOCR body + easyocr folio bands), geometry-fenced so injected text can never read as a folio. |
| `quotes.py` | Verbatim quote matching (normalization: hyphenation, quotes, dashes, whitespace). |
| `formatter.py` | Style×work-type pincite insertion/extraction/stripping — exact inverses, LLM never touches strings. |
| `audit_round.py` | Protocol-v2 audit harvest: gated collect + journaled apply (retire/splice/quote-swap). |

## Compile fidelity (engine preservation)

Any compile of the manuscript — the settling passes after footnote edits,
the final verification build — uses the **manuscript's own TeX engine**,
detected by `scripts/core/tex_engine.py` (the author's build log beside the
source wins; else preamble signals: `fontspec`/`unicode-math` → xelatex,
`luacode` → lualatex, `[T1]{fontenc}`/`libertine`/classic Type1 packages →
pdflatex; default pdflatex). Never impose an engine: a wrong one substitutes
fonts *silently* — a font WARNING, not an error — and re-typesets the whole
article (the 2026-09-01 Libertine incident: xelatex rendered a pdfTeX
manuscript in Computer Modern, 132pp vs the author's 127pp). After compiling,
when the author's own PDF exists, verify parity: `pdffonts` families and the
page count must match it, and the log must carry no `Font Warning.*undefined`.

## Standalone mode (existing-cites manuscript)

The pass does not require the placement pipeline. Subcommands read
`run_config.json` (`output_tex`, `citation_style`, `pdf_folder`),
`placement/citations.json`, and the tex — nothing else; the whole collect
test suite runs from exactly that state. A manuscript with author-written
citations runs the same chain once an operator harvest builds
`citations.json` from its footnotes; the recipe is "Standalone pincite
mode" in SKILL.md. Existing short forms (Id./supra) are out of scope by
construction — collect targets only occurrences carrying a work's full
title.

## Further reading

- `references/pincite-pass-design.md` — the living design spec: acquisition
  cascade details, page-map verification signals, remediation playbooks
  (wrong-version, map hints, operator-browser recipes), audit ledgers, and
  every hardening round with dates.
- `references/phase-details-footnotes.md` — Phase 5.5 in the context of the
  full footnote pipeline, including the locator fan-out protocol.
- `tests/test_pincite_*.py`, `tests/test_short_form_pincites.py` — the
  invariants above are enforced by ~2,590 tests (the skill's full suite is
  ~2,720; `python -m pytest tests`); the Lane-2 AST baseline pins `cmd_apply`
  against drive-by edits.
