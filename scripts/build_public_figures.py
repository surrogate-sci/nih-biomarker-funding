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

Figures with no report equivalent are built from the report's own
``share_table`` / ``dollar_table`` and chart functions (see ``FIGURES``).
Writes one PNG per figure (2x), ``figures.csv`` (the numbers drawn, from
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

    # 1a. Step 0 outcome, share of grant-periods (report: step0_by_institute) --
    f = figs["step0_by_institute"]
    pooled = {c: stage[c]["share"] for c in br.STEP0_ORDER}
    save(
        "1a_screening_grant_periods",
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

    # 1b. Step 0 outcome, share of dollars (new: dollar_table + stacked_bars) ---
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
        "1b_screening_dollars",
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

    # 2. Intended use (report: dim1_by_institute) -----------------------------
    f = figs["dim1_by_institute"]
    save(
        "2_intended_use",
        f["chart"],
        "Intended biomarker use of biomarker-research grant-periods, by institute",
        f"Each column is one institute's biomarker-research grant-periods and sums to 100%; darker = larger share. "
        f"{n_bio:,} grant-periods graded as biomarker research. {unit}",
        n_bio,
        f"{n_bio:,} biomarker-research grant-periods",
        "report figure dim1_by_institute, retitled",
    )

    # 3. Design x evidence (report: dim2_by_dim3) ------------------------------
    f = figs["dim2_by_dim3"]
    save(
        "3_design_by_evidence",
        f["chart"],
        "Evidence strength for biomarker validity within each research design",
        f"Each row is the biomarker-research grant-periods with one research design and sums to 100%; evidence "
        f"strength runs weak to strong, left to right (“{br.label(br.DIM3_UNRANKED[0])}” is not ranked). "
        f"Last column: graded grant-periods in the row; rows with fewer than {br.MIN_DENOM} are not shown as shares. "
        f"{n_bio:,} grant-periods graded as biomarker research. {unit}",
        n_bio,
        f"{n_bio:,} biomarker-research grant-periods (row n in the figure)",
        "report figure dim2_by_dim3, retitled",
    )

    # 4. Surrogate endpoint (report: dim1_dollars + surrogate_summary) ---------
    f = figs["dim1_dollars"]
    rb = R[R["past_step0"]]
    n_rec_bio = int((rb["dollars"].fillna(0) > 0).sum())
    save(
        "4_surrogate_endpoint",
        f["chart"],
        "Estimated dollars by intended biomarker use, with the surrogate endpoint count",
        f"{br.label('surrogate_endpoint')}: {sur['units_n']} of {sur['units_of']:,} graded biomarker-research "
        f"grant-periods ({sur['grants_n']} grants; weighted share {sur['share']:.2%}); "
        f"{sur['award_years_n']} graded award-years, estimated {br.usd(sur['usd'])} of {br.usd(sur['usd_of'])} "
        f"({sur['usd_share']:.2%}). Bars: estimated dollars (nominal) awarded to biomarker-research "
        f"grants, from {n_rec_bio:,} graded award-years, {k} NIH institutes, {span}; an amount resting on fewer than {br.MIN_DENOM} graded award-years "
        "is shown only for surrogate endpoint.",
        sur["units_of"],
        f"{sur['units_n']} of {sur['units_of']:,} biomarker-research grant-periods; {sur['award_years_n']} award-years",
        "report figure dim1_dollars, retitled; subtitle numbers from biomarker_report.surrogate_summary",
    )

    # 5. Causal preclinical and RCT by institute (new: rows of two report tables)
    d3 = br.share_table(
        P, "dim3_code", br.dim3_order(order), by="institute", by_order=inst, pooled=True
    )
    d2 = br.share_table(
        P, "dim2_primary", order[2], by="institute", by_order=inst, pooled=True
    )
    keep = {"causal_preclinical": d3, "experimental_rct": d2}
    t = pd.concat(
        [
            x[x[c] == code].rename(columns={c: "code"})
            for code, x in keep.items()
            for c in [x.columns[1]]
        ],
        ignore_index=True,
    )
    n_inst = d3.drop_duplicates("institute").set_index("institute")["n_denom"]
    cols = {
        i: f"{'All ' + str(k) if i == br.POOLED else i} | n={n_inst[i]:,}"
        for i in [br.POOLED, *inst]
    }
    rows = {
        "causal_preclinical": "Evidence: causal, preclinical",
        "experimental_rct": "Design: randomized controlled trial",
    }
    chart = br.heat_table(
        t,
        "code",
        list(keep),
        "institute",
        [br.POOLED, *inst],
        "",
        "",
        ramp,
        col_labels=cols,
        row_labels=rows,
        cell=(50, 34),
        bold_col=br.POOLED,
    )
    save(
        "5_preclinical_rct_by_institute",
        chart,
        "Share of biomarker-research grant-periods graded “causal, preclinical” evidence and “randomized controlled trial” design, by institute",
        "Top row: share with evidence strength “causal, preclinical” (Dimension 3). Bottom row: share with research "
        "design “experimental: randomized controlled trial” (Dimension 2). The two rows come from different "
        f"dimensions and do not add up. n = graded biomarker-research grant-periods per institute ({n_bio:,} in all). {unit}",
        n_bio,
        f"{n_bio:,} biomarker-research grant-periods (per-institute n in the column labels)",
        "new: rows of the report's share_table for dim3_by_institute and appendix_dim2_codes, drawn with heat_table",
        width_chars=118,
    )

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
