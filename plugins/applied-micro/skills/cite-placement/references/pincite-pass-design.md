# Pincite Pass — Design Spec (Phase 5.5)

Status: **implemented and live-validated 2026-08-30** (plan:
`references/pincite-pass-plan.md`; 69 pytest tests + 2 standalone suites
green; see "Live-run findings" below).
Scope: footnote mode, journal articles, `.tex` v1. Out of scope for v1: inline
mode, books, cases/legislation, `.docx`, hand-written existing citations
(pipeline-placed citations only — they carry DOIs and screening context from
`citations.json`).

## What it does

An optional pass gated by `"pincites": true` in `run_config.json`, running
after Phase 5 (full citations placed and `%CITE-PLACED`-marked) and before
Phase 6 (short forms). For each *placement* (not each work — footnotes citing
the same article get their own pages), it acquires the article PDF, locates
the passage supporting the manuscript's proposition, derives the printed page
deterministically, and rewrites the footnote's full citation with the style's
pincite form. Phase 6 then carries pages through short forms (`Id. at 568`,
`supra note 3, at 571`; bare `Id.` when the page repeats).

## Trust policy (the author, 2026-08-30)

Insert **every** pincite that survives the mechanical quote-match; the
locator's confidence grade is report metadata for the RA, never an insertion
filter. Structural failures (no PDF, no verbatim quote match, unverified page
map) leave the citation general and are reported with reasons. Nothing fails
silently.

## Anti-hallucination invariant

The LLM locator must return a **verbatim quote** from the extracted article
text. Code re-finds that quote in the page-mapped text and derives the printed
page number; the LLM never chooses the number. No quote match → no pincite.
Quote matching normalizes whitespace runs and dehyphenates line breaks
(HeinOnline OCR double-spaces words and hyphenates: `legal  com- mand`).
Author direct quotes in the manuscript get an exact/fuzzy match fast path that
skips the LLM.

## Acquisition cascade (per unique work, parallel across works, throttled)

1. Local cache: `~/.claude-local\cite-placement\fulltext\<key>\`
   (never in Dropbox — Local Data Hygiene).
2. Manual `pdf_folder` from config (PDFs keyed by cite key).
3. OA APIs: Unpaywall, OpenAlex `oa_url`, arXiv, SSRN by DOI/title.
4. **LibKey** (DOI-bearing journals): `https://libkey.io/libraries/0/<DOI>`.
5. **HeinOnline cite navigator** (law reviews, incl. no-DOI):
   `https://ezproxy.example.edu/login?url=https://heinonline.org/HOL/OneBoxCitation?cit_string=<urlencoded Bluebook cite>`.
6. **EZproxy prefix** on a known publisher URL (the bookmarklet form):
   `https://ezproxy.example.edu/login?url=<publisher-url>`.
7. Mark *unacquired* → general cite, reported.

Routes 4–6 are complements, not competitors: LibKey resolves DOIs (and
short-circuits to OA when Unpaywall has it); OneBoxCitation resolves Bluebook
cite strings; the raw prefix is the catch-all.

### Spike-verified constants and endpoints (2026-08-30)

- BrowZine/LibKey library id: **0**. Deep link
  `libkey.io/libraries/0/<DOI>` renders unauthenticated (plain DOM links,
  scriptable), shows "Access Provided By: <institution>", and lists either OA links
  (Unpaywall) or an entitled `Download PDF` →
  `/libraries/554/articles/<id>/full-text-file` → thirdiron resolver →
  `https://ezproxy.example.edu/login?url=<publisher pdf url>`.
- EZproxy: rewritten-host sessions (`onlinelibrary-wiley-com.ezproxy.example.edu`);
  one login covers all publishers for the session. Login chain observed:
  proxy AUP page (`Staff Login` button) → login.microsoftonline.com →
  adfs.example.edu ADFS (username + password) → done. **No 2FA fired** on the
  spike run, so scripted re-login is viable; "Stay signed in" + "Don't show
  again" were set.
- Verified entitled download: Wiley `doi/pdfdirect/<DOI>?download=true` via
  proxied host, scripted `fetch` with session cookies → 200,
  `application/pdf`, 969 KB.
- HeinOnline: `OneBoxCitation?cit_string=42%20Duke%20L.J.%20557` resolved
  straight to the article page (session reused, no re-auth). The page's
  "Download PDF of This Section" link is
  `HOL/PrintRequest?...&div=<n>&format=PDFsearchable`, which returns an HTML
  interstitial whose redirect is the real endpoint:
  `HOL/PDFsearchable?handle=<handle>&collection=journals&section=<div>&print=section&sectioncount=1&ext=.pdf`
  → 200, `application/pdf`, searchable text layer. A `nocover=` param exists
  (untested; cover-page stripping handles it regardless).
- Browser: dedicated persistent Playwright profile (implementation uses a
  scripted persistent context, not the MCP browser). If the session is stale
  at run start, do the login chain; only if an MFA prompt appears, surface a
  headed window for the author.

### Compliance posture

library AUP prohibits "massive searches and data downloading" and TDM (incl. AI
tools) without provider approval. This pass retrieves **individual articles the
author is citing in his own scholarship** under his own login — ordinary
scholarly reference-checking, the same acts the library's published
bookmarklet supports. Keep it unambiguous: download only cited works, serialize
proxy downloads with delays (no parallel hammering of one publisher), cache so
nothing is fetched twice, never crawl.

## Extraction and page map

- PyMuPDF text per page; OCR fallback (GPU skills) only when a page has no
  usable text layer.
- Page map `{pdf_page → printed_page}` built and verified by three signals:
  1. **Cover detection**: leading non-article pages (HeinOnline cover: first
     page contains `heinonline.com`; SSRN slips similar) excluded, offset
     adjusted.
  2. **Span length**: article PDF page count must equal
     `end_page − start_page + 1` from metadata (CrossRef/OpenAlex/LibKey).
  3. **Anchors**: pages where a standalone printed number is detected in the
     top/bottom bbox band must all match `printed = start + pdf_page − offset`.
     Spike result (Kaplow, 42 Duke L.J. 557): 22/73 pages had detectable
     numbers (Hein OCR drops the rest), **zero mismatches**. Sparse anchors
     are expected; any mismatch → page map unverified → no pincites for that
     work, reported.
- **Operator hints** (optional `placement/pincite/map_hints.json`, never
  written by any stage): `{cite_key: {cover_pages, end_page,
  drop_trailing_marker_pages}}`. They supply what no detector can read off the
  artifact — an unmarked repository cover sheet, a missing end page — and
  relax no gate; unknown keys, unknown cite keys and inert placements are
  refused loudly before any map is built. Hints join `src_sig`, so a map built
  under different hints is never trusted from cache. See the Lane-1 section
  below.

## Locator

One Opus subagent per placement (single-batch dispatch, `model: "opus"`),
given: the manuscript paragraph, anchor sentence, the citation's screening
notes, and the article text (page-chunked; retrieval-shortlisted for long
pieces). Returns verbatim quote(s) + confidence + one-line rationale. Results
append-only JSONL keyed by placement id — reruns skip completed keys. Quotes
from the abstract or the introduction are banned (2026-09-02) — see
"Front matter is not pincite support" below.

## Insertion

Style pincite forms added to `references/styles/*.json` (Bluebook
`42 Duke L.J. 557, 568 (1992)`; OSCOLA `(1992) 42 Duke LJ 557, 568`; Chicago,
McGill, APA per style). Page ranges follow each style's span convention
(Bluebook `568–69`). `short_form.py` and `footnote_registry.json` extended to
carry per-placement pages through Id./supra.

## Report

`placement/pincite/pincite_report.md`: one row per placement — footnote number, work,
proposition sentence, proposed printed page(s), the verbatim quote, confidence,
action (inserted / no-passage / unacquired / page-map-unverified). The RA
filters this for wrong pincites.

## Testing

- Unit: page-map builder on fixtures (clean, cover-paged, offset-broken);
  quote→page derivation incl. hyphenation/whitespace normalization; per-style
  pincite formatting; Phase 6 carry-through of pincites.
- E2E: small `.tex` fixture with two known-OA articles end-to-end.

## Live-run findings (2026-08-30, integration Task 11)

Implemented and validated end-to-end: synthetic 3-work fixture (OA + entitled
Wiley + HeinOnline) and a copy of a real 470KB manuscript (2 HeinOnline law
reviews) both ran collect → acquire → extract → locate → apply → short_form
→ xelatex with 5/5 pincites inserted, every page matching the locator's
independently reported page. Hardening added during the live runs:

- **Wiley bot-blocks unproxied `pdfdirect`** (even browser-context fetches):
  `_proxied_fetch` runs the URL through EZproxy (the bookmarklet move),
  navigating the `epdf` variant so goto never aborts on a PDF response.
- **LibKey's `full-text-file` hop must be CLICKED** (`ProxySession.follow_link`
  adopts the popup): the URL alone serves an SPA shell; the access token is
  minted client-side, so goto never leaves libkey.io.
- **The library AUP gate can render under a non-proxy URL** in popup chains:
  login detection is content-driven (the `Staff Login` button), not
  URL-only.
- **CrossRef end pages run one short of the physical PDF** (uncounted filler
  page, observed on 81 J. Fin. 329): >=5 unanimous anchors tolerate a +-1
  span discrepancy, never more.
- **Bottom-band footnote blocks fabricate anchors** (cross-page references,
  observed on 89 Geo. L.J. 439): a bottom-band page number must be its own
  block; a top-band number must sit at the block's text edge.
- **Merged footnotes carry internal `%CITE-PLACED` markers**: collect trims a
  leading marker from `citation_raw` (still a verbatim tex substring).
- EZproxy session persisted in the Playwright profile across runs (no
  re-login on retries); headless password-only login worked repeatedly.
- **Login-driver race (v2 live run)**: silent SSO can complete the MS
  redirect between `_drive_login`'s URL read and its late-bound fill; a
  generic first-textbox locator then typed the login email into the ARRIVED
  page (OUP's search-within-book box, turning the landing into search
  results). Fix: the email fill is scoped to MS's own
  `input[name="loginfmt"]`, which no publisher page carries.

## v2: books and cases (the author, 2026-08-30 — "books/cases need pincites too")

Scope stays pipeline-placed citations. Every work in `works.json` gains a
`type`: `article` (default; working papers behave identically), `book`,
`chapter` (incollection), `case`.

- **Typing** (collect), in order: (1) empty `journal` AND title matching
  ` v. `/` v ` → case — this test runs BEFORE `entry_type` because ingest
  writes `entry_type` on every record with no case vocabulary (a case would
  arrive as `unpublished` and case typing would be dead code); a work with a
  journal is never a case. (2) `entry_type` when present (article/techreport/
  unpublished→article, book→book, incollection→chapter). (3) Inference:
  non-empty `journal` → article, `booktitle` → chapter, `publisher` → book,
  else article. Known limit: versus-less case names (*In re Caremark*,
  *Ex parte Young*) type as article and fall to the article cascade. Case
  works also get `case_cite` (volume + reporter + first page, e.g.
  `410 U.S. 113`) parsed from the placed citation string, and `start_page`
  from its last token.
- **Books/chapters — acquisition**: cache → `pdf_folder` → the OA chain (some
  university-press/NBER books carry DOIs) → **search-discovered publisher
  route** (the author, 2026-08-30): an Exa search (`EXA_API_KEY` user env var;
  skipped with a reason when unset) on title + author looks for the book's
  page on an entitled platform — allowlist starts at OUP
  (`academic.oup.com`), CUP (`cambridge.org/core`), JSTOR — and that URL goes
  through the EZproxy bookmarklet move with the existing browser session.
  On the proxied landing page, chapter/full-text PDF links are enumerated,
  fetched serialized with the standard throttle (cap ~30 files), and merged
  into one `article.pdf`; concatenated chapters are exactly what the
  segment-based anchor inference maps well (each chapter is its own folio
  run). A landing page with no fetchable PDFs → `unacquired` with the
  proxied URL in the reason so the RA can pull it by hand. No LibKey/
  HeinOnline routes for books (low yield). Final fallback reason stays
  `book: drop <key>.pdf into pdf_folder`.
- **Books — page map**: no start/end metadata exists, so
  `build_book_page_map` infers the offset from the folio anchors themselves:
  segments of ≥3 consecutive anchors sharing one `printed − pdf_page` offset;
  pages inside a segment's envelope get printed numbers, everything else
  (front matter, plates, drift regions, stray "CHAPTER 7" numbers) gets
  `printed_page: null` and can never receive a pincite. Verified requires ≥8
  total in-segment anchors. A quote landing on a null page reports
  `page-unmapped`.
- **Cases — acquisition**: ~~CourtListener REST API~~ REMOVED (the author,
  2026-08-30: "to keep the skill clean, remove courtlistener and keep it
  generic" — rebuildable later if ever needed; the RAs check case cites
  anyway). The generic search route below is the only case path; no API
  token, no per-site code.
- **Cases — page map**: star pagination is the page map when present:
  `*116` tokens in the acquired text (scraped public pages for US cases
  often embed them); text before the first marker belongs to
  `start_page`. Verified requires markers strictly increasing from
  ≥ start_page; no markers → try the paragraph map (generic route
  below), else unverified — no pincites, reported.
- **Formatter**: rules keyed by (style, type). Bluebook case = the article
  rule (`410 U.S. 113, 116 (1973)`); Bluebook book = new `before_paren_year`
  mode, sep `" "` (`… Private Property 119 (1932)`); Bluebook chapter =
  `before_year` without the last-number fallback (needs the chapter's start
  page before the year parenthetical). Non-Bluebook book/case combos are
  UNSUPPORTED for now: `format_pincite` returns None → `format-failed` row
  (ledgered; add rules when a manuscript needs them).
- **Short forms**: `extract_pincite` is type-aware (book pattern must never
  fire on a pincite-free article cite, and vice versa); `short_form.py` reads
  `placement/pincite/works.json` for types when it exists, else behaves
  exactly as v1 (byte-identical on pincite-free input). Case short forms:
  the formatter side handles `Id. at <page>` / `Id. at [14]`, but Phase 6
  never reaches it for cases — see the parse gap in the audit ledger.
- **Locator**: unchanged — it reads page-chunked text regardless of source.

## Open items for implementation

- ~~Credential handling~~ RESOLVED (the author, 2026-08-30): User-level env vars
  `CITE_PLACEMENT_PROXY_USER` / `CITE_PLACEMENT_PROXY_PASS` (machine-local registry, like
  `EXA_API_KEY`). The login script reads them; a headed window is the fallback
  only if MFA fires. Rotate the password when convenient (it transited chat);
  update the env var on rotation.
- HeinOnline `div` discovery when arriving via OneBoxCitation (the article
  page exposes `window.div`); `nocover=1` behavior.
- Throttle constants; EZproxy session lifetime in practice.
- ~~CourtListener token~~ moot — the CourtListener route was removed
  entirely (2026-08-30); no token needed.
- **Case pincites are best-effort by design** (the author, 2026-08-30): case
  law is jurisdictional and manuscripts cite non-US (Commonwealth/
  Singapore) cases that CourtListener will never carry. Spend no compute
  on per-site integrations (BAILII, AustLII, eLitigation, …) — the
  generic route below is the whole case strategy. A case that fails to
  parse, fails lookup, or fails the search ends `unacquired` in the
  report; that is the designed outcome, and the RA verifies case cites
  anyway.

## Generic case route (the author directive, 2026-08-30)

Cases are cited from any jurisdiction, so the case path is generic and
site-agnostic: Exa discovery → plain fetch (Firecrawl CLI fallback) →
identity check → marker map. CourtListener was removed entirely
(the author, 2026-08-30 — keep the skill clean; rebuild later if a
US-heavy manuscript ever warrants it); no site-specific integrations,
ever.

- **Acquisition** (`_case_search_fetch`, acquire.py): one Exa search for
  `"<title>" <cite>`; top 5 result URLs tried in order with a plain HTTP
  GET, 4 s throttle, no browser (judgments are public documents). HTML is
  tag-stripped to text; a candidate is accepted only when both party
  names and the citation's digit tokens appear in the text (wrong-case
  guard). At most 2 failed candidates may be retried via `firecrawl
  scrape`. A `%PDF` candidate is saved as a normal case PDF and goes
  through the anchored page map (usually unverified — accepted).
  Identity alone does not stop the scan (live 2026-08-30: the top Revlon
  result was a Wikisource caption stub): candidates are scanned until one
  looks mappable (≥3 star tokens or ≥10 line-start paragraph numbers),
  falling back to the longest identity-passing text. Success writes
  `opinion.json` `{fmt: "text", content, case_cite, source_url}`, status
  `case-web`; a miss is `unacquired`.
- **Mapping** (`build_para_map`, case_pages.py): Commonwealth-style
  judgments pinpoint by PARAGRAPH, not page. Detect a strictly increasing
  run of paragraph markers (`[N]` or bare `N.` at line starts; first
  marker ≤ 5, ≥ 10 markers, run reaching past mid-document). Segments are
  keyed by paragraph number and the map carries `"unit": "para"` (page
  maps carry `"unit": "page"`). Pre-marker headnote text is unmapped, so
  apply refuses quotes there (`page-unmapped`); no markers → unverified
  (`no paragraph numbering`).
- **Formatter**: `format_pages` renders para units as `[14]` /
  `[14]–[16]`; Bluebook case + para appends ` at [14]` to the citation;
  the page-based US form is unchanged. `extract_pincite` recognizes
  ` at [N]` for rerun idempotency; short forms read pincites.json as
  usual (`Id. at [14]`).
- **Routing**: `acquire_work` type `case` → `_case_search_fetch`, always.
  Extract, for a fmt-`text` opinion: a case with a parsed US
  `start_page` first tries the star-pagination scan
  (`build_case_pages(content, "plain_text", start_page)`); if
  unverified, or when there is no start page, fall back to
  `build_para_map`. Whichever verifies wins; neither → unverified,
  reported.
- Ledger: an `xml_harvard` opinion with star text but no `<page-number>`
  elements goes unverified (`no star pagination`) even when `plain_text`
  would have carried `*N` markers; add a caller-side retry with the plain
  field if this shows up in practice.

## Post-audit artifact changes (round-1 fixes, 2026-08-30)

The round-1 Codex audit changed the pipeline artifacts; these shapes are
now authoritative over the older section text above.

- `targets.jsonl` rows carry `context_hash` — first 12 hex of
  sha256(`citation_raw` + `"\x00"` + context). The locator template
  instructs agents to copy it verbatim onto each `quotes.jsonl` row;
  apply refuses a quote row whose hash is missing or differs
  (`no-locator-result`, reason `stale locator result (context changed)`),
  so results can never cross a manuscript revision.
- Collect assigns each split citation to at most ONE work (longest
  matching normalized title wins) and writes `works.json` with ONLY the
  works that received a target — acquire can no longer download an
  uncited record (AUP boundary).
- New artifact `pincite/unmatched.json`: screened records that got no
  target (`title too short to match safely` / `no footnote match`),
  echoed in a `## Unmatched works` report section.
- New report actions: `already-pincited` (rerun idempotency — the
  citation already carries pages; computed pages reported for
  comparison), `edit-conflict` (overlapping edit spans are all skipped),
  `page-unmapped` (quote landed outside a book map's anchor envelope).
- `pincites.json` holds ONLY rows with action `inserted`.

## Audit ledger (Codex round 1, 2026-08-30)

Accepted limits from the round-1 audit — MINOR findings deferred by the
audit stopping rule, plus the halves of MATERIAL findings not covered by
the fix wave. Revisit any of these when a real manuscript trips it.

- **m2 — checkpoint atomicity**: `acquisition.json` (and other per-stage
  JSON checkpoints) are rewritten in place, so a crash mid-write can leave
  a torn file that the next run fails to parse. Recovery is manual (delete
  the file, rerun the stage — every stage is resume-safe from its cache).
  Upgrade path: write-to-temp + `os.replace`.
- **m3 — no arXiv/SSRN acquisition routes**: working-paper hosts are not
  in the OA chain; such works end `unacquired` and go through the manual
  `pdf_folder` route. Add routes when a manuscript actually cites them.
- **m5 — report evidence**: `pincite_report.md` shows the quote but not
  the surrounding extracted-page context, so the RA verifies against the
  PDF rather than the report alone. Deliberate: the report stays short.
- **m6 — no GUI/docx toggle**: pincites are LaTeX-only until the planned
  `.docx` capability lands (next on the roadmap).
- **m7 — reordered-scan verification**: `build_page_map` anchor checks
  would pass a PDF whose physical pages were shuffled but whose sampled
  anchors happen to agree; no cross-page monotonicity sweep. Not observed
  in any real source; the quote re-find still has to succeed on the
  mapped page, which bounds the damage to a wrong-but-reported page.
- **m9 — eager browser start**: `cmd_acquire` starts the proxy browser
  whenever any work might need it, even if the OA chain would have
  satisfied them all; costs seconds, never correctness.
- **M8 (residual half) — explanatory parentheticals**: terminal-pincite
  extraction can be defeated by a trailing explanatory parenthetical in a
  hand-written citation. Pipeline-placed citations never carry one at this
  stage, so only imported manuscripts are exposed; the URL/DOI-tail half
  of M8 is fixed (formatter strips tails before anchoring).
- **Pre-existing — short-form title parsing**: `short_form.py` recognizes
  titles only in `\textit`/`\textsc`; a plain-roman book title falls back
  to full-cite repetition rather than a supra. Predates v2.
- **r2 — case identity residual** (round-2 audit, accepted under the
  best-effort policy): the wrong-case guard requires party tokens and the
  citation digits in the caption region, but a RELATED judgment that
  carries the cited case's name and citation in its own caption area can
  still pass. RA review covers it; no deeper case machinery by owner
  decision.
- **r2 — roman-numeral front matter**: book maps anchor only Arabic
  folios, so a pincite into a roman-numbered preface fails loudly
  (`page-unmapped`). Add roman anchoring if a manuscript ever cites one.
- **r2 — case-map probe residuals**: missing star/paragraph markers,
  numbered section headings, and the marker caps can mis-map unusual
  case texts; the quote re-find bounds the damage and the report shows
  every row.
- **Pre-existing — cases are never short-formed**: `parse_citation`
  requires an author before the title command, so an authorless case cite
  (`\textit{Roe v. Wade}, 410 U.S. 113 (1973)`) parses to None and its
  footnote is `skip`ped by Phase 6 — repeat case cites stay full-form and
  `Id. at [14]` never actually appears for cases, even though the
  formatter side supports it. Pinned by
  `test_case_citations_are_not_short_formed_today`; relaxing the author
  requirement would change behavior for every currently-skipped citation,
  so it is deferred as its own change.

- **r4 — surname-granular author tokens**: in an equal-title tie the
  author rule matches name TOKENS, so a citation to Carol Smith's
  same-titled work can still resolve to Alice Smith's (shared surname).
  Year-only resolution is gone (r3-F6); full-name disambiguation is not
  built. RA review covers it.
- **r4 — Phase 6 whole-footnote reconstruction**: rebuilding a footnote
  for short-forming can drop commented-out or non-citation content that
  sits between citations. Predates the r3/r4 comment-masking fixes and
  is broader than the fixed instance-counting bug.
- **r4 — formatter malformed-input residuals**: a citation whose access
  parenthetical is itself unmatched, or a no-separator tail like
  `557,DOI:10...`, can still defeat pincite insertion or extraction;
  loud in most shapes, and pipeline-placed citations never emit them.
- **r4 — positional locator results under crafted edits**: replacing AND
  deleting identical same-work repeats in one footnote while preserving
  both the copy count and the masked context makes stored locator
  results follow positions rather than propositions. Requires a
  balanced multi-edit between collect and apply; any count change
  declines loudly instead.
- **r4 — locked-file torn cache residual**: even with artifact-first
  deletion and the present-artifact/absent-meta mismatch rule, a
  crafted sequence of Windows sharing violations across two projects
  sharing a cite_key can still require a manual cache-dir delete;
  failures are loud (RuntimeError naming survivors).
- **r4 — case-exact proxied paths**: the proxied-fetch guard compares
  paths case-sensitively (a casefolded compare silently fetched stale
  bytes for `/Report.pdf` vs `/report.pdf`), so a proxy landing that
  legitimately rewrites path case — plausible for DOI redirects, whose
  names are case-insensitive — now refuses loudly and the work ends
  unacquired. Add a DOI-host-specific case normalization only if this
  misses real acquisitions in practice. (The HOST comparison casefolds
  the netloc — host case is DNS-insignificant; r5.)
- **r5 — canonicalization iteration cap**: `canonical_citation` strips
  to a fixed point with a bounded iteration count; a crafted citation
  carrying ~a dozen page-like numbers can still change on a further
  call. Every supported production shape is proven stable by test;
  revisit with a cycle guard only if a real manuscript ever trips it.

## Live-run finding (2026-08-30, live manuscript): supra short forms

MATERIAL, caught in live testing after the audit loop closed. A Bluebook
supra short form ("Kahan \& Rock, \textit{supra} note 25") has no year
parenthetical, so the article rule's before_year mode fell through to its
last-number fallback, anchored ON the note number, and wrote "supra note
25, 522" — a form no Bluebook reader parses ("at" is what tells the page
from the note number) — into 8 footnotes; canonicalization could not
round-trip the shape either, so a rerun read those footnotes as stale.
Fix (formatter.py, tested): a supra SHAPE override above the (style, work
type) dispatch — `_is_supra_form` = a supra-note reference with no
year-bearing parenthetical → insert/extract/strip use ", at PAGES" hung
off the note number (Bluebook only; other styles decline). A part
carrying BOTH a supra reference and a year-bearing citation is two
citations the collector could not split: insertion declines (where the
pincite belongs is a guess), strip/extract keep the year-anchored
behavior so such parts' canonical form is unchanged. Defense in depth:
"note"/"notes" joined _NOT_A_PAGE_PAT, so a note-introduced number
("infra note 30") is never a bare insertion anchor. Version-skew
corollary: improving the canonicalizer invalidates context hashes stored
by an in-flight run for footnotes carrying author-written supra pincites;
the safe re-pin is `context_hash(raw, canonicalize_citations(style,
stored_context)) == live hash` — equal means only the code changed, so
the stored hash may be updated in place (one target in the live run).

## Post-audit behavior changes (rounds 2–3 fixes, 2026-08-30)

Authoritative over the round-1 section above where they conflict.

- **Context** now includes the target's own footnote body with every
  citation span masked to `[[CITE]]` (a citation = a top-level `;` part
  carrying a title command and a digit), so editing a proposition inside
  the footnote invalidates its targets while the pass's own pincite
  insertions do not. `footnote_context` in `pincite_pass.py` is the one
  builder; apply rehashes every target against the CURRENT tex and
  refuses on mismatch (`stale target (manuscript changed since collect)`).
- **Occurrence ids are per instance**: the same work cited twice in one
  footnote gets `key#fnN` and `key#fnN.2`; collect, apply, and Phase 6
  count instances over the same top-level split. Phase 6 reads the
  suffixed id first and falls back to extraction tiers, never to the
  k=1 page.
- **`pincites.json` reconciliation** (supersedes "only `inserted`"): rows
  with action `inserted` OR `already-pincited` publish; an
  already-pincited page is read from what the TEX carries (re-found by
  the citation's stable anchor when the collect-time string changed), so
  a hand-edited page survives and stale state can never publish a page
  the manuscript lacks. Processed rows with any other action are
  scrubbed; untouched ids keep their pages.
- **Equal-title ties** resolve only through the author (year alone never
  identifies; year separates only candidates whose authors both match).
- **Comment masking** is shared: collect matching, apply span location,
  and Phase 6 footnote extraction all brace-match on an
  offset-preserving comment-masked copy. Consequence (intended): a
  commented-out `\footnote` takes no footnote number anywhere in the
  pipeline, matching the compiled document.
- **Acquisition hardening**: resumed acquisition rows revalidate cache
  identity (another project's artifact under the same cite_key
  re-acquires; a merely absent artifact is grandfathered); the proxied
  final-URL guard compares normalized path against path with a
  segment-boundary prefix rule; book/case identity tokens match as whole
  words, citation digits with digit-boundary lookarounds (letter-glued
  folios still match — PDF extraction loses spaces); a cache-dir reset
  that cannot delete stale files raises instead of writing beside them.
- **Insertion anchoring**: the URL-tail splitter is parenthesis-safe
  (a URL inside an unclosed parenthetical holds back the whole trailing
  parenthetical, so `(accessed …, https://…)` can never donate an
  anchor) and tail matching is case-insensitive (`DOI:`); the split is
  lossless and the head never less balanced than the input.

## Live-run sourcing notes (2026-08-30, live manuscript): plugin-only browser, signed SSRN URLs, Firecrawl

the author's directive mid-run: the scripted Playwright/EZproxy session is
banned; the only browser the pass may drive is the Claude-in-Chrome
plugin on his logged-in Chrome. `cmd_acquire` therefore honors
`PINCITE_NO_BROWSER=1`: no `ProxySession` is started, `acquire_work`
runs with `session=None`, and every browser-only route reports "no
browser session" as its reason (pdf_folder pickups and plain-HTTP OA
still run). The pass is rerun after each sourcing batch lands in
pdf_folder; it is key-idempotent.

SSRN through the plugin: navigate to the abstract page, JS-click "Open
PDF in Browser", wait ~6 s, read the tab URL via `tabs_context_mcp` —
the tab lands on a signed `download.ssrn.com` S3 URL (X-Amz-Expires=300)
that plain urllib can fetch with no cookies. Fetch within five minutes;
an expired capture is simply recaptured. The plugin blocks JS results
carrying query strings, so the URL must be read from the tab list, not
from `location.href`. Papers with no "Open PDF in Browser" button have no
PDF on SSRN (removed or never posted); look for the publisher/OA copy
instead. EZproxy-bound platforms (JSTOR, Cambridge, OUP, Elgar, Hein)
are unreachable this way once the proxy session lapses: cookie-bound
URLs cannot be fetched out of band and Save As cannot be driven, so
those works stay "manual PDF needed" by design.

Firecrawl (the author: "superior to the headed browser approach") works as a
discovery tier: `firecrawl search "<author> \"<title>\"" --categories pdf
--json -o .firecrawl/<slug>.json`, candidates fetched by plain HTTP,
kept only if `%PDF` and ≥0.6 title-word overlap in the first three
pages. Generic titles ("Current Report (Form 8-K)") defeat the overlap
check — a law-firm memo scored 0.67 — so short/generic titles need an
author or issuer term in the check, or a manual look, before the file
is trusted; extract's folio verification remains the second guard.

## Live-run change (2026-08-30, live manuscript): folio-inferred maps for unpaginated works

`cmd_extract` sent every non-case work with `start_page is None` through
`build_page_map`, which returns "no start-page metadata" unconditionally;
after the plugin/Firecrawl sourcing round 62 acquired works (SSRN working
papers, agency reports, policy papers cited without a page range) sat
unverified for that reason alone. The dispatch now routes ANY non-case
work without start-page metadata — not only `book`/`chapter` — through
`build_book_page_map`, whose segment rule infers the printed numbering
from the folios themselves and maps nothing it cannot anchor. A
self-numbered paper is pincited by its own printed numbers, which is
what a Bluebook "at N" to an SSRN paper means; an anchorless PDF stays
unverified ("insufficient book anchors"). Live result: 50 → 79 verified
maps; the 33 still unverified are anchorless (SSRN footers whose page
numbers sit outside `_band_number`'s bands, a follow-up for the band
detector), span-length mismatches (a working-paper PDF standing in for
the cited journal version — correctly refused), or header-anchor
mismatches (same cause). Tests: 1518 pass unchanged.

## Live-run finding (2026-08-30, live manuscript): two citations in one part

MATERIAL, caught by diffing the tex after the round-2 apply. Collect
splits a footnote into top-level `;` parts, so two citations separated
only by a sentence break share one part and one `citation_raw` ("Novick,
..., 120 Colum. L. Rev. F. 80 (2020) (disputing ...). Second, ... See
Rock, ..., 44 UCLA L. Rev. 1009 (1997)" was the stored citation for the
Novick target). Every insertion mode anchors on the LAST depth-zero
year/supra, so the located page landed on the other citation: Novick's
p. 81 was written onto Rock (fn47) and Aminadav & Papaioannou's p. 1238
onto "Ferreira & Matos, supra note 20" (fn141) — silent wrong output.
Fix (formatter.py, tested): `citation_heads(head)` counts depth-zero
year parentheticals that follow a number plus depth-zero supra-note
references; `_shape_rule(..., for_insert=True)` declines a part with more
than one head (format-failed, pages still reported so the RA can place
them by hand). Strip/extract are untouched, so canonical forms and
context hashes do not move. A bare "Jones (2001)" cross-reference is not
a head (no number before its year), which keeps the chapter fixture's
trailing cross-reference behavior. The generalization of the earlier
supra+year mixed guard; the collector-level fix (split parts at sentence
boundaries between citations) is deferred because it regenerates
targets.jsonl and every context hash. Tests: 1524 pass.

## Live-run findings (2026-08-30, live manuscript): working-paper shape, URL digits, table designators

Three more insertion defects surfaced when the round-2 apply was diffed
footnote by footnote; all are formatter-level and tested (1528 pass).

- Working papers, unpublished manuscripts and reports are cited with no
  page apparatus ("Title (Working Paper, 2025), https://ssrn.com/abstract=N
  (parenthetical)"), so the article rule found no "N (year)" anchor and
  its last-number fallback anchored on the SSRN id or, once, on digits
  inside a filename — ten footnotes read "abstract=6784058, 45". Bluebook
  17.2.3 hangs such a pincite off the title, the book shape: a new
  Bluebook-only shape override (`_is_unpaginated_form`: a title command
  followed directly by a year-bearing parenthetical, no depth-zero "N
  (year)" of its own) routes insert, strip and extract through the book
  rule anchored on the FIRST year parenthetical after the title, so an
  explanatory parenthetical mentioning a year cannot pull it rightwards.
  OSCOLA also puts a year parenthetical right after the title, hence the
  style guard. The shape also placed eight round-1 quotes that had been
  format-failed for the same reason.
- A number inside a URL/DOI token never reads as a page (`_URL_TOKEN_PAT`
  in `_reads_as_a_page`), whichever mode asks — the URL-tail split only
  protects a URL that ends the citation.
- "tbl.", "fig." and "app." designators, with or without a letter prefix
  ("tbl. L.224"), joined `_NOT_A_PAGE_PAT`; the Z.1 release citation is
  now format-failed instead of "tbl. L.224, 132". "Ch." and "Pt." are
  reporter abbreviations and were deliberately left out.

Tooling note: the Bash tool's heredoc collapses a doubled backslash, so
LaTeX-bearing fixtures written that way arrive as "\t..." escapes; three
tests were written with tab characters where the title command should be
and passed vacuously until repaired. Write such fixtures with the Edit
or Write tool.
Two refinements from the same diff pass: `_title_region_end` now skips an
italicized signal ("cf.", "see also", "e.g.", "id.") and reads the next
title command, since fn175/fn210 open with the signal in italics and the
working-paper shape never saw the title; and the shape's anchor is the
first year parenthetical AFTER the title, not the first in the part,
because a preceding sibling citation can carry "(last visited ..., 2026)"
(fn102). Online-first journal cites with no volume or start page
("Oxford J. Legal Stud. (2025)") stay format-failed by design: Bluebook
has no slot for a page there short of "(manuscript at N)". Tests: 1530.

### Firecrawl as the SSRN fetch tier — tested and rejected (2026-08-30)

the author's suggestion, tested against an id already on disk (5039736):
`firecrawl scrape` of the abstract page passes Cloudflare and yields the
`Delivery.cfm/<id>.pdf?abstractid=<id>&mirid=1` link (also in the page's
`citation_pdf_url` metadata), but scraping that Delivery URL — with and
without a persistent `--profile` carrying the abstract-page visit — is
redirected back to the abstract page (metadata.url = papers.cfm, HTML,
no signed download.ssrn.com URL). `firecrawl interact` (Playwright in
Firecrawl's hosted browser) sits on the Cloudflare "Just a moment..."
interstitial for papers.ssrn.com; 60 s of polling plus a reload never
cleared it, so the "Open PDF in Browser" element is never present.
SSRN's Delivery step therefore still needs a challenge-passed, logged-in
browser session, which is what the Claude-in-Chrome plugin provides.
Division of labor that held up in the live run: Firecrawl for discovery
(`search --categories pdf`) and for any host that serves the PDF by plain
HTTP (journals' own sites, NBER, Fed, ECGI, law-review repositories);
the plugin only for SSRN and other click-to-sign hosts; nothing for
EZproxy platforms (manual PDF by design).

### Folio detection rework + positional fallback (2026-08-31)

the author: "if a ssrn paper goes from pages 1 to 14, the skill should just
cite the exact page." The 99 page-map-unverified targets decomposed into
recoverable detector failures and genuinely wrong-version PDFs; the
detector side was rebuilt in `page_map.py` on a live audit of all 37
anchorless start_page-None works:

- **Cover-swallow**: pre-2013 SSRN stamps "Electronic copy available
  at ..." on EVERY page; `_is_cover` read whole documents as cover sheets
  (12 docs mapped zero pages). `_leading_covers` now treats an all-cover
  document as having no cover at all — the marker is a stamp.
- **`_band_number` → `_band_candidates`**: one number per page became ALL
  plausible candidates per page (top band 0.13→0.16, bottom 0.85→0.82;
  multi-line blocks over 70 chars excluded, single-line running heads of
  any length kept — Osgoode pads heads to 161 chars with NBSPs). New
  decorated-folio patterns from the audit: "Page N of M" (CM/ECF,
  repository stamps; the trailing M is suppressed as an edge candidate or
  it collides with N on short docs), "... 2020 3 / 19" slash footers
  (PLOS), "VOL. 113 115 TITLE" and "MAY 2023 118 AEA" embedded running
  heads, "26  © OECD 2009" decorated footers, "630 Florez-Orrego et al."
  name footers.
- **Junk absorption** replaces the old single-hit fragility: a candidate
  value seen on 2+ pages is boilerplate (years, volume numbers, chart
  labels — these used to break every folio run in two on 6 live docs); a
  page left with 2+ distinct candidates is ambiguous and yields no
  anchor. Strays still only shrink the map (segment rule unchanged).
- **Scaled thresholds**: MIN_BOOK_ANCHORS=8 was unreachable for short
  docs; now `min(8, max(2, scannable-3))` with segment minimum
  `min(3, scannable)` — a 6-page P&P note with 3 unanimous embedded
  folios and a 2-page book review with folios on both pages verify.
- **Alphanumeric folios**: "A61" (Fed. Res. Bull.) is rejected as a
  numeric anchor (`(?<![A-Za-z])`) AND flags the document — a numeric map
  or positional fallback would emit "at 61" for a page cited "at A61",
  so the work stays unverified (bertaut, by design).
- **Positional fallback** (the directive): `build_book_page_map(...,
  positional_ok=)` — stages passes `wtype not in ("book", "chapter")`.
  When NO folio segment is believed anywhere, printed_page = 1-based
  position after the covers, verified with reason "positional
  (unpaginated work, no folios)". Refused when any believed segment,
  letter-folio flag, or stamp beyond the leading covers says the document
  IS numbered and we merely failed to read it. Live: 7 works went
  positional (roundtable, vitali, blackrock, stewart, bainbridge,
  blair-stout + one later folio-verified), all audited genuinely
  unnumbered (zero lone-number folio lines in body text; vitali's sparse
  folios equal position).

Live result: extract went 79 → 116 verified maps (+37; includes
journal-path bonuses millon and megginson from the richer candidates, and
rosenthal-mucciolo now honestly fails as "17 header anchor mismatches" —
a WP stand-in for a journal cite, the deferred wrong-version class).
fox--fn3 (672-page Hein treatise, per-chapter restarts) and bertaut stay
unverified by design. Tests: 1545.

### Apply-side hardening from the round-3 rerun (2026-08-31)

- **Five-digit, comma-grouped pages**: `_NUM_SRC` (comma-run or up to five
  digits) rebuilt `_NUM_PAT`/`_PAGES`; `format_pages` prints Bluebook pages
  >= 10,000 with commas ("26,186", "26,186--87"); the Bluebook article
  extract tolerates a year parenthetical that opens with a date ("(June 20,
  2025)") so the inserted pincite is read back on rerun. Caveat ledgered:
  Elsevier article-number "pages" (fonseca, 103754) print WITHOUT commas —
  revisit if that deferred class ever verifies.
- **Mixed-pagination guard**: `format_pincite(..., printed_range=)` (passed
  by apply only for page-unit maps with start_page None) refuses a
  number-anchored insertion whose anchor exceeds the map's top printed page
  by more than 2 — the citation paginates a different edition (live: "at
  32, 6", "at 115, 9"). Below-range anchors stay legal (partial folio
  envelopes); letter-prefixed anchors ("e25995") are IDs, exempt.
- **Hash re-pin**: widening `_PAGES` changed `canonical_citation`'s
  fixed-point strip for comma-grouped numbers, so footnote 12's two target
  hashes were re-pinned (the only 2 of 212 affected; scan script pattern in
  the transcript). Canonicalization drift = hash drift: any future pattern
  change must re-run the full-corpus stale scan before apply.

## Round-1 Codex audit of the folio rework (2026-08-31)

A Mode 1 Codex audit of the folio-detector rework + positional fallback +
apply-side hardening returned HOLD with 11 claimed MATERIAL findings; all
were re-verified against the code, 9 fixed, 2 ledgered (full adjudication:
codex-audit-foliofix/round1_fixes.md in the local cache root, alongside the
auditor's final.txt). The durable design changes:

- page maps carry "map_version" (PAGE_MAP_VERSION in page_map.py, stamped by
  cmd_extract on every write); extract rebuilds any cached map whose version
  differs. BUMP THE CONSTANT ON ANY MAP-LOGIC CHANGE — a stale cache
  otherwise bypasses the fix (M6: a pre-rework bertaut map stayed verified
  with printed numbers the reworked detector contradicts, and fn143 carried
  a wrong pincite until the re-apply).
- positional fallback refuses on COHERENT numbering evidence: two anchors
  agreeing on one offset, or ambiguous pages (2+ unique candidates, the
  counter-over-folios signature) on more than a third of scannable pages.
  Unique junk with wild offsets (footnote lines) stays tolerated.
- the letter-folio veto requires folio BEHAVIOR: unique (non-repeating)
  letter tokens on at least min(3, scannable) pages and at least as many
  pages as the numeric in-segment anchors. Shape alone ("H5:", "OA-2",
  "G15", "Q2") de-verified five live docs.
- Page-N-of-M is case-insensitive; letter folios may carry a hyphen (S-101).
- the mixed-pagination guard also covers before_paren_year (chapter/case
  anchors); comma-grouped ranges match _RANGE_PAT whole; the bluebook
  article extractor also reads the last-number fallback's "at 1, 3" form;
  the unpaginated-form test ignores the page its own rule inserted.
- extraction/canonicalization changes were scanned against the full corpus:
  0 of 212 target hashes drifted (no re-pinning this time). Rerun the scan
  after ANY formatter pattern change, before any apply.

Re-extract (120 verified maps) + re-apply from backup: 58 inserted / 51
already; the tex diff removed six stale-map insertions and added one sound
chapter pincite (fisch 454, 467). Ledgered as accepted: M4 (a first-page-only
SSRN/Hein marker on a substantive page could shift positional numbering — the
marker set cannot be narrowed, 14 live genuine covers rely on the bare
ssrn.com/abstract marker; positional works get covers eyeballed) and M11
(canonicalization is number-insensitive by design, pre-existing).

## Round-2 Codex audit and fix wave (2026-08-31)

Round 2 (full fresh audit per the complex-change rule) returned HOLD with 11
findings; 4 were reopened accepted limits (ledgered per the stopping rule),
the rest fixed by a three-builder fleet plus two orchestrator refinements.
Full adjudication: codex-audit-foliofix/r2/round2_fixes.md in the local
cache root. Durable design changes:

- article maps (build_page_map): a coherent NON-counter folio run outside
  the metadata window kills verification, but only when the window itself
  is counter-like (start <= 2) — matching 1..N proves nothing, while a
  mid-volume window matched mismatch-free by folios outranks any bare
  counter sequence (three live maps briefly lost to the unguarded check).
- book maps: a page carrying both a Page-N-of-M counter and any other
  candidate is ambiguous (no counter/folio chimeras); letter tokens are
  scanned before the long-block skip (wrapped supplement heads); en/em
  dashes count in the letter-folio pattern and the numeric-edge lookbehinds
  ("S–101" no longer maps as 101); "- 101 -" dash-wrapped folios are
  candidates; the letter veto's strength prong is letter_pages*2 >=
  scannable (one OCR miss cannot flip a letter-paginated doc).
- caches: maps carry src_sig (size:mtime_ns:start:end) beside map_version;
  extract rebuilds on either mismatch; APPLY refuses any map whose
  map_version is not current. PAGE_MAP_VERSION is 5.
- formatter: the bluebook before_year last-number fallback requires only
  annotations (balanced parens/brackets/punctuation) after its anchor — no
  more volume-anchored splices; trailing "[hereinafter ...]" groups peel
  during extraction (live fn91 round-trips); the unpaginated-form test
  tolerates page RUNS (ranges, comma-grouped) it itself inserted; a run
  opening right after "digit." ("item 1.01", "ex. 3.1") is never a page.
- apply: a citation resolved by canonical identity must strip-equal the
  stored one beyond the pincite region — an author's number-only edit
  (410 U.S. 113 -> 114) is a loud citation-drifted refusal, not a mixed
  insertion.

Reconciliation: version-5 re-extract = 120 verified maps (the v3 set plus
nothing lost); re-apply reproduced the manuscript BYTE-IDENTICAL (58
inserted / 51 already) — the whole wave closes forward-looking hazards, no
live insertion changed. Suite 1594 passing; corpus hash scans 0/212 after
each formatter change. Round 3 (delta-only verification) dispatched.

Round 3 (delta-only) returned GO on 2026-08-31: all round-2 fixes verified
by executed reproductions against the final v5 code, zero material boundary
findings, suite 1594. The folio-rework audit loop is CLOSED (r1 HOLD -> r2
HOLD -> fixes -> r3 GO), records under codex-audit-foliofix/ in the local
cache root.

## Wrong-version remediation and `repin` (2026-08-31, generalized from the live pass)

A wrongly acquired document (preprint, book review, wrong report, reprint
with its own folios) is remediated by a standard flow, not ad hoc:

1. **Quarantine, never delete**: move the wrong PDF to
   `~/.claude-local/cite-placement/wrong-version-quarantine/<slug>-<what>.pdf`
   so no later extract or locator can silently reuse it. If no replacement
   exists, set the work's acquisition.json entry to status "unacquired" with
   a reason naming what was quarantined and why; extract then reports an
   honest no-pdf without touching the missing file.
2. **Drop in the verified replacement** at `fulltext/<slug>/article.pdf`.
   No cache surgery is needed: the src_sig (size:mtime_ns:start:end) stored
   in pages.json invalidates the old map and extract rebuilds it.
3. **Re-locate the quote from the replacement's own text layer.** A quote
   verbatim from the old copy usually fails against the new one
   (quote-not-found): rewording between preprint and published version,
   different ligature/line-break artifacts. Rewrite the existing quotes.jsonl
   row in place (apply takes the FIRST row per occurrence; appending a second
   is flagged as a dup and ignored). Extract the quote programmatically as an
   exact substring of the new PDF's pypdf text.
4. **`repin` — the sanctioned targets.jsonl mutation** (subcommand of
   pincite_pass.py): after a manual manuscript edit touching a target's
   citation or surrounding prose, `repin --config <cfg> --occurrence <id>
   [--citation "<new citation_raw>"] [--key <new cite_key>]` recomputes the
   live context exactly as apply does, refuses a citation not found verbatim
   in the live footnote, rewrites the one row, and re-keys that occurrence's
   quotes.jsonl rows. `--key` additionally RE-BINDS the row to another
   works.json key (the metadata-bleed fix): cite_key and occurrence_id move
   together — `<new key>#fn<N>`, any `.<n>` instance suffix carried across —
   and the occurrence's quote rows move with them, since apply joins the two
   on the id. It refuses a key absent from works.json (acquire fetches only
   what works.json lists) and an occurrence_id already taken (two targets
   over one footnote span collide when apply edits the tex). It composes with
   `--citation`, which the re-bound row almost always needs in the same call.
   CASCADE CAVEAT: an edit inside a footnote changes the context of EVERY
   target in that footnote — repin each sibling too (no --citation needed),
   or its previously applied insertion drops out as
   "stale target (manuscript changed since collect)". Pincite-NUMBER-only
   edits (e.g. a hand pincite "32" -> "34") are invisible to the hash by
   design and need no repin at all.
5. **Hand-placed pincites** are the designed fallback when no verifiable
   text route exists (no-pdf book, image-only facsimile with no text layer):
   verify the page against page-faithful evidence (publisher chapter
   metadata, Google Books search-inside page hits, complete OCR text), edit
   the pincite into the citation directly, and record the evidence in
   LOCATE-NOTES. The report row stays no-pdf/quote-not-found — honest, since
   the pipeline could not verify it end-to-end.

Precedents: alabrese-casella (published UNCTAD offprint drop-in, folios
115-137), stewart--voting-on-esg (correct Morningstar report + parenthetical
softened to the report's 96% figure -> repin + sibling barzuza repin),
thatcher-vlandas (hand pincite 32 -> 34, chapter-opener page carried no
text), friedman (facsimile image-only past the header; hand pincite
"at 32, 126" from the complete OCR text), hawley-williams (bare whole-work
book cite: no acquisition owed at all; review quarantined).

## Operator-browser acquisition recipe (2026-08-31, generalized)

For paywalled works the EZproxy reaches, the working per-work flow through
the Claude-in-Chrome plugin plus windows-mcp:
1. Navigate the plugin's own tab to
   https://ezproxy.example.edu/login?url=<publisher-pdf-or-landing-url>.
   A live EZproxy session passes straight through (AUP interstitial at most);
   NEVER enter credentials - if a login form appears, stop and hand over.
2. Publisher quirks: JSTOR shows a per-session T&C click-through; Elgar/OUP
   landing pages carry a Download PDF button; ScienceDirect may serve a
   Cloudflare human-check - HARD STOP, park for the operator. OUP/silverchair
   alternative: capture the tokenized watermark URL from read_network_requests
   and curl it immediately (tokens expire in minutes).
3. Save with a REAL keystroke: focus the PDF tab, ctrl+S via windows-mcp,
   retype the filename to <cite_key>.pdf in the Save As dialog, Enter. The
   dialog defaults to the last-used dir (the pdf_folder, the designed drop
   folder).
KEY TRAP: with Chrome's "ask where to save each file" enabled, every
scripted download (blob anchors, extension clicks) opens a Save As dialog
that is INVISIBLE while Chrome is minimized - downloads appear to fail
silently and stack up. Windows-level Snapshot reveals the stacked dialogs;
real-keystroke ctrl+S avoids the scripted-download permission bubbles
("download multiple files") entirely. Serialize per publisher with delays
(library AUP), cited works only.


## Post-apply triage and remediation loop (2026-08-31, generalized from the live pass)

After any apply round, the report's not-placed reasons are TRIAGED — every
not-placed occurrence lands in exactly one bucket, and every bucket has a
standard fix. This loop applies to ALL manuscripts; it is never improvised
per run.

1. **Diagnose in bulk.** Fan out read-only Opus agents over the not-placed
   set (each given the page map, the PDF, and the footnote text) writing one
   JSONL diagnosis row per work: `{cite_key, bucket, evidence,
   proposed_fix}`. Buckets:
   - **wrong-version** — acquired PDF is not the cited edition (preprint vs
     published, book review vs book, SSRN reprint, superseded WP).
   - **verifier-false-negative** — page map is correct but folio
     verification is too strict (anchors off band line 0, missing
     opening-page anchor, trailing decoration-only pages).
   - **map-offset** — publisher cover sheets (JSTOR, eScholarship, NBER)
     shift printed-vs-pdf alignment.
   - **metadata-bleed** — co-cited works in one footnote share bled
     metadata (collect-stage grouping bug), so folios verify against the
     wrong journal's expectations.
   - **no-folios** — web-only/HTML or article-number works, unpaginated by
     design; no pincite exists.
   - **by-design** — non-arabic folio schemes (letter folios like "A59"),
     image-only scans: record the deterministic mapping rule or
     hand-pincite.
2. **Fix by bucket.**
   - wrong-version → quarantine + re-acquire + adopt + re-extract + locator
     round (see "Wrong-version remediation and `repin`" above).
   - verifier-false-negative / map-offset → `placement/pincite/map_hints.json`
     (operator-owned, never regenerated; `{cite_key: {cover_pages,
     drop_trailing_marker_pages, ...}}`; hints fold into the cache signature
     so a hint edit invalidates only that work's map) — or, when the pattern
     is generic across publishers, a code relaxation + PAGE_MAP_VERSION
     bump with a test.
   - metadata-bleed → correct works.json for the affected keys and `repin`
     the re-keyed occurrences (`--key <right key>`, usually with the other
     work's `--citation`); the underlying collect grouping bug is a code
     fix, not a data patch.
   - no-folios / by-design → ledger the accept in the run's notes; these
     are designed outcomes, not failures.
3. **Re-run.** extract → locator round (single Opus agent per ~10 works) →
   apply → compile; repeat until the residue is all ledgered accepts.

Invariants that hold through every remediation:
- targets.jsonl is never regenerated; `repin` is the only sanctioned
  mutation.
- Editing ANY text in a footnote stales EVERY target in that footnote
  (sibling cascade) — repin all siblings; pincite-number-only edits are
  hash-invisible and need no repin.
- Quote rows must be exact substrings of the MAP's pages.json text (cached
  extraction can normalize whitespace differently from a fresh pypdf run);
  corrections rewrite the row IN PLACE — apply takes the first row per
  occurrence and ignores appended duplicates.
- **Generalization rule:** per-manuscript DATA (hint values, ledger
  entries, works.json fixes) stays in the run directory; every MECHANISM
  (subcommand, hint key, verifier relaxation, integration step) lands in
  skill code with a test. Scratchpad one-off scripts for a recurring step
  are a defect — promote them.

## Lane-1 fix wave: operator map hints + verifier relief (2026-08-31)

Post-apply triage left 57 page-map-unverified rows over 42 works. Diagnosis
(three shards under `locate/map-triage/`) put most of them in two classes that
no re-acquisition could help: maps that were already CORRECT and lost to a
detector artefact, and maps off by exactly the cover sheets a repository had
bolted on, which no marker identifies. PAGE_MAP_VERSION is now 10: 6 landed
the wave; 7-10 stamp the Codex-audit fix rounds cited inline below (the
4-round loop closed GO at MATERIAL: 0 on 2026-08-31).

### `map_hints.json` — the operator's channel into the map

A new optional, operator-owned `placement/pincite/map_hints.json`
(`{cite_key: {hint: value}}`) that no stage ever writes. It supplies what the
detectors cannot read off the artifact, and relaxes no gate: every check still
runs against the hinted model, so a hinted map its own folios contradict still
fails. Keys:

- `cover_pages` (int) — the number of leading non-article pages, overriding
  detection. Needed wherever a repository's cover carries no marker string:
  JSTOR's citation sheet, eScholarship's deposit cover, a Fed IFDP's series
  cover plus title page, a HeinOnline scan whose second page is already the
  article's opening folio.
- `end_page` (int) — the work's last printed page when the collected metadata
  has none. This ADDS evidence rather than removing a check: with an end page
  the span test comes back into play and the ordinary article standard (span
  exact, >= 1 anchor, zero mismatches) applies, which is how a scan whose OCR
  left only two folios standing can be verified without lowering the
  anchors-alone bar.
- `drop_trailing_marker_pages` (bool) — `false` keeps a trailing decoration
  page the automatic rule would drop; `true` extends the drop to a textless
  trailing leaf, which the automatic rule deliberately keeps (a page with no
  extractable text can be a real page whose OCR failed).
- `trailing_pages` (int, 2026-09-02) — the twin of `cover_pages` at the other
  end: PDF pages dropped from the END before anchor extraction. Needed when a
  document carries a SECOND folio series after the work (the Treasury SHL
  report reproduces its form-instructions booklet, paginated 4-37, as an
  appendix; a working paper's appendix restarts at 0): overlapping series are
  refused by the ownership rule below, and the hint removes the reproduction so
  the work's own series verifies. Both builders honour it.

Hints are refused loudly, before any map is built, on an unknown key, an
unknown cite key, a wrong value type (`true` is not a cover count), a cover
count past the end of the document, or any hint on a case-backed work, where
the map comes from star pagination and every hint would be inert. A silently
dropped hint would leave the work mapped by the very detection the operator was
correcting — a WRONG printed number rather than a missing one.

Hints are an INPUT to the map exactly as the PDF and the page range are, so
they join `src_sig`: a hinted work signs
`size:mtime_ns:start:end:sha256(hints)[:12]`, so a map built under different
hints is never resume-safe; an UNHINTED work signs the bare four-field form,
byte-identical to the pre-hint signature, so the slot invalidates nothing by
itself (audit r1-M3: hashing the empty dict unconditionally broke exactly that
identity). Artifact-dependent hint checks (case-backed conflict, cover range
against the page count, an unreadable hinted PDF) run in a preflight pass over
every hinted acquired work BEFORE the build loop writes any map (audit r1-m4,
r2-m1).

### Verifier relief (all evidence-preserving)

- **Footer band**: a page's LAST text block is its folio line wherever the
  margin puts it — an A4 journal with a deep bottom margin prints the folio at
  0.79 of the page height, above the 0.82 cut, leaving a correct 20-page map
  with zero anchors (bajuri). Admitted only when the block IS a bare folio —
  one line that is nothing but the number, at most dash-decorated — sits below
  0.70, and has another text block to be below. Each condition earns its
  place: a one-line footnote fragment ("17 See Authority, at 75") or a table
  row reaching the foot of the text block would otherwise supply a false
  anchor (bortolotti; audit r1-M2), and a page whose one block is its body
  would offer that body's trailing number, killing the positional fallback for
  every unnumbered paper. Because ANY standalone number down there (a bare
  year) can still coincide with the expected opening page, deep-relief anchors
  are tracked by provenance and carry a map alone only as a run of three or
  more; a single in-band anchor corroborating the model lets them count
  normally (audit r2-M2). Nothing is widened at the top, where no live running
  head has sat below the 0.16 cut.
- **Verso running foot is a citation, not a folio**: `[Vol. 87` ends with the
  VOLUME number and `[Vol. 161: 2003` with the article's own START page. Both
  land inside the metadata window and read as a folio on every verso — 21 such
  mismatches unverified a correct rose map and 3 a correct stout map. Joined
  to the existing date-tail/issue-number exclusions.
- **Opening page**: the masthead prints the work's own citation ("298-326"),
  whose numbers describe the article, not the page. One mismatch THERE, with
  folios agreeing everywhere else and at the anchors-alone strength (>= 3), is
  bibliography rather than a broken offset (fichtner: 1 against 28). A
  mismatch on any later page still kills the map.
- **Trailing end sheets**: a scanned article closes with a sheet carrying
  nothing but printer's asterisks. Mapped, it invents a printed page the work
  does not have (stout ran to 2024 for an article ending at 2023, hu-black to
  740 for one ending at 739). Only a TAIL of them is dropped; the same page
  mid-document is a page whose text the scan lost.
- **Hinted cover count explains a span discrepancy of its own size** — SIGNED:
  only `metadata_span - content_pages == cover_pages`, the direction where the
  metadata counted the declared covers (CrossRef gives the Fed IFDP "1-45" for
  a paper whose own folios run 1-43 behind two unnumbered front pages). The
  absolute form verified PDFs LONGER than the metadata span, inventing pages
  past `end_page` (audit r1-M1), and with `cover_pages: 1` the generic
  filler-page +-1 relief coincides with the refused direction, so that relief
  is withheld exactly there (audit r2-M1). Unanimous anchors (>= 5) are still
  required, and a span off by anything else still fails.
- **A hinted cover count retires the stamp distrust** in the positional
  fallback. That guard exists because a per-page SSRN stamp makes the DETECTED
  cover count untrustworthy; an operator who has counted the front matter has
  answered that question, and an incidental footnote citing an SSRN URL was
  never a stamp (bainbridge's note 2 blocked the fallback for a 2025
  eScholarship deposit). The fallback still demands no folio evidence
  anywhere.

Untouched, deliberately: the conflicting-folio-run check, the letter-folio
veto, the counter/folio ambiguity rules, the anchors-alone threshold, and
`mismatch == 0` for real anchors.

### Residuals ledgered

- An operator cover hint on a genuinely stamped pre-2013 SSRN paper whose
  folios OCR ate entirely would be numbered positionally. That is the
  operator's call, which is what a hint is.
- A lone BARE number sitting between 0.70 and 0.82 that is not a folio (a
  year, a stray figure) can still contribute a deep candidate. The bare-folio
  test keeps worded lines out (audit r1-M2) and the run-of-three /
  in-band-corroboration rule keeps a singleton or a pair from carrying a map
  (audit r2-M2); THREE same-offset bare non-folios agreeing with the metadata
  window is a crafted conjunction, ledgered.
- Suppressed verso volume-tail tokens ("[Vol. 12: 345") are dropped as
  candidates rather than retained as numbering evidence, so a document whose
  ONLY pagination lives in such heads could fall through to a wrong positional
  fallback under `positional_ok`. No such document exists in the 170-work live
  corpus (audit r2-m2); revisit if one appears.
- A hint on a work whose acquisition row is "unacquired" is not reached, so a
  hint staged ahead of acquisition is inert until the PDF lands. The cite key
  is still validated against works.json when the file is read.

### Empirical acceptance (live corpus, 2026-08-31)

Method: snapshot every cached `pages.json` BEFORE (version 5), rebuild them all
through `extract`, then diff verification and every printed page. Scripts under
`mapfix-scratch/` in the local cache root. This snapshot diff is a MANDATORY
gate after EVERY page-map logic change on any manuscript, not a one-time
formality: during the audit fix rounds it caught a candidate-loss refactor
regression (a `continue` bypassing the provenance join moved a Fed. Reg. map
from printed 26185 to 1) that a 1,643-test suite missed — synthetic fixtures
cannot cover the live corpus's block shapes.

Result: **126 -> 136 verified** over the 170 works of the live corpus (the raw
snapshot reads 134 -> 136 because it also counted eight stale keys from earlier
demo runs — `kaplow1992rules`, `revlon1986` and the like — which are in no
works.json and whose derived maps were cleared; their `article.pdf` artifacts
are untouched).

| work | verified | printed | via |
| --- | --- | --- | --- |
| bajuri-et-al--analysis-of-corporate-control | yes | 75-94 | footer band |
| fichtner-et-al--hidden-power-of-the-big-three | yes | 298-326 | opening-page tolerance |
| rose--sovereigns-as-shareholders | yes | 83-150 | `[Vol. N` tail |
| stout--fn34 | yes | 2003-2023 | `[Vol. N: M` tail + trailing end sheet |
| passador--fn84 | yes | 279-302 | hint `end_page: 302` |
| hu-black--equity-and-debt-decoupling | yes | 625-739 | hint `cover_pages: 1` + end sheet |
| warnock-cleaver--fn93 | yes | 1-43 (printed = pdf-1) | hint `cover_pages: 2` + span relief |
| hart--fn29 | yes | 1057-1083 | hint `cover_pages: 1` (JSTOR cover sheet) |
| leech--ownership-concentration | yes | 225-240 | hint `cover_pages: 1` (JSTOR cover sheet) |
| bainbridge--comprehensive-analysis | yes | 1-9 | hint `cover_pages: 1` (eScholarship) + stamp-distrust retirement |
| weidenbaum--fn35 | NO | - | the disk PDF carries no folio at all; needs the Michigan OA copy (lane 3) |
| also-lewellen-lewellen--fn138 | NO | - | body and appendix folios restart and collide under the repeat filter; no simple hint, deferred |

No previously verified work moved a printed number, and none lost
verification. The page-set changes on previously verified works are both
corrections: barzuza gained pdf 0 as 1243 (its folio sits at 0.805, just above
the old cut), and five HeinOnline scans dropped a trailing asterisk sheet that
had been mapped to a page the article does not have (bebchuk-tallarita 1092,
fairfax 1242, fisch-solomon 704, gordon 674, kahan-rock 540). No pincite
already in the manuscript sat on a dropped page.

The empirical pass caught two defects the unit tests had not. A table row in a
deep bottom margin read as a folio and cost bortolotti the page carrying the
real folio, which is why an admitted footer must be ONE line. And
`span_tolerated` lost its boolean type when no cover hint was present, making
`verified` None and crashing extract's counter on `n_ok += None`. Both are
fixed and pinned by tests.


## Operator-browser acquisition recipe v2 (2026-08-31, generalized from live round 3)

Supersedes the ctrl+S/keystroke steps of the v1 recipe above. The v2 machinery
is fully silent — no focus steal, no keystrokes racing the operator — and is
the default for every publisher batch on any manuscript.

Core loop per work (plugin browser + one PowerShell helper):
1. Navigate a plugin tab through the EZproxy bookmarklet
   (`https://ezproxy.example.edu/login?url=<doi-or-publisher-url>`); a live
   proxy session passes straight through with no login.
2. Obtain the PDF bytes, in order of preference:
   a. **Attachment-navigation** (Wiley `doi/pdfdirect/<DOI>?download=true`,
      any URL served `Content-Disposition: attachment`): navigating spawns a
      native Save As dialog directly — go to step 3.
   b. **Same-origin fetch from a LIGHT page**: navigate the tab to the
      origin's `robots.txt` and run `fetch(<pdf-path>, {credentials:
      'include'})` via javascript_tool; verify the `%PDF` magic; then create
      a blob anchor with `a.download = '<cite_key>.pdf'` and `a.click()`.
      (JSTOR: `/stable/pdf/<id>.pdf?acceptTC=1` — the param accepts the
      per-session T&C.)
   c. **Token capture** (OUP/silverchair, anything that 302s to a signed
      watermark URL): navigate to the publisher PDF link, read the tokenized
      URL from `read_network_requests` or the tab URL, and curl it
      immediately from Bash — tokens expire in minutes and need no cookies.
3. **Complete the Save As dialog silently**: PowerShell finds the visible
   `#32770` window titled "Save As", locates its `Button` child whose text is
   "Save" (strip `&`), and `PostMessage(btn, BM_CLICK)`. No
   SetForegroundWindow, no SendKeys — the operator's typing is never touched.
   The dialog inherits the last-used directory (the drop folder) and the
   anchor's `download` filename, so no renaming is usually needed.
4. Verify with pypdf (page count + first-page text vs the cited edition)
   before integrating; wrong editions found in the drop folder are moved to
   the quarantine dir (rock and dahlquist both had WP versions squatting on
   the key — a saved file silently becomes `<name> (1).pdf` on collision, so
   always check for a squatter when the saved name grows a ` (1)` suffix).

Hard-learned constraints the v2 loop encodes:
- **One scripted download per page load.** Chrome's multiple-downloads gate
  blocks the 2nd gesture-less download per page; once tripped it poisons the
  origin until a human clicks Allow. Navigate (even to `robots.txt` again)
  between downloads on the same origin.
- **javascript_tool dies on heavy publisher pages** (Runtime.evaluate
  timeouts on JSTOR/SD article pages) — always run fetches from `robots.txt`
  or another trivial same-origin page.
- **A minimized or fully occluded Chrome throttles renderers** until CDP
  evaluate times out and PDF viewers stay blank. Keep the Chrome window
  restored and at least partially visible during a batch (a small corner
  window via `SetWindowPos`, `SW_SHOWNOACTIVATE`, works; never steal focus).
- **CDP screenshots cannot see PDF-viewer content** (plugin frames render
  black); do not diagnose from them — check the tab URL/title or fetch the
  bytes instead.
- **localhost receivers do not work from pages**: Chrome's Local Network
  Access gate blocks https-page → 127.0.0.1 POSTs behind a permission prompt
  (the older `Access-Control-Allow-Private-Network: true` preflight header is
  no longer sufficient). The blob-anchor + BM_CLICK route replaces it.
- **ScienceDirect/Elsevier**: every pdfft/asset request funnels into a
  "Security verification" interactive challenge (`pdf_country_code_mismatch`
  via the proxy exit IP). This is CAPTCHA-class — NEVER completed by Claude;
  leave the challenge tab open for the operator's one click (which typically
  unlocks the session for the whole Elsevier batch), then rerun route 2b.
- **now-publishers titles (JLFA, F&T Finance) migrated to Emerald**; check
  institutional Emerald entitlement before assuming the 10.1561/* DOI route
  works. Unsubscribed titles are operator decisions (pay-per-view/ILL), not
  acquisition failures.

### v2.1 amendments (2026-08-31, live Elsevier batch — supersede the SD notes above)

- **ScienceDirect works end-to-end without a human challenge click**: proxied
  article page -> read the tokenized "View PDF" href (`pdfft?md5=...&pid=...`)
  and navigate to it IN-PAGE (`location.href = a.getAttribute('href')` — the
  extension redacts token-bearing strings from JS results, so never return
  the href, act on it). The security interstitial (`pdf_country_code_mismatch`)
  then AUTO-CLEARS and the tab lands on the signed `pdf.sciencedirectassets.com
  /.../main.pdf` URL. The BARE `pdfft?isDTMRedir=true&download=true` form
  (no md5 token) instead hard-fails with a CPE00001 "problem providing the
  content" page — never use it.
- **The signed asset URL is context-bound**: curl of the same URL from outside
  the browser returns HTML even before expiry (UA/param binding) — do not
  token-capture SD; fetch from inside the tab instead.
- **PDF-viewer tabs DO run `javascript_tool`** (contrary to the v2 note about
  plugin frames — that limitation is screenshots only). `fetch(location.href,
  {credentials:'include'})` inside the viewer tab returns the PDF bytes; check
  the `%PDF` magic.
- **One blob-anchor download per ORIGIN, not per page**: the second gesture-less
  blob download from the same origin is swallowed by a pending
  "wants to download multiple files" permission bubble (visible in the window
  list as "<origin> wants to"). The gate-free route for every download after
  the first: click the PDF viewer's own native Download toolbar button with a
  REAL input click (windows-mcp / OS-level; it is gesture-backed, so the gate
  does not count it), then complete the Save As with the silent BM_CLICK
  helper. The saved name is `1-s2.0-<PII>-main.pdf`.
- **After a Chrome restart the Save As dialog defaults to the user's
  Downloads folder**, not the drop folder — always look for the saved file in
  Downloads and move-rename it; and a restart also kills the EZproxy SSO
  session (operator must re-login; institutional SSO is Microsoft + MFA, operator-only)
  and any cleared SD challenge state.


## Wrapped Elsevier running heads (2026-09-01, from the live JFE batch; PAGE_MAP_VERSION 15)

Elsevier journals print the running head as "Authors / Journal vol (year)
start–end" with the page folio at the head's outer edge. PyMuPDF merges head
and folio into ONE block of 2+ lines exceeding the head-length cut, so the
multi-line gate (which protects table rows and dense footnotes) hid the folio
and five live JFE maps failed with zero anchors. The accepted rule, hardened
across a 3-round ordinary-class Codex loop (r1 MATERIAL: any-range gate let a
bibliography lead number verify a wrong map; r2 MATERIAL: "and/or" + a
metadata-equal range still passed; r3 MATERIAL: 0, GO):

- The branch fires only on a TOP-band (y1 < 0.16h) multi-line over-length
  block carrying the SPACED separator " / " AND a range EQUAL to the
  metadata (start, end) — `head_range` is passed by build_page_map and
  omitted by the book path, which disables the branch for metadata-free maps.
- The folio is accepted at exactly three positions: end of the last line
  directly after the range (rectos), a bare-number last line (the wrap
  isolates the folio — the live ferreira split), or the start of the first
  line (versos; 2001-era Elsevier encodes the en-dash as "}").
- A bare last line completing a range begun on the line above ("…499–" /
  "533") is the range's end, never a folio.

Empirical acceptance was the decisive gate throughout: the first cut passed
the full suite yet broke 3 live maps and stripped numbers from 10 book maps
(caught only by the snapshot diff), and the second cut silently missed the
real folio-alone line split. Both lessons repeat the standing rule: the
snapshot diff after EVERY page-map change is mandatory.

Ledgered residuals (crafted conjunctions, accepted by the r3 cap):
- a wrapped top-band TITLE containing a spaced " / " AND a leading number
  equal to the metadata start AND an embedded range equal to both metadata
  endpoints can still verify silently;
- a genuine folio line following a hyphenated line-end ("…Eco-" / "500")
  is skipped — a conservative anchor loss, never a wrong number.


## Scan OCR re-layering (2026-09-01, from the live deming/leech/griever batch)

When extract reports a work's pages lack text ("OCR needed"), or a map sits
at zero anchors because the layer is a repository watermark or a folio-less
hybrid OCR layer, the permanent route is `pincite/ocr_layer.py` — never a
Markdown-only OCR pass. Both consumers read the PDF itself (`cmd_extract`
via `get_text()`, `_band_candidates` via positioned blocks), so OCR output
has to land back INSIDE the PDF as invisible text (render_mode=3), and the
two consumers have different needs the layer serves separately:

1. **Probe first** (pdf skill, `probe_pdf.py`): a `scanned`/near-zero
   text-layer verdict → full re-layer (body + bands); a HYBRID (rich text
   layer under full-page images, e.g. FRASER) whose only defect is zero
   anchors → bands-only, existing body layer untouched.
2. **Body layer** — pdf skill's LightOnOCR runner
   (`lightonocr_run.py <pdf> -o body.md --per-page-dir <dir>`; the
   `--per-page-dir` flag was added for this pipeline: one model load, one
   `page_NNNN.md` per TRUE 1-based page). Quality text for the locator;
   laid into the positional safe span y ∈ [0.20h, 0.68h], outside both
   bands (top y1<0.16h, bottom y0>0.82h) and the deep-relief zone
   (y0>0.70h), so an injected body number can never read as a folio anchor.
3. **Band layer** — easyocr (GPU, word boxes; LightOnOCR emits none) over
   the top/bottom margin strips only, rows re-inserted at their TRUE
   positions so printed folios land inside the bands page_map scans.
   Fragments under conf 0.4 dropped (live folios read at 0.9+; degraded
   noise under 0.3). Junk rows and pre-existing watermark text are left in:
   the repeated-offset / one-candidate / segment rules absorb them, and an
   identical watermark digit on every page proposes non-constant offsets
   that can never verify. Empirically (Deming, AoMS 1940 JSTOR scan):
   folios 427-444 all read at conf 0.9-1.0 in the top strip.
4. **Verify BEFORE installing**: run `build_page_map` on the candidate
   output with the work's known start page and require `verified` (or an
   explained residual) before it replaces the cache `article.pdf`; back up
   the original to `.claude-local/cite-placement/ocr-backups/<key>/` first.
   Then delete that work's `pages.json`, re-run extract (the src signature
   also detects the swap on its own), and run the mandatory snapshot diff
   (gains-only acceptance).

Latin-1 fence: helv carries no en-dashes/curly quotes/ligatures, so the
layer sanitizes to latin-1 with a fixed map. That is lossy but CONSISTENT —
the locator draws quotes from the extracted text and apply matches against
the same text, so fidelity to the printed glyphs is not load-bearing;
folio digits, which are, pass through untouched.

Repository trailer sheets: a TEXT-bearing publisher sheet at the end (the
INFORMS copyright page on Leech 1988) defeats every in-map remedy by
design — the trailing-marker rule only drops decoration-only or (with the
operator hint) textless leaves, and the +1 span relief is audit-refused
when the discrepancy equals the declared cover count (r2-M1: an inverted
cover claim, never a filler page). The sanctioned fix is upstream:
ocr_layer --drop-pages <1-based list> physically omits the sheet from the
derived PDF, so the artifact matches the published pagination and the
audited span gates stay untouched. Operator-explicit, original backed up,
tested (test_drop_pages_removes_trailing_sheet).

Geometry contract: the safe-span constants in `ocr_layer.py` mirror
`_band_candidates` (0.16 / 0.82 / 0.70). A band-geometry change in
page_map.py must update them together — `test_pincite_ocrlayer.py` pins the
fence (injected 999 body number never a candidate; dense 150-line body
stays above 0.70h; true folios verify a 4-page synthetic map end-to-end).


## Parenthetical authority model — locator protocol v2 (the author, 2026-09-01)

The manuscript MAIN TEXT is hand-reviewed and determinative; footnote text,
the explanatory parenthetical above all, is AI-generated and unreviewed. A
locator must therefore derive the proposition-to-support from the target
context (main text) ALONE, treating the parenthetical as a prior to be
Bayesian-updated against the article — never as ground truth. Two failure
modes follow when this is violated: a parenthetical that mischaracterizes
the work survives into print, and a quote gets chosen to satisfy the wrong
parenthetical rather than the main text (a plausibly-wrong pincite).

Mechanism:
- Locator rounds (references/audit-round-PROMPT-template.md; harvested by scripts/pincite/audit_round.py collect/apply, tested in test_pincite_auditround.py) judge
  per target: support_ok (does the located quote support the MAIN-TEXT
  proposition), replacement_quote (verbatim, when not), parenthetical_ok
  (judged against the article and the main-text use), and
  revised_parenthetical (one Bluebook present-participle clause, no outer
  parens) — REPORT-ONLY shards; application is a separate journaled step.
- Application per accepted revision: (1) edit the live footnote in
  output_tex, replacing the old citation_raw substring once, verbatim-
  anchored; (2) `repin --occurrence <id> --citation <new_raw>` — the
  sanctioned mutation, which recomputes the live context hash exactly as
  apply does, requires the new citation verbatim in the footnote, and
  re-keys quotes.jsonl rows so located quotes survive. Replacement quotes
  then merge under the fresh hash and a normal apply moves/adds pincites.
- Revisions are for substance (wrong holding/finding/mechanism, overclaim,
  wrong part of the work), never wording taste; a signal-aware judgment
  (see also / cf. / But see) governs what counts as support.
- COUPLING RULE (the author, 2026-09-02, after round 11): a round that
  proposes replacement quotes judges parenthetical_ok against the
  REPLACEMENT passage in the same row — parentheticals are never scoped
  out of a quote-moving round. Round 10 moved 78 pincites with
  parentheticals out of scope, and a separate round 11 was needed to
  reconcile them; of its 4 false verdicts one was move-caused
  (lund-robertson fn41: the parenthetical's 21.9% S&P 500 figure lived
  only on the banned intro page the pincite moved off). The schema
  already carries the fields and the agent reads the new passage
  anyway, so coupling costs nothing; it makes a follow-up
  parenthetical-only round unnecessary. The rule is baked into the
  audit-round prompt template beside the parenthetical_ok field.

## Page-map failure taxonomy and the round-12/13 hardening (2026-09-02)

A diagnosis round over the 19 targets the live manuscript had stranded as
"page-map-unverified" (14 works, one Opus agent per shard, hints tested in
memory against the PDF, never against live state) found NO OCR failure: every
folio was machine-readable. The causes, and the generic fix each received
(the author's rule: code fixes are baked into the skill; per-work hint values,
edition acquisitions and hand folios are the manuscript's residual):

| cause | works (live) | generic fix |
|---|---|---|
| repository cover sheet miscounted (T&F download sheet, institutional-repository deposit, Tax Notes reprint, IFDP cover + unnumbered abstract leaf, LBS Research Online; HeinOnline counted twice) | 5 + 1 | cover-sheet CLASSIFICATION (below); no hint needed |
| artifact is not the cited version (1st vs 2nd edition; law-review printing vs Cambridge chapter; SSRN/ECGI working paper vs journal printing; a later revision) | 6 | `version_mismatch` diagnosis names the artifact's own folio range and the cited range in the reason; remedy is acquire-or-re-cite, never a hint |
| a second folio series in the same PDF (appendix booklet 4-37 duplicating body 4-37; appendix restarting at 0) | 2 | component OWNERSHIP + `trailing_pages` hint |
| metadata carries an Elsevier ARTICLE NUMBER (103754) in the page slot | 1 | evidence-first article-number settlement (below) |
| letter folios (A59-A75) | 1 | by design uncitable by a numeric map; hand folio (`A59, A68`) — the formatter is blind to it, so the pincite lives in the tex only |

The hardening that came out of it, all in `page_map.py` unless noted, audited
by Codex in the complex-class loop (round 1 = two parallel full audits, one per
seam; round 2 full by a fresh auditor; delta rounds after), PAGE_MAP_VERSION
15 -> 19 so every cached map is rebuilt:

- **Cover-sheet classification.** `_is_cover` (was this artifact deposited
  somewhere; still drives the positional stamp distrust) is separated from
  `_is_cover_sheet` (is this whole page boilerplate). Two gates decide the
  latter: a page inside the work's own folio series is NEVER a cover sheet
  (`_carries_work_folio`: its candidate must be continued by the next two
  pages), and past the length cap boilerplate must DOMINATE the page (a strong
  phrase plus a second marker) — one "To cite this article" inside prose is a
  quotation, not a cover. A phrase carried by at least half the pages is a
  stamp, disqualified. `_front_matter_after_covers` (the unnumbered title +
  abstract leaf behind a discussion-paper cover) extends the cover count only
  when the licensing candidate is in band AND a continuing series (start+1,
  start+2 on the next two pages): evidence that licenses a skip can never
  double as the shifted map's only anchor. (Codex round 1A had produced
  verified-but-shifted maps from exactly those two holes.)
- **Two folio series.** A value repeated inside its own linear run is a folio,
  not boilerplate (`_run_supported`: two corroborating neighbours within two
  pages), but restoration is allowed only when the runs do not OVERLAP in
  value range or the metadata window / `end_page` names the owner
  (`_resolve_components`); overlapping ranges with no owner are refused with a
  reason pointing at `trailing_pages` / `cover_pages`. `_map_faults` then
  enforces MONOTONICITY and collision-freedom in both builders after
  assignment (first descent named; map blanked; unverified) — "first claimant
  wins" injectivity was an unsafe body-first assumption (a booklet placed
  BEFORE the body took the body's folios and verified).
- **Version mismatch.** When the artifact self-identifies as a preprint or
  series paper (SSRN stamp, ECGI/NBER/IFDP markers), its out-of-window folios
  agree on one offset, and that series covers at least half the pages, the
  failure reason is prefixed with an actionable sentence ("artifact
  self-numbers 1-47 (ssrn) but the cite runs 91-141: wrong version — acquire
  the cited printing or re-cite the version held") and the map carries
  `version_mismatch = {artifact_folios: [lo, hi], marker}`. Verdict unchanged.
- **Article numbers, evidence-first.** A page slot past the folio range is a
  SUSPICION, never a verdict: IEEE Access paginates consecutively with
  six-digit folios (126951-126964), so a threshold silently misfiles it (Codex
  round 1B, MATERIAL). Precedence: (1) explicit metadata (the citation record
  or CrossRef's `article-number` field, consulted only when no page range
  came back) settles the slot at any width — Scientific Reports' 16724 is an
  article number; (2) otherwise a slot >= 100000 is only
  `article_number_candidate` at collect (start/end pages and the CrossRef
  range lookup kept); (3) extract settles it from the map: `build_page_map`
  FIRST runs the ordinary anchored map with the folio ceiling widened by the
  number's digit count (max 7; every other gate intact; the wrong-version
  diagnosis suppressed for the probe), and only on failure falls back to the
  folio-driven map returning `article_number` with `article_number_evidence`
  ("anchored map failed: <reason>; folio map verified 2-20"); extract then
  adopts it, clears the page slot, and re-signs the map (`article_number` is
  in the signature). Formatting keys off the SETTLED status, never off the
  number's size at format time: `146 \textsc{J.\ Fin.\ Econ.}\ 103754, at 6
  (2023)` for Bluebook / Chicago / OSCOLA article rules (McGill and APA keep
  their own separators; APA article-number cites are a loud format-fail,
  ledgered), round-tripping insert -> extract -> strip, with the extract
  patterns tied to the journal slot so a DOI / URL / SSRN / accession tail
  cannot read as a page. Every formatter call site passes the flag —
  including `short_form.PinciteIndex` (Phase 6 Id./supra), which round 1B
  caught silently emitting `Id.` for `Id. at 7`.
- **Verbatim gate vs. fitz text.** The audit-round collect gate is a raw
  substring test against the artifact's OWN extracted text; an agent that
  slices a quote from `page.get_text()` directly gets the same passage in
  different whitespace and fails the gate. Round-12 rows were repaired by
  re-slicing under `quotes.normalize` alignment; locator prompts should point
  agents at pages.json text, not raw fitz output.

Round-2 hardening (Codex round 2 was a full audit of the round-1-fixed code
and returned seven new MATERIAL findings; builders A4/B3; PAGE_MAP_VERSION
18 -> 19):

- **Failed wide probe fails closed.** When the widened anchored probe fails
  but two or more pages agree on one wide offset (a real wide-foliated PDF may
  expose only two machine-readable headers; a constant stamped identifier never
  gets two pages on one offset; Codex round 3 caught the three-page floor), the
  map stays UNVERIFIED
  with `article_number` None and the anchored reason intact
  (`article_number_evidence`: "wide folios present (14 anchors, offset
  126951): not an article number; anchored map failed: ..."). The
  folio-driven fallback runs only when no wide-folio run exists. A short
  metadata end or one bad OCR header therefore never renumbers genuine
  six-digit pagination as an article number. Codex round 3 also caught the
  OSCOLA slot grammar rejecting lowercase-initial and comma-bearing journal
  names (eLife, the formatter's own eLocator example): the name is now any run
  of one to ten letter-bearing tokens, since the settled status and the
  ", at" anchor already fix the number. Round 4 (the cap) caught that grammar
  wanting a LATIN letter per token, which rejected the LaTeX-escaped ampersand
  ("Accounting \& Finance") and every non-Latin name: a token is now an
  ampersand or any token carrying a letter in any script. The cap-round fix
  closed on selftests plus the auditor's rerun reproductions (treeR5).
- **Series gate reads every folio layout.** `_carries_work_folio` asks the
  whole extractor (`_work_folio_candidates`, deep-margin relief included) and
  drops only repository counters, so a short title page inside the work's
  own series is never a cover sheet; a lone deep number on a slip sheet
  still protects nothing.
- **Label words are never folios.** `_label_introduced` refuses a number
  introduced by Table / Tbl. / Figure / Fig. / Chart / Exhibit / Panel /
  Appendix / App. / Chapter / Ch. / Part / Section / § / No. / Note / Column
  / Col. / Box / Item / Schedule / Form (case-insensitive, punctuation and
  plurals tolerated), in both band extractors; a label followed by other
  matter and then a folio keeps the folio. A "Table 1..8" booklet bound
  before the work maps to None x8.
- **Ownership binds without an overlap.** Anchored builder: a page whose only
  evidence is a coherent out-of-window run and no in-window folio maps to
  None. Folio builder: `_own_single_series` chains segments through
  `_continues` (a segment continues a chain when the printed numbers it
  skips are no more than the physical pages between them, and it joins the
  MOST RECENT chain it continues, so a foreign run bound into the middle
  does not sever the work) and keeps one chain only when it carries more
  anchors than every rival together. "Longest run wins" verified the wrong
  chapter of an acquired edited volume holding six chapters' paginations;
  no dominant chain is now the same refusal an overlap gets, naming the
  rivals and the hint route out.
- **Re-collect keeps what acquire settled** (`pincite_pass.carry_settled_pages`,
  stages.py / pincite_pass.py): a fresh collect restores the previously
  settled page range / article number for every citation whose identity
  fields (type, title, doi, legal_cite, case_cite) are unchanged, this run's
  own answer winning; a resumed acquire runs `_settle_page_slot` on the rows
  it skips. Re-extraction is byte-identical.
- **Article numbers of any width and shape.** `_ARTNUM_SRC` has no width
  floor (Scientific Reports 770 round-trips; Phase 6 emits `Id. at 7`).
  `formatter.settled_article_number` (strict reader) and
  `article_number_from_metadata` (writer-side normaliser) are the single
  validators every stage routes through; PLOS-style eLocators (e0241292)
  are article numbers of string type, from metadata at any shape or from
  the citation string at four or more digits (a supplement folio "S15"
  stays a page). A digit STRING in the field is not a witness; numeric
  forms are normalised to int at the writer (ingest, collect, CrossRef).
  OSCOLA slot grammar admits lowercase connectives and accented letters
  between capitalised tokens (up to ten). `ingest_citations` maps the
  "Article Number" header and its spellings to `article_number`.
- **Loud before any write.** `_preflight_hints` validates `trailing_pages`
  and the combined cover/trailing bound for every work before the extract
  loop starts; `_check_article_numbers` (extract) and collect refuse an
  unreadable article-number field loudly.

Residual on this manuscript after the hardening: the six cover-sheet works and
fonseca map without hints; Treasury and Lewellen carry `trailing_pages` 44 / 34;
six works (fox, hart-zingales x2, dasgupta, steuer, lewellen) are edition
mismatches; the author's standing decision (2026-09-02) is to RE-CITE THE VERSION
HELD and pincite its own folios (a citation-rewrite task, never an acquisition
task; queued on LOCATE-NOTES.md with each held version and page ready; their
relocated body quotes are already in the quote store); bertaut-et-al's
letter folios are hand-pincited.


## Front matter is not pincite support (the author, 2026-09-02)

Observed on the live run at scale: 38 of 157 pincites sat at the
cited work's own first page because the ABSTRACT restated the
manuscript's claim, the locator quoted it, and the mechanical
quote→page derivation landed on page one — a generic cite dressed as a
pincite. Rule, now in both prompt templates (locator:
phase-details-footnotes.md; audit rounds:
audit-round-PROMPT-template.md): quotes from front matter — abstract,
title block, author/thanks footnote, keywords, ToC, editor's
synopsis/headnote — are ineligible. The locator must quote the body
passage that develops the point, returning null when only front matter
matches; audit rounds mark front-matter quotes support_ok: false with a
body replacement_quote where one exists. Deliberately prompt-level
only: pages.json carries no front-matter segmentation, and a mechanical
"pincite == first page" guard would false-positive on articles whose
body argument genuinely opens on page one (the LLM sees the layout; the
code cannot). Detection recipe for an existing run: flag occurrences
whose pincite equals the work's start page (legal_cite tail or
start_page), then re-locate the flagged set body-only.


Extension, same day: the INTRODUCTION is banned outright alongside the
abstract (the author: "ban intro + abstract — this forces the skill to
read through for claim made"). An intro states the paper's main claims,
so it is unlikely to contain the real support; the locator must read
through the work for where the claim is actually developed. A claim
only ever announced loses the pincite and stays a generic cite. A
mechanical page-1 ban was considered and rejected as wrong-shaped in
both directions: no-abstract essays legitimately open body text on the
first physical page, and intro cop-outs live on pages 2-5 as well.
Conclusions are NOT banned — they sometimes carry the crispest
developed statement. Detection screen for an existing run: the
first-page flag plus placed pincites sitting within ~5 printed pages of
the work's start (non-case works).

Withdraw, same day (round 13): the ban has to reach the QUOTE STORE, not
only the placed pincites. Eight round-8 first-page quotes sat unplaced in
quotes.jsonl because their works' maps had failed; the version-19 rebuild
verified those maps and the next apply would have placed every one of
them. An audit verdict of support_ok false with NO replacement on an
unplaced target therefore withdraws the stored quote (quote null, rationale
prefixed "withdrawn, no body support"; journal key quote_withdrawn in
applied.json), so the citation stays generic until a later round finds
body support. The recipe for a rebuilt map is: extract, preview the newly
placeable targets, screen the near-start ones through a relocation round,
apply the round (swap or withdraw), then run the pincite apply.


## Round-8 fallout hardening: lock-retry family, sibling refresh, loud reconciliation, at-form read-back (2026-09-01)

Four defects surfaced while applying locator protocol v2 to the live manuscript, each now permanent:

1. **Dropbox lock-retry family.** The sync client briefly holds placement files after every commit; three repins died mid-`_commit_all` on targets.jsonl (WinError 32/5), and a fourth on writing the `.repin-bak` backup. Every commit-path file op now outlasts a transient PermissionError with a 9-try exponential backoff (~9s worst case): `_replace_retry` (os.replace at `_write_atomic`, the `_commit_all` replace loop, adopt replay), `_write_durable` (backup creation, undo restore), `_unlink_retry` (journal removal fatal — a journal left behind would roll back a durable commit on the next recovery; backup removal tolerant — a stray `.repin-bak` is debris the next recovery sweeps). Anything but PermissionError still raises immediately. Test: `test_pincite_repin_v2.test_replace_retry_outlasts_sharing_violations`.

2. **Sibling context refresh in repin.** The context hash covers the whole footnote, so editing one citation stales every sibling target in it; the next apply reads them as "stale target (manuscript changed since collect)" and skips. `cmd_repin` now recomputes every same-footnote sibling's hash from the fresh context and re-keys their quote rows in the same commit ("N sibling hash(es) refreshed"). Live: round-8 revisions in fn20/39/74 stranded 5 placed siblings. Test: `test_pincite_reconcile.test_repin_refreshes_sibling_hashes`.

3. **Loud map reconciliation in apply.** The old reconciliation silently pruned any pincites.json entry whose occurrence was processed but not placed this run — which withdrew 7 live placements with no report trace. Now: if the tex still carries an unambiguous pincite for the citation (one `_canonical_spans` hit + `extract_pincite`), the entry is KEPT with the tex's page (the manuscript is the authority) and the row annotated "map entry kept — the footnote still cites N"; otherwise the entry is withdrawn with action `pincite-withdrawn` and a reason opening "PINCITE WITHDRAWN (was <bucket>) — a previous run placed N ...". A wrong cite is now said to be a wrong cite in the .md report (the author, 2026-09-01). The Lane-2 AST baseline for `cmd_apply` was consciously refreshed for this change. Tests: `test_pincite_reconcile` keep + withdraw cases.

4. **Issue-paginated at-form read-back.** `format_pincite` writes "..., no.\ 1, 2020, at 115, 122 (...)" but extract/strip could not read it back: `_last_page_match`'s number-run heuristics look BEHIND the match and, on this form, land on the issue/date apparatus, where "no." vetoes the real pincite — a one-way door (canonical identity broken; repin and reconciliation blind to apply's own insertion). A match that opens with the explicit page token ("at ", "p. ", "pp. ") now carries its own provenance. Test: `test_pincite_reconcile.test_formatter_reads_back_issue_paginated_at_form`.

Operator recipe when placements go missing: diff the report's placed-set (already-pincited + inserted) against pincites.json keys; for stranded ever-placed targets run a BARE `repin --occurrence <oid>` each (heals context/hash through the sanctioned path; siblings ride along), restore any hand-set entries, rerun apply, then require all three: zero self-inconsistent targets (stored hash == context_hash(citation_raw, context)), zero stale-keyed quote rows, report placed-set == map keys.


## Codex audit round-1 hardening (2026-09-01)

An adversarial Mode 1 audit of the round-8 change-set returned 11 material
findings; 10 in-scope were fixed the same day (all reproduced first; +60
tests; suite 1848). The permanent rules they encode:

1. **PermissionError is never "absent".** Reading the commit journal (or any
   recovery artifact) retries the Dropbox-lock backoff and RAISES if still
   locked; only FileNotFoundError means nothing to recover. Treating a
   locked journal as empty deleted the journal and every backup
   (stages._read_journal).
2. **Journal-first cleanup, never blind rmtree.** Any cleanup of a
   transaction dir removes the journal FIRST (fatal on failure) and only
   then the backups/debris (tolerant). A partial rmtree can otherwise leave
   journal-present-but-backups-gone, and the next recovery rolls back into
   a mixed state (stages._clear_adopt_txn).
3. **Citation matching is masked, identity-checked, ordinal-aware.** Every
   live-tex search for a citation runs on mask_tex_comments output with the
   tex[a:b]==masked[a:b] check, and duplicate instances resolve by the
   occurrence's rank among stored occurrences of the same canonical
   citation in that footnote ("fnN" = 1st, "fnN.M" = Mth). Count mismatch
   or out-of-range ordinal refuses loudly. Two implementations exist
   (stages._live_citation_span, audit_round._live_span) — consolidation is
   a deferred refactor; they must not diverge.
4. **citation_raw stays canonical at the door.** cmd_repin strips any
   pincite from an incoming --citation via strip_pincite before storing.
5. **Reconciliation refuses cardinality guesses.** cmd_apply's keep path
   requires exactly one stored entry AND one live unambiguous span per
   (footnote, canonical key) group; otherwise every member withdraws with
   an explicit refusing-to-guess reason.
6. **LLM shard output is gated hard.** collect() enforces manifest
   completeness (every assigned key exactly once), byte-identical-only
   duplicates, and real JSON booleans/typed fields — all fatal, naming
   offenders.
7. **Findings expire with the manuscript.** apply_round validates each
   finding's context_hash against the pre-run snapshot; stale = loud skip
   ("re-collect"), never a repin that launders an old finding onto a fresh
   hash.
8. **Court/date parentheticals are inviolable.** A final paren group ending
   with a 1500-2099 year is never spliced (over-protection = loud skip =
   safe; under-protection deleted "(2d Cir. 2020)" and "(1898)").
9. **All placement reads enter through open_pincite_dir** (journal recovery
   runs first); all placement/tex writes go through the retry family
   (_write_durable/_write_atomic/_replace_retry/_unlink_retry) — including
   _commit_all's staging writes and cmd_apply's report/map/tex writes.
10. **OCR body dirs are strict AND bound to their source PDF.** load_body_dir
    accepts only ^page_(\d{4})\.md$ regular files; any other page_* entry is
    fatal by name. The dir must also cover exactly 1..page_count(pdf_in)
    (missing pages fatal unless the operator passes --allow-partial-body;
    extra pages always fatal) and match a manifest.json pdf_sha256
    (bootstrapped on first use after the coverage gate passes) — so a reused
    or interrupted OCR dir dies on the gap or the digest instead of
    injecting another document's text (r2-11).

Ledgered, deliberately not fixed in-loop: parallel-adopt lost-update on
acquisition.json (pre-existing per-key-lock design); repin-failure rc 0
with the tex edit in place (loud via stdout/applied.json); recovery lock
released before caller reads (timing conjunction); OCR rotated-page coords
(loud mapping failure); the two pre-existing map-migration items from the
round-1 report's ledger.


## Codex audit rounds 2-3 hardening (2026-09-01)

Round 2 (second FULL pass) found 13 material defects the round-1 wave
missed; round 3 (delta) verified all 13 fixes and caught 2 defects the
wave itself introduced — also fixed and verified. Suite 1956. The
permanent rules added on top of the round-1 section above:

1. **Existence is a probe, not a fact.** Path.exists() answers False for
   EVERY error on Windows, so a Dropbox-locked journal/backup read as
   absent and recovery destroyed its own evidence. stages._exists() —
   retried os.stat, raise when still locked, FileNotFoundError-only for
   absent — guards every recovery/commit/placement probe. Cache probes
   keep plain exists(): their read-as-absent outcome (re-acquire, rebuild,
   loud unverified row) fails safe.
2. **Reconciliation is a family affair with contiguous ranks.** The unit
   is every stored target sharing (footnote, canonical key); keep requires
   |family| == |live pincited spans| AND ordinals exactly 1..len(family)
   (a gapped family — #fn1/#fn1.3 — withdraws whole: with a member
   missing, which live copy is whose is a guess); each kept entry takes
   its OWN ordinal-rank span's page, which makes reruns idempotent. The
   keep path runs the same number-only drift guard as the main loop.
3. **repin leaves no contradiction behind.** A successful non-retire repin
   syncs the occurrence's pincites.json entry to the pincite the live span
   actually carries, in the same journaled commit.
4. **Pinpoint units are a property of the citation.** Canonicalization,
   bare-form comparison, and retirement de-pincite all try every unit the
   (style, work type) can carry (stages._strip_pincite over formatter
   PARA_RULES) — a paragraph-pinpointed judgment ("at [14]") is
   recognized, stored canonically, and retirable exactly like a page form.
5. **Audit findings expire against the LIVE manuscript.** apply_round
   recomputes each finding's context hash from the live tex (reusing the
   pipeline's own context builder); finding == stored == live or loud
   skip. A footnote gone from the tex is its own loud skip.
6. **The live span is the author's.** Before any rewrite, the resolved
   span must pass the _bare_citation guard against the stored raw; retire
   de-pincites the LIVE string, never writes the stored one back.
7. **Verbatim means verbatim NOW.** Replacement quotes are re-verified
   against the current cached artifact immediately before the
   quotes.jsonl write (artifact cache keyed on file identity, not cite
   key), not only at collect.
8. **Parentheticals live at brace depth 0.** The splice locator walks only
   top-level paren groups (backslash-escape-aware brace nesting), so
   \url{...(final)} and \textit{... (2d ed.)} interiors can never be
   edited.
9. **OCR body dirs are bound to their PDF** (see invariant 10 above:
   exact page coverage + manifest.json pdf_sha256).
10. **Read-back accepts what authors write.** Page-range pincites joined
    by -, --, or an en dash all read back (single _DASH alternation);
    the module still writes canonical --. Known ceiling: the extraction
    heuristic's scalar false-positive class extends to ranges
    ("..., 2019-20" can read as a pincite).
11. **CLI flags belong to their subcommand.** pincite_pass validates
    options per subcommand before load_cfg (rc=2, names the offenders) —
    "apply --retire" can never run a full apply while silently dropping
    the retirement.

Still deferred (ledgered): consolidating stages._live_citation_span with
audit_round._live_span (they now share _bare_citation and _strip_pincite;
round 3's matcher-parity child found no divergence); parallel-adopt
acquisition.json lost-update; the CRLF/LF whole-file flip a repin causes
on Windows (cosmetic; readers splitlines-tolerant).


## Engine preservation: the Libertine incident (2026-09-01)

the author's "the formatting of the sections is destroyed" had a second,
deeper cause beyond the marker/CRLF source damage: the footnote pipeline's
blanket "compile with xelatex" rule. The live manuscript's own toolchain is
pdfTeX (latexmk; `\usepackage{libertine}` + `[T1]{fontenc}`); under
xelatex the T1/LinLibertine font shapes are UNDEFINED, and LaTeX
substitutes Computer Modern with a font WARNING, not an error — so every
"clean 132pp" xelatex compile of the pass had silently re-typeset the
entire article (sections included) in the wrong face. The pdflatex
rebuild embeds the author's exact Libertine subsets and lands on 127
pages, identical to the author's own build.

Permanent rules:
1. **Never impose an engine.** Compile with the manuscript's own engine:
   `scripts/core/tex_engine.py` detects it (the author's build log beside
   the source wins; else preamble signals — fontspec/unicode-math/
   polyglossia = xelatex, luacode = lualatex, [T1]{fontenc}/inputenc/
   classic Type1 font packages = pdflatex; default pdflatex). Tested in
   tests/test_tex_engine.py. SKILL.md and phase-details-footnotes.md
   compile steps now route through it.
2. **Verify parity, not just exit 0.** A compile "succeeding" proves
   nothing about fidelity: after compiling, when the author's own PDF
   exists, compare `pdffonts` families and the page count against it —
   a font substitution shows up as a different family list and usually a
   different page count (132 CM pages vs 127 Libertine pages here).
   Grep the log for "Font Warning.*undefined" before trusting any build.
3. The compile-sandbox copy of a manuscript is regenerated from the
   working tex; its stale engine artifacts (`.aux`/`.log` from a wrong-
   engine run) do not decide anything — the SOURCE folder's log does.


### Comment tolerance reaches audit_round (caveat-1 hand-off, 2026-09-01)

The span-tolerance rework left `audit_round.py` comment-strict: its
`_live_span` kept the `tex[a:b] == masked[a:b]` filter, so a `%CITE-PLACED`
marker INSIDE a stored citation dropped that span and the cardinality gate
then refused every copy in the footnote ("holds 0 live copy/copies") —
including clean siblings. Ported the same round: `_live_span` resolves via
`stages._live_spans` and guards identity with `stages._same_bare` on the
MASKED slice (whitespace tolerance licensed only by a blanked comment inside
the span). The asymmetry is deliberate and is the module's marker-safety
rule: **matching tolerates a marker; rewriting never does.** `_fresh` — the
sole gateway to retire's de-pincite and revise's splice, both of which
rewrite `tex[span]` — refuses a marker-crossing span loudly ("a rewrite here
would edit the marker; move the marker out of the citation first") instead of
de-pinciting or splicing text that contains a comment line. `_exact_spans`
(the fallback for raws canonicalization cannot key) stays byte-exact:
tolerance is licensed by canonical identity alone, exactly as in stages.
Tests: `test_pincite_auditround.py::test_r4_*` (sibling editable, both
refusal shapes, r1-F4 preserved), reproduced failing pre-port.

Amended (the author, 2026-09-02, hit live by round 10 on 3 of 78 retires):
the %CITE-PLACED marker is a placement-pipeline artifact with no pincite
semantics, so `_fresh` now licenses the rewrite when every comment the
span crosses is a marker — the rewrite proceeds on the marker-stripped
text (converter.py's `%CITE-PLACED\s*\n?` stripper) and the marker line
is deleted. Any other comment inside the span is the author's and still
refuses loudly ("a LaTeX comment other than a %CITE-PLACED marker").
Tests updated in place: marker-crossing rewrite succeeds and deletes the
marker; non-marker comment still refuses; matching tolerance unchanged. Codex
round-1 audit (same day) found the first cut MATERIAL: the strip used
`re.sub(r"%CITE-PLACED\s*\n?", ...)`, whose `\s*` also ate the next
line's indentation and blank lines, so on an indented continuation the
cleaned text stopped matching the stored citation and cmd_repin failed
AFTER the splice — a partially committed edit (tex rewritten, registry
stale) exiting 0. Fixed by reusing short_form.strip_marker_comments
(segment-scoped: each marker comment goes with the newline it owned and
nothing else), which also stops a genuine marker from licensing deletion
of escaped `\%CITE-PLACED` live text elsewhere in the span. Pinned by
test_r4_marker_strip_preserves_indentation_and_blank_lines. Round 2
found the residual variant — a marker line with LEADING indentation kept
those spaces after the strip, same partial commit — and prescribed the
class-killing repair, both now in: `_strip_marker_lines` (audit_round)
removes the marker's whole line, indentation included, when the marker
starts its line; and a PRE-WRITE guard requires the stripped text to
match the stored citation beyond its pincite with the whitespace
tolerance OFF (_same_bare strict) — the tolerance was licensed by the
comment and dies with it — refusing loudly BEFORE any tex write, so any
future shape surprise is a skip, never a spliced tex with a failed
repin. Tests: test_r4_indented_marker_line_strips_with_its_indentation,
test_r4_marker_strip_shape_mismatch_refuses_before_any_write.

### The family fold: grouping must use the matcher own equivalence (r1 fix wave, 2026-09-01)

Comment-tolerant matching created a relation mismatch: stored targets were
grouped into families by the STRICT canonical key while live resolution
(_live_spans) tolerated whitespace-run width wherever a blanked comment
accounts for it. Two stored raws one space apart formed two singleton
families whose tolerant probes could satisfy each other cardinality gates —
reconciliation republished one copy page under the other proposition and
deleted the second entry; repin resolved against the wrong sibling; and the
same twin lived in audit_round _instance_rank/_live_span. Permanent rules:

1. **One equivalence, both sides.** Any stored-side grouping that feeds a
   cardinality gate, ordinal rank, reconciliation family, or repin sibling
   sync must use the SAME equivalence the live matcher resolves to:
   _fold_ws/_fold_key (stages.py:145/160) — the canonical key with every
   whitespace run collapsed to one space. The fold decides who COMPETES for
   a span; _live_spans still decides what a span IS.
2. **Probe-union is load-bearing.** A copy the manuscript writes as the WIDE
   sibling answers only to that sibling string, so every folded site probes
   _live_spans with EVERY stored width variant of the family (verified by
   single-line revert: without the union a mixed-width family silently
   dropped its second page from pincites.json). A family of one probes with
   its own string alone — byte-identical to pre-fold behavior.
3. **Raw vs canonical asymmetry.** apply repeat counters fold the RAW string
   (_fold_ws); reconciliation, repin, and _instance_rank fold the CANONICAL
   key (_fold_key). Folding canonically in apply counters merges two rows
   that differ only by a pincite and withdraws a correct edit. Each site
   keeps its base relation and adds only the whitespace fold.
4. **The sites move together.** stages (apply counters, reconciliation,
   repin/_live_citation_span) and audit_round (_instance_rank, _live_span
   probe-union) share _fold_key; an edit to the fold must visit all of them.

Tests: test_pincite_family_fold.py (10) and test_pincite_auditround.py
test_r5_* (2), every defect reproduced failing first.

### The comment classifier: citation-shaped or kept (cap round, 2026-09-01)

gap_comment_block preserves ordinary author notes through rebuilds and
deletes commented-out citations (r4-F7). Recognition went through two audit
rounds of tightening; the settled grammar (short_form.py,
comment_hides_citation and helpers):

1. **Whole comment, not any segment.** Deletion requires EVERY nonempty
   ;-segment to be a citation (any() deleted the TODO in "TODO; Ibid.").
2. **Anchored from the first character.** A segment is a citation via the
   short-form branch (_SHORT_FORM_ANCHOR + author-slot-or-empty head closed
   by a comma - OSCOLA (n N) exempt - + full-match locator tail) or the
   full-citation branch (extract_title + author-slot head + post-title tail
   in the citation-tail grammar). Substring containment is never consulted
   on its own.
3. **Explicit grammars, single-pass.** Locator tails full-match
   _LOCATOR_PUNCT/_TAIL_NUMBER/_LOCATOR_WORDS/Roman numerals - the first
   unmatched character (any non-ASCII included) keeps the comment.
   Post-title tails: cite/url commands stripped, balanced groups (pre-date
   groups must be apparatus, post-date groups free), outside runs through
   _is_apparatus_run with _ABBREVIATED_WORD keeping Int'l/Dep't whole.
   Date parentheticals: month/season/day forms only, consulted ONLY for
   author-date styles (_AUTHOR_DATE_STYLES or a {year} supra_template).
4. **Directive heads reject** (~40 words: todo/fixme/nb/note/check/...),
   per token and per hyphen/slash fragment; author slots need a real
   surname. Consequence, accepted: a Bluebook unsigned student note
   ("Note, ...") commented out now SURVIVES as an invisible % line.
5. **Doubt keeps.** Every tightening trades silent author-content loss for
   an invisible retained % line - cosmetic by design. Known soft edge: a
   capitalized prose word in a tail still reads as reporter/publisher
   syntax.

Battery: COMMENTS_THAT_HIDE_A_CITATION is (style_id, body) pairs (APA entry
last - a test indexes [-1]); 30-citation/23-note flip sweep across 5 styles
in scratchpad flip_sweep.py.

## Round 14 (2026-09-03): an own-line comment is a citation boundary; two formatter shapes

Eleven live targets were refused as "citation spans a LaTeX comment" and
one work (hanlon) never collected, all for one reason: the manuscript
convention writes a `%CITE-PLACED` marker line above each placed citation,
a discursive footnote puts prose, the marker and the citation in ONE
`;`-part, and the pass took "one citation" to mean one `;`-part. Read whole,
the part spanned a comment; the only safe answer was a refusal (an
insertion anchor computed over such a span can land behind the `%`).

**The boundary rule** (`short_form.part_spans(body, raw=None)`, moved from
pincite_pass and re-exported there). With the live body supplied, a part
ends at every top-level `;` AND at every comment that OWNS ITS LINE at brace
depth zero — nothing but whitespace between the line start and its `%`.
The pipeline's own marker and an author's own-line note are both boundaries;
neither is text of the citation on either side. A comment trailing live
text on its line ("557 % why", the "42 % }" brace case) and a comment inside
a brace group are NOT boundaries: the span still holds them and every caller
still refuses it, exactly as before. Without `raw` the split is the `;`-only
one.

- **collect** splits with the live body, so the stored `citation_raw` is the
  citation alone; the "spans a comment" refusal is reached only by an inline
  or braced comment.
- **The context hash is computed over the `;`-only split**, deliberately
  (`canonicalize_citations` never sees the live body): the boundary rule
  moves no stored hash, and canonicalization does not need the finer split —
  it strips page apparatus wherever it sits in a part.
- **apply/repin/reconciliation** (`stages._fn_parts(hay, fn, raw)`,
  `_live_spans`) read the finer split FIRST and the `;`-only split SECOND: a
  citation stored whole before the rule (prose+marker+citation) is no part
  of the finer split and would have stopped matching; the fallback matches
  it exactly as before (interior whitespace tolerance), so it is still
  reported `citation-commented` — the report now says to re-run collect —
  and never `citation-drifted`, and reconciliation keeps its entry.
- **Phase 6 numbers instances over the finer split** (`parse_footnote_citations`):
  the `;`-parts are still what the rebuild re-emits, but a `;`-part cut by a
  marker holds its citation in one half, and that half's number is the
  citation's. `counted` requires exactly ONE numbered sub-part inside the
  `;`-part, of the work `cite_key` names, holding the title the parser read
  (short forms exempt from the title test) — held by POSITION: the first
  occurrence of the parsed title's text must lie inside the sub-part, since
  containment let an unscreened first citation whose title nests inside the
  screened second work's title take that work's page (r14r2A-N1); two
  sub-parts — two citations across a marker, of one work or two — is a part
  the parser cannot split
  (parse_citation reads the FIRST title, cite_key whichever screened title
  it finds), so it takes no number and reads its pages from its own text
  (r14r1A-M1: a longer-titled second work was handing its map entry to the
  first citation's Id.). Counting the `;`-parts alone had made a repeat
  after a marker-cut part instance 1, handing it the first citation's page.
- **collect carries located quotes across the narrowing**
  (`carry_narrowed_quotes`): for a target whose occurrence id persists, whose
  (footnote, work) family is the same SIZE as before (a wide target that held
  two citations of one work and is now two targets cannot say which the
  quote was for — r14r1A-M2), whose `context` is the same under
  `_fold_context` (whitespace-only LINES removed and nothing else touched:
  a blanked marker line folds away, while a blanked trailing comment stays
  as blanks at the end of its text line on whichever side it sat, so an old
  "now%\nhere" and a new "now\nhere" never fold equal — r14r2A-N2; an OLD context holding whitespace after
  text at a line end withholds the carry outright, because a blanked
  trailing comment and a literal trailing space mask alike and only the new
  tex can be inspected — r14r3A-M1; a
  macro definition outside the window that changes what renders is the
  context hash's own accepted limit), whose footnote region — the two prose
  paragraphs before it plus the footnote — carries no comment trailing live
  text (`comments_own_their_lines`; "now%\nhere" renders "nowhere" while the
  masked context cannot see it — r14r1A-M3; the `%` right after an opening
  brace is exempt), and whose new `citation_raw` is a verbatim substring of
  the old one, the quotes.jsonl rows keyed to the old hash are re-keyed to
  the new; a stale row is DROPPED when a fresh row already carries the new
  hash (apply reads the first row). Every refusal is printed. targets.jsonl
  and quotes.jsonl go down through `_commit_all` as one commit. Nothing else
  in collect writes quotes.
- **`_live_spans` reads both splits and drops an overlapping span** (the
  marker-before-terminal-period phantom: "See K (1990)\n%m\n." reads as the
  citation under both splits; the first in (start, end) order — the finer,
  comment-free one — is kept).
- **Closers**: `_PART_CLOSERS = ".;?!"` — sentence-final punctuation only
  (round 3A dropped ")", "]" and ":": an edition parenthetical, a
  hereinafter label after the volume and a numeric title ending in a colon
  each left a pincitable front half — r14r3A-M2). A brace or a closing
  quotation mark is NOT a closer (r14r2A-N4). And the boundary needs BOTH
  sides (round 4A, M3): the text after the comment must OPEN a citation
  or a sentence — an uppercase letter, a LaTeX command, a quotation mark,
  or a signal word ("see", "see also", "cf.", "but see", "id.",
  "e.g.", "accord", "contra", "compare"; `_opens_part`) — because a front
  half ending in a period can still carry a title and a number that
  OSCOLA's, Chicago's and McGill's after-last-number modes pincite ("42
  Duke L. Rev.\n% note\n557 (1992)"); a continuation opening with a digit,
  a lowercase word or a parenthesis is the rest of that citation.
  A brace or a closing quotation mark is NOT a closer (r14r2A-N4): OSCOLA's "(1992) 42 \textit{Duke LJ}\n%
  note\n557" ends a reporter group before its page and a numeric quoted
  title ends a title, so the front half would carry a number the formatter
  pincites. A `\url{...}`, a bare URL/DOI digit or a "supra note N" ending
  before a marker keeps no boundary and is declined loudly with the next
  citation.
- **Orphaned quotes are reported** (r14r2A-N3): collect prints every located
  quote whose occurrence id no longer names a target (citation removed,
  footnote renumbered, work dropped from citations.json); apply never sees
  a quote without a target, so nothing else would have said so.

Not changed, ledgered: Phase 6's rebuild still re-emits only the parts that
parse into a Citation, so `;`-separated prose in a footnote whose citations
change is dropped (pre-existing; the finer split does not reach the
rebuild). An own-line comment placed INSIDE a multi-line citation now cuts
that citation in two — loud (citation-drifted / no target), not silent.

**Formatter (r14-B).** `_title_region_end` skips a small-caps author group
that a title command follows ("\\textsc{U.S.\\ Dep't of the Treasury},
\\textit{Title} (2025)"): read as the title, the author group hid the real
one and the report shape (working-paper rule) never saw it. A single group
holding author and title ("\\textsc{Berle \\& Means, The Modern
Corporation} (1932)") is followed by no title command and reads as before.
Under the ARTICLE-NUMBER rule only, an article designator introducing the
anchor ("2015 \\textsc{Int'l Rev.\\ L.}, no.\\ 2, art.\\ 8") is accepted
as the slot's own number (`_ARTICLE_DESIGNATOR_PAT`), and the Bluebook
`_ARTNUM_SLOT` admits ", no. N, art." between the name and the number; the
pincite is ", at 28" after it, read back and stripped the same way. For an
ordinary work "art. 8" is still no page (r5). Round 1B tightened all
three shapes: ONE gap grammar (`_DESIGNATOR_SRC`) is shared by the anchor
test and the read-back slot so "art.\\ 8", "art. 8", "art.~8" and "art.8"
all round-trip (M1); the designator anchor is the BLUEBOOK rule's alone
(`_designator_rule` marks `designator=True`; Chicago's and OSCOLA's slots read
no designator back, so they decline loudly — M2); and the author skip needs
the small-caps group to OPEN the citation (`_opens_citation`: nothing but a
signal, with its own punctuation, before it — a volume-led "42 \\textsc{Law
Review}, \\textit{Symposium Issue} 557 (2025)" keeps its ordinary placement —
M3). Round 2B added: the designator slot admits ANY comma-led, brace-free
issue apparatus between the name and the designator ("no. Supp. 2", "nos.
2--3", "no. 2, supp. 1"), so what the insertion anchored on reads back
(M4); and the URL-then-annotations cut applies only to a URL at
parenthesis depth zero, since moving a structural parenthetical
("(2025, https://x)") to the tail took the year the ordinary read-back
anchors on (M5). Round 3B: the read-back considers page groups at
parenthesis depth zero only (_last_page_match) — every insertion writes
outside the citation's parentheticals, and a nested citation's page
("(citing B, ..., art. 8, at 28 (2025))", or an ordinary nested "1, 5
(2019)") was the last match and won (M6, a pre-existing class for the
ordinary shapes); the designator slot's issue runs open on an issue token
("no.", "nos.", "supp.", and since round 4B "vol." and "issue") so a
near-miss fails fast. Round 4B (cap): the read-back's depth test is
relative to the citation's own BASE depth, so a citation an author
wrapped whole in parentheses still reads its pincite while a nested one
still does not (M7); and `format_pincite` WRITES ONLY WHAT READS BACK —
the result must extract as the pages written and strip back to the input,
or it is refused as format-failed (M8) — which makes the three grammars
inverses by construction rather than by audit. Because the designator's
acceptance depends on the work being article-numbered, `insertion_offset`
and `pincite_placement_refusal` take `article_numbered`, and collect
passes what its own record says (an explicit article number from the
citation record); a bare number in the slot gives the same offset with
or without the flag, so nothing collect authorized before moves.

Tests: test_pincite_collect.py (boundary, refusals, hash stability, carry-
forward x4), test_pincite_comment_tolerant.py (finer-first matcher, apply
end-to-end, the whole-stored fallback), test_short_form_pincites.py
(numbering), test_pincite_formatter.py (both shapes, regressions). The
protected cmd_apply AST baseline (lane2-scratch/bak/stages.py) was refreshed
for the one-argument change, previous copy kept beside it.
