"""Functions behind ``analysis/biomarker_report.qmd`` (the NIH biomarker report).

The report describes the rubric grades of ONE grading run: which Step 0
outcomes, intended biomarker uses (Dimension 1), research designs
(Dimension 2) and evidence-strength codes (Dimension 3) the graded grants
received, by institute, fiscal year, dollars and Clinical/Research category.
Plan: ``docs/plans/2026-12-10-nih-biomarker-report.md``.

Pipeline:

- ``build_grants``: one row per sampled grant (metadata, abstract usability,
  grade, sampling weight, cost).
- ``share_table``: weighted shares (and weighted dollars, raw n) of codes
  within groups, computed in pandas. Charts only draw these numbers.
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
    "methods_causal": "Methods: causal",
    "methods_correlational": "Methods: correlational",
    # Dimension 2: research design
    "observational_retrospective": "Observational: retrospective",
    "observational_crosssectional": "Observational: cross-sectional",
    "observational_cohort": "Observational: cohort",
    "observational_longitudinal": "Observational: longitudinal",
    "observational_case_cohort": "Observational: case-cohort",
    "observational_quasi": "Observational: quasi-experimental",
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
) -> pd.DataFrame:
    """Weighted share of each code within each ``by`` group.

    Returns one row per (group, code), completed with zeros: ``w`` (sum of
    weights), ``usd`` (sum of weight x cost), ``n`` (raw graded grants),
    ``n_denom`` (raw graded grants in the group), ``share`` (w / group w),
    ``small`` (group has fewer than MIN_DENOM graded grants; its shares are
    set to missing). Without ``by`` there is one group, POOLED. With
    ``pooled`` a POOLED group (all groups together) is added first.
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
    g = g.assign(usd=g["weight"] * g["cost"].fillna(0.0), n=1)
    agg = g.groupby([by, code]).agg(
        w=("weight", "sum"), usd=("usd", "sum"), n=("n", "sum")
    )
    full = pd.MultiIndex.from_product([by_order, order], names=[by, code])
    t = agg.reindex(full, fill_value=0).reset_index()
    tot = t.groupby(by)[["w", "n"]].transform("sum")
    t["n"] = t["n"].astype(int)
    t["n_denom"] = tot["n"].astype(int)
    t["small"] = t["n_denom"] < MIN_DENOM
    t["share"] = (t["w"] / tot["w"]).where(~t["small"])
    return t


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

# Second placeholder (lighter), also pending Manjari's choice: used with
# PLACEHOLDER_GREY for the two Step 0 exits beside the biomarker-research blue.
PLACEHOLDER_GREY_LIGHT = "#D2D2D2"
# Chrome (text, grid): neutral inks, not data colours.
INK, INK_SOFT, GRID = "#222222", "#5F5F5F", "#E9E9E9"
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"
TOO_FEW = "too few grants"
N_COLUMN = "Grants (n)"


def _alt():
    import altair as alt

    alt.data_transformers.disable_max_rows()
    return alt


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width) or [""]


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
):
    """Composition: one 100% bar per group, a segment per code, % printed.

    colors: code -> fill, in stacking order. dark: codes whose fill needs
    white text. Groups keep the order of ``table``; POOLED is bold.
    """
    alt = _alt()
    order = list(colors)
    t = table.copy()
    t["row"] = t[by].map(by_labels).fillna(t[by])
    rows = list(dict.fromkeys(t["row"]))
    t["seg"] = t[code].map(label)
    t["k"] = t[code].map(order.index)
    t = t.sort_values([by, "k"])
    t["x1"] = t.groupby(by, sort=False)["share"].cumsum()
    t["x0"] = t["x1"] - t["share"]
    t["mid"] = (t["x0"] + t["x1"]) / 2
    t["text"] = [pct(v) if v >= 0.04 else "" for v in t["share"]]
    t["ink"] = ["white" if c in dark else INK for c in t[code]]
    t["share_text"] = t["share"].map(pct)
    y = alt.Y(
        "row:N",
        sort=rows,
        title=None,
        axis=alt.Axis(
            domain=False,
            ticks=False,
            labelPadding=8,
            labelFontWeight=_bold_if(by_labels.get(POOLED)),
        ),
    )
    base = alt.Chart(t)
    bars = base.mark_bar(size=20, stroke="white", strokeWidth=1.5).encode(
        y=y,
        x=alt.X(
            "x0:Q",
            title=None,
            scale=alt.Scale(domain=[0, 1], nice=False),
            axis=alt.Axis(
                format=".0%", values=[0, 0.25, 0.5, 0.75, 1], domain=False, ticks=False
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
                title=None, orient="top", direction="horizontal", labelLimit=320
            ),
        ),
        tooltip=[
            alt.Tooltip("row:N", title="Institute"),
            alt.Tooltip("seg:N", title="Step 0 outcome"),
            alt.Tooltip(f"{code}:N", title="Rubric code"),
            alt.Tooltip("share_text:N", title="Weighted share"),
            alt.Tooltip("n:Q", title="Graded grants (raw n)", format=","),
            alt.Tooltip(
                "n_denom:Q", title="Graded grants in this bar (raw n)", format=","
            ),
        ],
    )
    text = base.mark_text(fontSize=12, fontWeight=500).encode(
        y=y, x="mid:Q", text="text:N", color=alt.Color("ink:N", scale=None)
    )
    chart = alt.layer(bars, text).properties(width=width, height=alt.Step(30))
    return _finish(chart, title, subtitle, width_chars=int((width + 250) / 6.4))


def heat_table(
    table: pd.DataFrame,
    row: str,
    row_order: list[str],
    col: str,
    col_order: list[str],
    title: str,
    subtitle: str,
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

    table: a ``share_table`` (tidy). value: 'share' (printed as %) or 'usd'
    (printed as $M/$B). Shading runs from the surface colour to
    PLACEHOLDER_GREY. With ``row_n`` the groups of the table are the rows and
    a last column gives each row's raw n; rows with too few grants say so.
    """
    alt = _alt()
    fmt = pct if value == "share" else usd
    row_labels = {**LABELS, **(row_labels or {})}
    col_labels = {**LABELS, **(col_labels or {})}
    t = table.copy()
    t["r"] = t[row].map(row_labels).fillna(t[row])
    t["c"] = t[col].map(col_labels).fillna(t[col])
    t["text"] = t[value].map(fmt)
    t["shade"] = t[value].fillna(0.0)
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
    vmax = float(t["shade"].max()) or 1.0
    cells = base.mark_rect(stroke="white", strokeWidth=2).encode(
        y=y,
        x=x,
        color=alt.Color(
            "shade:Q",
            scale=alt.Scale(domain=[0, vmax], range=["#FFFFFF", PLACEHOLDER_GREY]),
            legend=None,
        ),
        tooltip=[
            alt.Tooltip("r:N", title=hover[0]),
            alt.Tooltip(f"{row}:N", title=f"{hover[0]} (rubric code)"),
            alt.Tooltip("c:N", title=hover[1]),
            alt.Tooltip(f"{col}:N", title=f"{hover[1]} (rubric code)"),
            alt.Tooltip(
                "text:N",
                title="Weighted share" if value == "share" else "Estimated dollars",
            ),
            alt.Tooltip("n:Q", title="Graded grants in this cell (raw n)", format=","),
            alt.Tooltip(
                "n_denom:Q", title="Graded grants in the group (raw n)", format=","
            ),
        ],
    )
    text = base.mark_text(fontSize=13 if w >= 48 else 12, color=INK).encode(
        y=y, x=x, text="text:N"
    )
    layers = [cells, text]
    if row_n:
        n = t.drop_duplicates(row).copy()
        n["text"] = [
            f"{v:,}" + (f"  ({TOO_FEW})" if small else "")
            for v, small in zip(n["n_denom"], n["small"])
        ]
        n["c"] = N_COLUMN
        layers.append(
            alt.Chart(n)
            .mark_text(fontSize=13, color=INK_SOFT)
            .encode(y=y, x=x, text="text:N")
        )
    chart = alt.layer(*layers).properties(width=w * len(xdomain), height=h * len(rows))
    total = w * len(cols) + 250 + (80 if row_n else 0)
    return _finish(chart, title, subtitle, width_chars=int(total / 6.4))


def line_multiples(
    table: pd.DataFrame,
    panel: str,
    panel_order: list[str],
    periods: list[str],
    title: str,
    subtitle: str,
    panel_labels: dict[str, str] | None = None,
    colors: dict[str, str] | None = None,
    reference: pd.DataFrame | None = None,
    columns: int = 5,
    size: tuple[int, int] = (114, 110),
    panel_subtitles: bool = False,
):
    """Change over time: one panel per item, ALL panels on the same axes.

    table: tidy rows (panel, period, share, n, n_denom). First and last
    values are printed. colors: panel -> line colour (default
    PLACEHOLDER_GREY). reference: one series (period, share) drawn thin and
    light in every panel for comparison.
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
    ends = {0: periods[0], last: periods[-1]}
    lab = " : ".join(
        f"datum.value == {i} ? '{p.replace('FY', '').replace('-', '–')}'"
        for i, p in ends.items()
    )
    xenc = alt.X(
        "x:Q",
        title=None,
        scale=alt.Scale(domain=[-0.6, last + 0.6], nice=False),
        axis=alt.Axis(
            values=[0, last], labelExpr=f"{lab} : ''", grid=False, labelFontSize=11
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
        color = (colors or {}).get(p, PLACEHOLDER_GREY)
        layers = []
        if reference is not None:
            r = reference.assign(x=reference["period"].map(periods.index))
            layers.append(
                alt.Chart(r)
                .mark_line(strokeWidth=1.2, color="#C9C9C9")
                .encode(x=xenc, y=yenc)
            )
        base = alt.Chart(d).encode(x=xenc, y=yenc)
        layers.append(base.mark_line(strokeWidth=2.2, color=color))
        layers.append(
            base.mark_point(filled=True, size=34, color=color, opacity=1).encode(
                tooltip=[
                    alt.Tooltip(f"{panel}:N", title="Rubric code / institute"),
                    alt.Tooltip("years:N", title="Fiscal years"),
                    alt.Tooltip("text:N", title="Weighted share"),
                    alt.Tooltip("n:Q", title="Graded grants (raw n)", format=","),
                    alt.Tooltip(
                        "n_denom:Q",
                        title="Graded grants in the period (raw n)",
                        format=",",
                    ),
                ]
            )
        )
        by_x = d.set_index("x")["share"]
        for i, j, align, dx in ((0, 1, "left", -2), (last, last - 1, "right", 2)):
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
    order: list[str],
    title: str,
    subtitle: str,
    width: int = 480,
):
    """Amounts: one horizontal bar per code (table's ``usd``), $ at the bar end."""
    alt = _alt()
    t = table.copy()
    t["r"] = t[code].map(label)
    t["text"] = t["usd"].map(usd)
    rows = [label(c) for c in order]
    y = alt.Y(
        "r:N",
        sort=rows,
        title=None,
        scale=alt.Scale(domain=rows),
        axis=alt.Axis(domain=False, ticks=False, labelPadding=8),
    )
    x = alt.X(
        "usd:Q",
        title=None,
        axis=alt.Axis(
            labelExpr="datum.value == 0 ? '$0' : '$' + format(datum.value / 1e9, '.0f') + 'B'",
            tickCount=5,
            domain=False,
            ticks=False,
        ),
    )
    base = alt.Chart(t)
    bars = base.mark_bar(size=18, color=PLACEHOLDER_GREY, cornerRadiusEnd=3).encode(
        y=y,
        x=x,
        tooltip=[
            alt.Tooltip("r:N", title="Intended use"),
            alt.Tooltip(f"{code}:N", title="Rubric code"),
            alt.Tooltip("text:N", title="Estimated dollars"),
            alt.Tooltip("n:Q", title="Graded grants (raw n)", format=","),
        ],
    )
    text = base.mark_text(align="left", dx=5, fontSize=12, color=INK).encode(
        y=y, x="usd:Q", text="text:N"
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
                alt.Tooltip("n:Q", title="Graded grants (raw n)", format=","),
                alt.Tooltip(
                    "n_denom:Q",
                    title="Graded grants in the category (raw n)",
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


def build_figures(
    grants: pd.DataFrame,
    order: dict[int, list[str]],
    institute_colors: dict[str, str],
    institute_labels: dict[str, str],
    category_colors: dict[str, str],
    core_color: str,
) -> list[dict]:
    """Every figure of the report, in order.

    grants: ``build_grants`` + ``add_families``. institute_colors: short name
    -> colour, in the fixed institute order (charts.py). institute_labels:
    short name -> full label. Returns dicts with id, section, chart and
    notes (denominator and reading notes shown under the figure). Headlines
    are computed from the numbers drawn.
    """
    C, P = grants[grants["counted"]], grants[grants["past_step0"]]
    inst = [i for i in institute_colors if i in set(C["institute"])]
    k = len(inst)
    periods = sorted(C["period"].unique())
    p0, p1 = periods[0], periods[-1]
    d1 = dim1_use_codes(order)
    d2, d3 = order[2], dim3_order(order)
    fam1, fam2 = code_families(d1), code_families(d2)
    f1, f2 = family_order(d1, fam1), family_order(d2, fam2)
    cats = list(category_colors)
    col_short = {POOLED: f"All {k}"}
    row_full = {**institute_labels, POOLED: POOLED}
    span = f"FY{int(C['fy'].min())}–{int(C['fy'].max())}"
    n_c, n_p = f"{len(C):,}", f"{len(P):,}"
    base_c = f"Sample-weighted share of the {n_c} graded grants (keyword-matched, {k} NIH institutes, {span})."
    base_p = f"Sample-weighted share of the {n_p} grants graded as biomarker research ({k} NIH institutes, {span})."
    hover = "Hover for rubric codes and raw counts."
    d3_note = f"Evidence strength runs weak to strong, left to right or top to bottom; “{label(DIM3_UNRANKED[0])}” is not ranked."
    figs: list[dict] = []

    def add(fid, section, chart, notes):
        figs.append({"id": fid, "section": section, "chart": chart, "notes": notes})

    def by_period(frame, code, codes):
        return share_table(frame, code, codes, by="period", by_order=periods)

    # 1. Step 0 by institute -------------------------------------------------
    t = share_table(C, "step0", STEP0_ORDER, by="institute", by_order=inst, pooled=True)
    b = t[(t["step0"] == BIOMARKER) & (t["institute"] != POOLED)].sort_values("share")
    lo, hi = b.iloc[0], b.iloc[-1]
    add(
        "step0_by_institute",
        "step0",
        stacked_bars(
            t,
            "institute",
            row_full,
            "step0",
            {
                BIOMARKER: core_color,
                "disease_non_biomarker": PLACEHOLDER_GREY,
                "not_applicable": PLACEHOLDER_GREY_LIGHT,
            },
            {BIOMARKER},
            f"{pct(share_of(t, 'step0', BIOMARKER))} of keyword-matched grants are graded as biomarker research, "
            f"from {pct(lo['share'])} at {lo['institute']} to {pct(hi['share'])} at {hi['institute']}",
            f"Step 0 outcome of each institute's graded grants. {base_c}",
        ),
        f"Each bar is one institute's graded grants and sums to 100%. {hover}",
    )

    # 2. Step 0 over time, per institute ------------------------------------
    pooled = by_period(C, "step0", STEP0_ORDER)
    pooled = pooled[pooled["step0"] == BIOMARKER].assign(institute=POOLED)
    parts = [pooled]
    for i in inst:
        x = by_period(C[C["institute"] == i], "step0", STEP0_ORDER)
        parts.append(x[x["step0"] == BIOMARKER].assign(institute=i))
    t = pd.concat(parts, ignore_index=True)
    a0 = float(pooled.loc[pooled["period"] == p0, "share"].iloc[0])
    a1 = float(pooled.loc[pooled["period"] == p1, "share"].iloc[0])
    add(
        "step0_over_time",
        "step0",
        line_multiples(
            t,
            "institute",
            [POOLED, *inst],
            periods,
            f"The biomarker-research share of keyword-matched grants went from {pct(a0)} in {_years(p0)} "
            f"to {pct(a1)} in {_years(p1)}",
            f"Share of graded grants that are graded as biomarker research, by {BIN_YEARS}-fiscal-year period. "
            f"Coloured line: the institute. Thin grey line: all {k} institutes, for comparison. All panels share the same axes.",
            panel_labels=row_full,
            colors=institute_colors,
            reference=pooled,
            panel_subtitles=True,
        ),
        f"{base_c} The first and last periods are labelled. {hover}",
    )

    # 3. Intended use by institute ------------------------------------------
    def use_by_institute(fid, section, code, codes, what):
        t = share_table(P, code, codes, by="institute", by_order=inst, pooled=True)
        top = t[t["institute"] == POOLED].sort_values("share", ascending=False)
        add(
            fid,
            section,
            heat_table(
                t,
                code,
                codes,
                "institute",
                [POOLED, *inst],
                f"{_short(top.iloc[0][code])} ({pct(top.iloc[0]['share'])}) and {_short(top.iloc[1][code])} "
                f"({pct(top.iloc[1]['share'])}) are the most common {what}",
                f"Each column is one institute's biomarker-research grants and sums to 100%. Darker = larger share. {base_p}",
                col_labels=col_short,
                bold_col=POOLED,
                hover=("Code", "Institute"),
            ),
            f"Read down a column to see how one institute's grants split; read across a row to compare institutes. {hover}",
        )

    use_by_institute(
        "dim1_by_institute", "dim1", "dim1_family", f1, "intended biomarker uses"
    )

    # 4-5. Dollars -------------------------------------------------------------
    dollar_note = (
        f"Sample-weighted estimates (sum of weight × cost over the graded sample) for the keyword-matched grants of "
        f"these {k} institutes, not exact totals. Nominal dollars, {span}. Cost is TOTAL_COST, or TOTAL_COST_SUB_PROJECT "
        "where that is missing; sub-project dollars can be counted twice when an award's parent record is also in the dataset."
    )

    def dollars_pooled(fid, section, code, codes):
        t = share_table(P, code, codes)
        top = t.sort_values("usd", ascending=False).iloc[0]
        add(
            fid,
            section,
            amount_bars(
                t,
                code,
                codes,
                f"An estimated {usd(t['usd'].sum())} went to grants graded as biomarker research; "
                f"{_short(top[code]).lower()} uses received the most, {usd(top['usd'])}",
                f"Estimated total cost of biomarker-research grants by intended use, all {k} institutes, {span}, nominal dollars.",
            ),
            dollar_note + " " + hover,
        )

    dollars_pooled("dim1_dollars", "dollars", "dim1_family", f1)
    t = share_table(P, "dim1_family", f1, by="institute", by_order=inst)
    top = t.sort_values("usd", ascending=False).iloc[0]
    add(
        "dim1_dollars_by_institute",
        "dollars",
        heat_table(
            t,
            "dim1_family",
            f1,
            "institute",
            inst,
            f"The largest single block is {top['institute']}'s {_short(top['dim1_family']).lower()} grants: {usd(top['usd'])}",
            f"Estimated total cost of biomarker-research grants by intended use and institute, {span}, nominal dollars. Darker = more dollars.",
            value="usd",
            cell=(54, 28),
            hover=("Code", "Institute"),
        ),
        dollar_note + " " + hover,
    )

    # 6. Intended use over time ------------------------------------------------
    def over_time(fid, section, code, codes, what, columns=5, size=(114, 110)):
        t = by_period(P, code, codes).rename(columns={"period": "period"})
        wide = t.pivot(index=code, columns="period", values="share")
        change = (wide[p1] - wide[p0]).abs().sort_values(ascending=False)
        c = change.index[0]
        verb = "rose" if wide.loc[c, p1] > wide.loc[c, p0] else "fell"
        add(
            fid,
            section,
            line_multiples(
                t,
                code,
                codes,
                periods,
                f"{_short(c)} {verb} the most: from {pct(wide.loc[c, p0])} of biomarker-research grants in {_years(p0)} "
                f"to {pct(wide.loc[c, p1])} in {_years(p1)}",
                f"Share of biomarker-research grants with each {what}, by {BIN_YEARS}-fiscal-year period, all {k} institutes. "
                "All panels share the same axes, so heights are comparable.",
                columns=columns,
                size=size,
            ),
            f"{base_p} Within a period the panels sum to 100%. The first and last periods are labelled. {hover}",
        )

    over_time("dim1_over_time", "dim1_time", "dim1_family", f1, "intended use")

    # 7. Research design by institute ---------------------------------------
    use_by_institute("dim2_by_institute", "dim2", "dim2_family", f2, "research designs")

    # 8, 11, 12. Matrices -----------------------------------------------------
    def matrix(
        fid, section, row, rows, col, cols, title_fn, what, cell, wrap=None, angle=0
    ):
        t = share_table(P, col, cols, by=row, by_order=rows)
        add(
            fid,
            section,
            heat_table(
                t,
                row,
                rows,
                col,
                cols,
                title_fn(t),
                f"Each row is the biomarker-research grants with one {what} and sums to 100%. Darker = larger share. "
                "The last column gives the number of graded grants in the row.",
                col_labels=wrap,
                row_n=True,
                cell=cell,
                hover=("Row", "Column"),
                col_angle=angle,
            ),
            f"{base_p} Rows with fewer than {MIN_DENOM} graded grants are not shown as shares. {hover}",
        )

    def majority(t, row, col, code):
        ok = t[~t["small"]]
        top = ok.loc[ok.groupby(row)["share"].idxmax()]
        return int((top[col] == code).sum()), top[row].nunique()

    def t_design(t):
        n, m = majority(t, "dim1_family", "dim2_family", "observational_*")
        return f"Observational designs are the most common design in {n} of {m} intended uses"

    matrix(
        "dim1_by_dim2",
        "dim2",
        "dim1_family",
        f1,
        "dim2_family",
        f2,
        t_design,
        "intended use",
        (150, 28),
        {
            "observational_*": "Observational | (6 codes)",
            "experimental_*": "Experimental | (3 codes)",
            "methods_secondary_analysis": "Methods / | secondary analysis",
        },
    )

    # 9-10. Evidence strength -------------------------------------------------
    t = share_table(P, "dim3_code", d3, by="institute", by_order=inst, pooled=True)
    top = t[t["institute"] == POOLED].sort_values("share", ascending=False).iloc[0]
    add(
        "dim3_by_institute",
        "dim3",
        heat_table(
            t,
            "dim3_code",
            d3,
            "institute",
            [POOLED, *inst],
            f"{pct(top['share'])} of biomarker-research grants are graded “{label(top['dim3_code']).lower()}” on evidence for "
            f"biomarker validity; {pct(share_of(t, 'dim3_code', 'causal_clinical'))} are graded “causal, clinical”",
            f"Each column is one institute's biomarker-research grants and sums to 100%. Darker = larger share. {base_p}",
            col_labels=col_short,
            bold_col=POOLED,
            hover=("Code", "Institute"),
        ),
        f"{d3_note} {hover}",
    )
    over_time("dim3_over_time", "dim3", "dim3_code", d3, "evidence-strength grade")

    wrap3 = {
        "experimental_weak": "Experimental, | weak",
        "causal_preclinical": "Causal, | preclinical",
        "causal_clinical": "Causal, | clinical",
        "methods_for_causal": "Methods for | causal validation",
    }

    def t_evidence(t):
        n, m = majority(t, t.columns[0], "dim3_code", "correlational")
        return f"“Correlational” is the most common evidence grade in {n} of {m} intended uses"

    matrix(
        "dim1_by_dim3",
        "dim3",
        "dim1_family",
        f1,
        "dim3_code",
        d3,
        t_evidence,
        "intended use",
        (96, 28),
        wrap3,
    )

    def t_rct(t):
        r = t[t["dim2_primary"] == "experimental_rct"].set_index("dim3_code")["share"]
        return (
            f"{pct(r['experimental_weak'])} of randomized-trial grants are graded “experimental, weak” on evidence for "
            f"the biomarker; {pct(r['causal_clinical'])} are graded “causal, clinical”"
        )

    matrix(
        "dim2_by_dim3",
        "rct",
        "dim2_primary",
        d2,
        "dim3_code",
        d3,
        t_rct,
        "research design",
        (96, 28),
        wrap3,
    )

    # 13. Clinical vs Research -------------------------------------------------
    s0 = share_table(C, "step0", STEP0_ORDER, by="category", by_order=cats)
    panels = [
        ("Step 0 outcome (share of graded grants)", s0, "step0", STEP0_ORDER),
        (
            "Intended biomarker use (share of biomarker-research grants)",
            share_table(P, "dim1_family", f1, by="category", by_order=cats),
            "dim1_family",
            f1,
        ),
        (
            "Research design (share of biomarker-research grants)",
            share_table(P, "dim2_family", f2, by="category", by_order=cats),
            "dim2_family",
            f2,
        ),
        (
            "Evidence strength, weak to strong (share of biomarker-research grants)",
            share_table(P, "dim3_code", d3, by="category", by_order=cats),
            "dim3_code",
            d3,
        ),
    ]
    sb = s0[s0["step0"] == BIOMARKER].set_index("category")["share"]
    add(
        "clinical_vs_research",
        "category",
        grouped_bars(
            panels,
            "category",
            category_colors,
            f"{pct(sb[cats[0]])} of grants in the {cats[0]} category and {pct(sb[cats[1]])} of grants in the "
            f"{cats[1]} category are graded as biomarker research",
            f"Shares within each grant category, all {k} institutes, {span}. All four panels share one scale.",
        ),
        f"Sample-weighted shares. Within a panel each colour sums to 100%. {d3_note} {hover}",
    )

    # Appendix: the same tables with full codes -------------------------------
    use_by_institute(
        "appendix_dim1_codes", "appendix", "dim1_primary", d1, "intended biomarker uses"
    )
    use_by_institute(
        "appendix_dim2_codes", "appendix", "dim2_primary", d2, "research designs"
    )
    dollars_pooled("appendix_dim1_code_dollars", "appendix", "dim1_primary", d1)

    def t_plain(what):
        return lambda t: f"{what}, full rubric codes"

    matrix(
        "appendix_dim1_by_dim2_codes",
        "appendix",
        "dim1_primary",
        d1,
        "dim2_primary",
        d2,
        t_plain("Research design within each intended use"),
        "intended use",
        (52, 26),
        angle=-35,
    )
    matrix(
        "appendix_dim1_by_dim3_codes",
        "appendix",
        "dim1_primary",
        d1,
        "dim3_code",
        d3,
        t_plain("Evidence strength within each intended use"),
        "intended use",
        (96, 26),
        wrap3,
    )
    matrix(
        "appendix_dim2_family_by_dim3",
        "appendix",
        "dim2_family",
        f2,
        "dim3_code",
        d3,
        t_plain("Evidence strength within each research-design family"),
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
