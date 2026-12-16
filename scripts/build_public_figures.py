"""Static PNGs of NIH biomarker report figures for the public project page.

Ports figures of ``analysis/biomarker_report.qmd`` (functions in
``scripts/biomarker_report.py``) to ``analysis/public-page/``: same tables,
weights, units, labels, colours and chart functions. What changes:

- titles name what a figure shows (the report's headlines state findings);
- each subtitle carries the n the report puts in its notes line, which a
  PNG does not have;
- the screening figures show the three Step 0 outcomes side by side without
  the report's "kept / screened out" wording, in grant-periods and in dollars;
- a code the grading run's rubric did not have yet (``NEW_CODES``) is left
  out of the figures, since the grader could not assign it.

Main figures 1-8 are, in reading order: intended use; intended use x
design; intended use x evidence; design x evidence; surrogate endpoint; and
intended use, design and evidence by institute. A1-A2 (appendix) are the
screening outcome in grant-periods and in dollars. Figure 1 is the
all-institutes column of the report's intended-use-by-institute table; A2 has
no report figure and is drawn from the report's ``dollar_table`` and
``stacked_bars``. Writes one PNG per figure (2x), ``figures.csv`` (the numbers drawn, from
each chart's data) and ``figures.json`` (titles, subtitles, n).

Usage::

    .venv/bin/python scripts/build_public_figures.py [--run astra_pilot]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from scripts import biomarker_report as br  # noqa: E402
from scripts import grading_report as gr  # noqa: E402

OUT = REPO / "analysis" / "public-page"
# Dimension 1 codes added to RUBRIC.md after the December 4 pilot was graded.
NEW_CODES = {"biomarker_undecided"}
# Public name of Dimension 3 (Manjari, 2026-12-16); its level names are unchanged.
D3_NAME = "biomarker alignment of research design"


def retitle(chart, title: str, subtitle: str, width_chars: int = 110):
    """The same chart under a new headline and subtitle (same title style)."""
    t = chart.title
    t.text = br._wrap(title, int(width_chars * 0.66))
    t.subtitle = br._wrap(subtitle, width_chars)
    chart.title = t
    return chart


def drawn(chart) -> pd.DataFrame:
    """The rows of the chart's first layer: the numbers it draws."""
    spec = chart.to_dict()
    layer = spec["layer"][0]
    name = layer.get("data", spec.get("data", {}))["name"]
    return pd.DataFrame(spec["datasets"][name])


def keyword_figures(root: Path, sc, pal: dict) -> list[dict]:
    """K1-K3: grading_report.qmd charts C1, C2 and C5 on core-term grants only.

    The tables come from biomarker-screening's ``analyze`` functions
    (``grading_report.funding_tables``) run on the grants that matched a core
    term (EXPLICIT_BIOMARKER), and are drawn with the C1, C2 and C5 plot
    functions; nothing from the expanded term set is shown.
    """
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MultipleLocator

    df = sc.utils.load_dataset(root / "data/nih_biomarker_unified_2004-2024.csv")
    core = df[df["EXPLICIT_BIOMARKER"]]
    T = gr.funding_tables(core, sc.analyze)
    span = f"FY{int(core['FY'].min())}–{int(core['FY'].max())}"
    n_ic = core["ADMINISTERING_IC"].nunique()
    cover = (
        f"{len(core):,} grant records (award-years and sub-projects) that matched a core biomarker "
        f"keyword term, all {n_ic} administering institutes and agencies in NIH ExPORTER, {span}; total cost "
        f"{gr.billions(core['TOTAL_COST'].sum())}, nominal dollars. Keyword matching only; not graded."
    )
    c2 = T["C2"].copy()
    # institutes outside the 12 pilot ones have no short label in charts.py
    plain = c2["label"] == c2["ADMINISTERING_IC"]
    c2.loc[plain, "label"] = c2.loc[plain, "IC_NAME"].str.title()
    specs = [
        (
            "K1_core_funding_per_year",
            gr.plot_core_expanded_by_year(T["C1"], pal, core_only=True),
            "Funding per fiscal year, grants matching core biomarker keyword terms",
            cover,
            T["C1"][["FY", "core_funding", "core_count"]],
        ),
        (
            "K2_core_funding_by_institute",
            gr.plot_top_institutes(c2, pal, core_only=True),
            f"Funding by institute, grants matching core biomarker keyword terms ({len(c2)} largest institutes)",
            cover,
            c2[["ADMINISTERING_IC", "label", "core_funding", "core_count"]],
        ),
        (
            "K3_core_terms_clinical_research",
            gr.plot_terms_clinical_research(T["C5"], pal, ""),
            "Funding by core keyword term, clinical and research grants",
            f"A grant counts once for every core term it matched, so bars overlap; terms below "
            f"{gr.billions(sc.analyze.FUNDING_THRESHOLD, 0)} in total are grouped as Other. Clinical: "
            f"NIH_SPENDING_CATS contains a clinical category. {cover}",
            gr.term_table(T["C5"]),
        ),
    ]
    out = []
    for fid, fig, title, subtitle, data in specs:
        ax = fig.axes[0]
        ax.set_title("", loc="left")
        if fid.startswith("K2"):  # whole-billion ticks (the axis prints $nB)
            ax.xaxis.set_major_locator(MultipleLocator(5e9))
        head = br._wrap(title, 70)
        sub = br._wrap(subtitle, 105)
        h = fig.get_figheight()
        top = 0.12 + len(head) * 0.25 + len(sub) * 0.16 + 0.15  # header, inches
        fig.set_figheight(h + top)
        fig.tight_layout(rect=(0, 0, 1, h / (h + top)))
        y = 1 - 0.12 / (h + top)
        fig.text(
            0.01,
            y,
            "\n".join(head),
            ha="left",
            va="top",
            fontsize=13,
            weight="bold",
            color=br.INK,
        )
        y -= len(head) * 0.25 / (h + top)
        fig.text(
            0.01,
            y,
            "\n".join(sub),
            ha="left",
            va="top",
            fontsize=8.5,
            color=br.INK_SOFT,
            linespacing=1.3,
        )
        fig.savefig(OUT / f"{fid}.png", dpi=200)
        plt.close(fig)
        d = data.copy()
        d.insert(0, "figure", fid)
        out.append(
            {
                "figure": fid,
                "file": f"{fid}.png",
                "title": title,
                "subtitle": subtitle,
                "n": len(core),
                "n_text": f"{len(core):,} core-term grant records",
                "source": "grading_report.qmd chart "
                + {"K1": "C1", "K2": "C2", "K3": "C5"}[fid[:2]]
                + ", core-term grants only (core_only)",
                "data": d,
            }
        )
    return out


def main(run: str) -> None:
    import os

    os.chdir(REPO)  # inspect_task reads data/RUBRIC.md relative to the repo root
    root = gr.data_root(REPO)
    sc = gr.load_screening()
    pal = gr.palette(sc.charts)
    ramp = sc.charts.SEQUENTIAL_BLUE

    order = br.rubric_order()
    order[1] = [c for c in order[1] if c not in NEW_CODES]
    T = br.build_tables(root, run, sc)
    R, G = T["records"], T["grant_periods"]
    P = G[G["past_step0"]]
    inst = [i for i in pal["institutes"] if i in set(G["institute"])]
    inst_labels = {
        sc.charts.IC_CODE_TO_NAME[c]: sc.charts.IC_LABELS[c]
        for c in sc.charts.PILOT_ICS
    }
    cat = {c: pal[c] for c in ("Clinical", "Research")}
    figs = {
        f["id"]: f
        for f in br.build_figures(T, order, inst, inst_labels, cat, pal["core"], ramp)
    }

    k = len(inst)
    span = f"FY{int(R['fy'].min())}–{int(R['fy'].max())}"
    n_all, n_bio = G["unit"].nunique(), P["unit"].nunique()
    unit = (
        f"A grant-period is a grant (or a sub-project of a multi-component grant) in one "
        f"{br.BIN_YEARS}-fiscal-year period. Weighted estimates from a graded sample, {k} NIH institutes, {span}."
    )
    step0_colors = {
        br.BIOMARKER: ramp[-2],
        "disease_non_biomarker": ramp[2],
        "not_applicable": ramp[0],
    }
    rows_full = {**inst_labels, br.POOLED: br.POOLED}
    funnel = br.screening_funnel(T).set_index("stage")
    stage = {code: funnel.loc[s] for code, s in br.FUNNEL_STAGES.items()}
    sur = br.surrogate_summary(T)
    out: list[dict] = []

    def save(fid, chart, title, subtitle, n, n_text, source, width_chars=110):
        chart = retitle(chart, title, subtitle, width_chars)
        br.chart_png(chart, OUT / f"{fid}.png")
        data = drawn(chart)
        if "usd" in data and not data["usd"].any():  # share figures: no dollars
            data = data.drop(columns="usd")
        data.insert(0, "figure", fid)
        out.append(
            {
                "figure": fid,
                "file": f"{fid}.png",
                "title": title,
                "subtitle": subtitle,
                "n": n,
                "n_text": n_text,
                "source": source,
                "data": data,
            }
        )

    # A1. Step 0 outcome, share of grant-periods (report: step0_by_institute) --
    f = figs["step0_by_institute"]
    pooled = {c: stage[c]["share"] for c in br.STEP0_ORDER}
    save(
        "A1_screening_grant_periods",
        f["chart"],
        "Screening outcome of keyword-matched grant-periods, by institute",
        f"Share of the {n_all:,} graded grant-periods in each outcome. All {k} institutes: "
        + ", ".join(
            f"{br.label(c).lower()} {br.pct(v)} ({stage[c]['n']:,} graded)"
            for c, v in pooled.items()
        )
        + ". A grant-period whose records carry different outcomes is split equally between them. "
        + unit,
        n_all,
        f"{n_all:,} graded grant-periods",
        "report figure step0_by_institute (biomarker_report.build_figures), retitled",
    )

    # A2. Step 0 outcome, share of dollars (new: dollar_table + stacked_bars) ---
    C = R[R["counted"]]
    parts = [
        br.dollar_table(C, "step0", br.STEP0_ORDER).rename(
            columns={"group": "institute"}
        ),
        br.dollar_table(C, "step0", br.STEP0_ORDER, by="institute", by_order=inst),
    ]
    parts[0]["institute"] = br.POOLED
    t = pd.concat(parts, ignore_index=True)
    t["share"] = t["usd_share"].where(~t["small"])
    total = float(C["weight"].mul(C["dollars"].fillna(0)).sum())
    n_rec = int((C["dollars"].fillna(0) > 0).sum())
    chart = br.stacked_bars(
        t,
        "institute",
        rows_full,
        "step0",
        step0_colors,
        {br.BIOMARKER},
        "",
        "",
    )
    save(
        "A2_screening_dollars",
        chart,
        "Screening outcome of keyword-matched grants, share of dollars, by institute",
        f"Share of estimated dollars (nominal) awarded to keyword-matched grants of {k} NIH institutes, {span}, "
        f"from {n_rec:,} graded award-years. All {k} institutes, of {br.usd(total)}: "
        + ", ".join(
            f"{br.label(c).lower()} {br.usd(stage[c]['usd'])} ({br.pct(stage[c]['usd_share'])})"
            for c in br.STEP0_ORDER
        )
        + ". Unit: the award-year; an award-year's dollars follow the grade of its own abstract.",
        n_rec,
        f"{n_rec:,} graded award-years",
        "new: biomarker_report.dollar_table + stacked_bars (the report gives these dollars only in its screening table)",
    )

    base = f"{n_bio:,} grant-periods graded as biomarker research. {unit}"
    rows_note = (
        "Last column: graded grant-periods in the row; rows with fewer than "
        f"{br.MIN_DENOM} are not shown as shares."
    )
    d3_note = (
        f"{D3_NAME[0].upper()}{D3_NAME[1:]} (Dimension 3): levels run weak to strong, left to right "
        f"(“{br.label(br.DIM3_UNRANKED[0])}” is not ranked)."
    )
    d1 = br.dim1_use_codes(order)
    f1 = br.family_order(d1, br.code_families(d1))

    # 1. Intended use, all institutes (report: dim1_by_institute, pooled column)
    t = br.share_table(P, "dim1_family", f1, by="institute", by_order=inst, pooled=True)
    t = t[t["institute"] == br.POOLED]
    chart = br.heat_table(
        t,
        "dim1_family",
        f1,
        "institute",
        [br.POOLED],
        "",
        "",
        ramp,
        col_labels={br.POOLED: f"All {k} institutes"},
        cell=(150, 28),
    )
    save(
        "1_intended_use",
        chart,
        "Intended biomarker use of biomarker-research grant-periods",
        f"Share of biomarker-research grant-periods with each intended use (sums to 100%); darker = larger "
        f"share. {base}",
        n_bio,
        f"{n_bio:,} biomarker-research grant-periods",
        "report figure dim1_by_institute, its all-institutes column only",
        width_chars=70,
    )

    # 2-4. Contrasts (report: dim1_by_dim2, dim1_by_dim3, dim2_by_dim3) --------
    contrasts = [
        (
            "2_intended_use_by_design",
            "dim1_by_dim2",
            "Research design within each intended biomarker use",
            "Each row is the biomarker-research grant-periods with one intended use and sums to 100%; darker = "
            f"larger share. {rows_note}",
        ),
        (
            "3_intended_use_by_evidence",
            "dim1_by_dim3",
            f"{D3_NAME[0].upper()}{D3_NAME[1:]} within each intended biomarker use",
            "Each row is the biomarker-research grant-periods with one intended use and sums to 100%; darker = "
            f"larger share. {d3_note} {rows_note}",
        ),
        (
            "4_design_by_evidence",
            "dim2_by_dim3",
            f"{D3_NAME[0].upper()}{D3_NAME[1:]}, by research design",
            "Each row is the biomarker-research grant-periods with one research design and sums to 100%; "
            f"darker = larger share. {d3_note} {rows_note}",
        ),
    ]
    for fid, rid, title, sub in contrasts:
        save(
            fid,
            figs[rid]["chart"],
            title,
            f"{sub} {base}",
            n_bio,
            f"{n_bio:,} biomarker-research grant-periods (row n in the figure)",
            f"report figure {rid}, retitled",
        )

    # 5. Surrogate endpoint (report: dim1_dollars + surrogate_summary) ---------
    f = figs["dim1_dollars"]
    rb = R[R["past_step0"]]
    n_rec_bio = int((rb["dollars"].fillna(0) > 0).sum())
    save(
        "5_surrogate_endpoint",
        f["chart"],
        "Estimated dollars by intended biomarker use, with the surrogate endpoint count",
        f"{br.label('surrogate_endpoint')}: {sur['units_n']} of {sur['units_of']:,} graded biomarker-research "
        f"grant-periods ({sur['grants_n']} grants; weighted share {sur['share']:.2%}); "
        f"{sur['award_years_n']} graded award-years, estimated {br.usd(sur['usd'])} of {br.usd(sur['usd_of'])} "
        f"({sur['usd_share']:.2%}). Bars: estimated dollars (nominal) awarded to biomarker-research "
        f"grants, from {n_rec_bio:,} graded award-years, {k} NIH institutes, {span}; an amount resting on fewer "
        f"than {br.MIN_DENOM} graded award-years is shown only for surrogate endpoint.",
        sur["units_of"],
        f"{sur['units_n']} of {sur['units_of']:,} biomarker-research grant-periods; {sur['award_years_n']} award-years",
        "report figure dim1_dollars, retitled; subtitle numbers from biomarker_report.surrogate_summary",
    )

    # 6-8. By institute (report: dim1/dim2/dim3_by_institute) ------------------
    n_inst = P.groupby("institute")["unit"].nunique().reindex(inst).map("{:,}".format)
    inst_n = ", ".join(f"{i} {n}" for i, n in n_inst.items())
    by_inst = [
        ("6_intended_use_by_institute", "dim1_by_institute", "Intended biomarker use"),
        ("7_design_by_institute", "dim2_by_institute", "Research design"),
        (
            "8_evidence_by_institute",
            "dim3_by_institute",
            f"{D3_NAME[0].upper()}{D3_NAME[1:]}",
        ),
    ]
    for fid, rid, what in by_inst:
        extra = f" {d3_note}" if rid.startswith("dim3") else ""
        save(
            fid,
            figs[rid]["chart"],
            f"{what}, biomarker-research grant-periods by institute",
            "Each column is one institute's biomarker-research grant-periods and sums to 100%; darker = larger "
            f"share.{extra} Graded grant-periods per institute: {inst_n}. {base}",
            n_bio,
            f"{n_bio:,} biomarker-research grant-periods (per-institute n in the subtitle)",
            f"report figure {rid}, retitled",
        )

    out.extend(keyword_figures(root, sc, pal))

    data = pd.concat([o.pop("data") for o in out], ignore_index=True)
    keepcols = [
        c
        for c in [
            "figure",
            "row",
            "r",
            "c",
            "seg",
            "institute",
            "step0",
            "code",
            "dim1_family",
            "dim2_primary",
            "dim3_code",
            "share",
            "usd",
            "usd_share",
            "usd_shown",
            "n",
            "n_denom",
            "few",
            "small",
            "FY",
            "ADMINISTERING_IC",
            "label",
            "core_funding",
            "core_count",
            "term",
            "Clinical grants",
            "Clinical funding",
            "Research grants",
            "Research funding",
            "Total funding",
            "Clinical share of funding",
        ]
        if c in data
    ]
    data[keepcols].to_csv(OUT / "figures.csv", index=False)
    (OUT / "figures.json").write_text(
        json.dumps({"run": run, "figures": out}, indent=2, ensure_ascii=False) + "\n"
    )
    for o in out:
        print(o["file"], "|", o["n_text"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--run", default="astra_pilot", help="key in grading_report.RUNS")
    OUT.mkdir(parents=True, exist_ok=True)
    main(ap.parse_args().run)
