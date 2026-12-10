# Plan: the NIH biomarker report (rubric outcomes, one run)

Status: report 2 is built from this plan (`analysis/biomarker_report.qmd`; settings used are listed in `analysis/README.md` and in the report's "How to read the figures"). `analysis/grading_report.qmd` has not been split or removed. D2–D5 remain open; the weights (D6) are confirmed. Open choices are numbered under **Decide (Manjari)** and cited as [D1]…[D11].

## Scope

Three reports, never mixed. This plan covers report 2.

1. Funding descriptives ("Table 1") of the ExPORTER grants: precursor, largely `analysis/biomarker-screening/`.
2. **NIH biomarker report**: what the rubric grades say about the grants. One report per grading run, self-contained, naming no other run, model or earlier report.
3. LLM grading quality: appendix, later.

## Data

- **Grades**: GPT-6 Astra (Codex CLI) on the 12-institute pilot, 20,427 grants. The Nov 6 folder holds only the first 5,240 attempts; the complete set is its Inspect import, `logs/2026-12-04_pilot-20427_codex-astra_inspect/scored/*.eval` (Nov 6 plus the Dec 3–4 resume). The report reads the import [D1]. Every code in it is in the worktree's `data/RUBRIC.md` (22 Dim1, 10 Dim2, 5 Dim3).
- **Metadata**: `data/pilot_sample_12IC_tiered_seed42.csv` (20,644 sampled), joined to the unified CSV on `APPLICATION_ID` for `NIH_SPENDING_CATS` (Clinical/Research via `utils.grant_category`) and `TOTAL_COST_SUB_PROJECT`.

## Who is counted

The report opens with its only table: sampled → has abstract (217 do not) → valid grade (1 grant has none; 0 refusals) → usable abstract (`inspect_task.record_to_sample` drops empty, placeholder, title-only) → past Step 0.

- **Step 0**: RUBRIC.md's three outcomes (biomarker research, `disease_non_biomarker`, `not_applicable`) are reported first, over all usable valid grants. Dim2 and Dim3 are null for the two exit codes, so every later figure counts only grants past Step 0 and says so in its caption.
- **Weights**: the sample is stratified by institute × fiscal year at 5% (CA), 7% (large) or 10% (small), with a floor of 50 per cell that binds in 86 of 252 cells. Unweighted shares are therefore biased within an institute as well as across institutes. Each grant gets weight N_h / n_h: N_h is the cell's pool in the unified CSV under the sampler's P30 rule, n_h its usable valid graded grants [D6]. A test checks that the sampler's rule applied to N_h reproduces the sample's cell sizes. All shares are weighted; pooled values describe these 12 institutes only.
- **Dollars**: weight × cost, in their own figures (4-5). 2,824 sampled grants lack `TOTAL_COST` (mostly P01, P50, U54, P30, U19 records); 2,758 of them have `TOTAL_COST_SUB_PROJECT`, which the plan uses for them [D7].
- **Codes**: primary codes only [D9], shown in full, in RUBRIC.md order, under the rubric's names. No roll-ups unless Manjari defines them [D2–D4].
- **Small cells**: hover always shows raw n. A point is hidden when its denominator is below a threshold [D8]. No intervals are drawn [D8].

## Figure spec

Rules for every figure (Manjari's review, 2026-12-10: no dot plots across institutes, no per-institute dropdowns, shared axes, readable labels, publication quality):

- **Everything visible at once.** No dropdowns, sliders or tabs. Interaction is hover detail only (raw code, weighted share, raw n).
- **Standard forms.** Composition: stacked 100% bars. A grid of categories (codes x institutes, codes x codes): a shaded table with the number printed in every cell. Change over time: small-multiple lines. Amounts: bars. Two groups: grouped bars.
- **Shared axes** within a figure, always.
- **Fixed orders.** Institutes in `charts.py` `PILOT_ICS` order, with "All 12 institutes" first. Codes in RUBRIC.md order; Dimension 3 weak to strong.
- **Plain-English labels** from one map (`LABELS` in `scripts/biomarker_report.py`), kept close to the rubric's names; raw codes stay in hover.
- **Anatomy.** A headline that states what the figure shows (computed at render), a subtitle with measure and denominator, a notes line, percent with no decimals, dollars in $M/$B.
- **Colour.** `charts.py` only: `CORE_COLOR` (blue) for grants graded as biomarker research (figures 1-2), Clinical/Research colours (figure 13). Institutes are told apart by position and label, not colour: the 12 institute colours fail the dataviz palette check as one categorical set. Table shading and other marks use the placeholder grey until Manjari chooses.
- **Main text shows code families; an appendix shows the same tables with full codes.**

| # | Headline the reader should be able to say | Form | Rows / columns | Labels printed |
|---|---|---|---|---|
| 1 | "X% of keyword-matched grants are graded biomarker research; it ranges from A% to B% across institutes" | Stacked 100% horizontal bars | One bar per institute; 3 Step 0 segments | % in each segment |
| 2 | "The biomarker-research share moved from X% to Y%" and which institutes differ | Small-multiple lines, 13 panels, one shared scale | Panel per institute; 3-year periods | First and last value |
| 3 | "The most common intended uses are X and Y; institute Z differs" | Shaded table | Dim1 families x institutes; columns sum to 100% | % in every cell |
| 4 | "An estimated $X went to grants graded as use Y" | Horizontal bars | Dim1 families, pooled | $ at bar end |
| 5 | Which institute spends on which use | Shaded table | Dim1 families x institutes | $ in every cell |
| 6 | "Use X grew from A% to B%" | Small-multiple lines, one shared scale | Panel per Dim1 family, pooled | First and last value |
| 7 | "X% of biomarker-research grants use observational designs" | Shaded table | Dim2 families x institutes | % |
| 8 | Which designs go with which uses | Shaded table (the matrix she found useful) | Dim1 families x Dim2 families; rows sum to 100% | %, n per row |
| 9 | "X% are graded correlational, Y% causal-clinical" | Shaded table | Dim3 codes x institutes | % |
| 10 | "The correlational share moved from X% to Y%" | Small-multiple lines, one shared scale | Panel per Dim3 code, pooled | First and last value |
| 11 | Evidence strength for each intended use | Shaded table | Dim1 families x Dim3; rows sum to 100% | %, n per row |
| 12 | "X% of randomized-trial grants are graded experimental-weak for the biomarker" | Shaded table | Dim2 codes (full, so the RCT row is visible) x Dim3 | %, n per row |
| 13 | "Clinical grants are graded biomarker research more/less often than research grants" | Grouped horizontal bars, shared scale | Step 0, Dim1 families, Dim2 families, Dim3; Clinical vs Research | % at bar end |

There is no grants/dollars toggle and no fiscal-year filter: dollars have figures 4-5 and time has figures 2, 6 and 10. Rows with fewer than 30 graded grants are shown as "too few grants". The appendix repeats figures 3, 4, 7, 8 and 11 with full codes, and figure 12 with design families.

## Library

Altair (Vega-Lite), with Vega inlined through `vl-convert-python` so the HTML works offline (verified). All shares are computed in pandas and the charts only draw them. Each figure can also be written as a PNG with `vl-convert` for review.

## Code: reuse, move, retire

- **New**: `analysis/biomarker_report.qmd` with parameter `run` (default `astra_pilot`), rendered to a file named for the run; `scripts/biomarker_report.py` (weights, cell aggregation, forms A–C); `tests/test_biomarker_report.py`.
- **Reused unchanged**: `scripts/eval_grades.py`; from `scripts/grading_report.py`: `data_root`, `load_screening`, `read_sample`, `abstract_status`, `load_runs` (called with the one run's entry), `add_gate`, and the `palette()` entries taken from `charts.py`.
- **Not used here**: `palette()["models"]` (not Manjari's mapping), `code_distribution` tables, the matplotlib `plot_*` functions, `scripts/agreement.py`.
- **`analysis/grading_report.qmd` is split, then removed** [D11]: A–B go to report 1; the multi-run parts of C–D and all of E go to report 3. Only report 2 is built now. `analysis/README.md` is rewritten, since its "one report" rule no longer holds.

## Decide (Manjari)

1. **Data source**: is the Dec 4 import "the latest full run"?
2. **Estimand roll-up**: which codes, if any, count as a clear estimand or as surrogacy/mechanistic validation? RUBRIC.md does not say; the report shows full codes until you do.
3. **Families**: collapse Dim1 by prefix (prognostic_, predictive_, stratification_, methods_) or Dim2 by prefix (observational, experimental, methods)?
4. **Dim3**: ordered, or five unordered codes (plan: rubric order, no ordinal claim)?
5. **Colours missing from `charts.py`**: the pooled marker, the form-C mark, and, if wanted, Step-0 outcomes or a sequential ramp.
6. **Weights**: N_h / n_h treats grants without a usable abstract like the rest of their cell. Acceptable? (Missing abstracts cluster in FY2008, 2020, 2024.)
7. **Dollars**: sub-project cost where `TOTAL_COST` is missing? Nominal or inflation-adjusted?
8. **Small cells**: minimum denominator for showing a point; 3-year periods in the time figures; intervals wanted?
9. **Secondary codes**: ignore (plan) or show?
10. **Drill-down**: should clicking a point list example grants (title, RePORTER link)?
11. **Approvals**: install Altair (or Plotly); remove `grading_report.qmd` after the split; file names above.
