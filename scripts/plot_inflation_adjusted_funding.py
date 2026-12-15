"""
Regenerate the annual and cumulative biomarker funding CSVs and PNGs locally.

Computes per-year spending directly from the unified dataset instead of the
hardcoded series in plot_public_figures.py, then writes the same three CSVs
and renders four matplotlib PNGs. Makes no Datawrapper or GitHub calls.

plot_public_figures.py is imported, not edited: a push to main that touches it
triggers the Datawrapper publish workflow
(.github/workflows/biomarker_funding_datawrapper.yml).

Definitions (same as plot_public_figures.py):
  Expanded = all grants in the unified dataset
  Core     = grants with EXPLICIT_BIOMARKER == True
  Spending = sum of TOTAL_COST by FY; rows with TOTAL_COST missing are not counted
  Annual values are rounded to 0.01 $B before cumulating.
  2024 dollars use the CPI_U table below: BLS CPI-U annual averages (US city
  average, all items, 1982-84=100) as published, base 2024. Source:
  https://www.bls.gov/cpi/tables/supplemental-files/historical-cpi-u-202412.pdf
  plot_public_figures.py has an older, 1-decimal copy with wrong 2021 and 2024
  values; it is not edited here because a push to main that touches it
  publishes to Datawrapper.

These are totals for the keyword-matched pool, before any LLM screen.

Usage:
    .venv/bin/python scripts/plot_inflation_adjusted_funding.py \\
        --dataset data/nih_biomarker_unified_2004-2024.csv --dataset-version v3.1
"""

import argparse
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker as mticker  # noqa: E402
import pandas as pd  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "analysis" / "biomarker-screening"))

from charts import CORE_COLOR, EXPANDED_COLOR  # noqa: E402
from plot_public_figures import BAD_YEARS, YEARS, cumulative  # noqa: E402

# BLS CPI-U annual averages, as published (3 decimals).
CPI_U = {
    2004: 188.883, 2005: 195.292, 2006: 201.592, 2007: 207.342, 2008: 215.303,
    2009: 214.537, 2010: 218.056, 2011: 224.939, 2012: 229.594, 2013: 232.957,
    2014: 236.736, 2015: 237.017, 2016: 240.007, 2017: 245.120, 2018: 251.107,
    2019: 255.657, 2020: 258.811, 2021: 270.970, 2022: 292.655, 2023: 304.702,
    2024: 313.689,
}  # fmt: skip
CPI_BASE_YEAR = 2024


def inflation_adjust(annual: list[float], years: list[int]) -> list[float]:
    """Convert annual $B to CPI_BASE_YEAR dollars, rounded to 0.01."""
    base_cpi = CPI_U[CPI_BASE_YEAR]
    return [round(v * base_cpi / CPI_U[y], 2) for v, y in zip(annual, years)]


NOTES = "FY2005–06 likely undercounted despite title, term, and abstract search"


def annual_spending_b(df: pd.DataFrame) -> tuple[list[float], list[float]]:
    """Return (core, expanded) annual spending in $B, rounded to 0.01, for YEARS."""
    expanded = df.groupby("FY")["TOTAL_COST"].sum() / 1e9
    is_core = df["EXPLICIT_BIOMARKER"].astype(str).str.lower() == "true"
    core = df[is_core].groupby("FY")["TOTAL_COST"].sum() / 1e9
    core_b = [round(float(core.get(y, 0.0)), 2) for y in YEARS]
    exp_b = [round(float(expanded.get(y, 0.0)), 2) for y in YEARS]
    return core_b, exp_b


def write_csvs(data_dir: Path, core_b, exp_b, core_adj, exp_adj) -> None:
    """Write the three CSVs in the format plot_public_figures.py uses."""
    header = "Fiscal Year,Annual Funding (Billions),Cumulative Funding (Billions)"
    for name, series in [
        ("biomarker_cumulative_funding_by_year.csv", core_b),
        ("extended_biomarker_cumulative_funding_by_year.csv", exp_b),
    ]:
        lines = [header] + [
            f"{y},{a},{c}" for y, a, c in zip(YEARS, series, cumulative(series))
        ]
        (data_dir / name).write_text("\n".join(lines) + "\n")
        print(f"Saved: {data_dir / name}")

    rows = [
        "Fiscal Year,"
        "Core Annual Nominal ($B),Core Cumulative Nominal ($B),"
        "Core Annual 2024$ ($B),Core Cumulative 2024$ ($B),"
        "Extended Annual Nominal ($B),Extended Cumulative Nominal ($B),"
        "Extended Annual 2024$ ($B),Extended Cumulative 2024$ ($B),"
        "CPI-U Annual Avg,Data Gap Flag"
    ]
    core_cum_nom, core_cum_adj = cumulative(core_b), cumulative(core_adj)
    exp_cum_nom, exp_cum_adj = cumulative(exp_b), cumulative(exp_adj)
    for i, y in enumerate(YEARS):
        rows.append(
            f"{y},"
            f"{core_b[i]},{core_cum_nom[i]},"
            f"{core_adj[i]},{core_cum_adj[i]},"
            f"{exp_b[i]},{exp_cum_nom[i]},"
            f"{exp_adj[i]},{exp_cum_adj[i]},"
            f"{CPI_U[y]},{'Y' if y in BAD_YEARS else 'N'}"
        )
    path = data_dir / "biomarker_funding_2004_2024_with_cpi_adjustment.csv"
    path.write_text("\n".join(rows) + "\n")
    print(f"Saved: {path}")


def line_chart(core, expanded, title, ylabel, footer, out_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(11, 6.2))
    ax.plot(
        YEARS,
        expanded,
        color=EXPANDED_COLOR,
        linewidth=2.5,
        marker="o",
        markersize=5,
        label="Expanded (all keyword-matched grants)",
    )
    ax.plot(
        YEARS,
        core,
        color=CORE_COLOR,
        linewidth=2.5,
        marker="o",
        markersize=5,
        label="Core (EXPLICIT_BIOMARKER)",
    )
    for series, color in [(expanded, EXPANDED_COLOR), (core, CORE_COLOR)]:
        ax.annotate(
            f"${series[-1]:.2f}B",
            xy=(YEARS[-1], series[-1]),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            color=color,
            fontsize=10,
            fontweight="bold",
        )
    ax.set_title(title, fontsize=13, fontweight="bold", loc="left")
    ax.set_xlabel("NIH fiscal year")
    ax.set_ylabel(ylabel)
    ax.set_xlim(YEARS[0] - 0.5, YEARS[-1] + 2)
    ax.set_ylim(bottom=0)
    ax.set_xticks(range(YEARS[0], YEARS[-1] + 1, 2))
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"${x:.0f}B"))
    ax.legend(loc="upper left", fontsize=10)
    fig.text(0.01, 0.01, footer, fontsize=8, color="#555555", ha="left", va="bottom")
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    fig.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved: {out_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=REPO / "data" / "nih_biomarker_unified_2004-2024.csv",
    )
    parser.add_argument(
        "--dataset-version",
        required=True,
        help="Release tag of the unified dataset, printed on every figure (e.g. v3.1)",
    )
    parser.add_argument("--data-dir", type=Path, default=REPO / "data")
    parser.add_argument("--fig-dir", type=Path, default=REPO / "visualizations")
    args = parser.parse_args()

    df = pd.read_csv(
        args.dataset,
        usecols=["FY", "TOTAL_COST", "EXPLICIT_BIOMARKER"],
        low_memory=False,
    )
    core_b, exp_b = annual_spending_b(df)
    core_adj = inflation_adjust(core_b, YEARS)
    exp_adj = inflation_adjust(exp_b, YEARS)

    args.data_dir.mkdir(parents=True, exist_ok=True)
    args.fig_dir.mkdir(parents=True, exist_ok=True)
    write_csvs(args.data_dir, core_b, exp_b, core_adj, exp_adj)

    n_cost = int(df["TOTAL_COST"].notna().sum())
    source = (
        f"Source: NIH ExPORTER FY2004–2024, unified biomarker dataset "
        f"{args.dataset_version} ({len(df):,} award records, keyword-matched, before "
        f"LLM screen).\nSpending = sum of TOTAL_COST over the {n_cost:,} records "
        f"that report it."
    )
    cpi = (
        f"2024 dollars: BLS CPI-U annual averages, base {CPI_BASE_YEAR} = "
        f"{CPI_U[CPI_BASE_YEAR]}."
    )
    footer_nominal = f"{source}\n{NOTES}."
    footer_real = f"{source}\n{cpi} {NOTES}."
    span = "FY2004–2024"

    figs = [
        (
            core_adj,
            exp_adj,
            f"Annual NIH Biomarker Research Spending, {span} (2024 dollars)",
            "Annual spending (2024 $ billions)",
            footer_real,
            "annual_biomarker_funding_2024dollars.png",
        ),
        (
            cumulative(core_adj),
            cumulative(exp_adj),
            f"Cumulative NIH Biomarker Research Spending, {span} (2024 dollars)",
            "Cumulative spending (2024 $ billions)",
            footer_real,
            "cumulative_biomarker_funding_2024dollars.png",
        ),
        (
            cumulative(core_b),
            cumulative(exp_b),
            f"Cumulative NIH Biomarker Research Spending, {span} (nominal dollars)",
            "Cumulative spending (nominal $ billions)",
            footer_nominal,
            "cumulative_biomarker_funding_nominal.png",
        ),
        (
            cumulative(core_b),
            cumulative(exp_b),
            f"Cumulative NIH Biomarker Research Spending, {span} (nominal dollars)",
            "Cumulative spending (nominal $ billions)",
            footer_nominal,
            "cumulative_biomarker_funding_2004_2024.png",
        ),
    ]
    for core, exp, title, ylabel, footer, name in figs:
        line_chart(core, exp, title, ylabel, footer, args.fig_dir / name)

    print(
        f"Totals: core nominal {cumulative(core_b)[-1]}, expanded nominal "
        f"{cumulative(exp_b)[-1]}, core 2024$ {cumulative(core_adj)[-1]}, "
        f"expanded 2024$ {cumulative(exp_adj)[-1]}"
    )
    raw = df["TOTAL_COST"].sum() / 1e9
    print(f"Unrounded expanded nominal total: {raw:.3f} $B")


if __name__ == "__main__":
    main()
