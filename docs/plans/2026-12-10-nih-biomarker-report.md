# Plan: the NIH biomarker report (rubric outcomes, one run)

Status: report 2 is built from this plan (`analysis/biomarker_report.qmd`; settings used are listed in `analysis/README.md` and in the report's "How to read the figures"). `analysis/grading_report.qmd` has not been split or removed. D2–D5 remain open; the weights (D6) await confirmation. Open choices are numbered under **Decide (Manjari)** and cited as [D1]…[D11].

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
- **Dollars**: every figure has a grants / dollars toggle (weight × cost). 2,824 sampled grants lack `TOTAL_COST` (mostly P01, P50, U54, P30, U19 records); 2,758 of them have `TOTAL_COST_SUB_PROJECT`, which the plan uses for them [D7].
- **Codes**: primary codes only [D9], shown in full, in RUBRIC.md order, under the rubric's names. No roll-ups unless Manjari defines them [D2–D4].
- **Small cells**: hover always shows raw n. A point is hidden when its denominator is below a threshold [D8]. No intervals are drawn [D8].

## Questions and figures

Three forms, reused, so the encoding is learned once. Each has hover (institute, code, weighted share, raw n) and the grants/dollars toggle.

- **A, code × institute dot plot.** Codes on rows, share on x, one dot per institute in `INSTITUTE_COLORS`, plus a pooled 12-institute marker [D5]. Legend click highlights an institute; a slider sets the fiscal-year range.
- **B, trend.** Small multiples, one panel per code, share over time pooled across the 12 institutes, in 3-fiscal-year bins. Pooling and binning are needed: per institute, year and code the median is 1 grant for Dim1 and 2 for Dim3; pooled 3-year bins give roughly 45 and 110. Only for Step 0 (three outcomes) can one institute be overlaid from a dropdown. SUMMARY.md's data-quality years (2005, 2006, 2013, 2018) are annotated.
- **C, cross matrix.** Two dimensions as rows and columns, circle area = share within row; dropdown restricts to one institute. One mark colour [D5].

| # | Question | Figure |
|---|----------|--------|
| 1 | What share of keyword-matched grants is biomarker research, disease research without a biomarker component, or infrastructure, by institute and over time? | A and B, Step-0 outcomes |
| 2 | Which intended biomarker uses does each institute fund? | A, Dim1 (20 non-exit codes) |
| 3 | How have funded uses changed, FY2004–2024? | B, Dim1 |
| 4 | Which research designs, by institute and by intended use? | A, Dim2; C, Dim1 × Dim2 |
| 5 | How strong is the evidence for biomarker validity, by institute, over time and by intended use? | A and B, Dim3; C, Dim1 × Dim3 |
| 6 | Does an experimental design come with evidence for the biomarker itself? (RUBRIC.md, "RCT ≠ Biomarker Validation") | C, Dim2 × Dim3 |
| 7 | Do clinical and research grants differ? | A with two dots per code in `GRANT_CATEGORY_COLORS` |

Each section ends with an empty "Interpretation (Manjari)" box. Report text states only what a figure shows; every number is computed at render.

## Interactive library

Needed: hover and filters that run in the browser inside one `embed-resources` HTML file, colours passed in from `charts.py`. Datawrapper is not self-contained; AGENTS.md rules out Chart.js. Plotly, Altair and bokeh are all absent from `.venv`, so any choice is an install into the existing venv [D11].

Recommendation: **Altair (Vega-Lite)**. Python pre-aggregates to cells (institute, fiscal year, codes, Clinical/Research) carrying summed weight, summed weight × cost and raw n; the browser re-sums them, so a year slider or institute selection recomputes shares as ratios of sums, and no grant-level rows are shipped. Charts are specs returned by plain functions, which are testable. Fallback: **Plotly**, whose offline embedding is better established but whose filters toggle precomputed traces. Bokeh would need hand-written JavaScript callbacks.

Unverified: that Altair's output is fully inlined (it may need `vl-convert-python`). **First build step**: render one form-A chart and open the HTML with the network off; if it fails, use Plotly.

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
8. **Small cells**: minimum denominator for showing a point; 3-year bins in form B; intervals wanted?
9. **Secondary codes**: ignore (plan) or show?
10. **Drill-down**: should clicking a point list example grants (title, RePORTER link)?
11. **Approvals**: install Altair (or Plotly); remove `grading_report.qmd` after the split; file names above.
