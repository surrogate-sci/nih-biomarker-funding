# Full corpus with recovered abstracts, and a Step 0 screen of every grant

**Goal:** A rebuilt corpus of the keyword-matched NIH award-year records for 13 institutes with the best available abstract for each, and a Step 0 screen of every grant or own-unit sub-project in it, so that the biomarker report's population is the screened-in grants rather than an estimate from a 20k sample.

**Scope.** In: the records in `data/nih_biomarker_unified_2004-2024.csv` from the 12 pilot institutes plus NIEHS (AG, AI, AR, CA, DA, DK, EB, ES, GM, HD, HL, MH, NS), FY2004–2024, after the P30 rule used by `scripts/sample_grants.py` (P30 kept only when `NIH_SPENDING_CATS` contains "clinical"): 278,964 award-year records in 76,283 grants (core projects), plus the sub-projects that are their own units; recovery of unusable bulk abstracts from the RePORTER API; a Step 0-only screen with Luna through a sealed pi harness. Out: grading Dimensions 1–3 (a later run on the screened-in grants), changes to RUBRIC.md, embeddings.

Decisions made by Manjari (2026-12-15): the 12 pilot institutes plus NIEHS, after the P30 rule (changed from all institutes on 2026-12-15); Step 0 screens each unit (a grant, or a sub-project with its own abstract) once, using its most recent usable abstract when available. Grading of Dimensions 1–3 later happens at the unique-abstract level (each distinct abstract within a unit); the prompt is RUBRIC.md's Step 0 text verbatim; the full corpus is screened in stages, not all at once. The grader is `openai/gpt-6-luna` called directly through a sealed pi harness, not Codex/Astra. If Luna fails the Step 6 controls, the fallbacks are Claude Haiku or open models through Featherless AI.

## Context

- Abstract recovery code is on main from #58: `scripts/recover_abstracts.py` (finds unusable bulk abstracts with `compare_abstract_sources.bulk_unusable_reason`, which mirrors `inspect_task.record_to_sample`, and fetches them from the API, with a shared cache), `scripts/reporter_api.py` (rate-limited client), `scripts/abstract_text.py` (normalisation and text measures). On the samples it recovered 171 of 236 (pilot), 44 of 56 (NCI) and 84 of 132 (NIEHS) unusable abstracts. In a 1,000-grant comparison, 972 had usable text from both sources and 706 were identical after normalisation.
- `scripts/abstract_loader.py` notes that the FY2016 abstract zip was missing at one point; Step 1 checks which years are present.
- #54 (merged) stops a run when abstracts are missing or unusable, so unusable records must be resolved or excluded before the screen, not inside it.
- Unit decisions for the report (see the report plan `docs/plans/2026-12-10-nih-biomarker-report.md`): a grant (core project) or a sub-project of a multi-component grant with its own abstract is a unit; identical abstracts across years are repeats, not new information. Repeat Step 0 gradings of identical abstracts agreed with mean Jaccard 0.98 in the 20k run.
- The 20k Codex/Astra run (Dec 4 import) graded the full rubric, including Step 0, for the pilot sample; #59 imports CLI grading outputs into Inspect `.eval` logs.

## Steps

### Step 1: Inventory the inputs

Run `bash scripts/download-dataset.sh` to obtain the v3.1 unified and pilot CSVs. Place the annual `RePORTER_PRJ_C_FY*.csv` and `RePORTER_PRJABS_C_FY*.zip` files for FY2004–2024 in `~/Downloads` or pass their directory with `--abs-dir` to each command. Run the following commands in order from the repository root. For data in another checkout, add `--root <checkout>`.

```bash
python scripts/build_corpus.py inventory
python scripts/build_corpus.py recover
python scripts/build_corpus.py build
```

Inventory reports file availability, records by year and institute, and reasons for unusable bulk abstracts in `data/derived/full-corpus/inventory.md`. Unit counts at this stage use bulk text alone.

### Step 2: Recover abstracts from the RePORTER API

Recovery queries only in-scope records with unusable bulk text, at most 500 IDs per request and one request per second. It saves each batch in `data/derived/abstract-recovery/reporter_api_cache.json` so a rerun resumes. The recovery CSV and summary go in `data/derived/full-corpus/`.

### Step 3: Build the corpus file

The build keeps one row per in-scope award-year record and all unified columns in `data/nih_biomarker_corpus_2004-2024.csv`. It records the abstract source, usability, reason, normalized hash, sub-project ID, parent links, screening unit and award notice date. The build compares sub-projects with parents after substituting recovered text, using the same whitespace comparison as the bulk inventory.

The December 15 rebuild contains 278,964 records across 87,275 units. Of these, 252 lack usable text in every year. The build marks one record with `SCREEN_ABSTRACT=True` for each of the 87,023 screenable units. It selects the latest fiscal year with usable text, then the latest award notice date in that year. Known dates outrank blank dates. The highest numeric application ID resolves equal or entirely missing dates. Of 775 units with distinct abstracts in that year, the date resolved 741, and the application ID resolved the remaining 34.

### Step 4: Tests and controls for the corpus
Each is a unit test or a check the build script runs and fails on:
- **Completeness:** every in-scope `APPLICATION_ID` in the unified file appears exactly once; no rows added.
- **Precedence:** a usable bulk abstract is never replaced by API text; API text is used only where bulk is unusable, and `ABSTRACT_SOURCE` says which.
- **Reproduction:** for the 20,644 pilot-sample records, the corpus abstract equals the pilot CSV's `ABSTRACT_TEXT` wherever that was usable, and the API text from #58 wherever it was recovered. The tracked file `data/pr58_recovery_checks.csv` contains one row per sample and application ID from the December 10 pilot, NCI and NIEHS recovery CSVs. Each digest is SHA-256 of the exact UTF-8 `api_text` field when `api_usable=1`, otherwise blank. These comparisons require no local copy of the historical CSVs.
- **Usability rule:** `ABSTRACT_USABLE` uses the same function as `inspect_task.record_to_sample`, tested on the four unusable reasons.
- **Reconciliation table** per FY × institute: records, usable from bulk, recovered from API, still unusable. Totals must add up.
- **Screening count** — exactly one flagged record per screenable unit and none for units without usable text.
- **Distinct abstracts** — the rebuild has 122,311 distinct usable `(SCREEN_UNIT_ID, ABSTRACT_HASH)` pairs before screening. Only pairs from included units proceed to Dimensions 1–3.
- **Spot check:** 50 records with recovered API text, read side by side with the bulk record's title, by a person.

### Step 5: Step 0 screening prompt and task
**What:** A screening prompt generated at run time from RUBRIC.md's Step 0 text verbatim: the `not_applicable` and `disease_non_biomarker` definitions and the Step 0 decision block. Output: one of the three Step 0 outcomes. Parsed from RUBRIC.md as the full rubric prompt is, so rubric edits propagate; a test checks the extracted text matches RUBRIC.md exactly. The screen runs through a sealed pi harness. The harness is an existing, previously audited sealed configuration of Pi 1.8.0 (a `seal.ts` extension); the Dec 10 pi run in this project already used the identical seal. The screen runs as an ordinary Inspect task through an Inspect model provider for pi, `pi/<model>` (here `--model pi/openai/gpt-6-luna`). It is added to a separate, shared Inspect provider package (`inspect-cli`, not part of this repo) that already supplies `codex/` and `claude-code/` providers. The new provider reuses that package's shared code: the environment allow-list, a new empty working directory per call, the process limit and the text-only check. It adds `seal.ts` and logs each call's exact provider payload. The `.eval` log is written directly, so #59's importer is not needed for this run.
The `inspect-cli` package is a shared multi-project tool. It is kept outside this repo, and its providers (`codex/`, `claude-code/`, `pi/`) live only there. This project installs it into its `.venv` as an editable package. The Inspect task scripts for this project's inference calls and grading (the screening task, the prompt builder and the scorer) are committed here. The seal has four parts:
- the system prompt is exactly the screening prompt, set through `seal.ts`;
- pi's tools, context files, skills, extensions and prompt templates are all turned off;
- the environment is emptied with `env -i`, so no API keys reach pi and it signs in to ChatGPT through OAuth;
- each call's exact provider payload is logged.

The scorer validates the reply against the three Step 0 outcomes. The thinking level is set explicitly and recorded.
**Output:** Prompt builder and task code with tests; no run yet.
**Domain check:** the extracted Step 0 text is shown to Manjari before any run.

### Step 6: Controls for the screen
- **Smoke test:** 20 abstracts, end to end, including import.
- **Agreement with the full rubric:** screen a random 1,000 of the pilot grants that the 20k run already graded, and compare the screen's outcome with the full rubric's Step 0 on the same abstract: paired contingency table, Jaccard and MCC, grant-cluster bootstrap intervals.
- **Retest:** 500 abstracts screened twice; paired table, Jaccard, MCC.
- **Known cases:** the gold-labelled calibration examples with a Step 0 label.
- **Run checks:** per-batch counts of invalid outputs, refusals and failures; a batch with more than 1% failures stops the run.

- **Seal check:** reuses an earlier sealed-harness audit, which sealed Pi 1.8.0 with the same `seal.ts` and checked it live on `gpt-5.6-luna`. Here it is repeated on `gpt-6-luna` before the smoke test:
  - the logged payload has only the developer message (the screening prompt) and the user message (the abstract), with no tools or `<cwd>` section;
  - the audit's context probe (date? path? tools?) is answered "No" to all three;
  - the audit's canary probe returns "NO FILE ACCESS".

**Decide (user):** before Step 7, the control sizes (1,000 and 500), Luna's thinking level, and the agreement level that is acceptable.

### Step 7: Estimate and run the full screen, in stages
**What:** Estimate the calls (one per screenable unit, 87,023 in the December 15 rebuild) for each stage, measured from the smoke test. Run in stages (for example by fiscal year or institute), so any stage can be re-run alone. Get approval before launching each stage. Append a row per stage to the local run log.
**Output:** Step 0 outcome for every screenable unit, applied to all of that unit's award-year records.

### Step 8: Release
**What:** Add the Step 0 outcome to the corpus; new minor dataset release (v3.2), leaving the existing release assets untouched. Upload only with Manjari's approval.

## Screening report (systematic-review style)

The screen is reported the way systematic reviews report screening (PRISMA-style flow), with counts at each stage:

1. **Identified:** award-year records matched by keyword (unified dataset), 13 institutes, FY2004–2024.
2. **Excluded before screening:** P30 centre grants without a clinical spending category; records outside scope.
3. **Units formed:** records grouped into grants (core projects) and own-unit sub-projects. For each unit, the abstract screened is its **most recent usable abstract**: the latest fiscal year whose abstract passes the usability rule, from the bulk files or else the RePORTER API. Record the abstract's source and fiscal year per unit.
4. **Not screenable:** units with no usable abstract in any year (252 in the Dec 15 build), with reasons.
5. **Screened:** one Step 0 decision per unit, from a single grader (`gpt-6-luna`, sealed pi harness, RUBRIC.md Step 0 text verbatim, recorded thinking level and prompt hash).
6. **Outcome:** included (biomarker research) or excluded, with the exclusion reason being the Step 0 code (infrastructure or support; disease research without a biomarker component).
7. **Screening reliability:** the retest and full-rubric agreement controls from Step 6, and the human spot checks, reported alongside the flow.

The report states that screening used one abstract per unit, so a unit whose abstract changed is screened on its latest version only. Grading of Dimensions 1–3 then covers every distinct abstract of each included unit.

## Output spec

- `scripts/`: corpus build script and screening prompt builder, with tests in `tests/`.
- `inspect-cli` (shared package, outside this repo): a `pi/` provider with `seal.ts` and tests, next to `codex/` and `claude-code/`.
- This repo: the Inspect screening task, prompt builder and scorer, with tests.
- `data/nih_biomarker_corpus_2004-2024.csv` (gitignored) with abstract source, usability, hashes, unit IDs and, after Step 7, the Step 0 outcome.
- Reconciliation and control tables recorded in this plan.
- Inspect `.eval` logs of the screen in a human-named `logs/` folder.

## Validation

- Every Step 4 check passes, and the reconciliation table adds up per FY × institute.
- The screen agrees with the full rubric's Step 0 on the 1,000-grant control at a level Manjari accepts.
- The retest agreement is reported before the full run.
- The biomarker report can then be re-pointed at the screened-in population.
