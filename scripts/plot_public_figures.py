"""
Produce public-facing figures for surrogate-sci/biomarker-funding.

Reads per-year spending data (hardcoded below from dataset v3.0), computes
annual and cumulative totals in 2024 dollars (BLS CPI-U), then UPDATES existing
Datawrapper line charts and exports their PNGs to visualizations/.

IMPORTANT: Always update existing chart IDs — never create new ones.

Datawrapper chart IDs:
  ZOLb1 — annual spending, 2024-dollar adjusted
  pzYSe — cumulative spending, 2024-dollar adjusted

Dataset: nih_biomarker_unified_2004-2024.csv, v3.0 (generated 2026-04-03)
  Term definitions: scripts/keyword_terms.py (CORE_BIOMARKER_TERMS,
                    EXPANDED_BIOMARKER_TERMS) — do not edit terms here.
  Core  = records flagged EXPLICIT_BIOMARKER=TRUE  ($61.84B total, 127,394 award records)
  Expanded = all records in the unified dataset    ($175.22B total, 344,550 award records)
  Dollar totals sum TOTAL_COST over the 279,949 records that report it.

Usage:
    python3 scripts/plot_public_figures.py [--export-only]

    --export-only  Skip data upload; just re-export PNGs.

Requirements:
    pip install requests
    DATAWRAPPER_API_TOKEN set in .env (loaded via scripts/utils.py load_env())
"""

import argparse
import sys
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# Source data — from nih_biomarker_unified_2004-2024.csv, dataset v3.0
# (goofy-kowalevski branch, generated 2026-04-03)
#
# Expanded = all grants in the unified dataset (all 10 biomarker terms)
# Core     = grants flagged EXPLICIT_BIOMARKER=TRUE (4 core terms only)
#
# Note: v3 includes abstract-based matching, so FY2005/2006 are no longer
# dramatically undercounted. BAD_YEARS retained for now — confirm with Manjari
# whether 2005/2006 annotation still applies given v3 recovery.
# ---------------------------------------------------------------------------
YEARS = [
    2004, 2005, 2006, 2007, 2008, 2009, 2010, 2011, 2012, 2013,
    2014, 2015, 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024,
]

# Annual spending in billions — "expanded" = all grants in the unified dataset
# (see EXPANDED_BIOMARKER_TERMS in scripts/keyword_terms.py for full term list)
EXPANDED_ANNUAL_B = [
    2.87, 1.98, 2.26, 4.19, 4.50, 6.62, 7.04, 6.34, 7.21, 5.33,
    7.44, 7.83, 8.90, 10.01, 8.17, 11.87, 13.26, 13.69, 14.79, 15.42, 15.49,
]

# Annual spending in billions — "core" = grants flagged EXPLICIT_BIOMARKER=TRUE
# (see CORE_BIOMARKER_TERMS in scripts/keyword_terms.py for full term list)
CORE_ANNUAL_B = [
    0.82, 0.66, 0.78, 0.91, 1.02, 2.34, 2.62, 2.46, 2.79, 1.96,
    1.73, 1.89, 2.96, 3.50, 3.57, 4.39, 4.76, 5.19, 5.50, 6.04, 5.95,
]

# Years with known PROJECT_TERMS metadata gaps in NIH ExPORTER source files.
# FY2005: PROJECT_TERMS 68% populated; FY2006: PROJECT_TERMS completely empty.
# v3 abstract-based matching partially recovered these years, but they are
# still likely undercounted relative to fully-populated years.
# FY2013 and FY2018 dips reflect budget sequestration, not metadata gaps.
BAD_YEARS = {2005, 2006}

# ---------------------------------------------------------------------------
# BLS CPI-U annual averages (US city average, all items, 1982-84=100), as
# published to three decimals — used for inflation adjustment
# Base year: 2024 (313.689)
# Source: https://www.bls.gov/cpi/tables/supplemental-files/historical-cpi-u-202412.pdf
# ---------------------------------------------------------------------------
CPI_U = {
    2004: 188.883, 2005: 195.292, 2006: 201.592, 2007: 207.342, 2008: 215.303,
    2009: 214.537, 2010: 218.056, 2011: 224.939, 2012: 229.594, 2013: 232.957,
    2014: 236.736, 2015: 237.017, 2016: 240.007, 2017: 245.120, 2018: 251.107,
    2019: 255.657, 2020: 258.811, 2021: 270.970, 2022: 292.655, 2023: 304.702,
    2024: 313.689,
}
CPI_BASE_YEAR = 2024

# Datawrapper chart IDs — update these in place, never create new ones
DW_CHART_ANNUAL = "ZOLb1"   # Annual spending, 2024-dollar adjusted
DW_CHART_CUM    = "pzYSe"   # Cumulative spending, 2024-dollar adjusted

DW_API = "https://api.datawrapper.de/v3"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_token() -> str:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from utils import load_env
    load_env()
    import os
    token = os.environ.get("DATAWRAPPER_API_TOKEN")
    if not token:
        raise RuntimeError("DATAWRAPPER_API_TOKEN not found in environment / .env")
    return token


def cumulative(annual: list[float]) -> list[float]:
    totals, running = [], 0.0
    for v in annual:
        running = round(running + v, 2)
        totals.append(running)
    return totals


def inflation_adjust(annual: list[float], years: list[int], base_year: int = CPI_BASE_YEAR) -> list[float]:
    base_cpi = CPI_U[base_year]
    return [round(v * base_cpi / CPI_U[y], 2) for v, y in zip(annual, years)]


def build_csv(years, col1_annual, col2_annual, col1_label, col2_label, *, as_cumulative: bool = True) -> str:
    # Quote years as strings to prevent Datawrapper from parsing them as dates
    # and inserting monthly sub-ticks on the x-axis.
    lines = [f"Fiscal Year,{col1_label},{col2_label}"]
    if as_cumulative:
        c1_vals = cumulative(col1_annual)
        c2_vals = cumulative(col2_annual)
    else:
        c1_vals = col1_annual
        c2_vals = col2_annual
    for y, c1, c2 in zip(years, c1_vals, c2_vals):
        lines.append(f'"{y}",{c1},{c2}')
    return "\n".join(lines)


def dw_upload_data(chart_id: str, csv_text: str, token: str) -> None:
    r = requests.put(
        f"{DW_API}/charts/{chart_id}/data",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "text/csv"},
        data=csv_text.encode(),
    )
    r.raise_for_status()


def dw_patch_metadata(chart_id: str, patch: dict, token: str) -> None:
    r = requests.patch(
        f"{DW_API}/charts/{chart_id}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=patch,
    )
    r.raise_for_status()


def dw_publish(chart_id: str, token: str) -> str:
    r = requests.post(
        f"{DW_API}/charts/{chart_id}/publish",
        headers={"Authorization": f"Bearer {token}"},
    )
    r.raise_for_status()
    return r.json()["data"]["publicUrl"]


def dw_export_png(chart_id: str, token: str, out_path: Path, width: int = 900) -> None:
    r = requests.post(
        f"{DW_API}/charts/{chart_id}/export/png",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"width": width, "scale": 2, "plain": False},
    )
    r.raise_for_status()
    out_path.write_bytes(r.content)
    print(f"Saved: {out_path}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-only", action="store_true",
                        help="Skip data upload; only re-export PNGs")
    args = parser.parse_args()

    token = load_token()
    out_dir = Path(__file__).resolve().parent.parent / "visualizations"
    out_dir.mkdir(exist_ok=True)

    # Adjusted annual series
    core_adj   = inflation_adjust(CORE_ANNUAL_B,     YEARS)
    expand_adj = inflation_adjust(EXPANDED_ANNUAL_B, YEARS)

    DW_BYLINE = "Surrogate Science Project"
    DW_SOURCE = "NIH ExPORTER (FY2004\u20132024), keyword + abstract filtered; BLS CPI-U"
    DW_NOTES = "FY2005\u201306 likely undercounted despite title, term, and abstract search"
    DW_TITLE_ANNUAL = "Annual NIH Biomarker Research Spending, FY2004\u20132024 (2024 dollars)"
    DW_TITLE_CUM    = "Cumulative NIH Biomarker Research Spending, FY2004\u20132024 (2024 dollars)"
    DW_INTRO_ANNUAL = (
        "Annual NIH biomarker-related spending, adjusted to 2024 dollars"
    )
    DW_INTRO_CUM = (
        "NIH has spent between $62B and $175B on biomarker-related research since 2004, "
        "depending on how broadly \u201cbiomarker\u201d is defined. "
        "Adjusted to 2024 dollars using BLS CPI-U annual averages."
    )

    # Shared visualize patch: dots at every data point + full x/y grid
    viz_patch = {
        "metadata": {
            "visualize": {
                "x-grid": "on",
                "line-symbol-size": 4.5,
                "lines": {
                    "Core":     {"symbols": {"enabled": True, "on": "every", "size": 4.5}},
                    "Expanded": {"symbols": {"enabled": True, "on": "every", "size": 4.5}},
                },
                "line-widths": {"Core": 2.5, "Expanded": 2.5},
                "custom-colors": {"Core": "#1a6b9c", "Expanded": "#e8a85f"},
            },
        },
    }

    if not args.export_only:
        # --- Annual spending chart (VydiG), CPI-adjusted ---
        annual_csv = build_csv(
            YEARS, core_adj, expand_adj,
            "Core", "Expanded",
            as_cumulative=False,
        )
        print(f"Uploading annual CPI-adjusted data to {DW_CHART_ANNUAL}...")
        dw_upload_data(DW_CHART_ANNUAL, annual_csv, token)
        dw_patch_metadata(DW_CHART_ANNUAL, viz_patch, token)
        dw_patch_metadata(DW_CHART_ANNUAL, {
            "title": DW_TITLE_ANNUAL,
            "metadata": {
                "describe": {"intro": DW_INTRO_ANNUAL, "byline": DW_BYLINE, "source-name": DW_SOURCE},
                "annotate": {"notes": DW_NOTES},
            },
        }, token)
        url_annual = dw_publish(DW_CHART_ANNUAL, token)
        print(f"Published: {url_annual}")

        # --- Cumulative spending chart (pzYSe), CPI-adjusted ---
        cum_csv = build_csv(
            YEARS, core_adj, expand_adj,
            "Core", "Expanded",
            as_cumulative=True,
        )
        print(f"Uploading cumulative CPI-adjusted data to {DW_CHART_CUM}...")
        dw_upload_data(DW_CHART_CUM, cum_csv, token)
        dw_patch_metadata(DW_CHART_CUM, viz_patch, token)
        dw_patch_metadata(DW_CHART_CUM, {
            "title": DW_TITLE_CUM,
            "metadata": {
                "describe": {"intro": DW_INTRO_CUM, "byline": DW_BYLINE, "source-name": DW_SOURCE},
                "annotate": {"notes": DW_NOTES},
            },
        }, token)
        url_cum = dw_publish(DW_CHART_CUM, token)
        print(f"Published: {url_cum}")

    # --- Export PNGs ---
    print("Exporting PNGs...")
    dw_export_png(DW_CHART_ANNUAL, token,
                  out_dir / "annual_biomarker_funding_2024dollars.png",
                  width=700)
    dw_export_png(DW_CHART_CUM, token,
                  out_dir / "cumulative_biomarker_funding_2024dollars.png",
                  width=700)

    # Write all CSVs for the public repo
    data_dir = Path(__file__).resolve().parent.parent / "data"

    # Core standalone CSV
    core_lines = ["Fiscal Year,Annual Funding (Billions),Cumulative Funding (Billions)"]
    for y, a, c in zip(YEARS, CORE_ANNUAL_B, cumulative(CORE_ANNUAL_B)):
        core_lines.append(f"{y},{a},{c}")
    (data_dir / "biomarker_cumulative_funding_by_year.csv").write_text("\n".join(core_lines) + "\n")
    print(f"Saved: {data_dir / 'biomarker_cumulative_funding_by_year.csv'}")

    # Expanded standalone CSV
    exp_lines = ["Fiscal Year,Annual Funding (Billions),Cumulative Funding (Billions)"]
    for y, a, c in zip(YEARS, EXPANDED_ANNUAL_B, cumulative(EXPANDED_ANNUAL_B)):
        exp_lines.append(f"{y},{a},{c}")
    (data_dir / "extended_biomarker_cumulative_funding_by_year.csv").write_text("\n".join(exp_lines) + "\n")
    print(f"Saved: {data_dir / 'extended_biomarker_cumulative_funding_by_year.csv'}")

    # Combined CSV with CPI adjustment
    csv_path = data_dir / "biomarker_funding_2004_2024_with_cpi_adjustment.csv"
    rows = ["Fiscal Year,"
            "Core Annual Nominal ($B),Core Cumulative Nominal ($B),"
            "Core Annual 2024$ ($B),Core Cumulative 2024$ ($B),"
            "Extended Annual Nominal ($B),Extended Cumulative Nominal ($B),"
            "Extended Annual 2024$ ($B),Extended Cumulative 2024$ ($B),"
            "CPI-U Annual Avg,Data Gap Flag"]
    core_cum_nom  = cumulative(CORE_ANNUAL_B)
    core_cum_adj  = cumulative(core_adj)
    ext_cum_nom   = cumulative(EXPANDED_ANNUAL_B)
    ext_cum_adj   = cumulative(expand_adj)
    for i, y in enumerate(YEARS):
        rows.append(
            f"{y},"
            f"{CORE_ANNUAL_B[i]},{core_cum_nom[i]},"
            f"{core_adj[i]},{core_cum_adj[i]},"
            f"{EXPANDED_ANNUAL_B[i]},{ext_cum_nom[i]},"
            f"{expand_adj[i]},{ext_cum_adj[i]},"
            f"{CPI_U[y]},{'Y' if y in BAD_YEARS else 'N'}"
        )
    csv_path.write_text("\n".join(rows) + "\n")
    print(f"Saved: {csv_path}")


if __name__ == "__main__":
    main()
