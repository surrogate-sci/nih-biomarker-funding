# Analysis

Three reports, kept separate:

| Report | File | Status |
|---|---|---|
| 1. Funding descriptives ("Table 1") of the ExPORTER grants | Sections A-B of `analysis/grading_report.qmd`; `analysis/biomarker-screening/` | Not yet split out |
| 2. NIH biomarker report: the rubric grades of one grading run | `analysis/biomarker_report.qmd` | Built |
| 3. LLM grading quality (runs, agreement between models) | Sections C-E of `analysis/grading_report.qmd` | Not yet split out |

Report logic lives in tested functions in `scripts/` (`biomarker_report.py`, `grading_report.py`, `eval_grades.py`, `agreement.py`); the `.qmd` files call those functions and format their output.

**Rule: a new analysis becomes a section of the report it belongs to, or a new function in `scripts/` (with a test in `tests/`). Do not add a one-off script.** Before adding a section, get the analysis plan approved (question, data, exclusions, metrics, outputs).

## NIH biomarker report (`biomarker_report.qmd`)

One report per grading run, self-contained: it names no other run, model or report. The run is the parameter `run`, a key of `RUNS` in `scripts/grading_report.py` (default `astra_pilot`). Plan: `docs/plans/2026-12-10-nih-biomarker-report.md`.

- Every figure shows the rubric's categories one by one, on the primary grade, in `data/RUBRIC.md` order. Nothing is grouped by a shared word in its name. The ten research designs are never merged: research design by institute is one panel per design, not a stacked bar. `tests/test_biomarker_report.py` and `tests/test_build_public_figures.py` fail if a design figure has anything other than the ten designs.
- Counts and shares count each unit once in every 3-year period in which it has a graded record, weighted by its inclusion probability; no record is chosen to stand for a unit (`biomarker_report.grant_period_rows`). A unit is a grant (core project) or a sub-project of a multi-component grant whose abstract differs from its parent's (`biomarker_report.subproject_relations`, `pool_records`). Dollars are per award-year, weighted by institute-year record weights (`biomarker_report.add_weights`); a sub-project unit carries its own cost, which its parent award-year sheds where it is in the pool.
- `SUBPROJECT_ID` and the parents' abstracts are not in the unified dataset. They are read from the bulk ExPORTER files `RePORTER_PRJ_C_FY*.csv` and `RePORTER_PRJABS_C_FY*.zip` in `~/Downloads` (or `NIH_RAW_DIR`) and cached in `data/derived/subproject_links/links.csv`; the bulk files are needed only when that cache is missing. `tests/test_biomarker_report.py` checks that the sampler's rule reproduces the sample's cell sizes.
- Figures are interactive Altair charts drawn from pre-aggregated cells. Vega is inlined through `vl-convert-python`, so the HTML works without a network connection.
- Colours come from `analysis/biomarker-screening/charts.py`, including its sequential blue ramp (`SEQUENTIAL_BLUE`) for shaded tables. `scripts/biomarker_report.py` defines only neutral inks for text, grid and the reference line.

```sh
QUARTO_PYTHON=<main checkout>/.venv/bin/python quarto render analysis/biomarker_report.qmd \
  -P run:astra_pilot -o nih-biomarker-report_<run log folder>.html
<main checkout>/.venv/bin/python -m unittest tests.test_biomarker_report -v
```

Needs `altair` and `vl-convert-python` in the `.venv`, in addition to the packages listed under Render.

## Grading report (`grading_report.qmd`)

## Sections

| Section | Contents | Reads |
|---|---|---|
| A. Funding descriptives | Grants and total cost by fiscal year, by institute, core vs expanded terms, keyword vs abstract-only matches, clinical vs research; charts C1-C6 | `data/nih_biomarker_unified_2004-2024.csv`, via `analysis/biomarker-screening/` (`load_dataset` and the C1-C6 functions in `analyze.py`) |
| B. Grading samples | Each sample's design, size, institutes, years, and abstract usability (`inspect_task.record_to_sample`) | Sample CSVs in `data/` listed in `SAMPLES`; the Pi run's `queue.jsonl` |
| C. Grading runs | Which model graded which sample; valid, refused and invalid counts | Inspect `.eval` logs and CLI `results.jsonl` files listed in `RUNS`; `logs/manifest.csv` only to mark runs flagged "USE THIS" |
| D. Grade distributions | Codes per dimension by run; pilot by institute and fiscal year | The same grades as C |
| E. Agreement | Kappa with grant-level bootstrap CIs, companion statistics, chained agreement, for three pairs of runs | The same grades as C; abstract usability from B |

Each section ends with an empty "Interpretation (Manjari)" box. Text in the report describes what is shown, and every number in it is computed.

## Runs and samples

`RUNS` in `scripts/grading_report.py` lists the runs the report reads. It includes every log the run log marks "USE THIS", plus any run a section needs. To add a run, add an entry there (and a sample to `SAMPLES` if it is new). The report never shows the run log's free-text `reason` column or any per-call accounting fields.

## Data location

Data and logs are read from `NIH_DATA_ROOT` if set. Otherwise they are read from the main checkout, the parent of `git rev-parse --git-common-dir`, so a worktree reads the main checkout's gitignored `data/` and `logs/` without copying them. Grades read from large `.eval` logs are cached in `data/derived/eval_grades/`.

## Render

Use the main checkout's `.venv` (it needs `inspect_ai`, `pandas`, `scipy`, `matplotlib`, `seaborn`, `tabulate`, `ipykernel`). From a worktree, point `QUARTO_PYTHON` at the main checkout's `.venv/bin/python`.

```sh
QUARTO_PYTHON=<main checkout>/.venv/bin/python quarto render analysis/grading_report.qmd
# quick draft with fewer bootstrap replicates:
QUARTO_PYTHON=<main checkout>/.venv/bin/python quarto render analysis/grading_report.qmd -P n_boot:200
<main checkout>/.venv/bin/python -m unittest tests.test_grading_report tests.test_eval_grades tests.test_agreement -v
```

The rendered HTML and `*_files/` folders are not committed.

## Other analysis files

| File | Status |
|---|---|
| `analysis/biomarker-screening/` | Kept. Section A imports its loader, C1-C6 functions and colors. Its own `analyze.py` and `render_summary.py` still produce its charts and summary. |
| `scripts/analyze_eval_results.py` | Superseded by `scripts/eval_grades.py` (reads zstd `.eval` logs through Inspect). |
| `scripts/legacy/analyze_agreement.py`, `extract_disagreements.py` | Superseded by Section E (archived, pre-Inspect JSONL grades). |
| `scripts/analyze_keyword_distribution.py`, `scripts/analyze_keywords.py` | Kept: keyword-coverage and ad hoc term queries, outside the report's scope. |
| `scripts/generate_summary.py` (writes `data/filtered/SUMMARY.md`) | Kept: Phase 1 dataset-build summary. |
| `scripts/plot_funding_overview.py`, `scripts/create_html_charts.py` | Candidates to retire: Section A covers the same descriptives, and `create_html_charts.py` uses Chart.js. |
| `scripts/plot_public_figures.py` | Kept: Datawrapper public figures. |

## Public figure sets (`figures/`)

One folder per figure set, written by `scripts/build_public_figures.py --run <run> --out analysis/figures/<set>`:

- `figures/dec-26-luna/`: the 20% sample of grants, 13 institutes, FY2004–2025 (run `luna_20pct_2025`). The current set.
- `figures/dec-26-astra/`: the pilot sample, 12 institutes, FY2004–2024 (run `astra_pilot`). It also holds K1–K3, the Dec 16 keyword-only figures, which the script no longer builds.

`analysis/public-page/` was an older copy of the pilot set and has been removed. `--out` has no default, so a run cannot write a set to a stray folder.
