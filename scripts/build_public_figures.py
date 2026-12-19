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
import textwrap
import re
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from scripts import biomarker_report as br  # noqa: E402
from scripts import grading_report as gr  # noqa: E402
from scripts import unit_sample_tables as ut  # noqa: E402

OUT = REPO / "analysis" / "public-page"
# Dimension 1 codes added to RUBRIC.md after the December 4 pilot was graded.
NEW_CODES = {"biomarker_undecided"}
# Public name of Dimension 3 (Manjari, 2026-12-16); its level names are unchanged.
D3_NAME = "biomarker alignment of research design"
# unit_sample runs (one grade per grant): figures repeated by S1 / S2
DUPLICATES = {"1_intended_use", "3_intended_use_by_evidence"}
# unit_sample runs: left off the page (evidence within design mostly restates the rubric)
OMIT_UNIT = {"4_design_by_evidence"}


# Surrogate Science brand palette (surrogate-sci/science-pub-template colors.css:
# paper #F5F0E2, teal #235F66, orange #F28A1C, amber #FFB83E, charcoal #30332F).
# Evidence levels, weak -> strong, warm to cool: a darker orange (the brand orange
# sits too close to amber, normal-vision dE 11) and a lighter teal step;
# validate_palette.js: CVD and normal-vision separation PASS; the brand teal's low
# chroma and amber's lightness are kept, with values printed on every segment.
BRAND_TEAL, BRAND_AMBER, BRAND_GREY = "#235F66", "#FFB83E", "#A9AAA6"
BRAND_EVIDENCE = {
    "correlational": "#C8640A",
    "experimental_weak": BRAND_AMBER,
    "causal_preclinical": "#5E9CA3",
    "causal_clinical": BRAND_TEAL,
    "methods_for_causal": BRAND_GREY,
}
BRAND_EVIDENCE_DARK = {"correlational", "causal_clinical"}
# Step 0 outcomes read from ramp[0] (not applicable), ramp[2] (disease) and
# ramp[-2] (biomarker research) in build_figures and main.
BRAND_RAMP = [BRAND_GREY, "#F2D9A6", BRAND_AMBER, BRAND_TEAL, "#173F44"]


def brand_colors(pal: dict) -> dict:
    """Use the brand palette for every figure of a unit_sample run."""
    global ALIGNMENT_COLORS
    br.LABELS.update(PLAIN_ALIGNMENT)  # same evidence-level names in every figure
    br.EVIDENCE_COLORS = BRAND_EVIDENCE
    br.EVIDENCE_DARK = BRAND_EVIDENCE_DARK
    ALIGNMENT_COLORS = {k: v for k, v in BRAND_EVIDENCE.items() if k != "methods_for_causal"}
    return {**pal, "core": BRAND_TEAL, "other": BRAND_GREY}


def plain_family_labels() -> None:
    """Plain names for the rubric's code families (no '(3 codes)' suffix), the
    same names S1 uses, so every figure names a use the same way."""
    br.LABELS.update(PLAIN_USE)
    br.LABELS.update({"observational_*": "Observational", "experimental_*": "Experimental"})


# unit_sample runs: short titles in one pattern (what is shown, then "by" what)
UNIT_TITLES = {
    "A1_screening_grant_periods": "Share of grants graded as biomarker research, by institute",
    "A2_screening_dollars": "Share of dollars graded as biomarker research, by institute",
    "4_design_by_evidence": "Strength of biomarker evidence, by research design",
    "6_intended_use_by_institute": "What biomarker research grants are for, by institute",
    "8_evidence_by_institute": "Strength of biomarker evidence, by institute",
}


def spending_figure(y: pd.DataFrame) -> dict:
    """S0: cumulative nominal dollars, FY2004 on, 13 institutes. Lower bound:
    grants matching a core biomarker term. LLM grading: per institute, Luna's and
    Astra's shares of graded dollars combined by inverse variance, times the
    institute's spending on screened grants each year. The screened pool itself
    (a retrieval set from the expanded keyword terms) is never drawn or cited."""
    import matplotlib.pyplot as plt

    series = [
        ("llm_biomarker_ivw", "Biomarker research\n(LLM grading)", BRAND_TEAL),
        ("core_keyword", "Biomarker research\n(explicit keywords, lower)", "#C8640A"),
    ]
    cum = y.set_index("FY")[[c for c, _, _ in series]].cumsum() / 1e9
    fig, ax = plt.subplots(figsize=(10, 6.2))
    for col, name, color in series:
        v = cum[col]
        ax.plot(cum.index, v, color=color, linewidth=2.6)
        ax.text(cum.index[-1] + 0.4, v.iloc[-1], f"{name}\n${v.iloc[-1]:.0f}B",
                va="center", ha="left", fontsize=11, color=br.INK)
    ax.set_xlim(cum.index.min() - 0.3, cum.index.max() + 0.3)
    ax.set_ylim(0, None)
    ax.yaxis.set_major_formatter(lambda v, _: f"${v:.0f}B")
    ax.yaxis.grid(True, color="#E4E1D8", linewidth=0.8)
    ax.xaxis.grid(False)
    ax.set_xticks(range(int(cum.index.min()), int(cum.index.max()) + 1, 4))
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.tick_params(colors=br.INK_SOFT, labelsize=11, length=0)
    title = "Cumulative NIH spending on biomarker research since 2004"
    ax.set_title(title, loc="left", fontsize=13, fontweight="bold", color=br.INK, pad=12)
    fig.subplots_adjust(left=0.08, right=0.62, top=0.9, bottom=0.08)
    fig.savefig(OUT / "S0_spending_by_year.png", dpi=240)
    plt.close(fig)
    tot = cum.iloc[-1].round(1)
    se = y.attrs["total_se"] / 1e9
    comb = y.attrs["combined"]
    data = y.drop(columns="est_var").assign(figure="S0_spending_by_year")
    return {
        "figure": "S0_spending_by_year",
        "file": "S0_spending_by_year.png",
        "title": title,
        "subtitle": (
            f"Nominal dollars, FY{int(y['FY'].min())}–{int(y['FY'].max())}, 13 NIH institutes (the 12 pilot institutes and NIEHS). "
            f"Lower bound: grants matching a core biomarker term, ${tot['core_keyword']}B. Graded as biomarker research: "
            f"${tot['llm_biomarker_ivw']}B (95% interval ${tot['llm_biomarker_ivw'] - 1.96 * se:.0f}–"
            f"${tot['llm_biomarker_ivw'] + 1.96 * se:.0f}B). For each institute, Luna's and Astra's shares of graded dollars "
            f"are combined by inverse-variance weighting ({comb['share'].min():.0%}–{comb['share'].max():.0%} across institutes; "
            "NIEHS from Luna only) and applied to that institute's spending on the screened grants each year."
        ),
        "n": int(len(y)),
        "n_text": f"every core-term grant (lower bound); {y.attrs['n_graded']:,} graded grants (shares)",
        "source": "unit_sample_tables.spending_by_year",
        "data": data,
    }



def surrogate_keyword_figure(y: pd.DataFrame) -> dict:
    """Two panels sharing the year axis: unique grants per fiscal year mentioning a
    surrogate endpoint (NIH keyword field or explicit title/abstract phrase), and
    those grants' nominal dollars that year. Keyword counts only, no grading.
    Years where the keyword field cannot find them are drawn hollow."""
    import matplotlib.pyplot as plt

    d = y.set_index("FY")
    d["dollars_m"] = d["dollars"] / 1e6
    full, gap = d[~d["gap_year"]], d[d["gap_year"]]
    fig, axes = plt.subplots(2, 1, figsize=(10, 8.4), sharex=True)
    for ax, col, label, fmt in (
        (axes[0], "grants", "Grants", lambda v: f"{v:.0f}"),
        (axes[1], "dollars_m", "Dollars", lambda v: f"${v:.0f}M"),
    ):
        ax.plot(d.index, d[col], color=BRAND_TEAL, linewidth=2.2, zorder=1)
        ax.scatter(full.index, full[col], s=36, color=BRAND_TEAL, zorder=2)
        ax.scatter(gap.index, gap[col], s=36, facecolor="white", edgecolor=BRAND_TEAL, linewidth=1.6, zorder=2)
        last = d[col].iloc[-1]
        ax.text(d.index[-1] + 0.4, last, f"{fmt(last)}\nin {d.index[-1]}", va="center", ha="left", fontsize=11, color=br.INK)
        ax.set_ylim(0, None)
        ax.yaxis.set_major_formatter(lambda v, _, f=fmt: f(v))
        ax.yaxis.grid(True, color="#E4E1D8", linewidth=0.8)
        ax.xaxis.grid(False)
        ax.set_axisbelow(True)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.tick_params(colors=br.INK_SOFT, labelsize=11, length=0)
        ax.set_title(label, loc="left", fontsize=11, color=br.INK_SOFT, pad=6)
    axes[1].set_xlim(d.index.min() - 0.3, d.index.max() + 0.3)
    axes[1].set_xticks(range(int(d.index.min()), int(d.index.max()) + 1, 4))
    title = "Grants mentioning a surrogate endpoint, per year"
    fig.suptitle(title, x=0.08, ha="left", fontsize=13, fontweight="bold", color=br.INK)
    fig.subplots_adjust(left=0.1, right=0.8, top=0.9, bottom=0.06, hspace=0.25)
    fig.savefig(OUT / "S3_surrogate_keyword_grants.png", dpi=240)
    plt.close(fig)
    f = full["grants"]
    gaps = ", ".join(str(v) for v in gap.index)
    return {
        "figure": "S3_surrogate_keyword_grants",
        "file": "S3_surrogate_keyword_grants.png",
        "title": title,
        "subtitle": (
            f"Unique grants each fiscal year and their nominal dollars that year, FY{int(d.index.min())}–{int(d.index.max())}, "
            "13 NIH institutes, found by keywords alone (no grading): NIH's keyword field lists surrogate endpoint, or "
            "the title or abstract says \"surrogate endpoint\", \"surrogate marker\" or \"surrogate biomarker\". "
            f"{y.attrs['grants_ever']} distinct grants and ${y.attrs['dollars_total'] / 1e9:.1f}B over all years; "
            f"{f.min()}–{f.max()} grants a year where NIH's keyword field is complete. A lower bound: biomarker research "
            "that has a surrogate use in mind without using these words is not counted. "
            f"Hollow points ({gaps}): NIH's keyword field is empty, mostly empty, or lacks the term, so those years rest "
            "mostly on the abstract search and run lower."
        ),
        "n": int(y.attrs["grants_ever"]),
        "n_text": f"{y.attrs['grants_ever']} distinct grants",
        "source": "unit_sample_tables.surrogate_keyword_grants",
        "data": y.assign(figure="S3_surrogate_keyword_grants"),
    }


def use_by_institute_bars(
    P: pd.DataFrame, inst_labels: dict, min_share: float = 0.05, unit_name: str = "grants"
) -> dict:
    """Figure 6 for unit_sample runs: one strip of columns, one per intended use
    (uses with at least ``min_share`` overall, most common first); rows are all
    institutes then the 12 largest, named once on the left. One hue; the highest
    institute in each column is darker; a hairline marks the all-institutes share;
    numbers only on the all-institutes bar and the highest bar."""
    import matplotlib.pyplot as plt

    g = P.assign(use=P["dim1_family"].map(lambda f: PLAIN_USE.get(f, f)))
    g = g[g["use"].isin(PLAIN_USE.values())]
    tot = P.groupby("institute")["weight"].sum()
    by = g.groupby(["use", "institute"])["weight"].sum().div(tot, level="institute").unstack(fill_value=0)
    insts = [c for c in inst_labels if c in by.columns]
    pooled = g.groupby("use")["weight"].sum() / P["weight"].sum()
    uses = [u for u in pooled.sort_values(ascending=False).index if pooled[u] >= min_share]
    left_out = [u for u in pooled.sort_values(ascending=False).index if pooled[u] < min_share]
    ypos = [0, *[k + 1.6 for k in range(1, len(insts) + 1)]]
    names = [br.POOLED, *[inst_labels[c] for c in insts]]
    xmax = max(by.loc[uses].max().max(), pooled[uses].max())
    fig, axes = plt.subplots(1, len(uses), figsize=(16, 6.2), sharey=True, sharex=True)
    for ax, use in zip(axes, uses):
        v = by.loc[use, insts]
        top = v.idxmax()
        ax.barh(ypos[0], pooled[use], color=BRAND_TEAL, height=0.8)
        ax.barh(ypos[1:], v.to_numpy(), height=0.8,
                color=["#3E7F86" if c == top else "#A9C7CA" for c in insts])
        ax.text(pooled[use] + xmax * 0.03, ypos[0], f"{pooled[use]:.0%}", va="center",
                fontsize=10, fontweight="bold", color=br.INK)
        ax.text(v[top] + xmax * 0.03, ypos[1 + insts.index(top)], f"{v[top]:.0%}", va="center",
                fontsize=10, color=br.INK)
        ax.set_title("\n".join(textwrap.wrap(use, 14, break_long_words=False)), loc="left", fontsize=11.5,
                     fontweight="bold", color=br.INK)
        ax.grid(False)
        ax.set_xlim(0, xmax * 1.35)
        ax.set_xticks([])
        for side in ("top", "right", "bottom", "left"):
            ax.spines[side].set_visible(False)
        ax.tick_params(length=0)
    axes[0].set_yticks(ypos, names, fontsize=11, color=br.INK)
    axes[0].get_yticklabels()[0].set_fontweight("bold")
    axes[0].invert_yaxis()
    title = "What biomarker research grants are for, by institute"
    fig.suptitle(title, x=0.01, ha="left", fontsize=14, fontweight="bold", color=br.INK)
    fig.tight_layout(rect=(0, 0, 1, 0.93), w_pad=0.6)
    fig.savefig(OUT / "6_intended_use_by_institute.png", dpi=220)
    plt.close(fig)
    data = by.stack().rename("share").reset_index().assign(figure="6_intended_use_by_institute")
    return {
        "figure": "6_intended_use_by_institute",
        "file": "6_intended_use_by_institute.png",
        "title": title,
        "subtitle": (
            "Share of each institute's biomarker-research grants with each intended use, for each "
            "institute; the top bar is all of them together, the darker bar the highest institute. "
            f"Uses under {min_share:.0%} overall are not drawn: {', '.join(left_out)}."
        ),
        "n": int(P["unit"].nunique()),
        "n_text": f"{P['unit'].nunique():,} biomarker-research {unit_name}",
        "source": "use_by_institute_bars (weighted shares)",
        "data": data,
    }


def no_pool(text: str) -> str:
    """Drop the screened pool's total and 'keyword-matched' wording: the pool came
    from the expanded keyword terms, a retrieval step only, never cited."""
    text = re.sub(r"(All (?:\d+ )?institutes), of \$[0-9.,]+B: ", r"\1: ", text)
    return text.replace("keyword-matched grants", "screened grants")


def unit_words(text: str) -> str:
    """Grant-period wording -> grant wording, for runs graded once per grant.

    Also drops any total for the whole screened pool: that pool came from the
    expanded keyword terms, a retrieval step only, and its total is never cited."""
    text = re.sub(r"(All (?:\d+ )?institutes), of \$[0-9.,]+B: ", r"\1: ", text)
    text = text.replace(
        "Unit: the award-year; an award-year's dollars follow the grade of its own abstract.",
        f"Each grant's dollars over {YEARS} follow its one grade.",
    )
    text = text.replace("keyword-matched grants", "screened grants")
    text = text.replace(
        " A grant-period whose records carry different outcomes is split equally between them.", ""
    )
    for a, b in (
        ("grant-periods", "grants"),
        ("grant-period", "grant"),
        ("Grant-periods", "Grants"),
        ("graded award-years", "graded grants with a cost"),
        ("All 12 institutes", "All 13 institutes"),
        ("12 NIH institutes", "13 NIH institutes"),
        (" (per-institute n in the subtitle)", ""),
        (" (row n in the figure)", ""),
    ):
        text = text.replace(a, b)
    return text


def retitle(chart, title: str, subtitle: str, width_chars: int = 110):
    """The same chart under a new headline and subtitle (same title style)."""
    t = chart.title
    t.text = br._wrap(title, int(width_chars * 0.66))
    t.subtitle = br._wrap(subtitle, width_chars)
    t.fontSize = 14  # modest headline; detail lives in the caption
    chart.title = t
    return chart


def drawn(chart) -> pd.DataFrame:
    """The numbers the chart draws: its largest inline dataset (the table
    every layer and panel of a report chart reads from)."""
    data = chart.to_dict()["datasets"].values()
    return pd.DataFrame(max(data, key=len))


# Executive-summary figures S1-S2: a plain-English name for each of the
# report's intended-use families, one name per family (no families merged).
# assay_technology_unspecified has no plain name: it stays in the share
# denominator but is not drawn.
PLAIN_USE = {
    "diagnostic": "Diagnosis",
    "susceptibility_risk": "Risk / susceptibility",
    "prognostic_*": "Prognosis",
    "predictive_*": "Predicting treatment response",
    "efficacy_biomarker": "Treatment efficacy",
    "pharmacodynamic": "Pharmacodynamic",
    "target_engagement": "Target engagement",
    "monitoring": "Monitoring",
    "safety": "Safety",
    "stratification_*": "Stratification",
    "methods_*": "Quantitative methods",
    "surrogate_endpoint": "Surrogate endpoint",
    "biomarker_undecided": "Ambiguous biomarker research",
}
NOT_DRAWN = "assay_technology_unspecified"
# Evidence levels weakest -> strongest: warm to cool Okabe-Ito hues from
# analysis/biomarker-screening/charts.py (validate_palette.js: all PASS).
ALIGNMENT_COLORS = {
    "correlational": "#D55E00",
    "experimental_weak": "#E69F00",
    "causal_preclinical": "#56B4E9",
    "causal_clinical": "#0072B2",
}
PLAIN_ALIGNMENT = {
    "correlational": "Correlational",
    "experimental_weak": "Experiment, biomarker not tested",
    "causal_preclinical": "Causal evidence in cells/animals",
    "causal_clinical": "Causal evidence in patients",
    "methods_for_causal": "Methods for causal validation",
}
YEARS = "FY2004–2024"  # set from the run in main()
SOURCE = "Estimates from a graded sample of NIH grants, {scope}, {years}"


def summary_figures(P: pd.DataFrame, order, sc, pal: dict, scope: str = "12 institutes") -> list[dict]:
    """S1 (intended use) and S2 (use x biomarker alignment) for lay readers.

    P: biomarker-research grant-periods (``grant_period_rows``). Shares come
    from ``biomarker_report.share_table`` on the plain-name groups of
    ``PLAIN_USE``; nothing else is computed.
    """
    import matplotlib.pyplot as plt

    ink, soft, grid = br.INK, br.INK_SOFT, br.GRID
    plt.rcParams.update({"font.family": ["Helvetica Neue", "Helvetica", "Arial"]})
    d1 = br.dim1_use_codes(order)
    fam = br.code_families(d1)
    g = P.assign(use=P["dim1_primary"].map(fam).map(lambda f: PLAIN_USE.get(f, f)))
    # Denominator: every biomarker-research grant-period, the undrawn family
    # included; shares are not renormalised after it is dropped.
    s1 = br.share_table(g, "use", [*PLAIN_USE.values(), NOT_DRAWN])
    s1 = s1[(s1["use"] != NOT_DRAWN) & (s1["n"] > 0)].sort_values("share", ascending=False)
    rows = list(s1["use"])
    s1 = s1.reset_index(drop=True)

    def frame(fig, title):
        fig.text(
            0.015,
            0.985,
            "\n".join(br._wrap(title, 48)),
            ha="left",
            va="top",
            fontsize=13,
            linespacing=1.15,
            weight="bold",
            color=ink,
        )
        fig.text(0.015, 0.015, SOURCE.format(scope=scope, years=YEARS), ha="left", va="bottom", fontsize=11, color=soft)

    def axes_style(ax):
        ax.grid(False)
        ax.set_axisbelow(True)
        for sp in ("top", "right", "left"):
            ax.spines[sp].set_visible(False)
        ax.spines["bottom"].set_color(grid)
        ax.tick_params(axis="y", length=0, labelsize=14, colors=ink, pad=8)
        ax.tick_params(axis="x", length=0, labelsize=11, colors=soft)

    out = []

    # S1: ranked horizontal bars, one hue, value at the tip -------------------
    fig, ax = plt.subplots(figsize=(7.5, 6.0))
    y = list(range(len(rows)))
    ax.barh(y, s1["share"], height=0.62, color=pal["core"])
    for i, v in enumerate(s1["share"]):
        txt = f"{v:.2%}" if v < 0.01 else f"{v:.0%}"
        ax.text(v + 0.004, i, txt, va="center", ha="left", fontsize=14, color=ink)
    ax.set_yticks(y, rows)
    ax.invert_yaxis()
    ax.set_xlim(0, s1["share"].max() * 1.18)
    ax.set_xticks([])
    axes_style(ax)
    ax.spines["bottom"].set_visible(False)
    frame(fig, "What NIH biomarker research grants are for")
    fig.tight_layout(rect=(0, 0.05, 1, 0.93))
    fig.savefig(OUT / "S1_intended_use.png", dpi=240)
    plt.close(fig)
    out.append(
        _summary_entry(
            "S1_intended_use",
            "What NIH biomarker research grants are for: share by intended use",
            s1[["use", "share", "n", "n_denom"]],
            P,
            scope=scope,
        )
    )

    # S2: 100% stacked bar per use, warm-to-cool hues weakest to strongest ---
    levels = br.dim3_order(order)
    s2 = br.share_table(
        g, "dim3_code", levels, by="use", by_order=rows, keep=("Surrogate endpoint",)
    )
    colors = {**ALIGNMENT_COLORS, "methods_for_causal": pal["other"]}
    dark = {"causal_clinical"} | (BRAND_EVIDENCE_DARK if ALIGNMENT_COLORS["correlational"] == BRAND_EVIDENCE["correlational"] else set())
    n_row = s2.drop_duplicates("use").set_index("use")["n_denom"]
    rows = [u for u in rows if n_row.get(u, 0) > 0]  # e.g. a code the run's rubric lacked
    s2 = s2[s2["use"].isin(rows)]
    labels = [
        f"{u} ({n_row[u]} grants)" if n_row[u] < br.MIN_DENOM else u for u in rows
    ]
    fig, ax = plt.subplots(figsize=(7.5, 7.4))
    gap = 0.004  # 2px surface gap at 1800px over a 0-1 axis of ~1300px
    for i, u in enumerate(rows):
        left = 0.0
        for lv in levels:
            v = float(
                s2.loc[(s2["use"] == u) & (s2["dim3_code"] == lv), "share"].iloc[0]
            )
            if v > 0:
                ax.barh(i, max(v - gap, 0), left=left, height=0.62, color=colors[lv])
                if v >= 0.10:
                    ax.text(
                        left + (v - gap) / 2,
                        i,
                        f"{v:.0%}",
                        ha="center",
                        va="center",
                        fontsize=12,
                        color="white" if lv in dark else ink,
                    )
            left += v
    ax.set_yticks(range(len(rows)), labels)
    ax.invert_yaxis()
    ax.set_xlim(0, 1)
    ax.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0%", "25%", "50%", "75%", "100%"])
    axes_style(ax)
    ax.xaxis.grid(True, color=grid, linewidth=0.8)
    handles = [plt.Rectangle((0, 0), 1, 1, color=colors[lv]) for lv in levels]
    fig.legend(
        handles,
        [PLAIN_ALIGNMENT[lv] for lv in levels],
        loc="upper left",
        ncol=2,
        bbox_to_anchor=(0.01, 0.905),
        frameon=False,
        fontsize=11.5,
        handlelength=1.0,
        handleheight=1.0,
        columnspacing=1.4,
        labelcolor=ink,
    )
    title2 = "Strength of biomarker evidence, by intended use"
    frame(fig, title2)
    fig.tight_layout(rect=(0, 0.05, 1, 0.79))
    fig.savefig(OUT / "S2_use_by_alignment.png", dpi=240)
    plt.close(fig)
    d = s2.assign(level=s2["dim3_code"].map(PLAIN_ALIGNMENT))
    out.append(
        _summary_entry(
            "S2_use_by_alignment",
            title2,
            d[["use", "level", "dim3_code", "share", "n", "n_denom"]],
            P,
            scope=scope,
        )
    )
    return out


def _summary_entry(
    fid: str, title: str, data: pd.DataFrame, P: pd.DataFrame, scope: str = "12 institutes"
) -> dict:
    d = data.copy()
    d.insert(0, "figure", fid)
    n = int(P["unit"].nunique())
    return {
        "figure": fid,
        "file": f"{fid}.png",
        "title": title,
        "subtitle": SOURCE.format(scope=scope, years=YEARS),
        "n": n,
        "n_text": f"{n:,} biomarker-research grant-periods",
        "source": "biomarker_report.share_table on intended-use families with plain names (PLAIN_USE); assay technology (unspecified) is in the denominator but not drawn",
        "data": d,
    }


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
    unit_design = gr.RUNS[run].get("design") == "unit_sample"
    global YEARS
    YEARS = gr.RUNS[run].get("years", YEARS)
    # Presentation is the same for every run: brand palette, plain names for the
    # rubric's families, institute abbreviations, title-only images.
    plain_family_labels()
    pal = brand_colors(pal)
    ramp = BRAND_RAMP
    if unit_design:  # one grade per sampled grant, all institutes, current rubric
        br.POOLED = "All 13 institutes"
        T = ut.build_tables(root, run, sc)
    else:
        order[1] = [c for c in order[1] if c not in NEW_CODES]
        T = br.build_tables(root, run, sc)
    R, G = T["records"], T["grant_periods"]
    P = G[G["past_step0"]]
    inst = [i for i in pal["institutes"] if i in set(G["institute"])]
    inst_labels = {
        sc.charts.IC_CODE_TO_NAME[c]: sc.charts.IC_LABELS[c]
        for c in sc.charts.PILOT_ICS
    }
    if True:  # abbreviation only, e.g. "NCI", not "NCI (Cancer)"
        inst_labels = {k: v.split(" (")[0] for k, v in inst_labels.items()}
    if unit_design and "ES" in set(G["institute"]):  # set B adds NIEHS (no chart name)
        inst_labels["ES"] = "NIEHS"
        inst = [*inst, "ES"]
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
    if unit_design:
        unit = (
            "Unit: a grant, or a sub-project of a multi-component grant, graded once on its most "
            f"recent usable abstract. Weighted estimates from a stratified 20% sample of grants, 13 NIH institutes (the 12 pilot institutes and NIEHS), {span}."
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
        if unit_design:
            title, subtitle, n_text = (unit_words(x) for x in (title, subtitle, n_text))
        title, subtitle = (no_pool(x) for x in (title, subtitle))
        title = UNIT_TITLES.get(fid, title)
        # title only on the image; the subtitle becomes the caption under the
        # figure (figures.json "subtitle")
        chart = retitle(chart, title, "", width_chars)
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
    t["n_denom"] = t.groupby("institute")["n"].transform("sum")  # graded grants with a cost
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
        row_n=True,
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
        "n after each bar: graded grant-periods in the bar; bars with fewer than "
        f"{br.MIN_DENOM} are not shown as shares."
    )
    d3_note = (
        f"{D3_NAME[0].upper()}{D3_NAME[1:]} (Dimension 3): levels run weak to strong, left to right "
        f"warm to cool colours (“{br.label(br.DIM3_UNRANKED[0])}”, grey, is not ranked)."
    )
    d1 = br.dim1_use_codes(order)
    f1 = br.family_order(d1, br.code_families(d1))

    # 1. Intended use, all institutes (report: dim1_by_institute, pooled column)
    t = br.share_table(P, "dim1_family", f1, by="institute", by_order=inst, pooled=True)
    t = t[t["institute"] == br.POOLED]
    chart = br.bar_multiples(
        t,
        "institute",
        [br.POOLED],
        "dim1_family",
        f1,
        "",
        "",
        pal["core"],
        panel_labels={br.POOLED: br.POOLED if unit_design else f"All {k} institutes"},
        columns=1,
        panel_width=420,
    )
    save(
        "1_intended_use",
        chart,
        "Intended biomarker use of biomarker-research grant-periods",
        f"Share of biomarker-research grant-periods with each intended use (sums to 100%). {base}",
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
            "Each row is the biomarker-research grant-periods with one intended use and sums to 100%. "
            f"{rows_note}",
        ),
        (
            "3_intended_use_by_evidence",
            "dim1_by_dim3",
            f"{D3_NAME[0].upper()}{D3_NAME[1:]} within each intended biomarker use",
            "Each row is the biomarker-research grant-periods with one intended use and sums to 100%. "
            f"{d3_note} {rows_note}",
        ),
        (
            "4_design_by_evidence",
            "dim2_by_dim3",
            f"{D3_NAME[0].upper()}{D3_NAME[1:]}, by research design",
            "Each row is the biomarker-research grant-periods with one research design and sums to 100%. "
            f"{d3_note} {rows_note}",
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
        form = (
            "One panel per intended use; each bar is the share of an institute's biomarker-research "
            "grant-periods with that use, all panels on one scale."
            if rid.startswith("dim1")
            else "Each bar is one institute's biomarker-research grant-periods and sums to 100%."
        )
        save(
            fid,
            figs[rid]["chart"],
            f"{what}, biomarker-research grant-periods by institute",
            f"{form}{extra} Graded grant-periods per institute: {inst_n}. {base}",
            n_bio,
            f"{n_bio:,} biomarker-research grant-periods (per-institute n in the subtitle)",
            f"report figure {rid}, retitled",
        )

    # keyword figures live with analysis/biomarker-screening (appendix), not here
    scope = "13 institutes" if unit_design else f"{k} institutes"
    out.extend(summary_figures(P, order, sc, pal, scope))
    out = [o for o in out if o["figure"] != "6_intended_use_by_institute"]
    out.append(use_by_institute_bars(P, inst_labels, unit_name="grants" if unit_design else "grant-periods"))
    if unit_design:
        # S0 graded line: per institute, Luna's and Astra's dollar shares
        # combined by inverse variance, times that institute's yearly spending
        combined = ut.ivw_combine(
            {
                "luna": ut.ratio_share(T["records"]),
                "astra": ut.ratio_share(br.build_tables(root, "astra_pilot", sc)["records"]),
            }
        )
        y = ut.ivw_spending(root, combined, gr.RUNS[run].get("corpus", ut.CORPUS))
        y.attrs["combined"] = combined
        y.attrs["n_graded"] = int(T["records"]["unit_id"].nunique())
        out.insert(0, spending_figure(y))
        corpus = gr.RUNS[run].get("corpus", ut.CORPUS)
        s3 = surrogate_keyword_figure(ut.surrogate_keyword_grants(root, corpus))
        at = next((i + 1 for i, o in enumerate(out) if o["figure"] == "5_surrogate_endpoint"), len(out))
        out.insert(at, s3)
        for o in out:
            o["n_text"] = unit_words(o["n_text"])
    if True:  # 1 and 3 repeat S1 and S2
        drop = DUPLICATES | OMIT_UNIT
        for o in [o for o in out if o["figure"] in drop]:
            (OUT / o["file"]).unlink(missing_ok=True)
        out = [o for o in out if o["figure"] not in drop]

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
            "use",
            "level",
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
    ap.add_argument("--out", type=Path, default=OUT, help="output folder")
    a = ap.parse_args()
    OUT = a.out.resolve()
    OUT.mkdir(parents=True, exist_ok=True)
    main(a.run)
