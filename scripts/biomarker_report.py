"""Functions behind ``analysis/biomarker_report.qmd`` (the NIH biomarker report).

The report describes the rubric grades of ONE grading run: which Step 0
outcomes, intended biomarker uses (Dimension 1), research designs
(Dimension 2) and evidence-strength codes (Dimension 3) the graded grants
received, by institute, fiscal year, dollars and Clinical/Research category.
Plan: ``docs/plans/2026-12-10-nih-biomarker-report.md``.

Pipeline:

- ``build_tables``: ``records`` (one row per sampled record: metadata,
  abstract usability, grade, record weight, dollars) and ``grant_periods``
  (counted records weighted so that each grant counts once per fiscal-year
  period; no record is chosen to stand for a grant).
- Units: counts and shares count each grant (core project) once in every
  period in which it has a counted record; dollars are per award-year.
- ``share_table`` / ``dollar_table``: weighted shares and estimated dollars
  (with raw n) of codes within groups, computed in pandas. Charts only draw
  these numbers.
- ``stacked_bars``, ``heat_table``, ``line_multiples``, ``amount_bars``,
  ``grouped_bars``: Altair charts with a headline, a subtitle and hover.
  Everything is visible at once; there are no filters.
- ``LABELS``: the one map from rubric code to plain-English label.
- ``vega_bundle_html`` / ``chart_html``: self-contained HTML (Vega inlined
  once per page through ``vl-convert-python``; no network at view time).

Codes are shown in RUBRIC.md order with the rubric's names. Nothing here
groups, orders or scores codes beyond the Step 0 split RUBRIC.md defines.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from scripts import agreement
from scripts import grading_report as gr
from scripts.sample_grants import assign_rate

# ---------------------------------------------------------------------------
# Settings (each is stated in the report's captions)
# ---------------------------------------------------------------------------

MIN_DENOM = 30  # a point is hidden when its denominator has fewer graded grants
BIN_YEARS = 3  # width of the fiscal-year bins in trend figures
MIN_PER_STRATUM = 50  # scripts/sample_grants.py --min-per-stratum default
POOLED = "All 12 institutes"
BIOMARKER = "biomarker research"  # Step 0 outcome for any non-exit Dim 1 code
STEP0_ORDER = [BIOMARKER, "disease_non_biomarker", "not_applicable"]


# ---------------------------------------------------------------------------
# Rubric codes, in RUBRIC.md order
# ---------------------------------------------------------------------------


def rubric_order(rubric_path: Path | None = None) -> dict[int, list[str]]:
    """Codes of each dimension in the order RUBRIC.md lists them.

    Uses the grader's own patterns (``inspect_task``) so the code set is the
    one the scorer validates against; only the order is added here.
    """
    from inspect_task import _CODE_RE, _DIM_HEADER_RE

    path = Path(rubric_path or gr.REPO / "data" / "RUBRIC.md")
    out: dict[int, list[str]] = {}
    dim = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _DIM_HEADER_RE.match(line)
        if m:
            dim = int(m.group(1))
            out.setdefault(dim, [])
        elif line.startswith("## "):
            dim = None
        elif dim is not None:
            c = _CODE_RE.match(line)
            if c and c.group(1) not in out[dim]:
                out[dim].append(c.group(1))
    return out


def dim1_use_codes(order: dict[int, list[str]]) -> list[str]:
    """Dimension 1 codes other than the two Step 0 exit codes."""
    return [c for c in order[1] if c not in gr.NULL_DIM23]


# Figures that must not merge distinct rubric codes set this to True.
SPLIT_FAMILIES = False


def code_families(codes: list[str]) -> dict[str, str]:
    """Code -> family, from the code names RUBRIC.md gives.

    RUBRIC.md has no family headings inside a dimension, so the only grouping
    it carries is the shared first word of its code names (``prognostic_risk``,
    ``prognostic_efficacy``, ...). Codes whose first word is shared by two or
    more codes of the dimension form the family ``<word>_*``; every other code
    is its own family, under its own name.
    """
    if SPLIT_FAMILIES:  # every code its own family: no merged bars
        return {c: c for c in codes}
    first = [c.split("_")[0] for c in codes]
    return {c: (f"{w}_*" if first.count(w) > 1 else c) for c, w in zip(codes, first)}


def family_order(codes: list[str], families: dict[str, str]) -> list[str]:
    """Families in the order their first code appears in RUBRIC.md."""
    return list(dict.fromkeys(families[c] for c in codes))


def family_table(codes: list[str], families: dict[str, str]) -> pd.DataFrame:
    """The mapping as a small table: one row per family, with its codes."""
    rows = [
        (f, ", ".join(c for c in codes if families[c] == f))
        for f in family_order(codes, families)
    ]
    return pd.DataFrame(rows, columns=["family", "codes"])


# Dimension 3 is read weak -> strong (Manjari, 2026-12-10) in RUBRIC.md's
# listing order. ``methods_for_causal`` is defined there as a methodological
# contribution, "not direct validation of a specific biomarker", so it has no
# clear place on that scale: it is shown last and labelled as not ranked.
DIM3_UNRANKED = ("methods_for_causal",)


def dim3_order(order: dict[int, list[str]]) -> list[str]:
    """Dimension 3 codes weak -> strong, unranked codes last."""
    ranked = [c for c in order[3] if c not in DIM3_UNRANKED]
    return ranked + [c for c in order[3] if c in DIM3_UNRANKED]


# ---------------------------------------------------------------------------
# Sampling design: pools, expected cell sizes, weights
# ---------------------------------------------------------------------------


SAME, DIFFERS, NOT_COMPARABLE = "same", "differs", "not comparable"


def subproject_relations(links: pd.DataFrame) -> pd.DataFrame:
    """Each sub-project record against its parent award-year's abstract.

    links: bulk ExPORTER records of the core projects with sub-projects:
    app_id, core, fy, subproject_id ('' for a parent record) and
    abstract_key (``abstract_key``; '' without an abstract). The parent of a
    sub-project record is every record of the same core project and fiscal
    year without a SUBPROJECT_ID (there can be several: supplements).

    Returns one row per sub-project record: app_id, subproject_id and
    relation: SAME (its abstract equals a parent's after collapsing
    whitespace), DIFFERS (it equals none), or NOT_COMPARABLE (it has no
    abstract, or no parent record with an abstract exists).
    """
    is_sub = links["subproject_id"].fillna("") != ""
    par = links[~is_sub & (links["abstract_key"].fillna("") != "")]
    keys = par.groupby(["core", "fy"])["abstract_key"].agg(set).to_dict()
    sub = links[is_sub]
    rel = []
    for core, fy, key in zip(sub["core"], sub["fy"], sub["abstract_key"].fillna("")):
        theirs = keys.get((core, fy))
        if not key or not theirs:
            rel.append(NOT_COMPARABLE)
        else:
            rel.append(SAME if key in theirs else DIFFERS)
    out = sub[["app_id", "subproject_id"]].astype(str)
    return out.assign(relation=rel).reset_index(drop=True)


def pool_records(
    unified: pd.DataFrame, ics: list[str], relations: pd.DataFrame | None = None
) -> pd.DataFrame:
    """The records available to the sampler, one row per record.

    Applies ``scripts/sample_grants.py::load_grants``'s rule: keep the listed
    institutes; drop P30 grants unless NIH_SPENDING_CATS contains 'clinical'.
    relations: ``subproject_relations`` output (a sub-project record missing
    from it is NOT_COMPARABLE and identified by its own record id).

    Columns:

    - app_id, ic, fy, core (CORE_PROJECT_NUM; the record's own id where that
      is missing), cost (TOTAL_COST, else TOTAL_COST_SUB_PROJECT);
    - is_sub (a sub-project record: no TOTAL_COST but a
      TOTAL_COST_SUB_PROJECT), relation (of a sub-project record to its
      parent; '' otherwise) and own_unit (a sub-project record that is its
      own unit: every one whose abstract is not the SAME as its parent's);
    - unit_id: the unit the record belongs to. A grant's own records and
      its rolled-in sub-project records carry the core project; an own-unit
      sub-project record carries 'core / SUBPROJECT_ID';
    - parent_in_pool (a record of the same core project and fiscal year
      with TOTAL_COST is in the pool);
    - dollars: the record's cost without double counting. An own-unit
      sub-project keeps its cost. A parent record sheds the cost of the
      own-unit sub-project records of its award-year that are in the pool
      (several parent records shed it in proportion to their cost; never
      below zero: ``parent_adjusted``, ``parent_clamped``). A rolled-in
      sub-project record has zero dollars when its parent is in the pool.
    - dollars_before: the earlier rule, for comparison (every sub-project
      record zero when its parent award-year is in the pool).
    """
    u = unified.copy()
    u["ic"] = u["ADMINISTERING_IC"].astype(str).str.strip()
    u = u[u["ic"].isin(ics)]
    p30 = u["ACTIVITY"].astype(str).str.strip() == "P30"
    clinical = (
        u["NIH_SPENDING_CATS"]
        .fillna("")
        .astype(str)
        .str.lower()
        .str.contains("clinical")
    )
    u = u[~p30 | clinical]
    optional = ["CORE_PROJECT_NUM", "TOTAL_COST", "TOTAL_COST_SUB_PROJECT"]
    u = u.reindex(columns=[*u.columns, *(c for c in optional if c not in u)])
    app = u["APPLICATION_ID"].astype(str)
    total = pd.to_numeric(u["TOTAL_COST"], errors="coerce")
    sub = pd.to_numeric(u["TOTAL_COST_SUB_PROJECT"], errors="coerce")
    p = pd.DataFrame(
        {
            "app_id": app,
            "ic": u["ic"],
            "fy": u["FY"].astype(int),
            "core": u["CORE_PROJECT_NUM"].astype(object).fillna("record " + app),
            "cost": total.fillna(sub),
            "has_total": total.notna(),
            "is_sub": total.isna() & sub.notna(),
        }
    ).reset_index(drop=True)
    if relations is None:
        relations = pd.DataFrame(columns=["app_id", "subproject_id", "relation"])
    rel = relations.astype(str).drop_duplicates("app_id")
    p = p.merge(rel, on="app_id", how="left")
    p["subproject_id"] = p["subproject_id"].fillna("record " + p["app_id"])
    p["relation"] = p["relation"].fillna(NOT_COMPARABLE).where(p["is_sub"], "")
    p["own_unit"] = p["is_sub"] & (p["relation"] != SAME)
    p["unit_id"] = p["core"].where(
        ~p["own_unit"], p["core"].astype(str) + " / " + p["subproject_id"]
    )
    year = [p["core"], p["fy"]]
    p["parent_in_pool"] = p.groupby(year)["has_total"].transform("any")
    cost = p["cost"].fillna(0.0)
    subs = cost.where(p["own_unit"], 0.0).groupby(year).transform("sum")
    parents = cost.where(p["has_total"], 0.0).groupby(year).transform("sum")
    keep = (1 - subs / parents.where(parents > 0)).clip(lower=0.0).fillna(1.0)
    p["dollars_before"] = p["cost"].where(~(p["is_sub"] & p["parent_in_pool"]), 0.0)
    p["dollars"] = np.where(
        p["has_total"],
        p["cost"] * keep,
        p["cost"].where(p["own_unit"] | ~p["parent_in_pool"], 0.0),
    )
    p["parent_adjusted"] = p["has_total"] & (subs > 0)
    p["parent_clamped"] = p["has_total"] & (subs > parents)
    return p.drop(columns=["has_total", "subproject_id"])


def stratum_pools(unified: pd.DataFrame, ics: list[str]) -> pd.DataFrame:
    """Records available to the sampler per institute and fiscal year (N_h).

    ``pool_records`` counted per cell. Returns columns ic, fy, pool.
    """
    u = unified.assign(APPLICATION_ID=range(len(unified)))
    p = pool_records(u, ics)
    return p.groupby(["ic", "fy"]).size().rename("pool").reset_index()


def expected_cell_sizes(
    pools: pd.DataFrame, min_per_stratum: int = MIN_PER_STRATUM
) -> pd.DataFrame:
    """Sample size the sampler's rule gives each institute-year cell.

    Rate from ``sample_grants.assign_rate`` (on the institute's whole pool),
    then ``max(floor, round(pool * rate))``, capped at the pool, as in
    ``sample_grants.stratified_sample``. Adds columns rate, expected.
    """
    p = pools.copy()
    ic_pool = p.groupby("ic")["pool"].transform("sum")
    p["rate"] = [assign_rate(ic, int(n)) for ic, n in zip(p["ic"], ic_pool)]
    p["expected"] = [
        min(int(n), max(min_per_stratum, round(int(n) * r)))
        for n, r in zip(p["pool"], p["rate"])
    ]
    return p


def add_weights(grants: pd.DataFrame, pools: pd.DataFrame) -> pd.DataFrame:
    """Add ``weight`` = N_h / n_h to counted grants (0 for the others).

    N_h is the cell's pool, n_h the cell's counted grants (valid grade and
    usable abstract). Grants of a cell that are not counted are thereby
    represented by the counted grants of the same institute and year.
    """
    g = grants.merge(pools[["ic", "fy", "pool"]], on=["ic", "fy"], how="left")
    n_h = g[g["counted"]].groupby(["ic", "fy"]).size().rename("n_h").reset_index()
    g = g.merge(n_h, on=["ic", "fy"], how="left")
    g["weight"] = (g["pool"] / g["n_h"]).where(g["counted"], 0.0).fillna(0.0)
    return g


# ---------------------------------------------------------------------------
# Grant table
# ---------------------------------------------------------------------------


SECONDARY = ["dim1_secondary", "dim2_secondary"]


def step0_outcome(dim1_primary: pd.Series) -> pd.Series:
    """RUBRIC.md Step 0: the exit code, or BIOMARKER for any other Dim 1 code."""
    return dim1_primary.where(dim1_primary.isin(gr.NULL_DIM23), BIOMARKER)


def period_label(fy: int, start: int, width: int = BIN_YEARS) -> str:
    """Label of the ``width``-year bin holding ``fy``, e.g. 'FY2004-06'."""
    lo = start + ((int(fy) - start) // width) * width
    hi = lo + width - 1
    return f"FY{lo}-{hi % 100:02d}"


def assemble_grants(
    sample: pd.DataFrame,
    status: pd.DataFrame,
    grades: pd.DataFrame,
    unified: pd.DataFrame,
    ic_names: dict[str, str],
    grant_category,
    relations: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """One row per sampled record (an award-year, or a sub-project of one).

    sample: the sample CSV (APPLICATION_ID, FY, ADMINISTERING_IC, TOTAL_COST,
    HAS_ABSTRACT). status: ``grading_report.abstract_status`` output. grades:
    one run's rows from ``grading_report.load_runs``. unified: the unified
    dataset (APPLICATION_ID, FY, ADMINISTERING_IC, ACTIVITY,
    NIH_SPENDING_CATS, TOTAL_COST_SUB_PROJECT).

    ``cost`` is TOTAL_COST, or TOTAL_COST_SUB_PROJECT where TOTAL_COST is
    missing (``cost_source`` says which); nominal dollars. ``dollars``,
    ``unit_id``, ``own_unit`` and ``relation`` come from ``pool_records``
    (relations: ``subproject_relations``): a sub-project record whose
    abstract is not its parent's is its own unit and carries its own cost,
    which its parent award-year sheds. ``counted`` marks records with a
    valid grade and a usable abstract. ``core`` is the core project; record
    weights come from the unified dataset's institute-year pools.
    """
    g = pd.DataFrame(
        {
            "app_id": sample["APPLICATION_ID"].astype(str),
            "ic": sample["ADMINISTERING_IC"].astype(str).str.strip(),
            "fy": sample["FY"].astype(int),
            "total_cost": pd.to_numeric(sample["TOTAL_COST"], errors="coerce"),
            "has_abstract": sample["HAS_ABSTRACT"].astype(str).str.lower() == "true",
        }
    )
    g["institute"] = g["ic"].map(ic_names).fillna(g["ic"])
    g["abstract_key"] = (
        abstract_key(sample["ABSTRACT_TEXT"]).to_numpy()
        if "ABSTRACT_TEXT" in sample
        else ""
    )

    u = unified.assign(app_id=unified["APPLICATION_ID"].astype(str))
    u = u.drop_duplicates("app_id")[
        ["app_id", "NIH_SPENDING_CATS", "TOTAL_COST_SUB_PROJECT"]
    ]
    g = g.merge(u, on="app_id", how="left")
    sub = pd.to_numeric(g["TOTAL_COST_SUB_PROJECT"], errors="coerce")
    g["cost"] = g["total_cost"].fillna(sub)
    g["cost_source"] = "none"
    g.loc[g["total_cost"].isna() & sub.notna(), "cost_source"] = (
        "TOTAL_COST_SUB_PROJECT"
    )
    g.loc[g["total_cost"].notna(), "cost_source"] = "TOTAL_COST"
    g["category"] = g["NIH_SPENDING_CATS"].map(grant_category)
    g = g.drop(columns=["NIH_SPENDING_CATS", "TOTAL_COST_SUB_PROJECT"])

    st = status.rename(columns={"APPLICATION_ID": "app_id"}).astype(str)
    g = g.merge(st, on="app_id", how="left")
    g["unusable"] = g["unusable"].fillna("missing")

    cols = ["status", "dim1_primary", "dim2_primary", "dim3_code", *SECONDARY]
    for c in SECONDARY:
        if c not in grades:
            grades = grades.assign(**{c: ""})
    gd = grades.assign(app_id=grades["sample_id"].astype(str))[["app_id", *cols]]
    g = g.merge(gd.drop_duplicates("app_id"), on="app_id", how="left")
    g["status"] = g["status"].fillna("not graded")
    for c in cols[1:]:
        g[c] = g[c].fillna("")

    g["counted"] = (g["status"] == "valid") & (g["unusable"] == "")
    g["step0"] = step0_outcome(g["dim1_primary"]).where(g["counted"], "")
    g["past_step0"] = g["counted"] & (g["step0"] == BIOMARKER)
    start = int(g["fy"].min())
    g["period"] = [period_label(fy, start) for fy in g["fy"]]

    pool = pool_records(unified, sorted(g["ic"].unique()), relations)
    flags = [
        "is_sub",
        "own_unit",
        "parent_in_pool",
        "parent_adjusted",
        "parent_clamped",
    ]
    extra = ["core", "unit_id", "relation", "dollars", "dollars_before", *flags]
    g = g.merge(pool[["app_id", *extra]], on="app_id", how="left")
    g["core"] = g["core"].fillna("record " + g["app_id"])
    g["unit_id"] = g["unit_id"].fillna(g["core"])
    g["relation"] = g["relation"].fillna("")
    for c in flags:
        g[c] = g[c].fillna(False).astype(bool)
    for c in ("dollars", "dollars_before"):
        g[c] = g[c].fillna(g["cost"])
    pools = pool.groupby(["ic", "fy"]).size().rename("pool").reset_index()
    return add_weights(g, pools)


def _log_none_sampled(pool: pd.Series, n: pd.Series, k: pd.Series) -> pd.Series:
    """log P(none of k given records is among n drawn from pool, no replacement)."""
    lg = np.vectorize(math.lgamma)
    N, n, k = (x.to_numpy(float) for x in (pool, n, k))
    ok = N - k >= n
    a, b = np.where(ok, N - k, 1.0), np.where(ok, N - k - n, 0.0)
    out = lg(a + 1) - lg(b + 1) - lg(N + 1) + lg(N - n + 1)
    return pd.Series(np.where(ok, out, -np.inf), index=pool.index)


def abstract_key(text: pd.Series) -> pd.Series:
    """A key that is equal for abstracts equal after collapsing whitespace."""
    norm = text.fillna("").astype(str).str.split().str.join(" ")
    return norm.map(lambda x: hashlib.md5(x.encode()).hexdigest() if x else "")


def grant_period_rows(records: pd.DataFrame, pool: pd.DataFrame) -> pd.DataFrame:
    """Counted records, weighted so that each grant counts once per period.

    records: ``assemble_grants`` output. pool: ``pool_records``.

    The unit is the grant, or the own-unit sub-project of a multi-component
    grant (``unit_id``), in a fiscal-year period (``unit``): it is counted
    in every period in which it has a counted record. No record is chosen to stand for the grant. When a grant has
    several counted records in a period, each carries an equal share
    (``frac`` = 1 / their number) of the unit's weight, under its own
    grade, institute and category.

    The sample drew records, so a grant with several records in the pool
    had several chances to be drawn. The unit's inclusion probability is
    1 - P(none of its pool records of that period was drawn), from each
    institute-year's pool size and sample size; draws in different
    institute-years are independent. The unit's weight is 1 / that
    probability, times an institute factor that makes the counted units
    also stand for the sampled ones without a counted record.

    Returns one row per counted record with ``unit``, ``frac``, ``prob``
    and ``weight`` (unit weight x frac); ``cost`` is missing (dollars are
    computed from the record table).
    """
    keys = ["unit_id", "period"]
    start = int(records["fy"].min())
    n_h = records.groupby(["ic", "fy"]).size().rename("n_h").reset_index()
    cells = pool.groupby(["ic", "fy"]).size().rename("pool").reset_index()
    cells = cells.merge(n_h, on=["ic", "fy"], how="left").fillna({"n_h": 0})
    p = pool[pool["unit_id"].isin(set(records["unit_id"]))].copy()
    p["period"] = [period_label(fy, start) for fy in p["fy"]]
    k = p.groupby([*keys, "ic", "fy"]).size().rename("k").reset_index()
    k = k.merge(cells, on=["ic", "fy"], how="left")
    k["log_none"] = _log_none_sampled(k["pool"], k["n_h"], k["k"])
    prob = (1 - np.exp(k.groupby(keys)["log_none"].sum())).rename("prob")

    drop = ["weight", "pool", "n_h", "cost", "dollars", "dollars_before"]
    r = records.drop(columns=drop, errors="ignore").merge(
        prob.reset_index(), on=keys, how="left"
    )

    def spread(x):
        """Each record's equal share of its unit's 1 / prob."""
        frac = 1 / x.groupby(keys)["app_id"].transform("size")
        return x.assign(frac=frac, base=frac / x["prob"])

    sampled, c = spread(r), spread(r[r["counted"]])
    factor = sampled.groupby("ic")["base"].sum() / c.groupby("ic")["base"].sum()
    c["weight"] = c["base"] * c["ic"].map(factor)
    c["unit"] = c["unit_id"].astype(str) + " | " + c["period"]
    c["cost"] = np.nan
    return c.drop(columns="base").reset_index(drop=True)


PAIR_DIMS = {
    "step0": "Step 0 outcome",
    "dim1": "Dimension 1 (intended use)",
    "dim2": "Dimension 2 (research design)",
    "dim3": "Dimension 3 (evidence strength)",
}
PAIR_TYPES = {"identical": "Identical abstract", "changed": "Changed abstract"}


def grading_pairs(records: pd.DataFrame) -> pd.DataFrame:
    """Pairs of gradings of one grant in two different fiscal years.

    records: the record table (``assemble_grants``). Two counted records
    of the same unit (``unit_id``: a grant, or an own-unit sub-project) in
    different fiscal years make a pair; sub-project records rolled into
    their parent are left out, so a sub-project is never paired with its
    parent. ``core`` is the grant the pair belongs to and ``sub_unit``
    marks pairs of a sub-project unit. In every pair ``_a`` is the earlier
    fiscal year and ``_b`` the later one.

    Step 0 (the screen) is compared in every pair. Dimensions 1-3 are
    compared only where both gradings screened in as biomarker research
    (``both_biomarker``). Per dimension d in ``PAIR_DIMS``: ``<d>_a`` and
    ``<d>_b`` (the primary code; for step0 the outcome) and ``jaccard_<d>``
    (Jaccard index of the two code sets: {primary, secondary} for
    Dimensions 1 and 2, the single code for Step 0 and Dimension 3; missing
    for Dimensions 1-3 unless ``both_biomarker``). ``same_abstract``: the
    two abstracts are equal after collapsing whitespace.
    """
    r = records[records["counted"] & (~records["is_sub"] | records["own_unit"])]
    r = r.copy()
    r["dim1"], r["dim2"], r["dim3"] = (
        r["dim1_primary"],
        r["dim2_primary"],
        r["dim3_code"],
    )
    r["set_step0"] = [(x,) for x in r["step0"]]
    r["set_dim1"] = list(zip(r["dim1"], r["dim1_secondary"]))
    r["set_dim2"] = list(zip(r["dim2"], r["dim2_secondary"]))
    r["set_dim3"] = [(x,) for x in r["dim3"]]
    dims = list(PAIR_DIMS)
    sets = [f"set_{d}" for d in dims]
    left = r[
        ["unit_id", "core", "own_unit", "app_id", "fy", "abstract_key", "past_step0"]
        + [*dims, *sets]
    ]
    right = left.drop(columns=["core", "own_unit"])
    m = left.merge(right, on="unit_id", suffixes=("_a", "_b"))
    m = m[m["fy_a"] < m["fy_b"]].reset_index(drop=True)
    out = m[["core", "unit_id", "app_id_a", "app_id_b", "fy_a", "fy_b"]].copy()
    out["sub_unit"] = m["own_unit"]
    out["same_abstract"] = (m["abstract_key_a"] == m["abstract_key_b"]) & (
        m["abstract_key_a"] != ""
    )
    out["both_biomarker"] = m["past_step0_a"] & m["past_step0_b"]
    for d in dims:
        out[f"{d}_a"], out[f"{d}_b"] = m[f"{d}_a"], m[f"{d}_b"]
        j = [agreement.jaccard(a, b) for a, b in zip(m[f"set_{d}_a"], m[f"set_{d}_b"])]
        out[f"jaccard_{d}"] = (
            j if d == "step0" else np.where(out["both_biomarker"], j, np.nan)
        )
    return out


def dimension_pairs(pairs: pd.DataFrame, dim: str) -> pd.DataFrame:
    """The pairs one dimension is compared on: all for Step 0 (screening
    agreement), those screened in at both gradings for Dimensions 1-3."""
    return pairs if dim == "step0" else pairs[pairs["both_biomarker"]]


def pair_agreement_table(
    pairs: pd.DataFrame, n_boot: int = 2000, seed: int = 0
) -> pd.DataFrame:
    """Agreement of paired gradings: identical vs changed abstracts.

    pairs: ``grading_pairs`` output. Each dimension is computed on its own
    pairs (``dimension_pairs``), so n differs between Step 0 and
    Dimensions 1-3. One row per dimension and ``kind``
    (identical, changed, difference = changed - identical) with the mean
    Jaccard index (``jaccard``) and Gorodkin's R_K of the primary codes
    (``mcc``, from the earlier-by-later table), each with ``_lo``/``_hi``
    from a grant-cluster bootstrap (``agreement.cluster_bootstrap``: grants
    (core projects) are resampled, all their pairs kept, those of their
    sub-project units included; one set of replicates serves both kinds and
    their difference), ``pairs``, ``grants`` and ``units``.
    ``mcc_undefined`` is the share of replicates without a defined R_K.
    """
    all_pairs = pairs
    rows = []
    for d, name in PAIR_DIMS.items():
        pairs = dimension_pairs(all_pairs, d)
        cores = pd.Categorical(pairs["core"])
        g, n_g = cores.codes, len(cores.categories)
        kinds = {"identical": pairs["same_abstract"].to_numpy()}
        kinds["changed"] = ~kinds["identical"]
        cats = pd.Categorical(pd.concat([pairs[f"{d}_a"], pairs[f"{d}_b"]])).categories
        k = len(cats)
        a = pd.Categorical(pairs[f"{d}_a"], categories=cats).codes.astype(int)
        b = pd.Categorical(pairs[f"{d}_b"], categories=cats).codes.astype(int)
        j = pairs[f"jaccard_{d}"].to_numpy(float)
        # per grant, per kind: [sum of Jaccard, pairs, flattened k x k table]
        width = 2 + k * k
        x = np.zeros((n_g, 2 * width))
        for i, sel in enumerate(kinds.values()):
            o = i * width
            np.add.at(x, (g[sel], o), j[sel])
            np.add.at(x, (g[sel], o + 1), 1.0)
            np.add.at(x, (g[sel], o + 2 + a[sel] * k + b[sel]), 1.0)

        def mean_j(v, i):
            return v[i * width] / v[i * width + 1] if v[i * width + 1] else math.nan

        def mcc(v, i):
            o = i * width + 2
            return agreement.gorodkin_rk(v[o : o + k * k].reshape(k, k))

        stats = {
            "jaccard|identical": lambda v: mean_j(v, 0),
            "jaccard|changed": lambda v: mean_j(v, 1),
            "jaccard|difference": lambda v: mean_j(v, 1) - mean_j(v, 0),
            "mcc|identical": lambda v: mcc(v, 0),
            "mcc|changed": lambda v: mcc(v, 1),
            "mcc|difference": lambda v: mcc(v, 1) - mcc(v, 0),
        }
        ci = agreement.cluster_bootstrap(x, stats, n_boot=n_boot, seed=seed)
        for kind in ("identical", "changed", "difference"):
            sel = kinds.get(kind, np.ones(len(pairs), bool))
            jc, mc = ci[f"jaccard|{kind}"], ci[f"mcc|{kind}"]
            rows.append(
                {
                    "dim": d,
                    "dimension": name,
                    "kind": kind,
                    "pairs": int(sel.sum()),
                    "grants": int(pairs.loc[sel, "core"].nunique()),
                    "units": int(pairs.loc[sel, "unit_id"].nunique()),
                    "jaccard": jc["estimate"],
                    "jaccard_lo": jc["lo"],
                    "jaccard_hi": jc["hi"],
                    "mcc": mc["estimate"],
                    "mcc_lo": mc["lo"],
                    "mcc_hi": mc["hi"],
                    "mcc_undefined": mc["undefined_share"],
                }
            )
    return pd.DataFrame(rows)


def paired_counts(
    pairs: pd.DataFrame,
    dim: str,
    identical: bool,
    order: list[str],
    groups: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Paired contingency table of one dimension's primary codes.

    Rows are the grade in the earlier fiscal year, columns the grade in the
    later one (not symmetrised). pairs: ``grading_pairs`` output, restricted
    here to the dimension's pairs (``dimension_pairs``) with an identical or
    a changed abstract. ``groups`` maps
    codes to families when the table is to be collapsed. Returns every
    (earlier, later) combination of ``order`` with ``n`` (pairs).
    """
    p = dimension_pairs(pairs, dim)
    p = p[p["same_abstract"] == identical]
    a, b = p[f"{dim}_a"], p[f"{dim}_b"]
    if groups:
        a, b = a.map(groups).fillna(a), b.map(groups).fillna(b)
    missing = (set(a) | set(b)) - set(order)
    if missing:
        raise ValueError(f"codes not in order: {sorted(missing)}")
    n = pd.crosstab(a, b).reindex(index=order, columns=order, fill_value=0)
    out = n.rename_axis(index="earlier", columns="later").stack().rename("n")
    return out.reset_index()


def add_families(grants: pd.DataFrame, order: dict[int, list[str]]) -> pd.DataFrame:
    """Add ``dim1_family`` and ``dim2_family`` (empty where there is no code)."""
    g = grants.copy()
    g["dim1_family"] = (
        g["dim1_primary"].map(code_families(dim1_use_codes(order))).fillna("")
    )
    g["dim2_family"] = g["dim2_primary"].map(code_families(order[2])).fillna("")
    return g


LINK_COLUMNS = ["app_id", "core", "fy", "subproject_id", "abstract_key"]


def read_subproject_links(raw_dir: Path, cores: set[str], years) -> pd.DataFrame:
    """Bulk ExPORTER records of ``cores``: sub-project id and abstract key.

    Reads ``RePORTER_PRJ_C_FY<year>.csv`` and ``RePORTER_PRJABS_C_FY<year>.zip``
    in ``raw_dir`` (the unified dataset has neither SUBPROJECT_ID nor the
    parents' abstracts). Returns ``LINK_COLUMNS``.
    """
    from scripts.abstract_loader import load_abstracts_for_year

    cols = ["APPLICATION_ID", "CORE_PROJECT_NUM", "SUBPROJECT_ID"]
    out = []
    for fy in sorted(int(y) for y in years):
        path = Path(raw_dir) / f"RePORTER_PRJ_C_FY{fy}.csv"
        b = pd.read_csv(
            path, usecols=cols, dtype=str, encoding="latin-1", low_memory=False
        )
        b = b[b["CORE_PROJECT_NUM"].isin(cores)]
        text = load_abstracts_for_year(fy, Path(raw_dir))
        if not text:
            raise FileNotFoundError(f"no abstracts for FY{fy} in {raw_dir}")
        app = b["APPLICATION_ID"].str.strip()
        out.append(
            pd.DataFrame(
                {
                    "app_id": app,
                    "core": b["CORE_PROJECT_NUM"],
                    "fy": fy,
                    "subproject_id": b["SUBPROJECT_ID"].fillna("").str.strip(),
                    "abstract_key": abstract_key(app.map(text)),
                }
            )
        )
    return pd.concat(out, ignore_index=True).drop_duplicates("app_id")


def load_subproject_links(root: Path, pool: pd.DataFrame, raw_dir=None) -> pd.DataFrame:
    """``read_subproject_links`` for the pool's sub-project cores, cached.

    pool: ``pool_records`` (without relations). The table is kept in
    ``data/derived/subproject_links/links.csv`` under ``root`` and rebuilt
    when it does not hold every sub-project record of the pool. The bulk
    files are read from ``raw_dir``, else ``NIH_RAW_DIR``, else ~/Downloads.
    """
    import os

    path = Path(root) / "data/derived/subproject_links/links.csv"
    need = set(pool.loc[pool["is_sub"], "app_id"])
    if path.exists():
        links = pd.read_csv(path, dtype=str, keep_default_na=False)
        if need <= set(links["app_id"]):
            return links.astype({"fy": int})
    raw = Path(raw_dir or os.environ.get("NIH_RAW_DIR") or Path.home() / "Downloads")
    cores = set(pool.loc[pool["is_sub"], "core"])
    links = read_subproject_links(raw, cores, pool["fy"].unique())
    path.parent.mkdir(parents=True, exist_ok=True)
    links[LINK_COLUMNS].to_csv(path, index=False)
    return links


def build_tables(root: Path, run: str, screening) -> dict[str, pd.DataFrame]:
    """The report's three tables for one run in ``grading_report.RUNS``.

    ``unit_tables`` (records, grant_periods) plus ``pool``
    (``pool_records``, with sub-project units from the bulk files).
    """
    root = Path(root)
    spec = gr.RUNS[run]
    sample_path = root / gr.SAMPLES[spec["sample"]]["path"]
    records = gr.read_sample(sample_path)
    status = gr.abstract_status(records)
    sample = pd.DataFrame(records)
    grades = gr.load_runs(root, {run: spec})
    unified = pd.read_csv(
        root / "data/nih_biomarker_unified_2004-2024.csv",
        usecols=[
            "APPLICATION_ID",
            "FY",
            "ADMINISTERING_IC",
            "ACTIVITY",
            "NIH_SPENDING_CATS",
            "CORE_PROJECT_NUM",
            "TOTAL_COST",
            "TOTAL_COST_SUB_PROJECT",
        ],
        low_memory=False,
    )
    ics = sorted(sample["ADMINISTERING_IC"].astype(str).str.strip().unique())
    links = load_subproject_links(root, pool_records(unified, ics))
    relations = subproject_relations(links)
    records = assemble_grants(
        sample,
        status,
        grades,
        unified,
        screening.charts.IC_CODE_TO_NAME,
        screening.utils.grant_category,
        relations,
    )
    pool = pool_records(unified, ics, relations)
    return {**unit_tables(records, pool, rubric_order()), "pool": pool}


def build_grants(root: Path, run: str, screening) -> pd.DataFrame:
    """The record table of ``build_tables``."""
    return build_tables(root, run, screening)["records"]


def accounting_table(records: pd.DataFrame, units: pd.DataFrame) -> pd.DataFrame:
    """Records sampled -> graded -> counted, then units and grant-periods.

    records: ``assemble_grants``. units: ``grant_period_rows``. A unit is a
    grant or an own-unit sub-project of a multi-component grant. The Step 0
    outcomes are in ``screening_funnel``.
    """
    has = records["has_abstract"]
    valid = has & (records["status"] == "valid")
    counted = records["counted"]
    sub = units["own_unit"]
    rows = [
        ("Records sampled (award-years and sub-projects)", len(records)),
        ("with an abstract (sent to the grader)", int(has.sum())),
        ("with a valid grade", int(valid.sum())),
        ("with a usable abstract (counted records)", int(counted.sum())),
        ("Grants and sub-projects these records belong to", units["unit_id"].nunique()),
        ("of which grants (core projects)", units.loc[~sub, "unit_id"].nunique()),
        (
            "of which sub-projects of multi-component grants",
            units.loc[sub, "unit_id"].nunique(),
        ),
        ("Grant-periods (the unit of counts and shares)", units["unit"].nunique()),
        ("of which grants", units.loc[~sub, "unit"].nunique()),
        ("of which sub-projects", units.loc[sub, "unit"].nunique()),
    ]
    return pd.DataFrame(rows, columns=["", "count"])


FUNNEL_STAGES = {
    BIOMARKER: "Kept by the screen: biomarker research",
    "disease_non_biomarker": "Screened out: disease research without a biomarker component",
    "not_applicable": "Screened out: infrastructure or support",
}


def screening_funnel(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Section 1: the keyword-matched pool, then what Step 0 keeps and drops.

    tables: ``build_tables`` output. Rows:

    - the pool (every keyword-matched record of the dataset): its
      grant-periods and dollars, counted exactly (``exact`` True);
    - the graded sample: its grant-periods (raw n) and the dollars they
      stand for (sum of record weight x dollars);
    - one row per Step 0 outcome: grant-periods in the sample (``n``; one
      whose records carry different outcomes is split equally, so rounded),
      the pool grant-periods they stand for (``est_n``, sum of weights),
      weighted share of grant-periods (``share``), estimated dollars
      (``usd``) and their share of the estimated dollars (``usd_share``).
    """
    R, U, pool = tables["records"], tables["grant_periods"], tables["pool"]
    start = int(R["fy"].min())
    periods = [period_label(fy, start) for fy in pool["fy"]]
    pool_units = len(set(zip(pool["unit_id"].astype(str), periods)))
    C = R[R["counted"]]
    usd_c = C["weight"] * C["dollars"].fillna(0)
    rows = [
        {
            "stage": "Keyword-matched pool (every record in the dataset)",
            "n": int(pool_units),
            "usd": float(pool["dollars"].fillna(0).sum()),
            "exact": True,
        },
        {
            "stage": "Graded sample (what the estimates below rest on)",
            "n": int(U["unit"].nunique()),
            "est_n": float(U["weight"].sum()),
            "usd": float(usd_c.sum()),
            "exact": False,
        },
    ]
    for code, stage in FUNNEL_STAGES.items():
        u = U[U["step0"] == code]
        rows.append(
            {
                "stage": stage,
                "n": int(round(u["frac"].sum())),
                "est_n": float(u["weight"].sum()),
                "share": float(u["weight"].sum() / U["weight"].sum()),
                "usd": float(usd_c[C["step0"] == code].sum()),
                "usd_share": float(usd_c[C["step0"] == code].sum() / usd_c.sum()),
                "exact": False,
            }
        )
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Labels: one map from rubric code (or family) to a plain-English label
# ---------------------------------------------------------------------------

# Kept close to RUBRIC.md's own code names and Step 0 wording; they add no
# meaning. Raw codes stay in every figure's hover. A test checks that every
# rubric code and family has a label.
LABELS = {
    # Step 0 (RUBRIC.md "Step 0" wording)
    BIOMARKER: "Biomarker research",
    "disease_non_biomarker": "Disease research without a biomarker component",
    "not_applicable": "Infrastructure or support",
    # Dimension 1: intended biomarker use
    "susceptibility_risk": "Susceptibility / risk",
    "diagnostic": "Diagnostic",
    "monitoring": "Monitoring",
    "prognostic_risk": "Prognostic: risk",
    "prognostic_efficacy": "Prognostic: efficacy",
    "prognostic_enrichment": "Prognostic: enrichment",
    "predictive_optimal": "Predictive: optimal",
    "predictive_enrichment": "Predictive: enrichment",
    "predictive_ambiguous": "Predictive: ambiguous",
    "pharmacodynamic": "Pharmacodynamic",
    "target_engagement": "Target engagement",
    "efficacy_biomarker": "Efficacy biomarker",
    "safety": "Safety",
    "surrogate_endpoint": "Surrogate endpoint",
    "stratification_treatment": "Stratification: treatment",
    "stratification_diagnostic": "Stratification: diagnostic",
    "stratification_ambiguous": "Stratification: ambiguous",
    "assay_technology_unspecified": "Assay technology, use unspecified",
    "biomarker_undecided": "Ambiguous biomarker research",
    "methods_causal": "Methods: causal",
    "methods_correlational": "Methods: correlational",
    # Dimension 2: research design
    "observational_retrospective": "Observational: retrospective",
    "observational_crosssectional": "Observational: cross-sectional",
    "observational_cohort": "Observational: cohort",
    "observational_longitudinal": "Observational: longitudinal",
    "observational_case_cohort": "Observational: case-cohort",
    "observational_quasi": "Quasi-experimental",
    "experimental_singlearm": "Experimental: single-arm",
    "experimental_rct": "Experimental: randomized controlled trial",
    "experimental_perturbation": "Experimental: perturbation",
    "methods_secondary_analysis": "Methods / secondary analysis",
    # Dimension 3: evidence strength for biomarker validity
    "correlational": "Correlational",
    "experimental_weak": "Experimental, weak",
    "causal_preclinical": "Causal, preclinical",
    "causal_clinical": "Causal, clinical",
    "methods_for_causal": "Methods for causal validation",
    # Families (shared first word of the code names)
    "prognostic_*": "Prognostic (3 codes)",
    "predictive_*": "Predictive (3 codes)",
    "stratification_*": "Stratification (3 codes)",
    "methods_*": "Methods (2 codes)",
    "observational_*": "Observational (6 codes)",
    "experimental_*": "Experimental (3 codes)",
}


def label(code: str) -> str:
    """Plain-English label of a code or family (the code itself if unknown)."""
    return LABELS.get(code, code)


def label_table(order: dict[int, list[str]]) -> pd.DataFrame:
    """The label map as a table: rubric code (or family) -> label in the figures."""
    d1, d2 = dim1_use_codes(order), order[2]
    groups = [
        ("Step 0", STEP0_ORDER),
        ("Dimension 1", d1),
        ("Dimension 2", d2),
        ("Dimension 3", dim3_order(order)),
        (
            "Code family",
            sorted(
                {
                    f
                    for f in {**code_families(d1), **code_families(d2)}.values()
                    if f.endswith("*")
                }
            ),
        ),
    ]
    rows = [(g, c, label(c)) for g, codes in groups for c in codes]
    return pd.DataFrame(rows, columns=["Where", "Rubric code", "Label in the figures"])


def pct(v: float) -> str:
    """Percent with no decimals; '<1%' for small non-zero shares, '–' for zero."""
    if pd.isna(v):
        return ""
    if v == 0:
        return "–"
    return "<1%" if v < 0.005 else f"{v:.0%}"


def usd(v: float) -> str:
    """Dollars as $M / $B."""
    if pd.isna(v):
        return ""
    if v == 0:
        return "–"
    if v >= 1e9:
        return f"${v / 1e9:.1f}B"
    return f"${v / 1e6:.0f}M" if v >= 5e5 else "<$1M"


# ---------------------------------------------------------------------------
# Shares: every number a figure shows is computed here, in pandas
# ---------------------------------------------------------------------------


def share_table(
    grants: pd.DataFrame,
    code: str,
    order: list[str],
    by: str | None = None,
    by_order: list[str] | None = None,
    pooled: bool = False,
    keep: tuple[str, ...] = (),
) -> pd.DataFrame:
    """Weighted share of each code within each ``by`` group.

    Returns one row per (group, code), completed with zeros: ``w`` (sum of
    weights), ``usd`` (sum of weight x cost), ``n`` (raw rows), ``n_denom``
    (raw rows in the group), ``share`` (w / group w), ``few`` (group has
    fewer than MIN_DENOM rows) and ``small`` (few, and the group is not in
    ``keep``: its shares are set to missing). Without ``by`` there is one
    group, POOLED. With ``pooled`` a POOLED group (all groups together) is
    added first. Raw counts are distinct ``unit`` values where the frame
    has that column (``grant_period_rows``: a grant-period split over
    several records counts once per cell and once per group), else rows.
    """
    g = grants[(grants["weight"] > 0) & grants[code].isin(order)]
    if by is None:
        by, by_order, g = "group", [POOLED], g.assign(group=POOLED)
    else:
        by_order = list(by_order or sorted(g[by].unique()))
        g = g[g[by].isin(by_order)]
        if pooled:
            g = pd.concat([g.assign(**{by: POOLED}), g])
            by_order = [POOLED, *by_order]
    if "unit" not in g:
        g = g.assign(unit=np.arange(len(g)))
    g = g.assign(usd=g["weight"] * g["cost"].fillna(0.0))
    agg = g.groupby([by, code]).agg(
        w=("weight", "sum"), usd=("usd", "sum"), n=("unit", "nunique")
    )
    full = pd.MultiIndex.from_product([by_order, order], names=[by, code])
    t = agg.reindex(full, fill_value=0).reset_index()
    tot = t.groupby(by)[["w"]].transform("sum")
    t["n"] = t["n"].astype(int)
    denom = g.groupby(by)["unit"].nunique()
    t["n_denom"] = t[by].map(denom).fillna(0).astype(int)
    t["few"] = t["n_denom"] < MIN_DENOM
    t["small"] = t["few"] & ~t[by].isin(keep)
    t["share"] = (t["w"] / tot["w"]).where(~t["small"] & (tot["w"] > 0))
    return t


def dollar_table(
    records: pd.DataFrame,
    code: str,
    order: list[str],
    by: str | None = None,
    by_order: list[str] | None = None,
    keep: tuple[str, ...] = (),
) -> pd.DataFrame:
    """Estimated dollars per code (and group): sum of record weight x dollars.

    The unit is the award-year of a grant or of an own-unit sub-project:
    every counted record with dollars counts (``pool_records``'s
    ``dollars``: a sub-project unit's own cost; a parent's cost less its
    sub-project units'). ``n`` is the number of such records
    in the cell. A cell resting on fewer than MIN_DENOM records is ``few``;
    it is ``small`` (``usd_shown`` missing) unless its code is in ``keep``.
    ``usd_share`` is the cell's share of its group's dollars.
    """
    r = records[records["dollars"].fillna(0) > 0]
    t = share_table(r.assign(cost=r["dollars"]), code, order, by=by, by_order=by_order)
    t["few"] = t["n"] < MIN_DENOM
    t["small"] = t["few"] & ~t[code].isin(keep)
    t["usd_shown"] = t["usd"].where(~t["small"])
    t["usd_share"] = t["usd"] / t.groupby(t.columns[0])["usd"].transform("sum")
    return t.drop(columns="share")


def share_of(
    table: pd.DataFrame, code_col: str, code: str, group: str = POOLED
) -> float:
    """One share from a ``share_table`` (for the report's headlines)."""
    by = table.columns[0]
    row = table[(table[by] == group) & (table[code_col] == code)]
    return float(row["share"].iloc[0])


# ---------------------------------------------------------------------------
# Charts (Altair). They draw precomputed numbers; hover adds detail only.
# ---------------------------------------------------------------------------

# Chrome (text, grid, reference line): neutral inks, not data colours. Every
# data colour is passed in from analysis/biomarker-screening/charts.py.
INK, INK_SOFT, GRID = "#222222", "#5F5F5F", "#E9E9E9"
REFERENCE = "#C9C9C9"
SURFACE = "#FFFFFF"
# A shaded cell at or above this fraction of the table's largest value is
# dark enough to need white text.
WHITE_TEXT_FROM = 0.5
# Shown even when it rests on few grants (Manjari's decision), with its n.
ALWAYS_SHOWN = ("surrogate_endpoint",)
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"
TOO_FEW = "too few grants"
FEW = "few grants"
N_COLUMN = "Grant-periods (n)"
# Okabe-Ito colours of analysis/biomarker-screening/charts.py. Checked with
# the dataviz skill's validate_palette.js in drawn order (CVD and
# normal-vision separation PASS); grey is charts.py's "Other" and marks the
# level or family that is not part of the ranking.
GREY = "#BBBBBB"
EVIDENCE_COLORS = {  # Dimension 3, weak to strong: warm to cool
    "correlational": "#D55E00",
    "experimental_weak": "#E69F00",
    "causal_preclinical": "#56B4E9",
    "causal_clinical": "#0072B2",
    "methods_for_causal": GREY,
}
EVIDENCE_DARK = {"causal_clinical"}  # fills that take white text
DESIGN_COLORS = {  # Dimension 2 families
    "observational_*": "#009E73",
    "experimental_*": "#882255",
    "methods_secondary_analysis": GREY,
}
DESIGN_DARK = {"experimental_*"}


def _alt():
    import altair as alt

    alt.data_transformers.disable_max_rows()
    return alt


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width, break_on_hyphens=False) or [""]


def _finish(chart, title: str, subtitle: str, width_chars: int = 100):
    """Headline, subtitle and the shared look."""
    alt = _alt()
    return (
        chart.properties(
            title=alt.Title(
                _wrap(title, int(width_chars * 0.66)),
                subtitle=_wrap(subtitle, width_chars),
                anchor="start",
                fontSize=19,
                fontWeight=600,
                color=INK,
                subtitleFontSize=13.5,
                subtitleColor=INK_SOFT,
                subtitleLineHeight=17,
                subtitlePadding=6,
                offset=16,
            )
        )
        .configure(font=FONT)
        .configure_view(stroke=None)
        .configure_axis(
            labelFontSize=13,
            titleFontSize=13,
            titleFontWeight="normal",
            labelColor=INK,
            titleColor=INK_SOFT,
            gridColor=GRID,
            domainColor="#BDBDBD",
            tickColor="#BDBDBD",
            labelLimit=330,
        )
        .configure_legend(labelFontSize=12, titleFontSize=12, symbolType="square")
        .configure_concat(spacing=14)
    )


def _bold_if(value: str | None):
    if value is None:
        return "normal"
    return {
        "condition": {"test": f"datum.value == '{value}'", "value": "bold"},
        "value": "normal",
    }


def stacked_bars(
    table: pd.DataFrame,
    by: str,
    by_labels: dict[str, str],
    code: str,
    colors: dict[str, str],
    dark: set[str],
    title: str,
    subtitle: str,
    width: int = 560,
    hover: tuple[str, str] = ("Institute", "Step 0 outcome"),
    row_n: bool = False,
):
    """Composition: one 100% bar per group, a segment per code, % printed.

    colors: code -> fill, in stacking order. dark: codes whose fill needs
    white text. Groups keep the order of ``table``; POOLED is bold. A group
    whose shares are missing (``small``) gets no bar and says so. With
    ``row_n`` each bar is followed by its raw n (graded grant-periods).
    """
    alt = _alt()
    order = list(colors)
    t = table.copy()
    t["row"] = t[by].map({**LABELS, **by_labels}).fillna(t[by])
    rows = list(dict.fromkeys(t["row"]))
    t["seg"] = t[code].map(label)
    t["k"] = t[code].map(order.index)
    t["group_k"] = t["row"].map(rows.index)
    t = t.sort_values(["group_k", "k"])
    t["x1"] = t.groupby(by, sort=False)["share"].cumsum()
    t["x0"] = t["x1"] - t["share"]
    t["mid"] = (t["x0"] + t["x1"]) / 2
    t["text"] = [pct(v) if v >= 0.04 else "" for v in t["share"].fillna(0)]
    t["ink"] = ["white" if c in dark else INK for c in t[code]]
    t["share_text"] = [
        pct(v) if pd.notna(v) else f"not shown: fewer than {MIN_DENOM} graded"
        for v in t["share"]
    ]
    y = alt.Y(
        "row:N",
        sort=rows,
        title=None,
        scale=alt.Scale(domain=rows),
        axis=alt.Axis(
            domain=False,
            ticks=False,
            labelPadding=8,
            labelFontWeight=_bold_if(by_labels.get(POOLED)),
        ),
    )
    base = alt.Chart(t)
    bars = (
        base.transform_filter("isValid(datum.share)")
        .mark_bar(size=20, stroke="white", strokeWidth=1.5)
        .encode(
            y=y,
            x=alt.X(
                "x0:Q",
                title=None,
                scale=alt.Scale(domain=[0, 1], nice=False),
                axis=alt.Axis(
                    format=".0%",
                    values=[0, 0.25, 0.5, 0.75, 1],
                    domain=False,
                    ticks=False,
                ),
            ),
            x2="x1:Q",
            color=alt.Color(
                "seg:N",
                sort=[label(c) for c in order],
                scale=alt.Scale(
                    domain=[label(c) for c in order], range=list(colors.values())
                ),
                legend=alt.Legend(
                    title=None,
                    orient="top",
                    direction="horizontal",
                    labelLimit=320,
                    columns=3,
                ),
            ),
            tooltip=[
                alt.Tooltip("row:N", title=hover[0]),
                alt.Tooltip("seg:N", title=hover[1]),
                alt.Tooltip(f"{code}:N", title="Rubric code"),
                alt.Tooltip("share_text:N", title="Weighted share"),
                alt.Tooltip("n:Q", title="Graded grant-periods (raw n)", format=","),
                alt.Tooltip(
                    "n_denom:Q",
                    title="Graded grant-periods in this bar (raw n)",
                    format=",",
                ),
            ],
        )
    )
    text = base.mark_text(fontSize=12, fontWeight=500).encode(
        y=y, x="mid:Q", text="text:N", color=alt.Color("ink:N", scale=None)
    )
    layers = [bars, text]
    g = t.drop_duplicates(by).copy()
    hidden = g[g["share"].isna()].assign(
        x=0.0, note=f"not shown: fewer than {MIN_DENOM} graded grant-periods"
    )
    if len(hidden):
        layers.append(
            alt.Chart(hidden)
            .mark_text(align="left", fontSize=12, color=INK_SOFT, fontStyle="italic")
            .encode(y=y, x="x:Q", text="note:N")
        )
    if row_n:
        g["x"] = 1.0
        g["ntext"] = [
            f"n = {v:,}" + (f" ({FEW})" if few and not small else "")
            for v, few, small in zip(g["n_denom"], g["few"], g["small"])
        ]
        layers.append(
            alt.Chart(g)
            .mark_text(align="left", dx=8, fontSize=12, color=INK_SOFT)
            .encode(y=y, x="x:Q", text="ntext:N")
        )
    chart = alt.layer(*layers).properties(width=width, height=alt.Step(30))
    extra = 130 if row_n else 0
    return _finish(chart, title, subtitle, width_chars=int((width + 250 + extra) / 6.4))


def bar_multiples(
    table: pd.DataFrame,
    panel: str,
    panel_order: list[str],
    row: str,
    row_order: list[str],
    title: str,
    subtitle: str,
    color: str,
    value: str = "share",
    panel_labels: dict[str, str] | None = None,
    row_labels: dict[str, str] | None = None,
    bold_row: str | None = None,
    hover: tuple[str, str] = ("Code", "Institute"),
    columns: int = 4,
    panel_width: int = 140,
):
    """Small multiples of horizontal bars: one panel per ``panel`` value, a
    bar per ``row`` value, every panel on the same scale, value printed.

    table: a ``share_table`` (value 'share') or a ``dollar_table`` (value
    'usd_shown'). A missing value (fewer than MIN_DENOM graded) gets no bar
    and prints "n < MIN_DENOM". bold_row: the row (code) printed bold.
    """
    alt = _alt()
    money = value != "share"
    fmt = usd if money else pct
    unit = "award-years" if money else "grant-periods"
    plab = {**LABELS, **(panel_labels or {})}
    rlab = {**LABELS, **(row_labels or {})}
    t = table.copy()
    t["p"] = t[panel].map(plab).fillna(t[panel])
    t["r"] = t[row].map(rlab).fillna(t[row])
    t["bar"] = t[value].fillna(0.0)
    t["text"] = [fmt(v) if pd.notna(v) else f"n < {MIN_DENOM}" for v in t[value]]
    t["hover"] = [
        fmt(v) if pd.notna(v) else f"not shown: fewer than {MIN_DENOM} graded {unit}"
        for v in t[value]
    ]
    rows = [rlab.get(r, r) for r in row_order]
    top = float(t["bar"].max()) or 1.0
    y = alt.Y(
        "r:N",
        sort=rows,
        title=None,
        scale=alt.Scale(domain=rows, paddingInner=0.25),
        axis=alt.Axis(
            domain=False,
            ticks=False,
            labelPadding=6,
            labelFontSize=11,
            labelFontWeight=_bold_if(rlab.get(bold_row) if bold_row else None),
        ),
    )
    x = alt.X(
        "bar:Q",
        title=None,
        scale=alt.Scale(domain=[0, top * 1.45], nice=False),
        axis=None,
    )
    tip = [
        alt.Tooltip("p:N", title=hover[0]),
        alt.Tooltip(f"{panel}:N", title=f"{hover[0]} (rubric code)"),
        alt.Tooltip("r:N", title=hover[1]),
        alt.Tooltip(
            "hover:N", title="Estimated dollars" if money else "Weighted share"
        ),
        alt.Tooltip("n:Q", title=f"Graded {unit} (raw n)", format=","),
    ]
    if not money:
        tip.append(
            alt.Tooltip(
                "n_denom:Q",
                title="Graded grant-periods in the group (raw n)",
                format=",",
            )
        )
    base = alt.Chart(t)
    charts = []
    for p in panel_order:
        name = plab.get(p, p)
        d = base.transform_filter(alt.FieldEqualPredicate(field="p", equal=name))
        bars = d.mark_bar(color=color, cornerRadiusEnd=2).encode(y=y, x=x, tooltip=tip)
        text = d.mark_text(align="left", dx=4, fontSize=10.5, color=INK).encode(
            y=y, x=x, text="text:N"
        )
        charts.append(
            alt.layer(bars, text).properties(
                width=panel_width,
                height=alt.Step(14),
                title=alt.Title(
                    _wrap(name, int(panel_width / 5.2)),
                    fontSize=12,
                    fontWeight=600,
                    anchor="start",
                    color=INK,
                    offset=6,
                ),
            )
        )
    grid = alt.concat(*charts, columns=columns, spacing=22)
    return _finish(
        grid, title, subtitle, width_chars=int(columns * (panel_width + 90) / 6.4)
    )


AGREEMENT_COLORS = {"identical": "#0072B2", "changed": "#E69F00"}


def agreement_dots(agree: pd.DataFrame, title: str, subtitle: str):
    """Agreement of paired gradings: estimate and 95% interval per dimension.

    agree: ``pair_agreement_table`` output (its bootstrap intervals are drawn
    as they are). Two panels (mean Jaccard, MCC); a row per dimension; one
    dot per pair type (identical or changed abstract).
    """
    alt = _alt()
    names = {**PAIR_DIMS, "step0": "Screening (Step 0 outcome)"}
    t = agree[agree["kind"].isin(list(PAIR_TYPES))].copy()
    t["row"] = t["dim"].map(names)
    t["type"] = t["kind"].map(PAIR_TYPES)
    rows = [names[d] for d in PAIR_DIMS]
    types = list(PAIR_TYPES.values())
    color = alt.Color(
        "type:N",
        sort=types,
        scale=alt.Scale(domain=types, range=[AGREEMENT_COLORS[k] for k in PAIR_TYPES]),
        legend=alt.Legend(title=None, orient="top", direction="horizontal"),
    )
    charts = []
    for i, (m, what) in enumerate(
        (("jaccard", "Mean Jaccard index"), ("mcc", "MCC (Gorodkin's R_K)"))
    ):
        d = t.assign(est=t[m], lo=t[f"{m}_lo"], hi=t[f"{m}_hi"])
        d["text"] = [
            f"{e:.2f} ({a:.2f}–{b:.2f})" for e, a, b in zip(d["est"], d["lo"], d["hi"])
        ]
        y = alt.Y(
            "row:N",
            sort=rows,
            title=None,
            scale=alt.Scale(domain=rows),
            axis=alt.Axis(
                domain=False, ticks=False, labelPadding=8, labelLimit=260, labels=i == 0
            ),
        )
        off = alt.YOffset("type:N", sort=types, scale=alt.Scale(domain=types))
        x = alt.X(
            "est:Q",
            title=None,
            scale=alt.Scale(domain=[0, 1], nice=False),
            axis=alt.Axis(
                values=[0, 0.25, 0.5, 0.75, 1], format=".2f", domain=False, ticks=False
            ),
        )
        tip = [
            alt.Tooltip("row:N", title="Grade compared"),
            alt.Tooltip("type:N", title="Pairs"),
            alt.Tooltip("text:N", title=f"{what} (95% interval)"),
            alt.Tooltip("pairs:Q", title="Pairs of gradings", format=","),
            alt.Tooltip("grants:Q", title="Grants", format=","),
        ]
        base = alt.Chart(d)
        rule = (
            base.mark_rule(strokeWidth=2)
            .encode(y=y, yOffset=off, x=x, x2="hi:Q", color=color, tooltip=tip)
            .transform_calculate(est="datum.lo")
        )
        dots = base.mark_point(filled=True, size=70, opacity=1).encode(
            y=y, yOffset=off, x=x, color=color, tooltip=tip
        )
        charts.append(
            alt.layer(rule, dots).properties(
                width=300,
                height=alt.Step(18),
                title=alt.Title(
                    what, fontSize=13, fontWeight=600, anchor="start", color=INK
                ),
            )
        )
    chart = alt.hconcat(*charts, spacing=24).resolve_scale(color="shared")
    return _finish(chart, title, subtitle, width_chars=int(900 / 6.4))


def heat_table(
    table: pd.DataFrame,
    row: str,
    row_order: list[str],
    col: str,
    col_order: list[str],
    title: str,
    subtitle: str,
    ramp: list[str],
    value: str = "share",
    col_labels: dict[str, str] | None = None,
    row_labels: dict[str, str] | None = None,
    col_title: str | None = None,
    row_n: bool = False,
    cell: tuple[int, int] = (48, 28),
    bold_col: str | None = None,
    hover: tuple[str, str] = ("Row", "Column"),
    col_angle: int = 0,
):
    """A shaded table: the number is printed in every cell.

    table: a ``share_table`` (value 'share', printed as %) or a
    ``dollar_table`` (value 'usd_shown', printed as $M/$B; ``unit`` is then
    'award-years'). Shading runs from the surface colour through ``ramp``
    (light to dark); dark cells get white text. With ``row_n`` the groups of
    the table are the rows and a last column gives each row's raw n; rows
    with few grants say so.
    """
    alt = _alt()
    money = value != "share"
    fmt = usd if money else pct
    unit = "award-years" if money else "grant-periods"
    row_labels = {**LABELS, **(row_labels or {})}
    col_labels = {**LABELS, **(col_labels or {})}
    t = table.copy()
    t["r"] = t[row].map(row_labels).fillna(t[row])
    t["c"] = t[col].map(col_labels).fillna(t[col])
    t["text"] = t[value].map(fmt)
    t["shade"] = t[value].fillna(0.0)
    vmax = float(t["shade"].max()) or 1.0
    t["ink"] = [SURFACE if v >= WHITE_TEXT_FROM * vmax else INK for v in t["shade"]]
    t["hover"] = [
        x or f"not shown: fewer than {MIN_DENOM} graded {unit}" for x in t["text"]
    ]
    rows = [row_labels.get(r, r) for r in row_order]
    cols = [col_labels.get(c, c) for c in col_order]
    w, h = cell
    xdomain = [*cols, N_COLUMN] if row_n else cols
    two_line = any(" | " in c for c in cols)
    y = alt.Y(
        "r:N",
        sort=rows,
        title=None,
        scale=alt.Scale(domain=rows),
        axis=alt.Axis(domain=False, ticks=False, labelPadding=8),
    )
    x = alt.X(
        "c:N",
        sort=cols,
        title=col_title,
        scale=alt.Scale(domain=xdomain),
        axis=alt.Axis(
            orient="top",
            labelAngle=col_angle,
            labelAlign="left" if col_angle else "center",
            domain=False,
            ticks=False,
            labelPadding=22 if two_line else 6,
            labelLimit=260 if col_angle else w * 2,
            labelFontSize=12,
            labelFontWeight=_bold_if(
                col_labels.get(bold_col, bold_col) if bold_col else None
            ),
            labelExpr="split(datum.label, ' | ')",
        ),
    )
    base = alt.Chart(t)
    stops = [SURFACE, *ramp]
    cells = base.mark_rect(stroke=SURFACE, strokeWidth=2).encode(
        y=y,
        x=x,
        fill=alt.Fill(
            "shade:Q",
            scale=alt.Scale(
                domain=[vmax * i / (len(stops) - 1) for i in range(len(stops))],
                range=stops,
                interpolate="lab",
            ),
            legend=None,
        ),
        tooltip=[
            alt.Tooltip("r:N", title=hover[0]),
            alt.Tooltip(f"{row}:N", title=f"{hover[0]} (rubric code)"),
            alt.Tooltip("c:N", title=hover[1]),
            alt.Tooltip(f"{col}:N", title=f"{hover[1]} (rubric code)"),
            alt.Tooltip(
                "hover:N", title="Estimated dollars" if money else "Weighted share"
            ),
            alt.Tooltip("n:Q", title=f"Graded {unit} in this cell (raw n)", format=","),
            *(
                []
                if money
                else [
                    alt.Tooltip(
                        "n_denom:Q",
                        title="Graded grant-periods in the group (raw n)",
                        format=",",
                    )
                ]
            ),
        ],
    )
    text = base.mark_text(fontSize=13 if w >= 48 else 12).encode(
        y=y, x=x, text="text:N", color=alt.Color("ink:N", scale=None)
    )
    layers = [cells, text]
    if row_n:
        n = t.drop_duplicates(row).copy()
        n["text"] = [
            f"{v:,}" + (f"  ({TOO_FEW})" if small else f"  ({FEW})" if few else "")
            for v, small, few in zip(n["n_denom"], n["small"], n["few"])
        ]
        n["c"] = N_COLUMN
        layers.append(
            alt.Chart(n)
            .mark_text(
                fontSize=13,
                color=INK_SOFT,
                align="center" if w >= 80 else "left",
                dx=0 if w >= 80 else 8 - w // 2,
            )
            .encode(y=y, x=x, text="text:N")
        )
    chart = alt.layer(*layers).properties(width=w * len(xdomain), height=h * len(rows))
    total = w * len(cols) + 250 + (80 if row_n else 0)
    return _finish(chart, title, subtitle, width_chars=int(total / 6.4))


TOTAL = "Total"


def paired_table(
    counts: pd.DataFrame,
    order: list[str],
    title: str,
    subtitle: str,
    ramp: list[str],
    col_labels: dict[str, str] | None = None,
    cell: tuple[int, int] = (46, 28),
    col_angle: int = 0,
):
    """A paired contingency table of two gradings of the same grants.

    counts: ``paired_counts`` output (earlier, later, n). Rows are the grade
    in the earlier fiscal year, columns the grade in the later one. Every
    cell prints its raw number of pairs (zero cells stay empty) and is
    shaded from the surface colour through ``ramp``; the cells where both
    gradings agree (the diagonal) are outlined. The last row and column
    give the totals, unshaded.
    """
    alt = _alt()
    clab = {**LABELS, **(col_labels or {})}
    t = counts.copy()
    t["r"] = t["earlier"].map(LABELS).fillna(t["earlier"])
    t["c"] = t["later"].map(clab).fillna(t["later"])
    rows, cols = [label(c) for c in order], [clab.get(c, c) for c in order]
    t["text"] = [f"{n:,}" if n else "" for n in t["n"]]
    vmax = float(t["n"].max()) or 1.0
    t["ink"] = [SURFACE if n >= WHITE_TEXT_FROM * vmax else INK for n in t["n"]]
    t["same"] = np.where(t["earlier"] == t["later"], "same grade", "different grade")
    rows_t = t.groupby("r", as_index=False)["n"].sum().assign(c=TOTAL)
    cols_t = t.groupby("c", as_index=False)["n"].sum().assign(r=TOTAL)
    grand = pd.DataFrame({"r": [TOTAL], "c": [TOTAL], "n": [int(t["n"].sum())]})
    m = pd.concat([rows_t, cols_t, grand], ignore_index=True)
    m["text"] = m["n"].map("{:,}".format)
    w, h = cell
    ydomain, xdomain = [*rows, TOTAL], [*cols, TOTAL]
    two_line = any(" | " in c for c in cols)
    y = alt.Y(
        "r:N",
        sort=ydomain,
        title="Grade in the earlier fiscal year",
        scale=alt.Scale(domain=ydomain),
        axis=alt.Axis(
            domain=False,
            ticks=False,
            labelPadding=8,
            labelLimit=400,
            titleAngle=0,
            titleAlign="right",
            titleAnchor="start",
            titleX=-8,
            titleY=-12,
        ),
    )
    x = alt.X(
        "c:N",
        sort=xdomain,
        title="Grade in the later fiscal year",
        scale=alt.Scale(domain=xdomain),
        axis=alt.Axis(
            orient="top",
            labelAngle=col_angle,
            labelAlign="left" if col_angle else "center",
            domain=False,
            ticks=False,
            labelPadding=22 if two_line else 6,
            labelLimit=400 if col_angle else w * 2,
            labelFontSize=12,
            titlePadding=12,
            labelExpr="split(datum.label, ' | ')",
        ),
    )
    base = alt.Chart(t)
    stops = [SURFACE, *ramp]
    tip = [
        alt.Tooltip("r:N", title="Grade in the earlier fiscal year"),
        alt.Tooltip("earlier:N", title="Earlier grade (rubric code)"),
        alt.Tooltip("c:N", title="Grade in the later fiscal year"),
        alt.Tooltip("later:N", title="Later grade (rubric code)"),
        alt.Tooltip("n:Q", title="Pairs of gradings", format=","),
        alt.Tooltip("same:N", title="The two gradings carry"),
    ]
    cells = base.mark_rect(stroke=SURFACE, strokeWidth=2).encode(
        y=y,
        x=x,
        fill=alt.Fill(
            "n:Q",
            scale=alt.Scale(
                domain=[vmax * i / (len(stops) - 1) for i in range(len(stops))],
                range=stops,
                interpolate="lab",
            ),
            legend=None,
        ),
        tooltip=tip,
    )
    diagonal = (
        alt.Chart(t[t["earlier"] == t["later"]])
        .mark_rect(fillOpacity=0, stroke=INK, strokeWidth=1.5)
        .encode(y=y, x=x, tooltip=tip)
    )
    text = base.mark_text(fontSize=13 if w >= 48 else 12).encode(
        y=y, x=x, text="text:N", color=alt.Color("ink:N", scale=None), tooltip=tip
    )
    totals = (
        alt.Chart(m)
        .mark_text(fontSize=13 if w >= 48 else 12, color=INK_SOFT)
        .encode(
            y=y,
            x=x,
            text="text:N",
            tooltip=[
                alt.Tooltip("r:N", title="Grade in the earlier fiscal year"),
                alt.Tooltip("c:N", title="Grade in the later fiscal year"),
                alt.Tooltip("n:Q", title="Pairs of gradings", format=","),
            ],
        )
    )
    chart = alt.layer(cells, diagonal, text, totals).properties(
        width=w * len(xdomain), height=h * len(ydomain)
    )
    total = w * len(xdomain) + 250
    return _finish(chart, title, subtitle, width_chars=int(total / 6.4))


def pair_tables(pairs: pd.DataFrame, order: dict[int, list[str]], ramp: list[str]):
    """Paired tables for the report's notes: Step 0 and Dimension 1 families.

    pairs: ``grading_pairs`` output. One table per dimension and pair type
    (identical abstract, changed abstract), as {id, chart, notes}. The
    Step 0 tables (screening) hold every pair; the Dimension 1 tables hold
    the pairs screened in at both gradings, collapsed to families.
    """
    exits = [c for c in LABELS if c in gr.NULL_DIM23]
    use = dim1_use_codes(order)
    fam = code_families(use)
    specs = [
        (
            "step0",
            "Screening (Step 0) outcome",
            [BIOMARKER, *exits],
            None,
            (150, 34),
            0,
        ),
        (
            "dim1",
            "Dimension 1 primary code, grouped into families",
            family_order(use, fam),
            fam,
            (38, 26),
            -90,
        ),
    ]
    wrap = {"disease_non_biomarker": "Disease research without | a biomarker component"}
    out = []
    for dim, what, codes, groups, cell, angle in specs:
        for identical, tag in ((True, "identical"), (False, "changed")):
            t = paired_counts(pairs, dim, identical, codes, groups)
            chart = paired_table(
                t,
                codes,
                f"{what}: pairs of gradings with {'an identical' if identical else 'a changed'} abstract",
                f"{int(t['n'].sum()):,} pairs of gradings of the same grant or sub-project in two fiscal years"
                f"{'' if dim == 'step0' else ', both screened in as biomarker research'}. Each cell is a "
                "number of pairs; outlined cells are pairs with the same grade in both years. Darker = more pairs.",
                ramp,
                col_labels={} if angle else wrap,
                cell=cell,
                col_angle=angle,
            )
            notes = (
                "Unit: a pair of gradings of the same grant, or of the same sub-project, in two fiscal years. "
                "Rows are the grade in the earlier fiscal year, columns the grade in the later one. The last "
                "row and column are totals. Empty cells are zero. "
                "Raw counts, not weighted. Hover over a cell for the rubric codes."
            )
            out.append({"id": f"pairs_{dim}_{tag}", "chart": chart, "notes": notes})
    return out


def line_multiples(
    table: pd.DataFrame,
    panel: str,
    panel_order: list[str],
    periods: list[str],
    title: str,
    subtitle: str,
    color: str,
    panel_labels: dict[str, str] | None = None,
    reference: pd.DataFrame | None = None,
    columns: int = 5,
    size: tuple[int, int] = (114, 110),
    panel_subtitles: bool = False,
    label_from: int = 0,
):
    """Change over time: one panel per item, ALL panels on the same axes.

    table: tidy rows (panel, period, share, n, n_denom). The values of
    period number ``label_from`` and of the last period are printed; earlier
    periods are drawn with a dashed line and hollow points (shown, but not
    what the headline compares). reference: one series (period, share)
    drawn thin and light in every panel for comparison.
    """
    alt = _alt()
    panel_labels = {**LABELS, **(panel_labels or {})}
    t = table.copy()
    t["x"] = t["period"].map(periods.index)
    t["years"] = t["period"].str.replace("FY", "").str.replace("-", "–")
    t["text"] = t["share"].map(pct)
    top = float(t["share"].max())
    if reference is not None:
        top = max(top, float(reference["share"].max()))
    step = 0.1 if top <= 0.3 else 0.2 if top <= 0.6 else 0.25
    ymax = step * (int(top / step - 1e-9) + 1)
    ticks = [round(step * i, 2) for i in range(int(round(ymax / step)) + 1)]
    last = len(periods) - 1
    first = min(label_from, last)
    t["dot"] = [SURFACE if x < first else color for x in t["x"]]
    ends = {first: periods[first], last: periods[-1]}
    lab = " : ".join(
        f"datum.value == {i} ? '{p.replace('FY', '').replace('-', '–')}'"
        for i, p in ends.items()
    )
    xenc = alt.X(
        "x:Q",
        title=None,
        scale=alt.Scale(domain=[-0.6, last + 0.6], nice=False),
        axis=alt.Axis(
            values=[first, last], labelExpr=f"{lab} : ''", grid=False, labelFontSize=11
        ),
    )
    yenc = alt.Y(
        "share:Q",
        title=None,
        scale=alt.Scale(domain=[0, ymax], nice=False),
        axis=alt.Axis(
            format=".0%", values=ticks, domain=False, ticks=False, labelFontSize=11
        ),
    )
    charts = []
    for p in panel_order:
        d = t[t[panel] == p]
        layers = []
        if reference is not None:
            r = reference.assign(x=reference["period"].map(periods.index))
            layers.append(
                alt.Chart(r)
                .mark_line(strokeWidth=1.2, color=REFERENCE)
                .encode(x=xenc, y=yenc)
            )
        base = alt.Chart(d).encode(x=xenc, y=yenc)
        if first:
            layers.append(
                base.transform_filter(f"datum.x <= {first}").mark_line(
                    strokeWidth=1.6, color=color, strokeDash=[3, 3]
                )
            )
        layers.append(
            base.transform_filter(f"datum.x >= {first}").mark_line(
                strokeWidth=2.2, color=color
            )
        )
        layers.append(
            base.mark_point(size=34, color=color, opacity=1, strokeWidth=1.6).encode(
                fill=alt.Fill("dot:N", scale=None),
                tooltip=[
                    alt.Tooltip(f"{panel}:N", title="Rubric code / institute"),
                    alt.Tooltip("years:N", title="Fiscal years"),
                    alt.Tooltip("text:N", title="Weighted share"),
                    alt.Tooltip(
                        "n:Q", title="Graded grant-periods (raw n)", format=","
                    ),
                    alt.Tooltip(
                        "n_denom:Q",
                        title="Graded grant-periods in the period (raw n)",
                        format=",",
                    ),
                ],
            )
        )
        by_x = d.set_index("x")["share"]
        start = (first, first + 1, "center", 0) if first else (0, 1, "left", -2)
        for i, j, align, dx in (start, (last, last - 1, "right", 2)):
            # Put the label on the side the line is NOT heading to.
            below = j in by_x.index and i in by_x.index and by_x[j] > by_x[i]
            below = bool(below and by_x[i] > 0.2 * ymax)  # keep clear of the axis
            layers.append(
                base.transform_filter(f"datum.x == {i}")
                .mark_text(
                    dy=13 if below else -10,
                    dx=dx,
                    align=align,
                    fontSize=11,
                    fontWeight=600,
                    color=INK,
                )
                .encode(text="text:N")
            )
        name = panel_labels.get(p, p)
        head, _, tail = name.partition(" (")
        two = bool(tail) and panel_subtitles
        charts.append(
            alt.layer(*layers).properties(
                width=size[0],
                height=size[1],
                title=alt.Title(
                    head if two else _wrap(name, int(size[0] / 5.6)),
                    subtitle=tail.rstrip(")")
                    if two
                    else (" " if panel_subtitles else ""),
                    fontSize=12,
                    fontWeight=600,
                    subtitleFontSize=11,
                    subtitleColor=INK_SOFT,
                    subtitlePadding=2,
                    anchor="start",
                    color=INK,
                    offset=6,
                ),
            )
        )
    grid = alt.concat(*charts, columns=columns)
    return _finish(
        grid, title, subtitle, width_chars=int(columns * (size[0] + 45) / 6.4)
    )


def amount_bars(
    table: pd.DataFrame,
    code: str,
    title: str,
    subtitle: str,
    color: str,
    width: int = 480,
):
    """Amounts: one horizontal bar per code, largest first, $ at the bar end.

    table: a pooled ``dollar_table``. Codes whose estimate rests on fewer
    than MIN_DENOM award-years have no bar and say so; those kept anyway
    (``few`` but not ``small``) have a bar and their n printed beside it.
    """
    alt = _alt()
    t = table.sort_values(["small", "usd"], ascending=[True, False]).copy()
    t["r"] = t[code].map(label)
    t["bar"] = t["usd_shown"].fillna(0.0)
    t["text"] = [
        f"{TOO_FEW.replace('grants', 'award-years')} (n = {n:,})"
        if small
        else f"{usd(v)}  ({n:,} award-years; rests on few grants)"
        if few
        else usd(v)
        for v, n, small, few in zip(t["usd"], t["n"], t["small"], t["few"])
    ]
    t["ink"] = [INK_SOFT if x else INK for x in t["few"]]
    t["hover"] = [
        usd(v) if not small else "not shown" for v, small in zip(t["usd"], t["small"])
    ]
    t["share_text"] = [
        "" if small else ("<1%" if v < 0.005 else f"{v:.0%}")
        for v, small in zip(t["usd_share"], t["small"])
    ]
    rows = list(t["r"])
    y = alt.Y(
        "r:N",
        sort=rows,
        title=None,
        scale=alt.Scale(domain=rows),
        axis=alt.Axis(domain=False, ticks=False, labelPadding=8),
    )
    x = alt.X(
        "bar:Q",
        title=None,
        axis=alt.Axis(
            labelExpr="datum.value == 0 ? '$0' : '$' + format(datum.value / 1e9, '.0f') + 'B'",
            tickCount=5,
            domain=False,
            ticks=False,
        ),
    )
    base = alt.Chart(t)
    bars = base.mark_bar(size=18, color=color, cornerRadiusEnd=3).encode(
        y=y,
        x=x,
        tooltip=[
            alt.Tooltip("r:N", title="Intended use"),
            alt.Tooltip(f"{code}:N", title="Rubric code"),
            alt.Tooltip("hover:N", title="Estimated dollars"),
            alt.Tooltip("share_text:N", title="Share of the dollars shown"),
            alt.Tooltip("n:Q", title="Graded award-years (raw n)", format=","),
        ],
    )
    text = base.mark_text(align="left", dx=5, fontSize=12).encode(
        y=y, x="bar:Q", text="text:N", color=alt.Color("ink:N", scale=None)
    )
    chart = alt.layer(bars, text).properties(width=width, height=alt.Step(28))
    return _finish(chart, title, subtitle, width_chars=int((width + 250) / 6.4))


def grouped_bars(
    panels: list[tuple[str, pd.DataFrame, str, list[str]]],
    by: str,
    colors: dict[str, str],
    title: str,
    subtitle: str,
    width: int = 430,
):
    """Two (or a few) groups compared: grouped bars, one shared scale.

    panels: (panel title, share_table with groups in ``by``, code column,
    code order). colors: group -> fill, in legend order.
    """
    alt = _alt()
    groups = list(colors)
    top = max(float(t["share"].max()) for _, t, _, _ in panels)
    xmax = 0.1 * (int(top / 0.1) + 1)
    charts = []
    for i, (name, table, code, order) in enumerate(panels):
        t = table.copy()
        t["r"] = t[code].map(label)
        t["text"] = t["share"].map(pct)
        rows = [label(c) for c in order]
        y = alt.Y(
            "r:N",
            sort=rows,
            title=None,
            scale=alt.Scale(domain=rows, paddingInner=0.28),
            axis=alt.Axis(domain=False, ticks=False, labelPadding=8, minExtent=310),
        )
        off = alt.YOffset(f"{by}:N", sort=groups, scale=alt.Scale(domain=groups))
        last = i == len(panels) - 1
        x = alt.X(
            "share:Q",
            title=None,
            scale=alt.Scale(domain=[0, xmax], nice=False),
            axis=alt.Axis(
                format=".0%", tickCount=6, domain=False, ticks=False, labels=last
            ),
        )
        base = alt.Chart(t)
        bars = base.mark_bar(cornerRadiusEnd=2).encode(
            y=y,
            yOffset=off,
            x=x,
            color=alt.Color(
                f"{by}:N",
                sort=groups,
                scale=alt.Scale(domain=groups, range=[colors[g] for g in groups]),
                legend=alt.Legend(title=None, orient="top", direction="horizontal"),
            ),
            tooltip=[
                alt.Tooltip(f"{by}:N", title="Grant category"),
                alt.Tooltip("r:N", title=name),
                alt.Tooltip(f"{code}:N", title="Rubric code"),
                alt.Tooltip("text:N", title="Weighted share"),
                alt.Tooltip("n:Q", title="Graded grant-periods (raw n)", format=","),
                alt.Tooltip(
                    "n_denom:Q",
                    title="Graded grant-periods in the category (raw n)",
                    format=",",
                ),
            ],
        )
        text = base.mark_text(align="left", dx=4, fontSize=11, color=INK).encode(
            y=y, yOffset=off, x="share:Q", text="text:N"
        )
        charts.append(
            alt.layer(bars, text).properties(
                width=width,
                height=alt.Step(13),
                title=alt.Title(
                    name,
                    fontSize=13,
                    fontWeight=600,
                    anchor="start",
                    color=INK,
                    offset=6,
                ),
            )
        )
    chart = alt.vconcat(*charts, spacing=18).resolve_scale(color="shared")
    return _finish(chart, title, subtitle, width_chars=int((width + 250) / 6.4))


def _short(code: str) -> str:
    """Label without the '(n codes)' suffix, for headlines."""
    return label(code).split(" (")[0]


def _years(period: str) -> str:
    return period.replace("-", "–")


def unit_tables(
    records: pd.DataFrame, pool: pd.DataFrame, order: dict[int, list[str]]
) -> dict[str, pd.DataFrame]:
    """The two tables the figures read, with code families added.

    records: one row per sampled record (dollar figures; unit award-year).
    grant_periods: ``grant_period_rows`` (counts and shares; unit the grant
    in a fiscal-year period).
    """
    return {
        "records": add_families(records, order),
        "grant_periods": add_families(grant_period_rows(records, pool), order),
    }


def surrogate_summary(tables: dict[str, pd.DataFrame]) -> dict:
    """The numbers behind the surrogate-endpoint callout (primary codes only)."""
    code = ALWAYS_SHOWN[0]
    U = tables["grant_periods"]
    P = U[U["past_step0"]]
    hit = P[P["dim1_primary"] == code]
    d = dollar_table(
        tables["records"][tables["records"]["past_step0"]], "dim1_primary", [code]
    )
    R = tables["records"]
    all_usd = float((R["weight"] * R["dollars"].fillna(0))[R["past_step0"]].sum())
    return {
        "grants_n": int(hit["unit_id"].nunique()),
        "grants_of": int(P["unit_id"].nunique()),
        "units_n": int(hit["unit"].nunique()),
        "units_of": int(P["unit"].nunique()),
        "share": float(hit["weight"].sum() / P["weight"].sum()),
        "award_years_n": int(d["n"].iloc[0]),
        "usd": float(d["usd"].iloc[0]),
        "usd_of": all_usd,
        "usd_share": float(d["usd"].iloc[0] / all_usd),
    }


def small_pct(v: float) -> str:
    """Percent with one decimal, for shares below 1%."""
    return f"{v:.1%}"


def build_figures(
    tables: dict[str, pd.DataFrame],
    order: dict[int, list[str]],
    institutes: list[str],
    institute_labels: dict[str, str],
    category_colors: dict[str, str],
    core_color: str,
    ramp: list[str],
) -> list[dict]:
    """Every figure of the report, in order.

    tables: ``unit_tables``. institutes: short names in the fixed institute
    order (charts.py). institute_labels: short name -> full label. ramp: the
    sequential blue ramp of charts.py, light to dark. Returns dicts with id,
    section, chart and notes (unit, denominator and reading notes shown
    under the figure). Headlines are computed from the numbers drawn.

    Units: shares count each grant (core project) once in every
    fiscal-year period in which it has a counted record; dollars are per
    award-year.
    """
    C = tables["grant_periods"]
    P = C[C["past_step0"]]
    CT, PT = C, P
    R = tables["records"]
    RP = R[R["past_step0"]]
    inst = [i for i in institutes if i in set(C["institute"])]
    k = len(inst)
    periods = sorted(CT["period"].unique())
    last = len(periods) - 1
    a = 1 if last >= 2 else 0  # headline start: skip the first period
    p0, pa, p1 = periods[0], periods[a], periods[-1]
    d1 = dim1_use_codes(order)
    d2, d3 = order[2], dim3_order(order)
    fam1, fam2 = code_families(d1), code_families(d2)
    f1, f2 = family_order(d1, fam1), family_order(d2, fam2)
    cats = list(category_colors)
    col_short = {POOLED: "All" if POOLED == "All institutes" else f"All {k}"}
    row_full = {**institute_labels, POOLED: POOLED}
    span = f"FY{int(R['fy'].min())}–{int(R['fy'].max())}"
    n_c, n_p = f"{C['unit'].nunique():,}", f"{P['unit'].nunique():,}"
    unit_g = (
        f"Unit: grants and sub-projects of multi-component grants, per {BIN_YEARS}-fiscal-year period (a grant-period). "
        "Each is counted in every period in which it has a graded record, under the grade it has in that period."
    )
    unit_t = unit_g
    unit_d = (
        "Unit: the award-year (one fiscal year of a grant, or of a sub-project of a multi-component grant); dollars "
        "are annual awards, added up over fiscal years."
    )
    base_c = f"Weighted share of the {n_c} graded grant-periods (keyword-matched grants, {k} NIH institutes, {span})."
    base_p = f"Weighted share of the {n_p} grant-periods graded as biomarker research ({k} NIH institutes, {span})."
    hover = "Hover for rubric codes and raw counts."
    d3_note = (
        "Evidence strength runs weak to strong, left to right, warm to cool colours; "
        f"“{label(DIM3_UNRANKED[0])}” (grey) is not ranked."
    )
    early = (
        f"{_years(p0)} is drawn dashed with hollow points and is left out of the headline comparison."
        if a
        else ""
    )
    figs: list[dict] = []

    def add(fid, section, chart, notes):
        if "Unit:" not in notes:
            notes = f"{unit_g} {notes}"
        figs.append({"id": fid, "section": section, "chart": chart, "notes": notes})

    def by_period(frame, code, codes):
        return share_table(frame, code, codes, by="period", by_order=periods)

    def kept_note(t, col):
        """Sentence naming rows shown although they rest on few grants."""
        rows = list(dict.fromkeys(t.loc[t["few"] & ~t["small"], col]))
        if not rows:
            return ""
        names = ", ".join(f"“{label(r)}”" for r in rows)
        return f" {names} is shown although it has fewer than {MIN_DENOM}: its numbers rest on few grants."

    # 1. Step 0 by institute -------------------------------------------------
    t = share_table(C, "step0", STEP0_ORDER, by="institute", by_order=inst, pooled=True)
    add(
        "step0_by_institute",
        "step0",
        stacked_bars(
            t,
            "institute",
            row_full,
            "step0",
            {
                BIOMARKER: ramp[-2],
                "disease_non_biomarker": ramp[2],
                "not_applicable": ramp[0],
            },
            {BIOMARKER},
            "Screening outcome of keyword-matched grant-periods, by institute",
            f"Outcome of the screening step (Step 0) for each institute's graded grant-periods. {base_c}",
        ),
        f"Each bar is one institute's graded grant-periods and sums to 100%. {hover}",
    )

    # 2. Step 0 over time, per institute ------------------------------------
    pooled = by_period(CT, "step0", STEP0_ORDER)
    pooled = pooled[pooled["step0"] == BIOMARKER].assign(institute=POOLED)
    parts = [pooled]
    for i in inst:
        x = by_period(CT[CT["institute"] == i], "step0", STEP0_ORDER)
        parts.append(x[x["step0"] == BIOMARKER].assign(institute=i))
    t = pd.concat(parts, ignore_index=True)
    add(
        "step0_over_time",
        "step0",
        line_multiples(
            t,
            "institute",
            [POOLED, *inst],
            periods,
            "Share of keyword-matched grant-periods kept as biomarker research, by period and institute",
            f"Share of graded grant-periods that the screening step (Step 0) keeps as biomarker research, by {BIN_YEARS}-fiscal-year period. "
            f"Blue line: the institute. Thin grey line: all {k} institutes, for comparison. All panels share the same axes.",
            core_color,
            panel_labels=row_full,
            reference=pooled,
            panel_subtitles=True,
            label_from=a,
        ),
        f"{unit_t} Weighted shares, keyword-matched grants of {k} NIH institutes. "
        f"The values of {_years(pa)} and {_years(p1)} are printed. {early} {hover}",
    )

    # 3. Intended use by institute: small multiples, one panel per family ----
    def use_by_institute(fid, section, code, codes, what, title):
        t = share_table(P, code, codes, by="institute", by_order=inst, pooled=True)
        add(
            fid,
            section,
            heat_table(
                t,
                code,
                codes,
                "institute",
                [POOLED, *inst],
                title,
                f"Each column is one institute's biomarker-research grant-periods and sums to 100%. Darker = larger share. {base_p}",
                ramp,
                col_labels=col_short,
                bold_col=POOLED,
                hover=("Code", "Institute"),
            ),
            f"A lookup table of the {what}. Read down a column to see how one institute's grant-periods split; "
            f"read across a row to compare institutes. {hover}",
        )

    t = share_table(P, "dim1_family", f1, by="institute", by_order=inst, pooled=True)
    add(
        "dim1_by_institute",
        "dim1",
        bar_multiples(
            t,
            "dim1_family",
            f1,
            "institute",
            [POOLED, *inst],
            "Intended biomarker use, by institute",
            f"One panel per intended use; each bar is the share of an institute's biomarker-research grant-periods "
            f"with that use. All panels share one scale. {base_p}",
            core_color,
            row_labels=col_short,
            bold_row=POOLED,
        ),
        f"An institute's bars across all panels sum to 100%. {hover}",
    )

    # 4-5. Dollars -------------------------------------------------------------
    dollar_note = (
        f"{unit_d} Estimates for the keyword-matched awards of these {k} institutes (sum of record weight × cost over "
        f"the graded sample), not exact totals. Nominal dollars, {span}. An award-year's dollars follow the grade of its "
        "own abstract. A sub-project counted as its own unit carries its own cost, and that cost is taken out of its "
        f"parent award-year's total when the parent is in the dataset. An amount resting on fewer than {MIN_DENOM} graded award-years is not shown"
    )
    sur = surrogate_summary(tables)
    sur_code = ALWAYS_SHOWN[0]

    def dollars_pooled(fid, section, code, codes, title):
        t = dollar_table(RP, code, codes, keep=ALWAYS_SHOWN)
        add(
            fid,
            section,
            amount_bars(
                t,
                code,
                title,
                f"Estimated dollars awarded to biomarker-research grants by intended use, all {k} institutes, {span}, "
                "nominal dollars, largest first.",
                core_color,
            ),
            f"{dollar_note}, except “{label(sur_code)}”, which is shown with its n. {hover}",
        )

    dollars_pooled(
        "dim1_dollars",
        "dollars",
        "dim1_family",
        f1,
        "Estimated dollars to biomarker-research grants, by intended use",
    )
    t = dollar_table(
        RP, "dim1_family", f1, by="institute", by_order=inst, keep=ALWAYS_SHOWN
    )
    add(
        "dim1_dollars_by_institute",
        "dollars",
        bar_multiples(
            t,
            "dim1_family",
            f1,
            "institute",
            inst,
            "Estimated dollars to biomarker-research grants, by intended use and institute",
            f"One panel per intended use; each bar is an institute's estimated dollars, {span}, nominal. All panels "
            f"share one scale. “n < {MIN_DENOM}”: fewer than {MIN_DENOM} graded award-years.",
            core_color,
            value="usd_shown",
        ),
        f"{dollar_note} (“n < {MIN_DENOM}”), except in the “{label(sur_code)}” panel, which rests on "
        f"{sur['award_years_n']} graded award-years in all. {hover}",
    )

    # 6. Intended use over time ------------------------------------------------
    def over_time(fid, section, code, codes, what, title, columns=5, size=(114, 110)):
        t = by_period(PT, code, codes)
        add(
            fid,
            section,
            line_multiples(
                t,
                code,
                codes,
                periods,
                title,
                f"Share of biomarker-research grant-periods with each {what}, by {BIN_YEARS}-fiscal-year period, all {k} institutes. "
                "All panels share the same axes, so heights are comparable.",
                core_color,
                columns=columns,
                size=size,
                label_from=a,
            ),
            f"{unit_t} Weighted shares of the grant-periods graded as biomarker research. Within a period the panels sum to "
            f"100%. The values of {_years(pa)} and {_years(p1)} are printed. {early} {hover}",
        )

    over_time(
        "dim1_over_time",
        "dim1_time",
        "dim1_family",
        f1,
        "intended use",
        "Intended biomarker use, by period",
    )

    # 7. Research design by institute: one 100% bar per institute -------------
    def by_institute_bars(fid, section, code, codes, colors, dark, title, note):
        t = share_table(P, code, codes, by="institute", by_order=inst, pooled=True)
        add(
            fid,
            section,
            stacked_bars(
                t,
                "institute",
                row_full,
                code,
                colors,
                dark,
                title,
                f"Each bar is one institute's biomarker-research grant-periods and sums to 100%. {base_p}",
                hover=("Institute", "Code"),
                row_n=True,
            ),
            f"{note}n = graded grant-periods in the bar. {hover}",
        )

    by_institute_bars(
        "dim2_by_institute",
        "dim2",
        "dim2_family",
        f2,
        DESIGN_COLORS,
        DESIGN_DARK,
        "Research design, by institute",
        "",
    )

    # 8, 11, 12. One 100% bar per row group ----------------------------------
    def matrix(fid, section, row, rows, col, cols, title, what, colors, dark):
        t = share_table(P, col, cols, by=row, by_order=rows, keep=ALWAYS_SHOWN)
        add(
            fid,
            section,
            stacked_bars(
                t,
                row,
                {},
                col,
                colors,
                dark,
                title,
                f"Each bar is the biomarker-research grant-periods with one {what} and sums to 100%. {base_p}",
                hover=("Row", "Segment"),
                row_n=True,
            ),
            f"n = graded grant-periods in the bar. Bars with fewer than {MIN_DENOM} graded grant-periods are not "
            f"shown as shares.{kept_note(t, row)} {hover}",
        )

    def table_matrix(
        fid, section, row, rows, col, cols, title, what, cell, wrap=None, angle=0
    ):
        t = share_table(P, col, cols, by=row, by_order=rows, keep=ALWAYS_SHOWN)
        add(
            fid,
            section,
            heat_table(
                t,
                row,
                rows,
                col,
                cols,
                title,
                f"Each row is the biomarker-research grant-periods with one {what} and sums to 100%. Darker = larger share. "
                "The last column gives the number of graded grant-periods in the row.",
                ramp,
                col_labels=wrap,
                row_n=True,
                cell=cell,
                hover=("Row", "Column"),
                col_angle=angle,
            ),
            f"A lookup table. {base_p} Rows with fewer than {MIN_DENOM} graded grant-periods are not shown as "
            f"shares.{kept_note(t, row)} {hover}",
        )

    matrix(
        "dim1_by_dim2",
        "dim2",
        "dim1_family",
        f1,
        "dim2_family",
        f2,
        "Research design within each intended biomarker use",
        "intended use",
        DESIGN_COLORS,
        DESIGN_DARK,
    )

    # 9-10. Evidence strength -------------------------------------------------
    by_institute_bars(
        "dim3_by_institute",
        "dim3",
        "dim3_code",
        d3,
        EVIDENCE_COLORS,
        EVIDENCE_DARK,
        "Evidence strength for biomarker validity, by institute",
        f"{d3_note} ",
    )
    over_time(
        "dim3_over_time",
        "dim3",
        "dim3_code",
        d3,
        "evidence-strength grade",
        "Evidence strength for biomarker validity, by period",
    )
    matrix(
        "dim1_by_dim3",
        "dim3",
        "dim1_family",
        f1,
        "dim3_code",
        d3,
        "Evidence strength within each intended biomarker use",
        "intended use",
        EVIDENCE_COLORS,
        EVIDENCE_DARK,
    )
    matrix(
        "dim2_by_dim3",
        "rct",
        "dim2_primary",
        d2,
        "dim3_code",
        d3,
        "Evidence strength within each research design",
        "research design",
        EVIDENCE_COLORS,
        EVIDENCE_DARK,
    )

    # 13. Clinical vs Research -------------------------------------------------
    panels = [
        (
            "Intended biomarker use (share of biomarker-research grant-periods)",
            share_table(P, "dim1_family", f1, by="category", by_order=cats),
            "dim1_family",
            f1,
        ),
        (
            "Research design (share of biomarker-research grant-periods)",
            share_table(P, "dim2_family", f2, by="category", by_order=cats),
            "dim2_family",
            f2,
        ),
        (
            "Evidence strength, weak to strong (share of biomarker-research grant-periods)",
            share_table(P, "dim3_code", d3, by="category", by_order=cats),
            "dim3_code",
            d3,
        ),
    ]
    add(
        "clinical_vs_research",
        "category",
        grouped_bars(
            panels,
            "category",
            category_colors,
            f"{cats[0]} and {cats[1]} biomarker-research grants: intended use, research design and evidence strength",
            f"Shares of biomarker-research grant-periods within each grant category, all {k} institutes, {span}. "
            "All three panels share one scale.",
        ),
        f"{unit_g} Weighted shares. Within a panel each colour sums to 100%. {d3_note} {hover}",
    )

    # Appendix: lookup tables with full codes ---------------------------------
    use_by_institute(
        "appendix_dim1_codes",
        "appendix",
        "dim1_primary",
        d1,
        "intended biomarker uses",
        "Intended biomarker use, full rubric codes, by institute",
    )
    use_by_institute(
        "appendix_dim2_codes",
        "appendix",
        "dim2_primary",
        d2,
        "research designs",
        "Research design, full rubric codes, by institute",
    )
    dollars_pooled(
        "appendix_dim1_code_dollars",
        "appendix",
        "dim1_primary",
        d1,
        "Estimated dollars by intended use, full rubric codes",
    )
    wrap3 = {
        "experimental_weak": "Experimental, | weak",
        "causal_preclinical": "Causal, | preclinical",
        "causal_clinical": "Causal, | clinical",
        "methods_for_causal": "Methods for | causal validation",
    }
    table_matrix(
        "appendix_dim1_by_dim2_codes",
        "appendix",
        "dim1_primary",
        d1,
        "dim2_primary",
        d2,
        "Research design within each intended use, full rubric codes",
        "intended use",
        (52, 26),
        angle=-35,
    )
    table_matrix(
        "appendix_dim1_by_dim3_codes",
        "appendix",
        "dim1_primary",
        d1,
        "dim3_code",
        d3,
        "Evidence strength within each intended use, full rubric codes",
        "intended use",
        (96, 26),
        wrap3,
    )
    table_matrix(
        "appendix_dim2_family_by_dim3",
        "appendix",
        "dim2_family",
        f2,
        "dim3_code",
        d3,
        "Evidence strength within each research-design family",
        "research-design family",
        (96, 28),
        wrap3,
    )
    return figs


def chart_png(chart, path: Path, scale: float = 2.0) -> Path:
    """Write one figure as a PNG (for reviewing figures one by one)."""
    import vl_convert as vlc

    path = Path(path)
    path.write_bytes(vlc.vegalite_to_png(json.dumps(chart.to_dict()), scale=scale))
    return path


# ---------------------------------------------------------------------------
# Self-contained HTML
# ---------------------------------------------------------------------------

_STYLE = """<style>
.vega-embed { display: block; margin: 1.6em 0 0.2em 0; }
.fig-notes { color: #5F5F5F; font-size: 0.85em; line-height: 1.45; margin: 0 0 2.2em 0; max-width: 860px; }
</style>"""


def vega_bundle_html() -> str:
    """The Vega / Vega-Lite / vega-embed JavaScript, inlined (emit once per page)."""
    import altair as alt
    import vl_convert as vlc

    version = alt.SCHEMA_VERSION.lstrip("v")
    minor = "v_" + "_".join(version.split(".")[:2])
    try:
        bundle = vlc.javascript_bundle(vl_version=minor)
    except Exception:  # version not known to this vl-convert: use its default
        bundle = vlc.javascript_bundle()
    return f'{_STYLE}\n<script type="text/javascript">\n{bundle}\n</script>'


def chart_html(chart, div_id: str) -> str:
    """A div and the script that draws ``chart`` in it (needs ``vega_bundle_html``)."""
    spec = json.dumps(chart.to_dict()).replace("</", "<\\/")
    opts = json.dumps({"mode": "vega-lite", "actions": False, "renderer": "svg"})
    return (
        f'<div id="{div_id}"></div>\n<script type="text/javascript">\n'
        f'vegaEmbed("#{div_id}", {spec}, {opts}).catch(console.error);\n</script>'
    )


# ---------------------------------------------------------------------------
# Unit of analysis: checks behind the 2026-12-10 investigation
# ---------------------------------------------------------------------------


def subproject_reconciliation(records: pd.DataFrame) -> pd.DataFrame:
    """Per award-year with sub-projects: sub-project cost sum vs parent cost.

    records: COMPLETE ExPORTER project records (not the keyword-filtered
    unified file, which holds only some of an award's sub-projects) with
    CORE_PROJECT_NUM, FY, ACTIVITY, SUBPROJECT_ID, TOTAL_COST,
    TOTAL_COST_SUB_PROJECT. Returns one row per (core project, FY) that has
    sub-project records: parent_rows, sub_rows, parent_cost, sub_cost, ratio
    (sub / parent) and match (ratio within 1% of 1).
    """
    r = records.assign(is_sub=records["SUBPROJECT_ID"].notna())
    g = r.groupby(["CORE_PROJECT_NUM", "FY"]).agg(
        activity=("ACTIVITY", "first"),
        parent_rows=("is_sub", lambda x: int((~x).sum())),
        sub_rows=("is_sub", "sum"),
        parent_cost=("TOTAL_COST", "sum"),
        sub_cost=("TOTAL_COST_SUB_PROJECT", "sum"),
    )
    g = g[g["sub_rows"] > 0].copy()
    g["ratio"] = (g["sub_cost"] / g["parent_cost"]).where(g["parent_cost"] > 0)
    g["match"] = (g["ratio"] - 1).abs() <= 0.01
    return g.reset_index()


def pi_names(text) -> frozenset[str]:
    """The PI names of a PI_NAMEs field: upper case, '(contact)' removed."""
    if pd.isna(text):
        return frozenset()
    parts = str(text).upper().replace("(CONTACT)", "").split(";")
    return frozenset(" ".join(x.split()).strip(" ,.") for x in parts) - {""}


def subproject_independence(subs: pd.DataFrame, parents: pd.DataFrame) -> pd.DataFrame:
    """Compare each sub-project record with its parent award-year record(s).

    subs, parents: columns core, fy, abstract_key (``abstract_key``; '' when
    there is no abstract), pi (PI_NAMEs) and org (ORG_NAME); subs also
    app_id and activity. A parent is a record of the same core project and
    fiscal year that is not a sub-project; there can be several
    (supplements). Returns subs with parent_found, parent_has_abstract and
    three flags that are True when the sub-project matches NONE of its
    parent records: diff_abstract (missing when the sub-project or every
    parent lacks an abstract), diff_pi (no PI name in common; missing when
    either side has no name) and diff_org (missing when either is blank).
    """
    par = {k: g for k, g in parents.groupby(["core", "fy"])}

    def norm(x):
        return "" if pd.isna(x) else " ".join(str(x).upper().split())

    rows = []
    for r in subs.itertuples(index=False):
        g = par.get((r.core, r.fy))
        row = {"app_id": r.app_id, "parent_found": g is not None}
        row.update(parent_has_abstract=False, diff_abstract=None, diff_pi=None)
        row["diff_org"] = None
        if g is not None:
            keys = [k for k in g["abstract_key"] if k]
            row["parent_has_abstract"] = bool(keys)
            if keys and r.abstract_key:
                row["diff_abstract"] = r.abstract_key not in keys
            mine, theirs = pi_names(r.pi), [pi_names(x) for x in g["pi"]]
            if mine and any(theirs):
                row["diff_pi"] = not any(mine & t for t in theirs)
            org, orgs = norm(r.org), [norm(x) for x in g["org"] if norm(x)]
            if org and orgs:
                row["diff_org"] = org not in orgs
        rows.append(row)
    return subs.merge(pd.DataFrame(rows), on="app_id", how="left")


def core_project_consistency(counted: pd.DataFrame) -> pd.DataFrame:
    """One row per core project with two or more counted records.

    counted: counted grants with CORE_PROJECT_NUM and is_sub (the record is a
    sub-project) joined on. Columns: records, fiscal_years, has_sub,
    step0_differs, dim1_differs (more than one distinct value among the core
    project's records).
    """
    g = counted.groupby("CORE_PROJECT_NUM").agg(
        records=("app_id", "size"),
        fiscal_years=("fy", "nunique"),
        has_sub=("is_sub", "max"),
        step0_differs=("step0", lambda x: x.nunique() > 1),
        dim1_differs=("dim1_primary", lambda x: x.nunique() > 1),
    )
    return g[g["records"] > 1].reset_index()
