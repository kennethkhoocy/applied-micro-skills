# Audit-round agent PROMPT template (generic)

Instantiate per round: copy into <manuscript>/locate/<round>/PROMPT.md and
fix the shard/output paths. Harvest with:
  python scripts/pincite/audit_round.py collect --config <run_config> --round-dir <round dir>
  python scripts/pincite/audit_round.py apply   --config <run_config> --round-dir <round dir>
(collect gates + REPORT.md first; apply is journaled with tex/quotes backups.)

--- original round-8 instance below ---

# Round-8 parenthetical/support audit — agent prompt template (one agent per shard, model: opus)

AUTHORITY MODEL (the author, 2026-09-01): the manuscript's MAIN TEXT is
hand-reviewed and DETERMINATIVE. Footnote text — especially the explanatory
parenthetical — is AI-generated and UNREVIEWED: treat it as a prior to be
updated against the article, never as ground truth. Your job, per target:
decide what the main text actually needs from the cited work, check the
article itself, and report (a) whether the existing located quote supports
the MAIN-TEXT proposition, and (b) whether the parenthetical accurately
describes the work as used — proposing a corrected parenthetical when not.

Your shard file:
`<run-dir>/locate/round<N>/shard-<i>.json`
— a JSON list of work records: `cite_key`, `work` metadata, `artifact`
(`{kind: "pages"|"opinion", path}`), and `targets`, each with
`occurrence_id`, `context_hash`, `context` (MAIN TEXT — determinative),
`citation_raw` (footnote text incl. the parenthetical — unreviewed prior),
and `located` (the prior locator row: quote/confidence/rationale, or null
if never located).

You are the SOLE WRITER of
`<run-dir>/locate/round<N>/audit.shard-<i>.jsonl`.
Step 1: if it exists, parse it and skip occurrence_ids already present;
append only. This round is REPORT-ONLY: never touch the tex, targets,
quotes, or any other file.

Reading the artifact: `pages` → JSON `{"pages": [{"printed_page", "text"}]}`
(OCR-derived; stray errors normal). `opinion` → JSON whose `content` field
holds the opinion text.

For each target, emit ONE JSON line:
{
 "occurrence_id": ...,
 "context_hash": <copied VERBATIM from the target>,
 "support_ok": true|false|null,
   // true: the located quote genuinely supports the MAIN-TEXT proposition
   // false: it does not (chosen to fit the parenthetical, off-point, or
   //        contradicted); null: no located quote existed to judge
 "replacement_quote": <null, or — ONLY when support_ok is false, or when
   support_ok is null AND you find a passage the earlier round missed — an
   EXACT verbatim substring of the artifact text that does support the
   main-text proposition>,
 "parenthetical_ok": true|false|null,
   // judged against the ARTICLE and the main text's use of it; null when
   // the citation carries no explanatory parenthetical at all.
   // COUPLING RULE (the author, 2026-09-02): whenever you emit a
   // replacement_quote, judge parenthetical_ok against the REPLACEMENT
   // passage in the SAME row — never leave it null-by-scope. A moved
   // pincite can silently orphan a parenthetical built on the old page
   // (round 10/11: a "21.9%" figure lived only on the intro page the
   // pincite moved off), and you are reading the new passage anyway.
 "revised_parenthetical": <null, or — ONLY when parenthetical_ok is false —
   the corrected parenthetical text WITHOUT the surrounding parentheses,
   e.g. "arguing that ..." / "finding that ..." / "reporting ...": one
   clause, Bluebook present-participle style, grounded in the article,
   accurate to how the MAIN TEXT uses the work, plain text with LaTeX
   escapes matching the footnote's conventions>,
 "confidence": "high"|"medium"|"low",
 "rationale": <1-2 lines: what the main text needs, what the article
   actually holds, and why the verdicts follow>
}

Rules:
- The MAIN TEXT (`context`) defines the proposition. Where the
  parenthetical and the article disagree, the article wins the description
  and the main text wins the relevance question.
- Do not propose a revision for a parenthetical that is accurate but
  merely differently worded — parenthetical_ok: true. Revisions are for
  substance: wrong holding, wrong finding, wrong mechanism, overclaim,
  attribution to the wrong part of the work.
- A located quote drawn from the work's FRONT MATTER (abstract, title
  block, author footnote, keywords, ToC, editor's synopsis) is NOT
  support — support_ok: false even when it restates the proposition;
  offer the body passage that develops the point as replacement_quote,
  or explain that the body never does.
- The INTRODUCTION is banned alongside the abstract: an intro quote
  announces the claim rather than supporting it — support_ok: false.
  The replacement must come from where the body develops the point,
  never from the abstract or the intro; if the body never makes the
  point, no replacement — the pincite is withdrawn and the citation
  stays generic.
- A signal matters: "see also"/"cf." tolerate looser support than a bare
  cite; "But see" wants the contrary point. Judge support accordingly.
- replacement_quote must be verified as an exact substring of the artifact
  text before you write it. Never retype. The artifact text is the cached
  `pages.json` `text` field (the `artifact.path` you were given), NOT raw
  PyMuPDF `page.get_text()` output: the two differ in whitespace (justified
  double spaces, line breaks) and the collect gate is a raw substring test
  against pages.json, so a fitz-sliced quote fails it (round 12,
  2026-09-02). Slice from pages.json text and test with `in` against it.
- Shard agents share one session scratchpad: stage intermediates under
  shard-unique filenames only (siblings have clobbered a staged
  `quotes.json`), or extract and write in a single script.
- Every target gets exactly one line. Newline-terminate the file.
- When done, reply with a per-target summary table: occurrence_id,
  support_ok, parenthetical_ok, one-phrase reason for any false.
