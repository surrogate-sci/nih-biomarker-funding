"""Report tables for a run graded on a stratified sample of screening units.

The December 17-18 run (``luna_20pct`` in ``grading_report.RUNS``) used a
different design from the pilot runs that ``biomarker_report.build_tables``
handles:

- pool: the 87,023 screening units of ``data/nih_biomarker_corpus_2004-2024.csv``
  (a grant, or an own-unit sub-project of a multi-component grant, with a
  usable abstract; ``SCREEN_ABSTRACT`` marks the record whose abstract the
  screen read, the unit's most recent usable one);
- sample: a stratified draw of units by institute x fiscal year of that
  record (``queue.jsonl`` of the screen run);
- Step 0 screen on every sampled unit, then the full rubric on every unit
  the screen did not call infrastructure, on the same abstract.

The unit is the grant: one grade per sampled unit (issue #77: grading every
unique abstract is a later fix). A unit's weight is (units in its stratum) /
(units sampled from it). Units the screen called infrastructure count as
``not_applicable`` at Step 0 (``screen_infrastructure`` marks them). Dollars
are the unit's nominal cost over FY2004-2024: ``TOTAL_COST`` of its award
records, ``TOTAL_COST_SUB_PROJECT`` of an own-unit sub-project, which its
parent award-year sheds (never below zero); a sub-project that is not its own
unit carries no cost of its own when its parent award-year is in the corpus.

``build_tables`` returns ``records`` and ``grant_periods`` in the columns
``biomarker_report.build_figures`` reads; both have one row per sampled unit
(``frac`` = 1, ``period`` from the screened record's fiscal year).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from scripts import biomarker_report as br
from scripts import grading_report as gr

# The 12 pilot institutes plus NIEHS; smaller institutes have too few sampled
# grants per cell and are left out of set B.
INSTITUTES = ["CA", "HL", "AG", "AI", "NS", "MH", "DK", "HD", "GM", "DA", "EB", "AR", "ES"]

CORPUS = "data/nih_biomarker_corpus_2004-2024.csv"
INFRASTRUCTURE = "infrastructure"


def unit_dollars(corpus: pd.DataFrame) -> pd.Series:
    """Nominal dollars per ``SCREEN_UNIT_ID`` (rule in the module docstring)."""
    return record_costs(corpus).groupby(corpus["SCREEN_UNIT_ID"].to_numpy()).sum()


def record_costs(corpus: pd.DataFrame) -> pd.Series:
    """Nominal dollars per corpus record, so that no dollar is counted twice."""
    c = corpus.copy()
    c["app"] = c["APPLICATION_ID"].astype(str)
    sub = c["IS_SUBPROJECT"].astype(str).str.lower() == "true"
    own = c["OWN_UNIT"].astype(str).str.lower() == "true"
    parent = c["PARENT_APPLICATION_IDS"].fillna("").astype(str).str.split(";").str[0]
    parent_in = parent.isin(set(c["app"]))
    sub_cost = pd.to_numeric(c["TOTAL_COST_SUB_PROJECT"], errors="coerce").fillna(0)
    cost = pd.to_numeric(c["TOTAL_COST"], errors="coerce").fillna(0)
    shed = sub_cost[sub & own & parent_in].groupby(parent[sub & own & parent_in]).sum()
    cost = (cost - c["app"].map(shed).fillna(0)).clip(lower=0)
    return cost.where(~sub, np.where(own | ~parent_in, sub_cost, 0.0))


def screened_records(corpus: pd.DataFrame) -> pd.DataFrame:
    """One row per screening unit: the record whose abstract the screen reads."""
    return corpus[corpus["SCREEN_ABSTRACT"].astype(str).str.lower() == "true"].copy()


def screen_labels(root: Path, spec: dict) -> pd.Series:
    """Step 0 screen label per sampled ``application_id`` (later sources win)."""
    out: dict[str, str] = {}
    for p in spec["screen_logs"]:
        p = root / p
        if p.suffix == ".jsonl":
            for line in p.open():
                r = json.loads(line)
                if r.get("valid"):
                    out[str(r["application_id"])] = r["grade"]["screen"]
        else:
            from inspect_ai.log import read_eval_log

            for s in read_eval_log(str(p)).samples:
                sc = next(iter(s.scores.values()), None) if s.scores else None
                if sc is not None and sc.answer:
                    out[str(s.id)] = sc.answer
    return pd.Series(out, name="screen")


def full_rubric_grades(root: Path, run: str) -> pd.DataFrame:
    """One row per graded unit (``grading_report.load_runs``: batches, then retries)."""
    return gr.load_runs(root, {run: gr.RUNS[run]}).drop_duplicates("sample_id", keep="last")


def build_tables(root: Path, run: str, screening) -> dict[str, pd.DataFrame]:
    root = Path(root)
    spec = {**gr.RUNS[run], "key": run}
    cols = [
        "APPLICATION_ID", "FY", "ADMINISTERING_IC", "CORE_PROJECT_NUM",
        "NIH_SPENDING_CATS", "TOTAL_COST", "TOTAL_COST_SUB_PROJECT",
        "IS_SUBPROJECT", "OWN_UNIT", "PARENT_APPLICATION_IDS",
        "SCREEN_UNIT_ID", "SCREEN_ABSTRACT",
    ]
    corpus = pd.read_csv(root / spec.get("corpus", CORPUS), usecols=cols, low_memory=False)
    dollars = unit_dollars(corpus)
    units = screened_records(corpus)
    if spec.get("base_corpus"):
        # A unit already in the base pool keeps the screened record (and so the
        # stratum) it was sampled under; units new in the extension use theirs.
        base = screened_records(pd.read_csv(root / spec["base_corpus"], usecols=cols, low_memory=False))
        units = pd.concat([base, units[~units["SCREEN_UNIT_ID"].isin(base["SCREEN_UNIT_ID"])]])
    units["ic"] = units["ADMINISTERING_IC"].astype(str).str.strip()
    units["fy"] = units["FY"].astype(int)
    units = units[units["ic"].isin(INSTITUTES)]
    pools = units.groupby(["ic", "fy"]).size().rename("pool").reset_index()

    queues = spec["queue"] if isinstance(spec["queue"], list) else [spec["queue"]]
    queue = pd.DataFrame(json.loads(x) for q in queues for x in (root / q).open())
    queue = queue.rename(columns={"application_id": "app_id"}).astype({"app_id": str})
    u = units.assign(app_id=units["APPLICATION_ID"].astype(str))
    g = queue[["app_id"]].merge(u, on="app_id", how="inner", validate="1:1")
    n_h = g.groupby(["ic", "fy"]).size().rename("n_h").reset_index()
    g = g.merge(pools, on=["ic", "fy"]).merge(n_h, on=["ic", "fy"])

    g["screen"] = g["app_id"].map(screen_labels(root, spec))
    grades = full_rubric_grades(root, run).rename(columns={"sample_id": "app_id"})
    cols = ["status", "dim1_primary", "dim2_primary", "dim3_code", *br.SECONDARY]
    for c in cols:
        if c not in grades:
            grades[c] = ""
    g = g.merge(grades[["app_id", *cols]], on="app_id", how="left")
    infra = g["screen"] == INFRASTRUCTURE
    g["screen_infrastructure"] = infra
    g.loc[infra, "status"] = "valid"
    g.loc[infra, "dim1_primary"] = "not_applicable"
    g["status"] = g["status"].fillna("not graded")
    for c in cols[1:]:
        g[c] = g[c].fillna("")

    g["institute"] = g["ic"].map(screening.charts.IC_CODE_TO_NAME).fillna(g["ic"])
    g["category"] = g["NIH_SPENDING_CATS"].map(screening.utils.grant_category)
    g["unit_id"] = g["SCREEN_UNIT_ID"]
    g["core"] = g["CORE_PROJECT_NUM"]
    g["unit"] = g["unit_id"]
    g["counted"] = g["status"] == "valid"
    g["step0"] = br.step0_outcome(g["dim1_primary"]).where(g["counted"], "")
    g["past_step0"] = g["counted"] & (g["step0"] == br.BIOMARKER)
    start = int(units["fy"].min())
    g["period"] = [br.period_label(fy, start) for fy in g["fy"]]
    g["dollars"] = g["unit_id"].map(dollars).fillna(0.0)
    g["dollars_before"] = g["dollars"]
    g["cost"] = g["dollars"]
    g["frac"] = 1.0
    # counted units also stand for sampled units without a valid grade (none expected)
    base = g["pool"] / g["n_h"]
    factor = base.groupby(g["ic"]).sum() / base[g["counted"]].groupby(g["ic"][g["counted"]]).sum()
    g["weight"] = (base * g["ic"].map(factor)).where(g["counted"], 0.0)
    g = g.drop(columns=["APPLICATION_ID", "FY", "ADMINISTERING_IC", "SCREEN_ABSTRACT"])

    order = br.rubric_order()
    rec = br.add_families(g, order)
    return {
        "records": rec,
        "grant_periods": rec[rec["counted"]].reset_index(drop=True),
        # one row per pool unit (fy of its screened record) with its dollars
        "pool": units.assign(
            unit_id=units["SCREEN_UNIT_ID"],
            dollars=units["SCREEN_UNIT_ID"].map(dollars).fillna(0.0),
        ),
    }


def spending_by_year(root: Path, records: pd.DataFrame) -> pd.DataFrame:
    """Nominal dollars per fiscal year: the keyword-matched pool, its core-term
    records, and the weighted estimate for grants graded as biomarker research.

    records: ``build_tables(...)["records"]``. The pool is every corpus record
    of a unit with a usable abstract; the estimate gives each sampled unit's
    weight to all of its records' costs, under its one grade (issue #77).
    """
    c = pd.read_csv(
        Path(root) / CORPUS,
        usecols=[
            "APPLICATION_ID", "FY", "TOTAL_COST", "TOTAL_COST_SUB_PROJECT",
            "IS_SUBPROJECT", "OWN_UNIT", "PARENT_APPLICATION_IDS",
            "SCREEN_UNIT_ID", "EXPLICIT_BIOMARKER", "SCREEN_ABSTRACT", "ADMINISTERING_IC",
        ],
        low_memory=False,
    )
    c["cost"] = record_costs(c).to_numpy()
    scr = c[c["SCREEN_ABSTRACT"].astype(str).str.lower() == "true"]
    screened = scr.loc[scr["ADMINISTERING_IC"].astype(str).str.strip().isin(INSTITUTES), "SCREEN_UNIT_ID"]
    pool = c[c["SCREEN_UNIT_ID"].isin(set(screened))]  # units with a usable abstract
    core = pool["EXPLICIT_BIOMARKER"].astype(str).str.lower() == "true"
    bio = records[records["past_step0"]].set_index("unit_id")["weight"]
    est = pool[pool["SCREEN_UNIT_ID"].isin(bio.index)]
    est_usd = est["cost"] * est["SCREEN_UNIT_ID"].map(bio)
    # Unweighted share: per fiscal year, the share of sampled grants' dollars
    # graded as biomarker research, applied to that year's total dollars of the
    # screened grants (no institute-by-year weights).
    samp = pool[pool["SCREEN_UNIT_ID"].isin(set(records["unit_id"]))]
    is_bio = samp["SCREEN_UNIT_ID"].isin(bio.index)
    share = samp[is_bio].groupby("FY")["cost"].sum() / samp.groupby("FY")["cost"].sum()
    # One share for all years (no per-year or per-institute weighting): the share
    # of all sampled grants' dollars graded as biomarker research, and as
    # biomarker research or disease research without a biomarker component.
    upper_units = set(records.loc[records["step0"].isin([br.BIOMARKER, "disease_non_biomarker"]), "unit_id"])
    s_bio = samp.loc[is_bio, "cost"].sum() / samp["cost"].sum()
    s_upper = samp.loc[samp["SCREEN_UNIT_ID"].isin(upper_units), "cost"].sum() / samp["cost"].sum()
    return pd.DataFrame(
        {
            "llm_biomarker_share": share,
            "all_keyword": pool.groupby("FY")["cost"].sum(),
            "core_keyword": pool[core].groupby("FY")["cost"].sum(),
            "llm_biomarker": est_usd.groupby(est["FY"]).sum(),
        }
    ).fillna(0.0).rename_axis("FY").reset_index().assign(
        llm_biomarker_unweighted=lambda d: d["llm_biomarker_share"] * d["all_keyword"],
        llm_biomarker_flat=lambda d: s_bio * d["all_keyword"],
        llm_upper_flat=lambda d: s_upper * d["all_keyword"],
        share_biomarker=s_bio,
        share_upper=s_upper,
    )



def dollar_shares(records: pd.DataFrame) -> tuple[float, float]:
    """Unweighted shares of graded dollars: (biomarker research, biomarker
    research or disease research without a biomarker component). ``records``
    from either build_tables: counted rows with ``step0`` and ``dollars``."""
    r = records[records["counted"]]
    d = r["dollars"].fillna(0.0)
    bio = d[r["step0"] == br.BIOMARKER].sum() / d.sum()
    upper = d[r["step0"].isin([br.BIOMARKER, "disease_non_biomarker"])].sum() / d.sum()
    return float(bio), float(upper)


def ratio_share(records: pd.DataFrame) -> pd.DataFrame:
    """Per institute (``ic``): the share of graded dollars graded as biomarker
    research and its standard error.

    One row per grant (records summed): x = graded dollars, y = the part graded
    as biomarker research. The share sum(y)/sum(x) is the slope of a weighted
    least-squares fit of y on x (no intercept, weights 1/x), with
    heteroskedasticity-robust HC1 errors (statsmodels).
    """
    import statsmodels.api as sm

    r = records[records["counted"]].copy()
    r["x"] = r["dollars"].fillna(0.0)
    r["y"] = r["x"].where(r["step0"] == br.BIOMARKER, 0.0)
    g = r.groupby(["ic", "unit_id"])[["x", "y"]].sum().reset_index()
    g = g[g["x"] > 0]
    rows = []
    for ic, d in g.groupby("ic"):
        fit = sm.WLS(d["y"], d[["x"]], weights=1.0 / d["x"]).fit(cov_type="HC1")
        rows.append({"ic": ic, "share": float(fit.params["x"]), "var": float(fit.bse["x"]) ** 2, "n": len(d)})
    return pd.DataFrame(rows)


def ivw_combine(tables: dict[str, pd.DataFrame], method: str = "fixed") -> pd.DataFrame:
    """Per institute, the runs' shares combined with
    ``statsmodels.stats.meta_analysis.combine_effects`` (``method`` "fixed":
    inverse-variance weighting; "random": DerSimonian-Laird random effects).
    An institute graded by one run keeps that run's estimate."""
    from statsmodels.stats.meta_analysis import combine_effects

    long = pd.concat([t.assign(run=k) for k, t in tables.items()], ignore_index=True)
    rows = []
    for ic, d in long.groupby("ic"):
        if len(d) == 1:
            share, se = float(d["share"].iloc[0]), float(d["var"].iloc[0]) ** 0.5
        else:
            res = combine_effects(d["share"].to_numpy(), d["var"].to_numpy(), method_re="dl")
            share = float(res.mean_effect_fe if method == "fixed" else res.mean_effect_re)
            se = float(res.sd_eff_w_fe if method == "fixed" else res.sd_eff_w_re)
        row = {"ic": ic, "share": share, "se": se}
        for _, x in d.iterrows():
            row[f"share_{x['run']}"], row[f"n_{x['run']}"] = x["share"], x["n"]
        rows.append(row)
    return pd.DataFrame(rows)


# Explicit phrases searched in titles and abstracts (plurals and "end point" included).
SURROGATE_TEXT = r"surrogate (?:end ?points?|markers?|biomarkers?)"
# Years where NIH's keyword field (PROJECT_TERMS) cannot find surrogate-endpoint
# grants, checked against the raw ExPORTER project files for the 13 institutes:
# FY2004-2005 no record lists the term; FY2006 the field is empty; FY2013 and
# FY2018 it is filled for about a third of records. Those years rest mostly on
# the title/abstract search and are not comparable with the others.
KEYWORD_FIELD_GAP_YEARS = (2004, 2005, 2006, 2013, 2018)


def surrogate_census(root: Path, corpus: str = CORPUS) -> pd.DataFrame:
    """Corpus records of grants that mention a surrogate endpoint: NIH's keyword
    field (``MATCHED_TERMS`` has "surrogate endpoint", the curated match) or an
    explicit phrase in the record's title or abstract (``SURROGATE_TEXT``)."""
    c = pd.read_csv(
        Path(root) / corpus,
        usecols=["APPLICATION_ID", "FY", "ADMINISTERING_IC", "SCREEN_UNIT_ID", "SCREEN_ABSTRACT",
                 "MATCHED_TERMS", "ABSTRACT_TEXT", "PROJECT_TITLE", "TOTAL_COST",
                 "TOTAL_COST_SUB_PROJECT", "IS_SUBPROJECT", "OWN_UNIT", "PARENT_APPLICATION_IDS"],
        low_memory=False,
    )
    c["cost"] = record_costs(c).to_numpy()  # on the whole corpus, so sub-project dollars are not double counted
    text = (c["PROJECT_TITLE"].fillna("") + " " + c["ABSTRACT_TEXT"].fillna("")).str.lower()
    c["by_keyword"] = c["MATCHED_TERMS"].fillna("").str.contains("surrogate endpoint")
    c["by_text"] = text.str.contains(SURROGATE_TEXT)
    return c[c["by_keyword"] | c["by_text"]]


def surrogate_keyword_grants(root: Path, corpus: str = CORPUS) -> pd.DataFrame:
    """Per fiscal year, unique grants (screening units) in the surrogate census
    (``surrogate_census``); ``gap_year`` marks KEYWORD_FIELD_GAP_YEARS."""
    c = surrogate_census(root, corpus)
    years = range(2004, int(c["FY"].max()) + 1)
    out = pd.DataFrame(
        {
            "grants": c.groupby("FY")["SCREEN_UNIT_ID"].nunique(),
            "dollars": c.groupby("FY")["cost"].sum(),
        }
    ).reindex(years, fill_value=0)
    out = out.rename_axis("FY").reset_index()
    out["grants"] = out["grants"].astype(int)
    out["gap_year"] = out["FY"].isin(KEYWORD_FIELD_GAP_YEARS)
    out.attrs["grants_ever"] = int(c["SCREEN_UNIT_ID"].nunique())
    out.attrs["dollars_total"] = float(c["cost"].sum())
    return out


def ivw_spending(root: Path, combined: pd.DataFrame, corpus: str = CORPUS) -> pd.DataFrame:
    """Per fiscal year: dollars of core-term grants (lower bound) and the
    estimate for biomarker research, sum over institutes of the institute's
    combined share times its spending on screened grants that year."""
    c = pd.read_csv(
        Path(root) / corpus,
        usecols=[
            "APPLICATION_ID", "FY", "TOTAL_COST", "TOTAL_COST_SUB_PROJECT",
            "IS_SUBPROJECT", "OWN_UNIT", "PARENT_APPLICATION_IDS",
            "SCREEN_UNIT_ID", "EXPLICIT_BIOMARKER", "SCREEN_ABSTRACT", "ADMINISTERING_IC",
        ],
        low_memory=False,
    )
    c["cost"] = record_costs(c).to_numpy()
    scr = c[c["SCREEN_ABSTRACT"].astype(str).str.lower() == "true"]
    unit_ic = scr.set_index("SCREEN_UNIT_ID")["ADMINISTERING_IC"].astype(str).str.strip()
    unit_ic = unit_ic[unit_ic.isin(INSTITUTES)]
    unit_ic = unit_ic[~unit_ic.index.duplicated()]
    pool = c[c["SCREEN_UNIT_ID"].isin(unit_ic.index)].copy()
    pool["ic"] = pool["SCREEN_UNIT_ID"].map(unit_ic)
    core = pool["EXPLICIT_BIOMARKER"].astype(str).str.lower() == "true"
    by = pool.groupby(["FY", "ic"])["cost"].sum().rename("spend").reset_index()
    by = by.merge(combined[["ic", "share", "se"]], on="ic", how="left")
    by["est"] = by["spend"] * by["share"]
    by["est_var"] = (by["spend"] * by["se"]) ** 2
    y = by.groupby("FY")[["est", "est_var"]].sum()
    # Cumulative total: one share per institute in every year, so an
    # institute's error is shared across its years; institutes are independent.
    per_ic = by.groupby("ic").agg(spend=("spend", "sum"), se=("se", "first"))
    total_se = float(np.sqrt(((per_ic["spend"] * per_ic["se"]) ** 2).sum()))
    y["core_keyword"] = pool[core].groupby("FY")["cost"].sum()
    y = y.fillna(0.0).rename(columns={"est": "llm_biomarker_ivw"}).reset_index()
    y.attrs["total_se"] = total_se
    return y
