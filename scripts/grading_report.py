"""Functions behind ``analysis/grading_report.qmd``.

The report is the single place for descriptive and agreement analyses of the
grading pipeline. New analyses are added here as functions (with tests in
``tests/test_grading_report.py``) and shown as a section of the report, not as
new one-off scripts.

Sections and the functions they use:

- A. Funding descriptives: ``load_screening`` (reuses
  ``analysis/biomarker-screening``'s loader, definitions and colors),
  ``funding_tables``, ``funding_summary`` and the ``plot_*`` functions.
- B. Grading samples: ``SAMPLES``, ``abstract_status``, ``sample_overview``.
- C. Grading runs: ``RUNS``, ``manifest_flags``, ``load_runs``,
  ``run_status_table``.
- D. Grade distributions: ``add_gate``, ``code_distribution``, ``share_past_gate``.
- E. Agreement: ``pair_frame``, ``kappa_row``, ``agreement_table``,
  ``joint_agreement``, ``companions``, ``code_table``.

Data and logs are read from a root folder (``data_root``): the environment
variable ``NIH_DATA_ROOT`` if set, else the main checkout of this repository,
so a worktree reads the main checkout's gitignored ``data/`` and ``logs/``.
"""

from __future__ import annotations

import csv
import importlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from scripts.agreement import (
    bootstrap_ci,
    cohen_kappa,
    kappa_max,
    krippendorff_alpha_nominal,
    per_code,
    stuart_maxwell,
)

REPO = Path(__file__).resolve().parent.parent
SCREENING_DIR = REPO / "analysis" / "biomarker-screening"
NULL_DIM23 = ("not_applicable", "disease_non_biomarker")
BIOMARKER = "biomarker code"
MIN_N = 10  # suppress agreement statistics for cells with fewer grants


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def data_root(repo: Path = REPO) -> Path:
    """Folder holding ``data/`` and ``logs/``.

    ``NIH_DATA_ROOT`` wins; otherwise the main checkout (the parent of the git
    common dir), which is ``repo`` itself outside a worktree.
    """
    env = os.environ.get("NIH_DATA_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    out = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return Path(out).parent


# ---------------------------------------------------------------------------
# Section A: reuse analysis/biomarker-screening (loader, definitions, colors)
# ---------------------------------------------------------------------------


def load_screening(screening_dir: Path = SCREENING_DIR) -> SimpleNamespace:
    """Import ``utils``, ``charts`` and ``analyze`` from biomarker-screening.

    Those modules import each other by bare name, so their folder goes on
    ``sys.path`` while they load. ``charts`` switches matplotlib to the Agg
    backend on import; the previous backend is restored so figures still
    display inline in a notebook. Nothing in that folder is written: its
    renderers are never constructed here.
    """
    import matplotlib

    backend = matplotlib.get_backend()
    d = str(screening_dir)
    sys.path.insert(0, d)
    try:
        for name in ("utils", "charts", "analyze"):
            mod = sys.modules.get(name)
            if mod is not None and Path(getattr(mod, "__file__", "")).parent != Path(d):
                del sys.modules[name]
        mods = {n: importlib.import_module(n) for n in ("utils", "charts", "analyze")}
    finally:
        sys.path.remove(d)
        matplotlib.use(backend)
    for n, m in mods.items():
        if Path(m.__file__).resolve().parent != Path(d).resolve():
            raise ImportError(f"{n} resolved to {m.__file__}, not {d}")
    return SimpleNamespace(**mods)


def palette(charts) -> dict:
    """Every color the report uses, taken from biomarker-screening's charts.py.

    Core/expanded, clinical/research and institute colors are that file's.
    Models get the Okabe-Ito colors from the same file that the core/expanded
    and clinical/research pairs do not use, in a fixed order.
    """
    inst = charts.INSTITUTE_COLORS
    return {
        "core": charts.CORE_COLOR,
        "expanded": charts.EXPANDED_COLOR,
        "Clinical": charts.GRANT_CATEGORY_COLORS["Clinical"],
        "Research": charts.GRANT_CATEGORY_COLORS["Research"],
        "institutes": dict(inst),
        "other": inst["Other"],
        # New assignments (Okabe-Ito colors already in charts.py):
        "models": {
            "Claude Opus 5.5": inst["NIA"],  # bluish green
            "GPT-6 Astra": inst["NIAID"],  # orange
            "Claude Sonnet 5.5": inst["NINDS"],  # reddish purple
        },
    }


class CaptureRenderer:
    """Stands in for biomarker-screening's renderers and keeps their inputs.

    The analysis functions in ``analyze.py`` compute a table and hand it to a
    renderer; this one stores the table instead of drawing or publishing.
    """

    backend = "capture"

    def __init__(self):
        self.frames: dict = {}

    def spending_over_time(self, df, filename):
        self.frames["C1"] = df.copy()

    def institute_allocation(self, df, filename):
        self.frames["C2"] = df.copy()

    def institute_over_time(self, top_lines, other_band, filename):
        self.frames["C3"] = (top_lines.copy(), other_band.copy())

    def category_over_time(self, pivot, filename):
        self.frames["C4"] = pivot.copy()

    def term_by_category(self, df, filename, title=None):
        key = "C5" if filename.startswith("core") else "C6"
        self.frames[key] = df.copy()


def funding_tables(df: pd.DataFrame, analyze) -> dict:
    """Tables C1-C6 computed by biomarker-screening's own functions."""
    r = CaptureRenderer()
    analyze.spending_over_time(df, r)
    analyze.institute_allocation(df, r, n=12)
    analyze.institute_over_time(df, r)
    analyze.category_over_time(df, r)
    analyze.core_terms_by_category(df, r)
    analyze.expanded_terms_by_category(df, r)
    return r.frames


def funding_summary(df: pd.DataFrame) -> dict:
    """Headline counts and dollar totals for the unified dataset."""
    core = df["EXPLICIT_BIOMARKER"].astype(bool)
    src = df["MATCH_SOURCE"].value_counts()
    n = len(df)
    return {
        "n_grants": n,
        "fy_min": int(df["FY"].min()),
        "fy_max": int(df["FY"].max()),
        "n_ic": int(df["ADMINISTERING_IC"].nunique()),
        "total_usd": float(df["TOTAL_COST"].sum()),
        "missing_cost": int(df["TOTAL_COST"].isna().sum()),
        "core_n": int(core.sum()),
        "core_share": float(core.mean()) if n else math.nan,
        "core_usd": float(df.loc[core, "TOTAL_COST"].sum()),
        "keyword_n": int(src.get("keywords_only", 0)),
        "abstract_only_n": int(src.get("abstract_only", 0)),
        "match_sources": {str(k): int(v) for k, v in src.items()},
    }


def billions(x: float, nd: int = 1) -> str:
    return f"${x / 1e9:,.{nd}f}B"


def _style(ax, title: str, xlabel: str = "", ylabel: str = ""):
    ax.set_title(title, loc="left", fontsize=12)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def spread_labels(ys, min_gap: float) -> list[float]:
    """Label positions near ``ys`` but at least ``min_gap`` apart, same order as ``ys``.

    Positions are pushed apart symmetrically around the group's mean so that
    end-of-line labels do not overlap.
    """
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    pos = [float(ys[i]) for i in order]
    for _ in range(100):
        moved = False
        for k in range(1, len(pos)):
            gap = pos[k] - pos[k - 1]
            if gap < min_gap - 1e-12:
                shift = (min_gap - gap) / 2
                pos[k - 1] -= shift
                pos[k] += shift
                moved = True
        if not moved:
            break
    out = [0.0] * len(ys)
    for k, i in enumerate(order):
        out[i] = pos[k]
    return out


def _usd_axis(axis):
    import matplotlib.ticker as mt

    axis.set_major_formatter(mt.FuncFormatter(lambda x, _: f"${x / 1e9:,.0f}B"))


def plot_core_expanded_by_year(c1: pd.DataFrame, pal: dict, core_only: bool = False):
    """C1: stacked area, core-term funding below expanded-only funding.

    With ``core_only`` only the core-term area is drawn.
    """
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8, 4.5))
    layers = [c1["core_funding"]] + ([] if core_only else [c1["expanded_funding"]])
    colors = [pal["core"]] + ([] if core_only else [pal["expanded"]])
    ax.stackplot(c1["FY"], *layers, colors=colors)
    last = c1.iloc[-1]
    x = last["FY"] + 0.3
    ax.text(x, last["core_funding"] / 2, "Core terms", va="center", color=pal["core"])
    if not core_only:
        ax.text(
            x,
            last["core_funding"] + last["expanded_funding"] / 2,
            "Expanded terms only",
            va="center",
            color=pal["expanded"],
        )
    ax.set_xlim(c1["FY"].min(), c1["FY"].max() + 4)
    _usd_axis(ax.yaxis)
    _style(ax, "Funding per fiscal year", "Fiscal year", "Total cost (USD)")
    fig.tight_layout()
    return fig


def plot_top_institutes(c2: pd.DataFrame, pal: dict, core_only: bool = False):
    """C2: horizontal stacked bars, core and expanded-only funding per institute.

    With ``core_only`` only core-term funding is drawn, labelled in dollars.
    """
    import matplotlib.pyplot as plt

    d = c2.reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(d) + 1.2))
    y = range(len(d))
    ax.barh(y, d["core_funding"], color=pal["core"], label="Core terms")
    if not core_only:
        ax.barh(
            y,
            d["expanded_funding"],
            left=d["core_funding"],
            color=pal["expanded"],
            label="Expanded terms only",
        )
    for i, r in d.iterrows():
        end = r["core_funding"] if core_only else r["total_funding"]
        text = (
            billions(end)
            if core_only
            else f"{billions(end)}, {r['core_pct']:.0f}% core"
        )
        ax.text(end, i, f"  {text}", va="center", fontsize=8)
    ax.set_yticks(list(y), d["label"])
    ax.invert_yaxis()
    top = d["core_funding"] if core_only else d["total_funding"]
    ax.set_xlim(0, top.max() * 1.35)
    _usd_axis(ax.xaxis)
    if not core_only:
        ax.legend(loc="lower right", frameon=False)
    _style(ax, "Funding by institute", "Total cost (USD)")
    fig.tight_layout()
    return fig


def plot_institutes_by_year(c3: tuple, pal: dict):
    """C3: one line per top institute, remaining institutes as a shaded band."""
    import matplotlib.pyplot as plt

    top, other = c3
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.fill_between(other.index, 0, other.values, color=pal["other"], alpha=0.35)
    ax.text(
        other.index[-1] + 0.3,
        other.values[-1],
        "All other institutes",
        va="center",
        fontsize=8,
    )
    ends = top.iloc[-1].tolist()
    ys = spread_labels(ends, 0.05 * max(other.max(), top.max().max()))
    for name, y in zip(top.columns, ys):
        c = pal["institutes"].get(name, pal["other"])
        ax.plot(top.index, top[name], color=c, linewidth=2)
        ax.text(top.index[-1] + 0.3, y, name, va="center", color=c, fontsize=8)
    ax.set_xlim(top.index.min(), top.index.max() + 5)
    _usd_axis(ax.yaxis)
    _style(
        ax,
        f"Funding per fiscal year, {len(top.columns)} largest pilot institutes",
        "Fiscal year",
        "Total cost (USD)",
    )
    fig.tight_layout()
    return fig


def plot_clinical_research_by_year(c4: pd.DataFrame, pal: dict):
    """C4: stacked area, research funding below clinical funding."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.stackplot(
        c4.index,
        c4["Research"],
        c4["Clinical"],
        colors=[pal["Research"], pal["Clinical"]],
    )
    last = c4.iloc[-1]
    x = c4.index[-1] + 0.3
    ax.text(x, last["Research"] / 2, "Research", va="center", color=pal["Research"])
    ax.text(
        x,
        last["Research"] + last["Clinical"] / 2,
        "Clinical",
        va="center",
        color=pal["Clinical"],
    )
    ax.set_xlim(c4.index.min(), c4.index.max() + 3)
    _usd_axis(ax.yaxis)
    _style(
        ax,
        "Funding per fiscal year, clinical and research grants",
        "Fiscal year",
        "Total cost (USD)",
    )
    fig.tight_layout()
    return fig


def term_table(cross: pd.DataFrame) -> pd.DataFrame:
    """C5/C6 table: one row per term, clinical and research funding and counts."""
    t = cross.pivot_table(
        index="term",
        columns="category",
        values=["total_funding", "grant_count"],
        aggfunc="sum",
        fill_value=0,
    )
    out = pd.DataFrame(index=t.index)
    for cat in ("Clinical", "Research"):
        out[f"{cat} grants"] = t["grant_count"].get(cat, 0).astype(int)
        out[f"{cat} funding"] = t["total_funding"].get(cat, 0.0)
    out["Total funding"] = out["Clinical funding"] + out["Research funding"]
    out["Clinical share of funding"] = out["Clinical funding"] / out["Total funding"]
    return out.sort_values("Total funding", ascending=False).reset_index()


def plot_terms_clinical_research(cross: pd.DataFrame, pal: dict, title: str):
    """C5/C6: dodged horizontal bars, clinical and research funding per term."""
    import matplotlib.pyplot as plt

    t = term_table(cross)
    fig, ax = plt.subplots(figsize=(8, 0.55 * len(t) + 1.4))
    h = 0.38
    for k, cat in enumerate(("Research", "Clinical")):
        ys = [i + (k - 0.5) * h for i in range(len(t))]
        ax.barh(ys, t[f"{cat} funding"], height=h, color=pal[cat])
        # label each series once, at the top bar
        ax.text(
            t[f"{cat} funding"].iloc[0],
            ys[0],
            f"  {cat}",
            va="center",
            color=pal[cat],
            fontsize=8,
        )
    ax.set_yticks(range(len(t)), t["term"])
    ax.invert_yaxis()
    _usd_axis(ax.xaxis)
    ax.set_xlim(0, t[["Research funding", "Clinical funding"]].values.max() * 1.25)
    _style(ax, title, "Total cost (USD)")
    fig.tight_layout()
    return fig


# ---------------------------------------------------------------------------
# Section B: grading samples
# ---------------------------------------------------------------------------

# Paths are relative to data_root(). ``design`` says how each sample was drawn
# and names the script or file that records it; sizes, years, institutes and
# overlaps are computed by ``sample_overview``, not written here.
SAMPLES = {
    "pilot_12ic": dict(
        name="12-institute pilot",
        path="data/pilot_sample_12IC_tiered_seed42.csv",
        design="Random sample from the unified dataset, stratified by institute and year "
        "at tiered rates per institute; P30 grants excluded unless NIH_SPENDING_CATS "
        "contains 'clinical' (scripts/sample_grants.py).",
    ),
    "pilot_ca_fy20_24": dict(
        name="Pilot NCI subset, FY2020-2024",
        path="data/pilot_CA_fy2020-2024_n1000_seed42.csv",
        design="Random draw of NCI grants from the 12-institute pilot, recent fiscal years.",
    ),
    "pilot_nonca_fy20_24": dict(
        name="Pilot non-NCI subset, FY2020-2024",
        path="data/pilot_nonCA_fy2020-2024_n4500_seed42.csv",
        design="Random draw of non-NCI grants from the 12-institute pilot, recent fiscal years.",
    ),
    "nci_v31": dict(
        name="NCI v3.1",
        path="data/nci_sample_v31_seed42.csv",
        design="The NCI grants of the 12-institute pilot.",
    ),
    "nci_100": dict(
        name="NCI 100 (Pi queue)",
        path="logs/2026-12-10_nci-100_pi-astra/queue.jsonl",
        design="The grants queued for the Pi run, drawn from NCI v3.1.",
    ),
    "selective_v1": dict(
        name="Selective v1 (NCI)",
        path="data/selective_v1_nci.csv",
        design="NCI grants combining gold-labeled grants, a random draw, and grants on which "
        "earlier models disagreed (column SOURCE).",
    ),
    "niehs_320": dict(
        name="NIEHS 300 + 20",
        path="data/niehs300_plus_grant_abstracts_v31.csv",
        design="NIEHS grants drawn per fiscal year (scripts/sample_ic_by_year.py) plus "
        "grants from grant_abstracts_v31.csv (column SOURCE).",
    ),
    "niehs_all": dict(
        name="NIEHS, all biomarker grants",
        path="data/niehs_biomarker_FY2004-2024_with_abstracts.csv",
        design="All NIEHS grants in the unified dataset, with abstracts joined.",
    ),
}


def read_sample(path: Path) -> list[dict]:
    """Rows of a sample file as string dicts (CSV, or JSONL queue)."""
    path = Path(path)
    if path.suffix == ".jsonl":
        out = []
        with path.open() as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    out.append(
                        {
                            "APPLICATION_ID": str(r.get("application_id", "")),
                            "FY": str(r.get("fy", "")),
                            "ADMINISTERING_IC": str(r.get("ic", "")),
                            "PROJECT_TITLE": r.get("title") or "",
                            "ABSTRACT_TEXT": r.get("abstract") or "",
                        }
                    )
        return out
    csv.field_size_limit(10**9)
    with path.open(newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def abstract_status(records: list[dict], to_sample=None) -> pd.DataFrame:
    """Gradability of each record, decided exactly as the grader decides it.

    Uses ``inspect_task.record_to_sample`` so a "missing" abstract
    (HAS_ABSTRACT false or empty text) and the placeholder / title-only /
    unreadable rules match what a grading run would skip. Returns columns
    APPLICATION_ID and ``unusable`` (empty string when gradable).
    """
    if to_sample is None:
        from inspect_task import record_to_sample as to_sample
    rows = []
    for r in records:
        md = to_sample(
            {k: ("" if v is None else str(v)) for k, v in r.items()}
        ).metadata
        rows.append(
            {
                "APPLICATION_ID": str(r.get("APPLICATION_ID", "")),
                "unusable": ""
                if md.get("has_abstract")
                else md.get("abstract_unusable", "missing"),
            }
        )
    return pd.DataFrame(rows, columns=["APPLICATION_ID", "unusable"])


def sample_overview(
    root: Path, samples: dict = SAMPLES, to_sample=None, reference: str = "pilot_12ic"
):
    """One row per sample: size, institutes, years, overlap, abstract usability.

    ``in <reference>`` counts each sample's grants that are also in the
    ``reference`` sample. ``SOURCE`` summarises that column when present.
    Returns (overview table, {sample key: abstract_status frame}).
    """
    rows, status = [], {}
    ref_ids: set = set()
    if reference in samples and (Path(root) / samples[reference]["path"]).exists():
        ref_ids = {
            r["APPLICATION_ID"]
            for r in read_sample(Path(root) / samples[reference]["path"])
        }
    for key, s in samples.items():
        path = Path(root) / s["path"]
        if not path.exists():
            rows.append({"sample": s["name"], "grants": "file not found"})
            continue
        recs = read_sample(path)
        st = abstract_status(recs, to_sample)
        status[key] = st
        fy = pd.to_numeric(
            pd.Series([r.get("FY") or r.get("YEAR") for r in recs]), errors="coerce"
        )
        ics = sorted({r.get("ADMINISTERING_IC", "") for r in recs} - {""})
        reasons = st["unusable"].value_counts()
        row = {
            "sample": s["name"],
            "file": Path(s["path"]).name,
            "grants": len(recs),
            "unique IDs": st["APPLICATION_ID"].nunique(),
            "institutes": len(ics) if len(ics) > 3 else ", ".join(ics),
            "fiscal years": f"{int(fy.min())}-{int(fy.max())}"
            if fy.notna().any()
            else "",
            f"in {samples[reference]['name']}"
            if reference in samples
            else "in reference": int(st["APPLICATION_ID"].isin(ref_ids).sum()),
            "SOURCE": "; ".join(
                f"{k}: {v}"
                for k, v in pd.Series(
                    [r["SOURCE"] for r in recs if r.get("SOURCE")], dtype=object
                )
                .value_counts()
                .items()
            ),
            "usable abstract": int((st["unusable"] == "").sum()),
        }
        for reason in ("missing", "empty", "placeholder", "title_only"):
            row[f"unusable: {reason}"] = int(reasons.get(reason, 0))
        rows.append(row)
    return pd.DataFrame(rows), status


# ---------------------------------------------------------------------------
# Section C: grading runs
# ---------------------------------------------------------------------------

_CONS = "logs/2026-11-09_nci-3718-niehs-320_opus-sonnet-5.5_consolidated/"

# Runs shown in the report. A run is listed here if the run log marks its log
# file "USE THIS", or if an analysis below needs it; ``manifest_flags`` reports
# which is which. ``logs`` are read in order; a later log only replaces grants
# that are not valid in an earlier one (refusal retries). ``cache_labels``
# ({log index: label}) reuses grade caches written by earlier analyses.
RUNS = {
    "opus_nci": dict(
        model="Claude Opus 5.5",
        transport="Inspect, Anthropic API",
        sample="nci_v31",
        date="2026-11-06",
        logs=[
            _CONS
            + "2026-11-06T19-12-37-00-00_biomarker-grading_WMhKp7XSZB9fKqnTcSPDe7.eval",
            "logs/2026-11-06_nci-6-refused_opus-5.5_retry/"
            "2026-11-06T20-02-09-00-00_biomarker-grading_MCvTUj3X7AFYkaAfeZieEk.eval",
        ],
    ),
    "sonnet_nci": dict(
        model="Claude Sonnet 5.5",
        transport="Inspect, Anthropic API",
        sample="nci_v31",
        date="2026-11-06",
        logs=[
            _CONS
            + "2026-11-06T19-12-43-00-00_biomarker-grading_KMNwUYE8RSF95zPrGkWTuP.eval"
        ],
    ),
    "sonnet_niehs320": dict(
        model="Claude Sonnet 5.5",
        transport="Inspect, Anthropic API",
        sample="niehs_320",
        date="2026-11-06",
        logs=[
            _CONS
            + "2026-11-06T19-24-51-00-00_biomarker-grading_7LgXVqkGbEfJhLhPebnSyh.eval"
        ],
    ),
    "astra_pilot": dict(
        cache_labels={0: "astra_pilot_2026-12-04"},
        model="GPT-6 Astra",
        transport="Codex CLI, imported to Inspect",
        sample="pilot_12ic",
        date="2026-11-06 to 2026-12-04",
        logs=[
            "logs/2026-12-04_pilot-20427_codex-astra_inspect/scored/"
            "2026-12-04T23-48-20+00-00_biomarker-grading-cli-import_813a4f87ba844920910897.eval"
        ],
    ),
    "opus_pilot_nonca": dict(
        cache_labels={0: "opus_nonCA_2026-12-07"},
        model="Claude Opus 5.5",
        transport="Inspect, Anthropic API",
        sample="pilot_nonca_fy20_24",
        date="2026-12-07",
        logs=[
            "logs/2026-12-07_pilot-nonCA-fy20-24-4500_opus-5.5/"
            "2026-12-07T16-58-02-00-00_biomarker-grading_g6PLNdAhscW4YVNfUbD5bK.eval"
        ],
    ),
    "opus_pilot_ca": dict(
        cache_labels={0: "opus_CA_2026-12-07"},
        model="Claude Opus 5.5",
        transport="Inspect, Anthropic API",
        sample="pilot_ca_fy20_24",
        date="2026-12-07",
        logs=[
            "logs/2026-12-07_pilot-CA-fy20-24-1000_opus-5.5/"
            "2026-12-07T20-50-17-00-00_biomarker-grading_2R8FwWcZMnznYPFwCs9APg.eval"
        ],
    ),
    "astra_niehs": dict(
        model="GPT-6 Astra",
        transport="Codex CLI (results.jsonl)",
        sample="niehs_all",
        date="2026-12-08",
        logs=["logs/2026-12-08_niehs-7581_codex-astra/results.jsonl"],
    ),
    # 20% stratified sample of screening units, all institutes; one grade per
    # unit (design: scripts/unit_sample_tables.py; issue #77)
    "luna_20pct": dict(
        model="GPT-6 Luna",
        transport="Inspect, pi CLI (ChatGPT sign-in)",
        sample="screen_20pct",
        design="unit_sample",
        date="2026-12-17",
        queue="logs/2026-12-16_step0-screen-20pct-stratified_pi-luna/queue.jsonl",
        screen_logs=[
            "logs/2026-12-16_step0-screen-20pct-stratified_pi-luna/results.jsonl",
            "logs/2026-12-17_step0-screen-20pct-remaining-563_pi-luna-inspect/"
            "2026-12-17T18-22-22-00-00_step0-screen_ANezpWwQuaKV7Yqg6sXLJX.eval",
        ],
        logs=[
            "logs/2026-12-17_full-rubric-20pct-batch1-2000_pi-luna-inspect/"
            "2026-12-17T19-01-55-00-00_biomarker-grading_45hYk9t3dwJN627yw9Wx9R.eval",
            "logs/2026-12-17_full-rubric-20pct-batch2-3000_pi-luna-inspect/"
            "2026-12-17T20-35-21-00-00_biomarker-grading_SxDKJU2nhWrKKQC8ASFgnu.eval",
            "logs/2026-12-17_full-rubric-20pct-batch3-3000_pi-luna-inspect/"
            "2026-12-17T22-55-51-00-00_biomarker-grading_Zfba5qWohEMxYneTs9KLW6.eval",
            "logs/2026-12-17_full-rubric-20pct-batch4-3000_pi-luna-inspect/"
            "2026-12-18T01-33-12-00-00_biomarker-grading_HASxWWmBVdtLkBncHBvd47.eval",
            "logs/2026-12-18_full-rubric-20pct-batch5-2400_pi-luna-inspect/"
            "2026-12-18T03-56-48-00-00_biomarker-grading_hGBJoyFFFbJZ7PGw7hgZZW.eval",
            "logs/2026-12-18_full-rubric-20pct-batch6-2332_pi-luna-inspect/"
            "2026-12-18T05-56-43-00-00_biomarker-grading_bEodWMSiHHwArimJ4p6ieS.eval",
        ],
        retry_logs=[
            "logs/2026-12-17_full-rubric-20pct-batch2-truncated-3_pi-luna-inspect_retry/"
            "2026-12-17T22-55-25-00-00_biomarker-grading_injt7eb9W2TBZFaPEdvNrP.eval",
            "logs/2026-12-17_full-rubric-20pct-batch3-invalid-2_pi-luna-inspect_retry/"
            "2026-12-18T01-32-46-00-00_biomarker-grading_7PC9JSQoqU5EYSB5xBZSbw.eval",
            "logs/2026-12-18_full-rubric-20pct-batch4to6-invalid-retry_pi-luna-inspect_retry/"
            "2026-12-18T07-49-57-00-00_biomarker-grading_ZMi8Ax53DVEnNBsuC5av5f.eval",
        ],
    ),
}
# Set B extended to FY2025 (Dec 18): the same Luna run plus a 20% institute-stratified
# sample of the 4,719 grants new in FY2025, screened and graded with the same prompts.
# Units already in the 2004-2024 pool keep their sampling stratum and grade; dollars
# come from the 2004-2025 corpus.
RUNS["luna_20pct_2025"] = dict(
    RUNS["luna_20pct"],
    date="2026-12-18",
    corpus="data/nih_biomarker_corpus_2004-2025.csv",
    base_corpus="data/nih_biomarker_corpus_2004-2024.csv",
    years="FY2004–2025",
    queue=[
        RUNS["luna_20pct"]["queue"],
        "logs/2026-12-18_step0-screen-fy2025-20pct_pi-luna/queue.jsonl",
    ],
    screen_logs=[
        *RUNS["luna_20pct"]["screen_logs"],
        "logs/2026-12-18_step0-screen-fy2025-944_pi-luna-inspect/"
        "2026-12-18T17-41-59-00-00_step0-screen_Dajsw7VJkk4c78JNSb4i9e.eval",
    ],
    logs=[
        *RUNS["luna_20pct"]["logs"],
        "logs/2026-12-18_full-rubric-fy2025-859_pi-luna-inspect/"
        "2026-12-18T17-52-25-00-00_biomarker-grading_nbvLgGNgSSVeB9Btm2A3GA.eval",
    ],
    retry_logs=[
        *RUNS["luna_20pct"]["retry_logs"],
        "logs/2026-12-18_full-rubric-fy2025-invalid-2_pi-luna-inspect_retry/"
        "2026-12-18T18-34-01-00-00_biomarker-grading_K2cY4VXVBPRomqrR2VTsWX.eval",
    ],
)
RUNS.update({
    "astra_nci100_pi": dict(
        model="GPT-6 Astra",
        transport="Pi CLI (results.jsonl)",
        sample="nci_100",
        date="2026-12-10",
        logs=["logs/2026-12-10_nci-100_pi-astra/results.jsonl"],
    ),
})


def manifest_flags(manifest: Path, runs: dict = RUNS) -> dict:
    """{run key: True if any of its log files has a run-log row saying USE THIS}.

    Only ``log_path`` and ``reason`` are read; ``reason`` is searched for the
    marker and otherwise never returned.
    """
    flagged: set[str] = set()
    with Path(manifest).open(newline="") as f:
        for row in csv.DictReader(f):
            if "USE THIS" in (row.get("reason") or ""):
                flagged.add(Path(row.get("log_path") or "").name)
    return {k: any(Path(p).name in flagged for p in r["logs"]) for k, r in runs.items()}


def merge_retry(base: list[dict], retry: list[dict]) -> list[dict]:
    """Replace grants that are not valid in ``base`` with valid ``retry`` rows."""
    fix = {r["sample_id"]: r for r in retry if r["status"] == "valid"}
    return [fix.get(r["sample_id"], r) if r["status"] != "valid" else r for r in base]


def load_runs(
    root: Path, runs: dict = RUNS, cache_dir: Path | None = None
) -> pd.DataFrame:
    """Per-grant grade table for every run, with a ``run`` column."""
    from scripts.eval_grades import load_grades

    root = Path(root)
    cache_dir = cache_dir or root / "data/derived/eval_grades"
    frames = []
    for key, r in runs.items():
        rows: list[dict] = []
        for i, p in enumerate(r["logs"]):
            path = root / p
            label = r.get("cache_labels", {}).get(i, f"{key}__{i}")
            got = load_grades({label: path}, cache_dir)
            # unit_sample runs list batches of distinct grants, not retries
            if i == 0:
                rows = got
            elif r.get("design") == "unit_sample":
                rows = rows + got
            else:
                rows = merge_retry(rows, got)
        for j, p in enumerate(r.get("retry_logs", [])):
            label = f"{key}__retry{j}"
            rows = merge_retry(rows, load_grades({label: root / p}, cache_dir))
        f = pd.DataFrame(rows).astype(str).replace({"nan": "", "None": ""})
        f["run"] = key
        frames.append(f)
    return pd.concat(frames, ignore_index=True)


def combine_runs(grades: pd.DataFrame, keys: list[str], new_key: str) -> pd.DataFrame:
    """Rows of ``keys`` relabelled as one run ``new_key`` (e.g. two halves of a sample)."""
    sub = grades[grades["run"].isin(keys)].copy()
    if sub["sample_id"].duplicated().any():
        raise ValueError(f"runs {keys} grade some grants more than once")
    sub["run"] = new_key
    return sub


STATUS_ORDER = [
    "valid",
    "refused",
    "invalid_codes",
    "unparseable",
    "timeout",
    "runner_error",
    "unscored",
]


def run_status_table(
    grades: pd.DataFrame,
    runs: dict = RUNS,
    flags: dict | None = None,
    samples: dict = SAMPLES,
) -> pd.DataFrame:
    """One row per run: model, transport, sample, and grant counts by status."""
    counts = grades.groupby(["run", "status"]).size().unstack(fill_value=0)
    rows = []
    for key, r in runs.items():
        c = counts.loc[key] if key in counts.index else pd.Series(dtype=int)
        row = {
            "run": key,
            "model": r["model"],
            "transport": r["transport"],
            "sample": samples[r["sample"]]["name"],
            "date": r["date"],
        }
        if flags is not None:
            row["run log: USE THIS"] = "yes" if flags.get(key) else "no"
        row["graded"] = int(c.sum())
        for s in STATUS_ORDER:
            if s in c.index and c[s]:
                row[s] = int(c[s])
        rows.append(row)
    out = pd.DataFrame(rows)
    for s in STATUS_ORDER:
        if s in out.columns:
            out[s] = out[s].fillna(0).astype(int)
    return out


# ---------------------------------------------------------------------------
# Section D: grade distributions
# ---------------------------------------------------------------------------


def add_gate(valid: pd.DataFrame) -> pd.DataFrame:
    """Add ``gate``: the Step 0 exit code, or BIOMARKER for any other Dim 1 code."""
    v = valid.copy()
    v["gate"] = v["dim1_primary"].where(v["dim1_primary"].isin(NULL_DIM23), BIOMARKER)
    return v


def code_distribution(
    valid: pd.DataFrame,
    col: str,
    by: str = "run",
    past_gate_only: bool = False,
    counts: bool = True,
) -> pd.DataFrame:
    """Counts and within-group shares of the codes in ``col``, one column per group.

    Cells read "share (count)", or "share" with ``counts=False``. With ``past_gate_only`` only grants whose Dim 1
    primary code is not a Step 0 exit code are counted (Dim 2 and Dim 3).
    """
    v = valid
    if past_gate_only:
        v = v[~v["dim1_primary"].isin(NULL_DIM23)]
    ct = pd.crosstab(v[col], v[by])
    share = ct / ct.sum()
    out = pd.DataFrame(index=ct.index)
    for g in ct.columns:
        out[g] = [
            (f"{s:.1%} ({n})" if counts else f"{s:.1%}") if n else ""
            for s, n in zip(share[g], ct[g])
        ]
    out.loc["n grants"] = [str(int(ct[g].sum())) for g in ct.columns]
    order = ct.sum(axis=1).sort_values(ascending=False).index.tolist() + ["n grants"]
    return out.loc[order].rename_axis(col)


def share_past_gate(valid: pd.DataFrame, by) -> pd.DataFrame:
    """Per group: valid grants, grants past Step 0, and that share."""
    v = valid.assign(past=~valid["dim1_primary"].isin(NULL_DIM23))
    g = (
        v.groupby(by)["past"]
        .agg(["size", "sum"])
        .rename(columns={"size": "valid grants", "sum": "past Step 0"})
    )
    g["share past Step 0"] = g["past Step 0"] / g["valid grants"]
    return g.reset_index()


def plot_share_past_gate(
    table: pd.DataFrame,
    label_col: str,
    color_col: str | None,
    colors: dict,
    title: str,
    default_color: str,
):
    """Horizontal bars of the share past Step 0, labeled with share and n."""
    import matplotlib.pyplot as plt

    t = table.reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(t) + 1.2))
    cs = (
        [colors.get(c, default_color) for c in t[color_col]]
        if color_col
        else default_color
    )
    ax.barh(range(len(t)), t["share past Step 0"], color=cs)
    for i, r in t.iterrows():
        ax.text(
            r["share past Step 0"],
            i,
            f"  {r['share past Step 0']:.0%} of {int(r['valid grants']):,}",
            va="center",
            fontsize=8,
        )
    ax.set_yticks(range(len(t)), t[label_col])
    ax.invert_yaxis()
    ax.set_xlim(0, 1.2)
    ax.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0%", "25%", "50%", "75%", "100%"])
    _style(ax, title, "Share of validly graded grants with a biomarker code")
    fig.tight_layout()
    return fig


# ---------------------------------------------------------------------------
# Section E: agreement
# ---------------------------------------------------------------------------


def pair_frame(
    grades: pd.DataFrame, run_a: str, run_b: str, exclude: set | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Grants graded by both runs.

    Returns (all shared grants with both statuses, grants valid in both minus
    ``exclude``). Columns get suffixes ``_a`` and ``_b``; ``ic`` comes from
    run A, else run B, else "institute unrecorded"; ``gate_a``/``gate_b`` hold
    the Step 0 gate.
    """
    a = grades[grades["run"] == run_a]
    b = grades[grades["run"] == run_b]
    m = a.merge(b, on="sample_id", suffixes=("_a", "_b"))
    m["ic"] = m["ic_a"].where(m["ic_a"] != "", m["ic_b"])
    m["ic"] = m["ic"].where(m["ic"] != "", "institute unrecorded")
    both = m[(m["status_a"] == "valid") & (m["status_b"] == "valid")]
    if exclude:
        both = both[~both["sample_id"].isin(exclude)]
    both = both.copy()
    for s in ("a", "b"):
        both[f"gate_{s}"] = both[f"dim1_primary_{s}"].where(
            both[f"dim1_primary_{s}"].isin(NULL_DIM23), BIOMARKER
        )
    return m, both


def _fmt(x, nd=2):
    return (
        "" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{nd}f}"
    )


def kappa_row(name, a, b, strata=None, n_boot=2000, min_n=MIN_N, seed=0) -> dict:
    """Cohen's kappa with a grant-level percentile bootstrap CI.

    Resamples within ``strata`` when given. Suppressed below ``min_n`` grants.
    """
    n = len(a)
    if n < min_n:
        return {
            "subset": name,
            "n": n,
            "kappa": f"suppressed (n<{min_n})",
            "95% CI": "",
        }
    r = bootstrap_ci(
        list(a),
        list(b),
        cohen_kappa,
        strata=None if strata is None else list(strata),
        n_boot=n_boot,
        seed=seed,
    )
    note = (
        f" ({r['undefined_share']:.0%} undefined)" if r["undefined_share"] > 0 else ""
    )
    return {
        "subset": name,
        "n": n,
        "kappa": _fmt(r["estimate"]),
        "95% CI": f"{_fmt(r['lo'])} to {_fmt(r['hi'])}{note}",
    }


def agreement_table(both: pd.DataFrame, n_boot=2000, min_n=MIN_N) -> pd.DataFrame:
    """Kappa per dimension: gate on all grants, Dims 1-3 where both are past the gate."""
    g = both[(both["gate_a"] == BIOMARKER) & (both["gate_b"] == BIOMARKER)]
    strata_all = both["ic"] if both["ic"].nunique() > 1 else None
    strata_g = g["ic"] if g["ic"].nunique() > 1 else None
    rows = [
        kappa_row(
            "Step 0 gate (all grants)",
            both["gate_a"],
            both["gate_b"],
            strata_all,
            n_boot,
            min_n,
        ),
        kappa_row(
            "Dim 1 primary (both past gate)",
            g["dim1_primary_a"],
            g["dim1_primary_b"],
            strata_g,
            n_boot,
            min_n,
        ),
        kappa_row(
            "Dim 2 primary (both past gate)",
            g["dim2_primary_a"],
            g["dim2_primary_b"],
            strata_g,
            n_boot,
            min_n,
        ),
        kappa_row(
            "Dim 3 (both past gate)",
            g["dim3_code_a"],
            g["dim3_code_b"],
            strata_g,
            n_boot,
            min_n,
        ),
    ]
    return pd.DataFrame(rows)


def by_institute(
    both: pd.DataFrame, col: str, n_boot=2000, min_n=MIN_N, past_gate=False
) -> pd.DataFrame:
    """Kappa for ``col`` (stem, e.g. ``gate`` or ``dim1_primary``) overall and per institute."""
    d = both
    if past_gate:
        d = d[(d["gate_a"] == BIOMARKER) & (d["gate_b"] == BIOMARKER)]
    rows = [
        kappa_row(
            "All institutes", d[f"{col}_a"], d[f"{col}_b"], d["ic"], n_boot, min_n
        )
    ]
    for ic in d["ic"].value_counts().index:
        s = d[d["ic"] == ic]
        rows.append(kappa_row(ic, s[f"{col}_a"], s[f"{col}_b"], None, n_boot, min_n))
    return pd.DataFrame(rows)


def companions(a, b) -> pd.DataFrame:
    """Kappa, maximum kappa for these marginals, Krippendorff's alpha, Stuart-Maxwell."""
    a, b = list(a), list(b)
    sm = stuart_maxwell(a, b)
    return pd.DataFrame(
        [
            {
                "n": len(a),
                "Cohen's kappa": _fmt(cohen_kappa(a, b)),
                "kappa max (given marginals)": _fmt(kappa_max(a, b)),
                "Krippendorff alpha (nominal)": _fmt(krippendorff_alpha_nominal(a, b)),
                "Stuart-Maxwell chi2": _fmt(sm["statistic"], 1),
                "df": sm["df"],
                "p": f"{sm['p_value']:.2g}",
            }
        ]
    )


def code_table(a, b, name_a: str, name_b: str, min_n=MIN_N) -> pd.DataFrame:
    """Per-code one-vs-rest kappa and positive agreement; small codes suppressed."""
    t = pd.DataFrame(per_code(list(a), list(b)))
    t = t.rename(
        columns={
            "n_rater_a": f"n {name_a}",
            "n_rater_b": f"n {name_b}",
            "n_both": "n both",
            "positive_agreement": "positive agreement",
        }
    )
    small = (t[f"n {name_a}"] + t[f"n {name_b}"]) < min_n
    for c in ("kappa", "positive agreement"):
        t[c] = ["suppressed" if s else _fmt(v) for v, s in zip(t[c], small)]
    return (
        t.drop(columns="n")
        .sort_values(f"n {name_a}", ascending=False)
        .reset_index(drop=True)
    )


def joint_agreement(
    both: pd.DataFrame, n_boot=2000, min_n=MIN_N
) -> tuple[pd.DataFrame, dict]:
    """Chained agreement: each stage among grants matching at every earlier stage.

    Also returns the count of grants with the same primary code on every
    dimension that applies (for exit-code grants, the exit code alone).
    """

    def strata(d):
        return d["ic"] if d["ic"].nunique() > 1 else None

    d = both
    rows = [
        kappa_row(
            "Step 0 gate (all grants)",
            d["gate_a"],
            d["gate_b"],
            strata(d),
            n_boot,
            min_n,
        )
    ]
    d = d[(d["gate_a"] == d["gate_b"]) & (d["gate_a"] == BIOMARKER)]
    rows.append(
        kappa_row(
            "Dim 1, given matching biomarker gate",
            d["dim1_primary_a"],
            d["dim1_primary_b"],
            strata(d),
            n_boot,
            min_n,
        )
    )
    d = d[d["dim1_primary_a"] == d["dim1_primary_b"]]
    rows.append(
        kappa_row(
            "Dim 2, given matching Dim 1",
            d["dim2_primary_a"],
            d["dim2_primary_b"],
            strata(d),
            n_boot,
            min_n,
        )
    )
    d = d[d["dim2_primary_a"] == d["dim2_primary_b"]]
    rows.append(
        kappa_row(
            "Dim 3, given matching Dim 1 and Dim 2",
            d["dim3_code_a"],
            d["dim3_code_b"],
            strata(d),
            n_boot,
            min_n,
        )
    )

    same_gate = both[both["gate_a"] == both["gate_b"]]
    exit_only = same_gate["gate_a"] != BIOMARKER
    full = (same_gate["dim1_primary_a"] == same_gate["dim1_primary_b"]) & (
        exit_only
        | (
            (same_gate["dim2_primary_a"] == same_gate["dim2_primary_b"])
            & (same_gate["dim3_code_a"] == same_gate["dim3_code_b"])
        )
    )
    return pd.DataFrame(rows), {"n": len(both), "all_match": int(full.sum())}


def crosstab(a, b, name_a: str, name_b: str) -> pd.DataFrame:
    """Count table, rows = rater A codes, columns = rater B codes, most used first."""
    ct = pd.crosstab(pd.Series(list(a), name=name_a), pd.Series(list(b), name=name_b))
    cats = sorted(
        set(ct.index) | set(ct.columns),
        key=lambda c: -(ct.sum(axis=1).get(c, 0) + ct.sum(axis=0).get(c, 0)),
    )
    return ct.reindex(index=cats, columns=cats, fill_value=0)
