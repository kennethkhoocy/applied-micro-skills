# Human Adjudication Sheets from LLM-Pipeline Data

A recipe for building human adjudication and hand-labeling sheets from the
intermediate data of an LLM classifier or rater panel, without silently
truncating the evidence a person needs to rule on. Adjudication sheets assembled
from pipeline intermediates tend to carry "excerpt" columns that were made for
machine diffing, not human judging, so the decisive sentence often sits past the
cutoff and the resulting rulings are invalid. This skill traces the true rating
basis from the scoring code, delivers a properly formatted spreadsheet that a
human can actually read and fill in, and handles the CSV and Excel gotchas that
otherwise make cells look empty. It is one of a cluster of LLM-pipeline methods
skills for running classifiers and rater panels over research data, and stands
alone.

## When to use

- You are preparing a CSV or Excel sheet for a human to rule on cases an LLM
  classifier or rater panel judged.
- A labeler reports "there is no information to label from," or cells look empty
  in Excel.
- Excerpt columns cluster at one exact length (for example every row at 1,500
  characters) or end with a "[…]" marker — the sign of a hard truncation cap
  rather than natural length.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/adjudication-sheets/` for Claude Code or
`~/.agents/skills/adjudication-sheets/` for Codex. Both hosts discover it when a
task involves building an adjudication or hand-labeling sheet from pipeline data,
or when a labeler complains a sheet has no readable content. Invoke it explicitly
with `/adjudication-sheets` in Claude Code or `$adjudication-sheets` in Codex.

## What it has you do

1. **Trace the true rating basis from the scoring code, not from the
   intermediates.** Find the line where text is passed to the model and
   reproduce that construction exactly; verify the stored excerpt equals the full
   text sliced to the same cap, or match against the LLM request cache.
2. **Deliver an `.xlsx`, not a `.csv`,** for any sheet with multi-line text: wrap
   text, freeze the header, widen the evidence columns, and put a data-validation
   dropdown on the ruling column with the exact allowed codes.
3. **Handle the Excel 32,767-character cell cap explicitly.** If the full text
   exceeds it, inline the first ~30k with a loud continuation marker and write
   the complete text to a per-case companion `.txt` file, adding a path column.
   Write companion files for every case regardless — they are the comfortable
   reading surface.
4. Keep the original CSV untouched as the machine-readable artifact; the xlsx is
   the human ruling surface, and rulings are harvested from the returned xlsx.
   If the labeler works outside the project folder, ship one zip containing the
   xlsx and the companion-texts folder side by side.
5. Tell the labeler the epistemics: rule from the provided record only, treat
   silence as negative, and keep any outside research in a notes column, never in
   the ruling itself — otherwise the labels leak information the classifier could
   never see.

## Requirements

Python for the sheet-building steps, with a dataframe library (pandas) and an
Excel writer that supports formatting and data validation (openpyxl) for the
`.xlsx` output. No external service is required.

## Notes and limitations

- Uniform-length clustering of excerpts is the fastest tell that a sheet is
  truncated — check it before handing any sheet to a human.
- Harvest gotcha: when comparing harvested rulings to prior labels, coerce both
  sides to numeric first. Excel and pandas round-trip floats as "1.0" versus a
  dropdown's "1," so a naive string compare falsely flags every row as a
  disagreement.
- If the pipeline caches LLM requests content-addressed, verify the rebuilt
  rating basis against that cache rather than trusting a deterministic builder to
  have stayed stable.
