# Plan: compare ExPORTER bulk abstracts with RePORTER API abstracts (whole text)

Replaces the approach in PR #58. Question: for the same grant, does the abstract
text in the ExPORTER bulk files (what the grader sees) differ from the text the
RePORTER API returns, and how? Only counts and distributions are reported; no
difference is labelled as mattering or not.

## Sample

- Frame: `data/nih_biomarker_unified_2004-2024.csv` (all fiscal years present).
- Seeded sample drawn from dataset rows **before** any abstract lookup, so grants
  with no bulk abstract are included. Rows are sorted by `APPLICATION_ID` within
  each FY before sampling, so a seed always gives the same sample.
- Allocation: equal number per fiscal year (`--n` total, split evenly; the
  remainder goes to the earliest years). `--n` and `--seed` are CLI arguments.
- Bulk text: from the CSV's `ABSTRACT_TEXT` column if it has one, otherwise
  joined from `RePORTER_PRJABS_C_FY{year}.zip` (`--abs-dir`). A grant absent
  from its year's zip counts as empty in bulk. A missing zip stops the run.
- API text: RePORTER API, batches of at most 500 IDs, cached to JSON after every
  batch. Three API states are kept apart: not returned, returned empty, text.

## Per-grant measures

Text is normalized the same way for both sources: NUL bytes dropped, line
endings unified, `[unreadable]` tokens replaced by a space, ASCII whitespace
collapsed. No character-level mapping between the sources.

1. **Coverage.** `unusable_abstract_reason` from `inspect_task.py` (the
   grader's own check, with the grant title) on each side; reason kept in the
   row. Category: `both_usable`, `bulk_only_usable`,
   `bulk_unusable_api_usable` (empty, placeholder or title-only in bulk but
   usable in the API), `neither_usable`, `api_not_returned`.
2. **Whole-text similarity.** `difflib.SequenceMatcher(autojunk=False)` ratio
   over word tokens of the normalized texts, plus an `identical` flag. Blank
   unless both sides are usable.
3. **Lengths.** Characters and words of each normalized text; delta = API − bulk.
4. **Truncation.** Whether one normalized text is a strict prefix of the other
   (both non-empty, unequal length); direction recorded.

## Output (`--out-dir`, never into `data/`)

- `<name>_compare.csv`: one row per grant with the measures above.
- `<name>_summary.md`: per fiscal year and overall — n, coverage counts,
  identical count, truncation counts, and quantiles (min, 10th, 25th, median,
  75th, 90th, max) of similarity and length delta. No bins, no thresholds.
- `<name>_api.json`: the API cache.

## Revision after PI review (same day)

Decisions: equal per year; title-only counts as unusable; exact-prefix
truncation test kept as is.

**Recovery (main deliverable).** `scripts/recover_abstracts.py` takes dataset
CSVs, selects every grant whose bulk abstract the grader cannot use (as in
`record_to_sample`: missing, empty, placeholder, title_only), fetches it from
the API, and writes `data/derived/<stem>_api_recovery.csv` (application_id,
fy, ic, source, bulk reason, API state, API usable, API reason, API text) and a
per-FY summary: unusable in bulk, recovered, still unusable by reason. One API
cache serves all datasets. `--count-only` counts unusable bulk abstracts per
FY without API calls (used on the full unified dataset).

**Embedding cosine.** For at most 1,000 both-usable pairs from the equal-per-FY
sample: cosine of bulk and API embeddings (OpenAI embedding model through the
LiteLLM proxy, `LITELLM_BASE_URL` / `LITELLM_API_KEY` loaded with
`scripts.utils.load_env`). Identical pairs are set to 1 without a request.
Before any request the cost is bounded by UTF-8 bytes x an assumed price; the
run stops above $1. Tokens used and estimated cost go to `<name>_cosine.json`
and the summary.

**Summary additions.** Length-delta tables split into both-usable and
bulk-unusable/API-usable grants; `[unreadable]` token counts per FY (grants with
any, total tokens); per FY, both-usable pairs that are not identical and whose
length differs by more than 10% of the bulk length; the 10 lowest-similarity
grants (by cosine when available, else difflib) with excerpts of the first
differing word regions.
