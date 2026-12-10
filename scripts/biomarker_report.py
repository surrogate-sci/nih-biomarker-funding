"""Functions behind ``analysis/biomarker_report.qmd`` (the NIH biomarker report).

The report describes the rubric grades of ONE grading run: which Step 0
outcomes, intended biomarker uses (Dimension 1), research designs
(Dimension 2) and evidence-strength codes (Dimension 3) the graded grants
received, by institute, fiscal year, dollars and Clinical/Research category.
Plan: ``docs/plans/2026-12-10-nih-biomarker-report.md``.

Pipeline:

- ``build_grants``: one row per sampled grant (metadata, abstract usability,
  grade, sampling weight, cost).
- ``cell_table``: sums of weight, weight x cost and raw n per institute,
  fiscal year and code(s). Charts receive these cells, never grant rows; the
  browser re-sums them, so filters recompute shares as ratios of sums.
- ``dot_plot`` (form A), ``category_dot_plot`` (form A, Clinical/Research),
  ``trend`` (form B), ``cross_matrix`` (form C): Altair charts.
- ``vega_bundle_html`` / ``chart_html``: self-contained HTML (Vega inlined
  once per page through ``vl-convert-python``; no network at view time).

Codes are shown in RUBRIC.md order with the rubric's names. Nothing here
groups, orders or scores codes beyond the Step 0 split RUBRIC.md defines.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from scripts import grading_report as gr
from scripts.sample_grants import assign_rate

# ---------------------------------------------------------------------------
# Settings (each is stated in the report's captions)
# ---------------------------------------------------------------------------

# PLACEHOLDER colour, pending Manjari's choice: analysis/biomarker-screening/
# charts.py has no entry for the pooled 12-institute marker or for the
# cross-matrix circles. This is the only colour defined outside charts.py.
PLACEHOLDER_GREY = "#9A9A9A"

MIN_DENOM = 30  # a point is hidden when its denominator has fewer graded grants
BIN_YEARS = 3  # width of the fiscal-year bins in trend figures
MIN_PER_STRATUM = 50  # scripts/sample_grants.py --min-per-stratum default
POOLED = "All 12 institutes"
NO_OVERLAY = "None"
BIOMARKER = "biomarker research"  # Step 0 outcome for any non-exit Dim 1 code
STEP0_ORDER = [BIOMARKER, "disease_non_biomarker", "not_applicable"]
MEASURES = ["Grants", "Dollars"]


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


def code_families(codes: list[str]) -> dict[str, str]:
    """Code -> family, from the code names RUBRIC.md gives.

    RUBRIC.md has no family headings inside a dimension, so the only grouping
    it carries is the shared first word of its code names (``prognostic_risk``,
    ``prognostic_efficacy``, ...). Codes whose first word is shared by two or
    more codes of the dimension form the family ``<word>_*``; every other code
    is its own family, under its own name.
    """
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


def stratum_pools(unified: pd.DataFrame, ics: list[str]) -> pd.DataFrame:
    """Grants available to the sampler per institute and fiscal year (N_h).

    Applies ``scripts/sample_grants.py::load_grants``'s rule: keep the listed
    institutes; drop P30 grants unless NIH_SPENDING_CATS contains 'clinical'.
    Returns columns ic, fy, pool.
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
    out = u.groupby(["ic", u["FY"].astype(int).rename("fy")]).size().rename("pool")
    return out.reset_index()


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
) -> pd.DataFrame:
    """One row per sampled grant.

    sample: the sample CSV (APPLICATION_ID, FY, ADMINISTERING_IC, TOTAL_COST,
    HAS_ABSTRACT). status: ``grading_report.abstract_status`` output. grades:
    one run's rows from ``grading_report.load_runs``. unified: the unified
    dataset (APPLICATION_ID, FY, ADMINISTERING_IC, ACTIVITY,
    NIH_SPENDING_CATS, TOTAL_COST_SUB_PROJECT).

    ``cost`` is TOTAL_COST, or TOTAL_COST_SUB_PROJECT where TOTAL_COST is
    missing (``cost_source`` says which); nominal dollars. ``counted`` marks
    grants with a valid grade and a usable abstract. Weights are added from
    the unified dataset's institute-year pools.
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

    cols = ["status", "dim1_primary", "dim2_primary", "dim3_code"]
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

    ics = sorted(g["ic"].unique())
    return add_weights(g, stratum_pools(unified, ics))


def add_families(grants: pd.DataFrame, order: dict[int, list[str]]) -> pd.DataFrame:
    """Add ``dim1_family`` and ``dim2_family`` (empty where there is no code)."""
    g = grants.copy()
    g["dim1_family"] = (
        g["dim1_primary"].map(code_families(dim1_use_codes(order))).fillna("")
    )
    g["dim2_family"] = g["dim2_primary"].map(code_families(order[2])).fillna("")
    return g


def build_grants(root: Path, run: str, screening) -> pd.DataFrame:
    """``assemble_grants`` for one run in ``grading_report.RUNS``, read from disk."""
    root = Path(root)
    spec = gr.RUNS[run]
    sample_path = root / gr.SAMPLES[spec["sample"]]["path"]
    records = gr.read_sample(sample_path)
    status = gr.abstract_status(records)
    sample = pd.DataFrame(records).drop(columns=["ABSTRACT_TEXT"], errors="ignore")
    grades = gr.load_runs(root, {run: spec})
    unified = pd.read_csv(
        root / "data/nih_biomarker_unified_2004-2024.csv",
        usecols=[
            "APPLICATION_ID",
            "FY",
            "ADMINISTERING_IC",
            "ACTIVITY",
            "NIH_SPENDING_CATS",
            "TOTAL_COST_SUB_PROJECT",
        ],
        low_memory=False,
    )
    return assemble_grants(
        sample,
        status,
        grades,
        unified,
        screening.charts.IC_CODE_TO_NAME,
        screening.utils.grant_category,
    )


def accounting_table(grants: pd.DataFrame) -> pd.DataFrame:
    """Sampled -> has abstract -> valid grade -> usable abstract -> Step 0."""
    has = grants["has_abstract"]
    valid = has & (grants["status"] == "valid")
    counted = grants["counted"]
    rows = [
        ("Grants sampled", len(grants)),
        ("with an abstract (sent to the grader)", int(has.sum())),
        ("with a valid grade", int(valid.sum())),
        ("with a usable abstract (counted in this report)", int(counted.sum())),
    ]
    for s in STEP0_ORDER:
        label = "Step 0: " + (
            "biomarker research (past Step 0)" if s == BIOMARKER else s
        )
        rows.append((label, int((grants["step0"] == s).sum())))
    return pd.DataFrame(rows, columns=["", "grants"])


# ---------------------------------------------------------------------------
# Cells: what the charts receive
# ---------------------------------------------------------------------------


def cell_table(
    grants: pd.DataFrame,
    codes: dict[str, list[str]],
    by: tuple[str, ...] = ("institute", "fy"),
    extra: dict[str, list[str]] | None = None,
    pooled: bool = True,
    complete: bool = True,
) -> pd.DataFrame:
    """Sum weight (``w``), weight x cost (``wd``) and raw n per cell.

    codes: {column: code order}; grants whose value is not in the order (the
    empty string of grants that do not reach that dimension) are dropped, so
    pass the already-restricted set of grants only for clarity, not need.
    extra: further grouping columns with their levels (e.g. category).
    With ``complete`` cells are filled with zeros over the full product, so a
    code no grant received still has a (zero) point; without it empty cells
    are dropped (the cross matrix draws nothing for them). With ``pooled`` the same cells summed
    over institutes are appended under institute = POOLED.
    """
    levels = dict(codes) | dict(extra or {})
    g = grants[grants["weight"] > 0]
    for col, order in levels.items():
        g = g[g[col].isin(order)]
    g = g.assign(wd=g["weight"] * g["cost"].fillna(0.0), n=1)
    keys = [*by, *levels]
    agg = g.groupby(keys).agg(w=("weight", "sum"), wd=("wd", "sum"), n=("n", "sum"))
    by_levels = [sorted(grants[b].unique()) for b in by]
    full = pd.MultiIndex.from_product([*by_levels, *levels.values()], names=keys)
    cells = agg.reindex(full, fill_value=0).reset_index()
    if pooled and "institute" in by:
        rest = [k for k in keys if k != "institute"]
        tot = cells.groupby(rest, as_index=False)[["w", "wd", "n"]].sum()
        tot["institute"] = POOLED
        cells = pd.concat([cells, tot[cells.columns]], ignore_index=True)
    if not complete:
        cells = cells[cells["n"] > 0].reset_index(drop=True)
    cells["n"] = cells["n"].astype(int)
    cells["w"] = cells["w"].round(3)
    cells["wd"] = cells["wd"].round(0)
    return cells


def shares(cells: pd.DataFrame, code: str, within: list[str], measure: str = "Grants"):
    """Weighted share of each code within ``within`` groups (Python twin of the
    in-browser calculation; used for tests and the report's text)."""
    v = "w" if measure == "Grants" else "wd"
    s = cells.groupby([*within, code], as_index=False)[[v, "n"]].sum()
    tot = s.groupby(within)[[v, "n"]].transform("sum")
    s["share"] = s[v] / tot[v]
    s["n_denom"] = tot["n"]
    return s[s["n_denom"] >= MIN_DENOM].drop(columns=[v])


# ---------------------------------------------------------------------------
# Charts (Altair)
# ---------------------------------------------------------------------------


def _alt():
    import altair as alt

    alt.data_transformers.disable_max_rows()
    return alt


def _measure_param(alt):
    return alt.param(
        name="measure",
        value=MEASURES[0],
        bind=alt.binding_radio(options=MEASURES, name="Share of: "),
    )


def _year_params(alt, fy_min: int, fy_max: int):
    lo = alt.param(
        name="fy_from",
        value=fy_min,
        bind=alt.binding_range(
            min=fy_min, max=fy_max, step=1, name="From fiscal year "
        ),
    )
    hi = alt.param(
        name="fy_to",
        value=fy_max,
        bind=alt.binding_range(min=fy_min, max=fy_max, step=1, name="To fiscal year "),
    )
    return lo, hi


def _institute_param(alt, institutes: list[str], first: str, label: str):
    return alt.param(
        name="inst",
        value=first,
        bind=alt.binding_select(options=[first, *institutes], name=label),
    )


def _share_pipeline(chart, group: list[str], within: list[str], min_denom: int):
    """Filter-independent part: sum cells, divide by the group total, hide small."""
    return (
        chart.transform_calculate(v="measure == 'Dollars' ? datum.wd : datum.w")
        .transform_aggregate(v="sum(v)", n="sum(n)", groupby=group)
        .transform_joinaggregate(v_tot="sum(v)", n_tot="sum(n)", groupby=within)
        .transform_filter(f"datum.n_tot >= {min_denom} && datum.v_tot > 0")
        .transform_calculate(share="datum.v / datum.v_tot")
    )


def _tooltip(alt, fields: list[tuple[str, str]]):
    return [
        *[alt.Tooltip(f"{f}:N", title=t) for f, t in fields],
        alt.Tooltip("share:Q", title="Weighted share", format=".1%"),
        alt.Tooltip("n:Q", title="Graded grants in this point (raw n)", format=","),
        alt.Tooltip(
            "n_tot:Q", title="Graded grants in the denominator (raw n)", format=","
        ),
    ]


def _title(alt, text: str):
    return alt.Title(text, anchor="start", fontSize=12, offset=8)


def _institute_scale(alt, institutes: list[str], colors: dict[str, str]):
    return alt.Scale(
        domain=[*institutes, POOLED],
        range=[*[colors[i] for i in institutes], PLACEHOLDER_GREY],
    )


def dot_plot(
    cells: pd.DataFrame,
    code: str,
    order: list[str],
    colors: dict[str, str],
    code_title: str,
    min_denom: int = MIN_DENOM,
    width: int = 520,
):
    """Form A: codes on rows, weighted share on x, one dot per institute.

    The pooled value is a larger diamond in PLACEHOLDER_GREY. Controls:
    fiscal-year range, grants/dollars; clicking a legend entry highlights it.
    """
    alt = _alt()
    institutes = [i for i in colors if i in set(cells["institute"])]
    measure = _measure_param(alt)
    lo, hi = _year_params(alt, int(cells["fy"].min()), int(cells["fy"].max()))
    pick = alt.selection_point(fields=["institute"], bind="legend")
    base = alt.Chart(cells).transform_filter("datum.fy >= fy_from && datum.fy <= fy_to")
    base = _share_pipeline(base, ["institute", code], ["institute"], min_denom)
    chart = base.mark_point(filled=True, stroke="white", strokeWidth=0.5).encode(
        y=alt.Y(
            f"{code}:N",
            sort=order,
            title=None,
            scale=alt.Scale(domain=order),
            axis=alt.Axis(labelLimit=260, grid=True),
        ),
        x=alt.X("share:Q", title="Weighted share", axis=alt.Axis(format=".0%")),
        color=alt.Color(
            "institute:N",
            scale=_institute_scale(alt, institutes, colors),
            sort=[*institutes, POOLED],
            title="Institute (click to highlight)",
        ),
        shape=alt.Shape(
            "institute:N",
            scale=alt.Scale(
                domain=[*institutes, POOLED],
                range=[*["circle"] * len(institutes), "diamond"],
            ),
            sort=[*institutes, POOLED],
            title="Institute (click to highlight)",
        ),
        size=alt.condition(
            f"datum.institute == '{POOLED}'", alt.value(170), alt.value(70)
        ),
        opacity=alt.condition(pick, alt.value(0.9), alt.value(0.12)),
        tooltip=_tooltip(alt, [("institute", "Institute"), (code, code_title)]),
    )
    return chart.add_params(measure, lo, hi, pick).properties(
        width=width, height=alt.Step(24), title=_title(alt, code_title)
    )


def category_dot_plot(
    cells: pd.DataFrame,
    code: str,
    order: list[str],
    category_colors: dict[str, str],
    code_title: str,
    institutes: list[str],
    min_denom: int = MIN_DENOM,
    width: int = 520,
):
    """Form A variant: two dots per code, Clinical and Research.

    Shares are within category. Controls: institute (default: pooled),
    fiscal-year range, grants/dollars.
    """
    alt = _alt()
    cats = list(category_colors)
    measure = _measure_param(alt)
    lo, hi = _year_params(alt, int(cells["fy"].min()), int(cells["fy"].max()))
    inst = _institute_param(alt, institutes, POOLED, "Institute: ")
    base = alt.Chart(cells).transform_filter(
        "datum.fy >= fy_from && datum.fy <= fy_to && datum.institute == inst"
    )
    base = _share_pipeline(base, ["category", code], ["category"], min_denom)
    chart = base.mark_point(filled=True, size=110, opacity=0.9).encode(
        y=alt.Y(
            f"{code}:N",
            sort=order,
            title=None,
            scale=alt.Scale(domain=order),
            axis=alt.Axis(labelLimit=260, grid=True),
        ),
        x=alt.X("share:Q", title="Weighted share", axis=alt.Axis(format=".0%")),
        color=alt.Color(
            "category:N",
            scale=alt.Scale(domain=cats, range=[category_colors[c] for c in cats]),
            title="Grant category",
        ),
        tooltip=_tooltip(alt, [("category", "Grant category"), (code, code_title)]),
    )
    return chart.add_params(measure, lo, hi, inst).properties(
        width=width, height=alt.Step(24), title=_title(alt, code_title)
    )


def trend(
    cells: pd.DataFrame,
    code: str,
    order: list[str],
    colors: dict[str, str],
    code_title: str,
    overlay: bool = False,
    columns: int = 4,
    independent_y: bool = False,
    min_denom: int = MIN_DENOM,
    panel: tuple[int, int] = (165, 115),
):
    """Form B: one panel per code, pooled weighted share per fiscal-year bin.

    cells need a ``period`` column in place of ``fy``. The pooled line is
    PLACEHOLDER_GREY. With ``overlay`` a dropdown adds one institute's line in
    its own colour. Control: grants/dollars.
    """
    alt = _alt()
    institutes = [i for i in colors if i in set(cells["institute"])]
    periods = sorted(cells["period"].unique())
    measure = _measure_param(alt)
    params = [measure]
    keep = f"datum.institute == '{POOLED}'"
    if overlay:
        params.append(
            _institute_param(alt, institutes, NO_OVERLAY, "Overlay institute: ")
        )
        keep += " || datum.institute == inst"
    enc = alt.Chart().encode(
        x=alt.X(
            "period:O",
            sort=periods,
            title=None,
            axis=alt.Axis(labelAngle=-45, labelFontSize=9),
        ),
        y=alt.Y("share:Q", title=None, axis=alt.Axis(format="%", tickCount=4)),
        color=alt.Color(
            "institute:N",
            scale=_institute_scale(alt, institutes, colors),
            legend=None,
        ),
        tooltip=_tooltip(
            alt,
            [
                ("institute", "Institute"),
                ("period", "Fiscal years"),
                (code, code_title),
            ],
        ),
    )
    layered = alt.layer(
        enc.mark_line(), enc.mark_point(filled=True, size=45)
    ).properties(width=panel[0], height=panel[1])
    # The transforms sit on the facet chart, not on the panels: inside a panel
    # only that panel's code is visible and every share would be 100%.
    chart = alt.FacetChart(
        data=cells,
        spec=layered,
        facet=alt.Facet(
            f"{code}:N",
            sort=order,
            title=None,
            header=alt.Header(
                labelFontSize=11, labelFontWeight="bold", labelLimit=panel[0] + 40
            ),
        ),
        columns=columns,
    ).transform_filter(keep)
    chart = _share_pipeline(
        chart, ["institute", "period", code], ["institute", "period"], min_denom
    ).add_params(*params)
    resolve = {}
    if independent_y:
        resolve["y"] = "independent"
    if len(order) % columns:
        # a shared x axis would draw a stray axis under each empty grid slot
        resolve["x"] = "independent"
    return chart.resolve_scale(**resolve) if resolve else chart


_USD = (
    "datum.usd >= 1e9 ? '$' + format(datum.usd / 1e9, '.2f') + 'B' : "
    "'$' + format(datum.usd / 1e6, ',.0f') + 'M'"
)
_USD_AXIS = (
    "datum.value >= 1e9 ? '$' + format(datum.value / 1e9, '.1f') + 'B' : "
    "'$' + format(datum.value / 1e6, ',.0f') + 'M'"
)


def dollar_bars(
    cells: pd.DataFrame,
    code: str,
    order: list[str],
    colors: dict[str, str],
    code_title: str,
    min_denom: int = MIN_DENOM,
    width: int = 520,
):
    """Estimated dollars per code: sum of weight x cost, one bar per code.

    Controls: institute (default: pooled) and fiscal-year range; the amounts
    are totals over the selected years. Hover gives the amount, its share of
    the institute's dollars and the raw n. Pooled bars are PLACEHOLDER_GREY,
    an institute's bars take its colour.
    """
    alt = _alt()
    institutes = [i for i in colors if i in set(cells["institute"])]
    lo, hi = _year_params(alt, int(cells["fy"].min()), int(cells["fy"].max()))
    inst = _institute_param(alt, institutes, POOLED, "Institute: ")
    base = (
        alt.Chart(cells)
        .transform_filter(
            "datum.fy >= fy_from && datum.fy <= fy_to && datum.institute == inst"
        )
        .transform_aggregate(usd="sum(wd)", n="sum(n)", groupby=["institute", code])
        .transform_joinaggregate(
            usd_tot="sum(usd)", n_tot="sum(n)", groupby=["institute"]
        )
        .transform_filter(f"datum.n_tot >= {min_denom} && datum.usd_tot > 0")
        .transform_calculate(share="datum.usd / datum.usd_tot", label=_USD)
    )
    enc = base.encode(
        y=alt.Y(
            f"{code}:N",
            sort=order,
            title=None,
            scale=alt.Scale(domain=order),
            axis=alt.Axis(labelLimit=260),
        ),
        x=alt.X(
            "usd:Q",
            title="Estimated total cost, nominal dollars",
            axis=alt.Axis(labelExpr=_USD_AXIS, tickCount=6),
        ),
        tooltip=[
            alt.Tooltip("institute:N", title="Institute"),
            alt.Tooltip(f"{code}:N", title=code_title),
            alt.Tooltip("label:N", title="Estimated total cost"),
            alt.Tooltip("share:Q", title="Share of these dollars", format=".1%"),
            alt.Tooltip("n:Q", title="Graded grants in this bar (raw n)", format=","),
            alt.Tooltip(
                "n_tot:Q", title="Graded grants, all codes (raw n)", format=","
            ),
        ],
    )
    bars = enc.mark_bar().encode(
        color=alt.Color(
            "institute:N", scale=_institute_scale(alt, institutes, colors), legend=None
        )
    )
    text = enc.mark_text(align="left", dx=4, fontSize=10).encode(text="label:N")
    return (
        alt.layer(bars, text)
        .add_params(lo, hi, inst)
        .properties(width=width, height=alt.Step(22), title=_title(alt, code_title))
    )


def cross_matrix(
    cells: pd.DataFrame,
    row: str,
    col: str,
    row_order: list[str],
    col_order: list[str],
    row_title: str,
    col_title: str,
    institutes: list[str],
    min_denom: int = MIN_DENOM,
    step: int = 46,
):
    """Form C: rows x columns, circle area = weighted share within the row.

    Shares of 5% or more are printed. A row is hidden when it has fewer than
    ``min_denom`` graded grants. Circles are PLACEHOLDER_GREY. Controls:
    institute (default: pooled), fiscal-year range, grants/dollars.
    """
    alt = _alt()
    measure = _measure_param(alt)
    lo, hi = _year_params(alt, int(cells["fy"].min()), int(cells["fy"].max()))
    inst = _institute_param(alt, institutes, POOLED, "Institute: ")
    base = alt.Chart(cells).transform_filter(
        "datum.fy >= fy_from && datum.fy <= fy_to && datum.institute == inst"
    )
    base = _share_pipeline(base, [row, col], [row], min_denom).transform_filter(
        "datum.v > 0"
    )
    enc = base.encode(
        y=alt.Y(
            f"{row}:N",
            sort=row_order,
            # a vertical title is longer than a short matrix is tall
            title=row_title if len(row_order) >= 8 else None,
            scale=alt.Scale(domain=row_order),
            axis=alt.Axis(labelLimit=260, grid=True),
        ),
        x=alt.X(
            f"{col}:N",
            sort=col_order,
            title=col_title,
            scale=alt.Scale(domain=col_order),
            axis=alt.Axis(labelAngle=-30, labelLimit=260, orient="top", grid=True),
        ),
        tooltip=_tooltip(alt, [(row, row_title), (col, col_title)]),
    )
    circles = enc.mark_circle(color=PLACEHOLDER_GREY, opacity=0.75).encode(
        size=alt.Size(
            "share:Q",
            scale=alt.Scale(domain=[0, 1], range=[0, (step - 6) ** 2 * 0.78]),
            legend=None,
        )
    )
    labels = (
        enc.transform_filter("datum.share >= 0.05")
        .mark_text(fontSize=10, color="black")
        .encode(text=alt.Text("share:Q", format=".0%"))
    )
    return (
        alt.layer(circles, labels)
        .add_params(measure, lo, hi, inst)
        .properties(width=alt.Step(step + 14), height=alt.Step(step - 14))
    )


# ---------------------------------------------------------------------------
# Self-contained HTML
# ---------------------------------------------------------------------------

_STYLE = """<style>
.vega-embed { display: block; }
.vega-embed .vega-bindings { margin-top: 6px; font-size: 0.85em; }
.vega-embed .vega-bind { display: inline-block; margin: 0 18px 4px 0; }
.vega-embed .vega-bind-name { margin-right: 6px; font-weight: 600; }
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
# Unit of analysis (investigation, 2026-12-10; not used by the report yet)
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
