# Conversion example (real before/after)

A single regression table (`table_02`, a 4-column DiD table) taken through the
procedure. The same two moves apply to every table: (a) delete the legend rows
from the fragment, (b) switch the wrapper to `\estwide` and add a `\minipage`
note in the manuscript.

## 1. The fragment: `Tables/table_02.tex`

estout body fragments carry no `\toprule`/`\bottomrule` (the wrapper adds
those). They DO often carry an explanatory legend as the last row(s). Those are
what move out.

**Before** (last rows of the fragment):

```latex
\midrule
\multicolumn{5}{l}{\textit{DV: board\_indep}} \\
... data rows ...
$R^2$ (within)         & 0.0504 & 0.0494 & 0.0183 & 0.0374 \\
\midrule
\multicolumn{5}{l}{\footnotesize $p$-values in parentheses. \sym{*} $p<0.10$, \sym{**} $p<0.05$, \sym{***} $p<0.01$.}
```

**After** — delete only the trailing `\midrule` + `\footnotesize` legend row.
Keep the panel header (`\textit{DV: ...}`), every data row, and the `R^2` row:

```latex
\midrule
\multicolumn{5}{l}{\textit{DV: board\_indep}} \\
... data rows ...
$R^2$ (within)         & 0.0504 & 0.0494 & 0.0183 & 0.0374 \\
```

(The `diff` between the two files should be exactly the deleted legend line(s)
and nothing else — that is your proof the numbers are untouched.)

## 2. The float in `main.tex`

**Before** — plain `\estauto`, no note, no `\centering`; on a 4-column table
this can overflow and has no standalone note:

```latex
\begin{table}[H]
\caption{H1: Difference-in-Differences --- Board Independence}
\label{tab:h1_did}
\estauto{Tables/table_02.tex}{4}{c}
\end{table}
```

**After** — `\estwide` (fills `\textwidth`), `\centering`, and the legend +
a descriptive sentence as a `\minipage` note below the table:

```latex
\begin{table}[!htbp]
\caption{Difference-in-Differences: Board Independence}
\label{tab:h1_did}
\centering
\estwide{Tables/table_02.tex}{4}{c}
\begin{minipage}{\textwidth}
\footnotesize{Note: \sym{***} $p<0.01$, \sym{**} $p<0.05$, \sym{*} $p<0.10$. Values in parentheses are $p$-values. The main panel estimates difference-in-differences effects on board\_indep across sample windows, with controls, firm fixed effects, year fixed effects, and firm-clustered inference.}
\end{minipage}
\end{table}
```

Notes:

- The `\label` name (`tab:h1_did`) is preserved so existing `\ref{tab:h1_did}`
  in the prose keeps resolving. Caption text can be tidied, but if other text
  refers to the table by its old caption wording, leave it.
- The descriptive sentence is built from the deleted legend and the paragraph
  that discusses the table — it states the dependent variable, the controls, the
  fixed effects, and the clustering. It asserts no result the table doesn't show.
- A summary-statistics table's note would instead mention the sample and period;
  a robustness table's note would say what its panels compare.

## 3. A summary table with panels

For a multi-panel table (e.g. summary statistics with Panel A/B/C), the panel
header rows stay in the fragment:

```latex
\multicolumn{7}{l}{\textbf{Panel A: Firm-Year Variables (2019--2024)}} \\
\midrule
 & N & Mean & SD & P25 & Median & P75 \\
\midrule
... rows ...
```

Only the trailing `\footnotesize` legend/explanatory rows move to the
`\minipage`. The column count passed to `\estwide{...}{6}{c}` is unchanged.

## 4. Grouped column headers

When several columns share a super-header, use `\specialcell` for the stacked
title and `\cmidrule(lr){a-b}` to underline the group (this is standard estout
and booktabs):

```latex
 & \multicolumn{2}{c}{\specialcell{Votes For As \\ \% Votes Cast}}
 & \multicolumn{1}{c}{\specialcell{Votes For As \\ \% Shares Out}} \\
\cmidrule(lr){2-3}\cmidrule(lr){4-4}
 & \multicolumn{1}{c}{(1)} & \multicolumn{1}{c}{(2)} & \multicolumn{1}{c}{(3)} \\
```

## 5. Verification that this conversion was clean

```
pdflatex -interaction=nonstopmode -file-line-error main.tex
bibtex main
pdflatex -interaction=nonstopmode -file-line-error main.tex
pdflatex -interaction=nonstopmode -file-line-error main.tex
grep -E "^!|:[0-9]+:" main.log                 # -> empty (no errors / no Misplaced \omit)
grep -ciE "undefined (reference|citation)" main.log   # -> 0
grep -cE "Overfull \\\\hbox \(([2-9][0-9])" main.log  # table overflow gone
python scripts/validate_stars.py               # -> ALL PASS (if the project has it)
diff backup/table_02.tex Tables/table_02.tex   # -> only legend rows removed
```
