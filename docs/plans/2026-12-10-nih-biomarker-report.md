# Plan: the NIH biomarker report (rubric outcomes, one run)

Status: report 2 is built from this plan (`analysis/biomarker_report.qmd`; settings used are listed in `analysis/README.md` and in the report's "How to read the figures"). `analysis/grading_report.qmd` has not been split or removed. D2 remains open. D3 and D4 are decided (see **Decide**): categories are not grouped by name, research designs are always shown one by one, and Dimension 3 is read weak to strong. Decided by Manjari (relayed 2026-12-14): the unit of analysis (grant = core project), the dollar rule, the blue ramp, and the surrogate-endpoint emphasis; they are written into the sections below. Open choices are numbered under **Decide (Manjari)** and cited as [D1]…[D11].

## Scope

Three reports, never mixed. This plan covers report 2.

1. Funding descriptives ("Table 1") of the ExPORTER grants: precursor, largely `analysis/biomarker-screening/`.
2. **NIH biomarker report**: what the rubric grades say about the grants. One report per grading run, self-contained, naming no other run, model or earlier report.
3. LLM grading quality: appendix, later.

## Data

- **Grades**: GPT-6 Astra (Codex CLI) on the 12-institute pilot, 20,427 grants. The Nov 6 folder holds only the first 5,240 attempts; the complete set is its Inspect import, `logs/2026-12-04_pilot-20427_codex-astra_inspect/scored/*.eval` (Nov 6 plus the Dec 3–4 resume). The report reads the import [D1]. Every code in it is in the worktree's `data/RUBRIC.md` (22 Dim1, 10 Dim2, 5 Dim3).
- **Metadata**: `data/pilot_sample_12IC_tiered_seed42.csv` (20,644 sampled records), joined to the unified CSV on `APPLICATION_ID` for `NIH_SPENDING_CATS` (Clinical/Research via `utils.grant_category`), `CORE_PROJECT_NUM`, `TOTAL_COST` and `TOTAL_COST_SUB_PROJECT`.

## Unit of analysis (decided; relayed 2026-12-14)

The sample drew records. A record is one fiscal year of a grant, or one sub-project of a large award in one fiscal year. The 20,644 sampled records belong to 16,295 core projects (`CORE_PROJECT_NUM`); 2,758 of the records are sub-project records (mostly P50, P01, U54, U19, P30, P20, P41).

- **No record is chosen to stand for a grant** (Manjari, relayed 2026-12-15). The earlier rule (parent record, then latest fiscal year, then lowest id) is withdrawn: there is no basis for privileging one grading.
- **Counts and shares: the grant in a 3-year period.** The periods are those of the trend figures. A grant is counted in each period in which it was active, meaning it has a counted sampled record in that period, under the grade its records carry in that period. A grant graded differently in two periods is counted under each grade, once per period. Sub-projects counted as their own unit are treated the same way (below); the counts are given there.
- **Several records in one period** (1,215 of the 19,097 grant-periods, now that sub-projects are their own units; the screening outcome differs in 36; among records the screen kept, the Dimension 1 code differs in 51): every counted record carries an equal share of the grant-period's weight, under its own grade, institute and Clinical/Research category. Approved by Manjari (relayed 2026-12-15). Raw n and the 30-grant threshold count distinct grant-periods.
- **All-years tables and figures** are built from the same grant-period rows, so a grant active in three periods counts three times.
- **Dollars: the award-year, or the sub-project in a fiscal year.** Annual dollars are added over fiscal years, and each record's dollars follow the grade of its own abstract.
- **Sub-projects of multi-component grants are their own units** (Manjari, relayed 2026-12-15). Measured on the Dec 4 run: of the 2,758 sampled sub-project records, 2,640 differ from the parent's abstract (own units), 29 are the same (rolled in) and 89 cannot be compared (own units; 5 of them are counted records). The 20,408 counted records give 17,461 units (15,156 grants and 2,305 sub-projects) and 19,097 grant-periods (16,609 and 2,488). In the pool, 36,743 sub-project records differ, 445 are the same and 1,128 cannot be compared (718 of those in FY2007–08, where abstracts are missing).
  - A sub-project record (one with a `SUBPROJECT_ID`) whose abstract differs from its parent's is its own unit, identified by parent core project + `SUBPROJECT_ID`. It is counted per fiscal-year period like any grant, under its own grade, and its inclusion probability is computed in the same way from the pool records of that sub-project.
  - A sub-project record whose abstract equals the parent's (after collapsing whitespace) rolls into the parent grant's unit.
  - A sub-project record that cannot be compared (it or every parent record of its award-year has no abstract) is its own unit; the count is flagged in the report's notes.
  - The rule is applied per record; 13 sampled sub-projects have records with different outcomes (mostly one comparable and one not). The pool's sub-project records are classified by the same rule from the bulk files, so a parent grant's inclusion probability no longer counts the records of its own-unit sub-projects.
  - `SUBPROJECT_ID` and the parents' abstracts are not in the unified CSV. They are read from the bulk ExPORTER project files and abstract zips (`~/Downloads`, or `NIH_RAW_DIR`) by a repo function and cached in `data/derived/subproject_links/`.
  - The parent is the record(s) of the same core project and fiscal year without a `SUBPROJECT_ID`.
- **Megagrants**: a P01 or U54 is its parent grant plus one unit per sub-project, as above.

## Who is counted

The report opens with its only table: sampled → has abstract (217 do not) → valid grade (1 grant has none; 0 refusals) → usable abstract (`inspect_task.record_to_sample` drops empty, placeholder, title-only) → grants, sub-projects and grant-periods. The Step 0 outcomes are in the funnel table of section 1, not here.

- **Step 0 is the LLM screening step** (Manjari, relayed 2026-12-15). The keyword pool is large because keywords screen loosely; Step 0 finds the relevant grants. Grant-periods graded `not_applicable` (infrastructure or support) or `disease_non_biomarker` are screened out and appear in no number of the report except in the screening step itself.
  - **Section 1 is the screening funnel**: the keyword-matched pool (grant-periods and dollars), what the screen kept as biomarker research (grant-periods and dollars), and what it screened out, by exit. Measured on the Dec 4 run: the pool holds 139,872 grant-periods and $141.5B (exact). The graded sample has 19,097 grant-periods and stands for an estimated $142.6B. The sample's weights add up to 139,393 pool grant-periods. The screen keeps 10,668 sampled grant-periods as biomarker research (standing for 77,918 in the pool; 56% weighted; $78.0B, 55% of the estimated dollars) and screens out 5,226 as disease research without a biomarker component (39,679; 28%; $32.7B, 23%) and 3,204 as infrastructure or support (21,797; 16%; $32.0B, 22%). The screen keeps 68% of Clinical and 45% of Research grant-periods.
  - Figures 1 and 2 (Step 0 by institute and over time) stay in section 1, reframed as the share of keyword-matched grant-periods the screen keeps; their headline is the screening yield. The yield by Clinical/Research category is given there too.
  - Every other headline, figure, table, dollar total and callout covers screened-in biomarker-research units only. Figure 13 (Clinical vs Research) loses its Step 0 panel. The Step 0 rows leave the "Grants counted" table for the funnel table.
- **Sampling design**: records were drawn by institute × fiscal year at 5% (CA), 7% (large) or 10% (small), with a floor of 50 per cell that binds in 86 of 252 cells. N_h is the cell's pool in the unified CSV under the sampler's P30 rule; a test checks that the sampler's rule applied to N_h reproduces the sample's cell sizes.
- **Grant weights (option A)**: a grant with several records in the pool had several chances to be drawn. Its inclusion probability is 1 − P(none of its pool records was drawn), computed exactly from the pool size and sample size of each institute-year in which it has records (draws without replacement within a cell, independent across cells). Weight = 1 ÷ that probability, times an institute-level factor so that the counted units also stand for the sampled ones without a counted record. The calculation is done per grant-period, from the period's records only; within a period the weights sum to about the number of units (parent grants plus sub-project units) with a pool record in that period (checked on the Dec 4 run: 139,393 against 139,872 unit-periods in the pool; grants 120,157 against 120,153, sub-projects 19,237 against 19,719; sampled sub-project records without an abstract, mostly FY2007–08, cannot be graded and their weight is spread over all counted units of the institute). All shares are weighted; pooled values describe these 12 institutes only.
- **Dollars**: record weight (N_h ÷ counted records in the cell) × dollars, in their own figures (4-5). A parent record's cost is `TOTAL_COST`; a sub-project record's is `TOTAL_COST_SUB_PROJECT`. Each sub-project unit carries its own cost. Where the parent award-year is in the pool, the costs of its own-unit sub-project records in the pool are subtracted from the parent's cost, so nothing is counted twice; a parent never goes below zero (several parent records of one award-year shed the cost in proportion to their `TOTAL_COST`). A rolled-in sub-project record keeps zero dollars when its parent award-year is in the pool. Measured: summed over the pool the dollars are $141.21B before and $141.53B after; the $0.32B difference is the excess in the 465 parent award-years whose pool sub-projects add up to more than the parent's total. 9,420 pool parent records (7,727 award-years) shed cost, 1,247 of them to zero. In the sample, 682 parent records (669 award-years) shed cost, 71 to zero, 39 clamped. The estimate over all graded records moves from $142.5B to $142.6B, and for biomarker research from $79.7B to $78.0B, because sub-project dollars now follow the sub-project's own grade.
- **Surrogate endpoints**: the report states prominently how small this category is (share of grants, grant count, dollars), and its row is always shown with its n, also where the small-n rule would hide it.
- **Categories**: primary grade only [D9], each category shown on its own, in RUBRIC.md order, under the rubric's names. No roll-ups and no groups unless Manjari defines them by name and members [D2–D3]. The ten research designs are never grouped.
- **Small cells**: hover always shows raw n. A share is hidden when its denominator has fewer than 30 graded grants; a dollar amount is hidden when it rests on fewer than 30 graded award-years. The surrogate-endpoint row is the exception. No intervals are drawn.

## Figure spec

Rules for every figure (Manjari's review, 2026-12-10: no dot plots across institutes, no per-institute dropdowns, shared axes, readable labels, publication quality):

- **Everything visible at once.** No dropdowns, sliders or tabs. Interaction is hover detail only (raw code, weighted share, raw n).
- **Standard forms.** Composition: stacked 100% bars. A grid of categories (codes x institutes, codes x codes): a shaded table with the number printed in every cell. Change over time: small-multiple lines. Amounts: bars. Two groups: grouped bars.
- **Shared axes** within a figure, always.
- **Fixed orders.** Institutes in `charts.py` `PILOT_ICS` order, with "All 12 institutes" first. Codes in RUBRIC.md order; Dimension 3 weak to strong.
- **Plain-English labels** from one map (`LABELS` in `scripts/biomarker_report.py`), kept close to the rubric's names; raw codes stay in hover.
- **Anatomy.** A headline that states what the figure shows (computed at render), a subtitle with measure and denominator, a notes line, percent with no decimals, dollars in $M/$B.
- **Unit stated.** Every figure says in its subtitle or notes whether it counts grant-periods or award-years.
- **Colour.** `charts.py` only. `SEQUENTIAL_BLUE` is a six-step light-to-dark ramp built from `CORE_COLOR` (#0072B2 is its fourth step); it passes the dataviz skill's `validate_palette.js --ordinal`. Shaded tables use the ramp from white; single-series bars and lines use `CORE_COLOR`; the three Step 0 segments use three ramp steps (builder's choice, to be confirmed); Clinical/Research keep their colours (figure 13). Institutes are told apart by position and label, not colour: the 12 institute colours fail the palette check as one categorical set. No placeholder grey remains.
- **Trend headlines** compare FY2007–09 with FY2022–24. FY2004–06 is drawn (dashed, hollow points) but not used, because of the keyword-field gaps in FY2005 and FY2006.
- **Main text shows every category on its own.** No figure groups categories by a shared word in their names (withdrawn 2026-12-24, see [D3]). The appendix holds lookup tables of the same numbers.

| # | Headline the reader should be able to say | Form | Rows / columns | Labels printed |
|---|---|---|---|---|
| 1 | "The screen keeps X% of keyword-matched grant-periods as biomarker research; from A% to B% across institutes" | Stacked 100% horizontal bars | One bar per institute; 3 Step 0 segments | % in each segment |
| 2 | "The share the screen keeps moved from X% to Y%" and which institutes differ | Small-multiple lines, 13 panels, one shared scale | Panel per institute; 3-year periods | FY2007–09 and last value |
| 3 | "The most common intended uses are X and Y; institute Z differs" | Shaded table | Intended uses x institutes; columns sum to 100% | % in every cell |
| 4 | "Surrogate-endpoint uses received an estimated $X of the $Y awarded to biomarker-research grants" | Horizontal bars, sorted by dollars | Intended uses, pooled | $ at bar end; n beside the surrogate bar |
| 5 | Which institute spends on which use | Shaded table | Intended uses x institutes | $ in every cell |
| 6 | "Use X grew from A% to B%" | Small-multiple lines, one shared scale | Panel per intended use, pooled | FY2007–09 and last value |
| 7 | Which research designs each institute funds | Small-multiple bars, one panel per design, one shared scale (not a stacked bar) | The ten research designs x institutes | % on the all-institutes bar and the highest bar; n per design |
| 8 | Which designs go with which uses | Small-multiple bars, one panel per design (changed 2026-12-24, not yet confirmed by Manjari); the shaded table she found useful is kept in the report appendix | Intended uses x the ten research designs; rows sum to 100% | %, n per row |
| 9 | "X% are graded correlational, Y% causal-clinical" | Shaded table | Dim3 codes x institutes | % |
| 10 | "The correlational share moved from X% to Y%" | Small-multiple lines, one shared scale | Panel per Dim3 code, pooled | FY2007–09 and last value |
| 11 | Evidence strength for each intended use | Shaded table | Intended uses x Dim3; rows sum to 100% | %, n per row |
| 12 | "X% of randomized-trial grants are graded experimental-weak for the biomarker" | Shaded table | Dim2 codes (full, so the RCT row is visible) x Dim3 | %, n per row |
| 13 | "The largest difference between Clinical and Research biomarker research is in X" | Grouped horizontal bars, shared scale | Intended uses, the ten research designs, Dim3 (screened-in only); Clinical vs Research | % at bar end |

There is no grants/dollars toggle and no fiscal-year filter: dollars have figures 4-5 and time has figures 2, 6 and 10. Rows with fewer than 30 graded grants are shown as "too few grants", except the surrogate-endpoint row, which is shown and marked "few grants". The appendix holds lookup tables for figures 3, 7 and 11.

## Agreement between a grant's gradings in different fiscal years

In the report's notes ("Grants counted"), from tested functions (`grading_pairs`, `pair_agreement_table`, `paired_counts` in `scripts/biomarker_report.py`; `jaccard`, `gorodkin_rk`, `cluster_bootstrap` in `scripts/agreement.py`). A pair is two counted records of the same unit (a grant, or a sub-project counted as its own unit) in different fiscal years; a sub-project is never paired with its parent, and sub-project records rolled into their parent are left out. The bootstrap cluster stays the core project, so the pairs of a grant's sub-projects are resampled with it. Each pair is one of:

- **(a) identical abstract** (after collapsing whitespace): the grader graded the same text twice, so this is grader test–retest;
- **(b) changed abstract**: grader inconsistency plus any real change.

No percentage of pairs "with a different grade" is shown anywhere [withdrawn: not a proper test–retest metric, and not understandable]. Three things are computed instead, for (a) and (b) separately. The Step 0 row is screening agreement: both gradings' Step 0 outcome, over all pairs. Dimensions 1–3 are computed only on pairs in which both gradings screened in as biomarker research, so each row has its own n of pairs and grants [changed 2026-12-15: exit codes are no longer carried as codes of Dimensions 1–3]. Codes are used as graded (code level, not families).

1. **Mean Jaccard index** between the two gradings' code sets. Dimensions 1 and 2: the set {primary, secondary}, nulls dropped. Step 0 and Dimension 3: one code, so 1 if equal and 0 if not. 1 = both gradings gave the same codes, 0 = no code in common.
2. **Multiclass MCC (Gorodkin's R_K)** on the primary codes, from the paired table below. Implemented with numpy.
3. **Paired contingency table** of primary codes: rows = the grade in the earlier fiscal year, columns = the grade in the later fiscal year, not symmetrised, raw pair counts with row and column totals, shaded with the `SEQUENTIAL_BLUE` ramp, diagonal outlined, plain-English labels, counts in the hover. One table per pair type.

Jaccard is the set-based measure (primary and secondary codes); MCC and the paired tables use primary codes only.

95% intervals are percentile intervals from a grant-cluster bootstrap: grants are resampled with replacement and all pairs of a drawn grant are kept; 2,000 replicates; seed 0. One resample of grants per replicate gives (a), (b) and the difference (b − a) together, since a grant can have pairs of both types. No chance correction and no kappa [not wanted yet].

**In the biomarker report**: only the small table (dimension × identical/changed: mean Jaccard and MCC with intervals, n pairs, n grants), and the paired tables for Step 0 (all pairs) and Dimension 1 (pairs screened in at both gradings). The Dimension 1 tables there show every intended use against every intended use; Jaccard and MCC use the same categories. The report says in one sentence what Jaccard means and that it is unknown whether the differences in (b) exceed the grader inconsistency in (a).

**In the later LLM-evaluation report** (not built now): the full analysis, including the difference (b − a) with its interval and the full set of paired tables (Dimension 1 at code level, Dimensions 2 and 3). The same pairs serve it as a test–retest measure at no extra grading cost.

Measured on the Dec 4 run: 3,491 pairs (353 of sub-project units); 1,753 of them screened in at both gradings. A grant with three records makes three pairs, which is why the bootstrap resamples grants. Estimate (95% interval); n is pairs (grants):

| Grade compared | Measure | n (a) | (a) identical abstract | n (b) | (b) changed abstract | (b) − (a) |
|---|---|---|---|---|---|---|
| Screening (Step 0 outcome) | Mean Jaccard | 1,881 (1,490) | 0.98 (0.98 to 0.99) | 1,610 (983) | 0.91 (0.89 to 0.93) | -0.07 (-0.09 to -0.05) |
| Screening (Step 0 outcome) | MCC | 1,881 (1,490) | 0.97 (0.96 to 0.98) | 1,610 (983) | 0.85 (0.82 to 0.88) | -0.12 (-0.15 to -0.09) |
| Dimension 1 (intended use) | Mean Jaccard | 977 (815) | 0.94 (0.93 to 0.95) | 776 (510) | 0.72 (0.67 to 0.77) | -0.22 (-0.27 to -0.17) |
| Dimension 1 (intended use) | MCC | 977 (815) | 0.94 (0.92 to 0.96) | 776 (510) | 0.69 (0.63 to 0.75) | -0.25 (-0.31 to -0.19) |
| Dimension 2 (research design) | Mean Jaccard | 977 (815) | 0.94 (0.93 to 0.95) | 776 (510) | 0.73 (0.70 to 0.77) | -0.21 (-0.25 to -0.17) |
| Dimension 2 (research design) | MCC | 977 (815) | 0.93 (0.90 to 0.95) | 776 (510) | 0.72 (0.68 to 0.77) | -0.20 (-0.26 to -0.15) |
| Dimension 3 (evidence strength) | Mean Jaccard | 977 (815) | 0.95 (0.94 to 0.97) | 776 (510) | 0.86 (0.83 to 0.90) | -0.09 (-0.13 to -0.05) |
| Dimension 3 (evidence strength) | MCC | 977 (815) | 0.91 (0.88 to 0.94) | 776 (510) | 0.72 (0.65 to 0.79) | -0.20 (-0.26 to -0.12) |

MCC was defined in every bootstrap replicate. The intervals of (b) − (a) are reported here and to the LLM-evaluation report only; the biomarker report shows (a) and (b) and does not interpret them.

## Next: calibration candidates

The pairs whose two gradings carry different primary codes (the off-diagonal cells of the paired tables) are test cases for a future calibration or scientist-judged run. Two types:

- identical-abstract pairs off the diagonal (grader inconsistency);
- changed-abstract pairs off the diagonal (possible real change).

Off-diagonal pairs, by type and dimension (a pair can appear in more than one row; primary codes at code level; Dimensions 1–3 among pairs screened in at both gradings):

| Primary code that differs | Identical abstract | Changed abstract |
|---|---|---|
| Screening (Step 0 outcome) | 34 | 142 |
| Dimension 1 (intended use) | 50 | 208 |
| Dimension 2 (research design) | 60 | 182 |
| Dimension 3 (evidence strength) | 47 | 105 |

Same-year records, sub-project records rolled into their parent, and parent-with-sub-project pairs are not in these counts.

No sample is built or exported. Size, stratification and who judges are Manjari's call.

## Library

Altair (Vega-Lite), with Vega inlined through `vl-convert-python` so the HTML works offline (verified). All shares are computed in pandas and the charts only draw them. Each figure can also be written as a PNG with `vl-convert` for review.

## Code: reuse, move, retire

- **New**: `analysis/biomarker_report.qmd` with parameter `run` (default `astra_pilot`), rendered to a file named for the run; `scripts/biomarker_report.py` (weights, cell aggregation, forms A–C); `tests/test_biomarker_report.py`.
- **Reused unchanged**: `scripts/eval_grades.py`; from `scripts/grading_report.py`: `data_root`, `load_screening`, `read_sample`, `abstract_status`, `load_runs` (called with the one run's entry), `add_gate`, and the `palette()` entries taken from `charts.py`.
- **Not used here**: `palette()["models"]` (not Manjari's mapping), `code_distribution` tables, the matplotlib `plot_*` functions, and the kappa functions of `scripts/agreement.py` (its `jaccard`, `gorodkin_rk` and `cluster_bootstrap` are used).
- **`analysis/grading_report.qmd` is split, then removed** [D11]: A–B go to report 1; the multi-run parts of C–D and all of E go to report 3. Only report 2 is built now. `analysis/README.md` is rewritten, since its "one report" rule no longer holds.

## Decide (Manjari)

1. **Data source**: is the Dec 4 import "the latest full run"?
2. **Estimand roll-up**: which codes, if any, count as a clear estimand or as surrogacy/mechanistic validation? RUBRIC.md does not say; the report shows full codes until you do.
3. **Groups of categories**: decided 2026-12-24. No grouping by a shared first word, for either dimension: "First words are no good basis for grouping. I have not explicitly approved such a heuristic. Get rid of it." Research designs are never grouped: "This was only for that context of use. Not everything, especially not experimental design." Her 2026-12-10 answer ("grouping codes is good idea") and her 2026-12-18 request to combine intended uses "by topic for readability to an audience that is non-technical" concern intended use only, and no topic list has been approved: she did not approve "Prognosis" or "Predicting treatment response" and rejects the second. Until she gives a topic list by name and members, every intended use is shown on its own.
4. **Dim3**: decided 2026-12-10: "Dim3 can be ordered from weak to strong."
5. **Colours**: decided, relayed 2026-12-14 (one blue ramp from #0072B2). Still to confirm: ramp steps for the three Step 0 segments.
6. **Weights**: decided, relayed 2026-12-14 (grant-level, option A). The record-selection rule is withdrawn (2026-12-15); the unit is the grant-period. The equal split among several records of one unit in one period is approved (2026-12-15).
7. **Dollars**: decided, relayed 2026-12-14 and 2026-12-15 (annual dollars, nominal; sub-project units carry their own cost, subtracted from the parent award-year where it is in the pool).
8. **Small cells**: minimum denominator for showing a point; 3-year periods in the time figures; intervals wanted?
9. **Secondary codes**: ignore (plan) or show?
10. **Drill-down**: should clicking a point list example grants (title, RePORTER link)?
11. **Approvals**: install Altair (or Plotly); remove `grading_report.qmd` after the split; file names above.
