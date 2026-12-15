"""Sub-project links and record units (moved from the report branch).

Moved verbatim from ``scripts/biomarker_report.py`` on
``analysis/grading-report`` (PR #64) so that the corpus build
(``scripts/build_corpus.py``) and the report share one definition:
``SAME``/``DIFFERS``/``NOT_COMPARABLE``, ``subproject_relations``,
``pool_records``, ``abstract_key``, ``LINK_COLUMNS``,
``read_subproject_links`` and ``load_subproject_links``. Once both branches
are merged, ``biomarker_report`` should import these from here.

A grant (core project) is a unit; a sub-project record of a multi-component
grant whose abstract is not the SAME as its parent award-year's is its own
unit (``unit_id`` 'core / SUBPROJECT_ID'). ``abstract_key`` (whitespace
collapsed, md5) is used only for that SAME/DIFFERS relation.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd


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


def abstract_key(text: pd.Series) -> pd.Series:
    """A key that is equal for abstracts equal after collapsing whitespace."""
    norm = text.fillna("").astype(str).str.split().str.join(" ")
    return norm.map(lambda x: hashlib.md5(x.encode()).hexdigest() if x else "")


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
