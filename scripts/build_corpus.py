"""Build the 13-institute corpus with the best available abstract per record.

Scope: records of data/nih_biomarker_unified_2004-<FY>.csv (FY = --last-fy,
default 2024) from the institutes in ICS, after ``sample_grants.load_grants``'s
P30 rule (P30 kept only when NIH_SPENDING_CATS contains "clinical"). Plan:
docs/plans/2026-12-15-full-corpus-step0-screen.md (Steps 1-4).

Subcommands (paths are relative to --root, the checkout that holds data/):

  inventory  Step 1, no network. Bulk files present, records per FY x
             institute, unusable bulk abstracts per FY by reason, sub-project
             units and distinct (unit, abstract) pairs before recovery.
             -> data/derived/full-corpus/inventory.md
  recover    Step 2, calls the RePORTER API for every unusable bulk abstract
             in scope that is not already cached (recover_abstracts'
             functions; <=500 IDs per request, 1 request/s; the shared cache
             data/derived/abstract-recovery/reporter_api_cache.json is
             written after every batch, so a rerun resumes).
             -> data/derived/full-corpus/corpus_13IC_api_recovery{.csv,_summary.md}
  build      Steps 3-4, no network. Writes data/nih_biomarker_corpus_2004-2024.csv
             only if every check passes (exit 1 otherwise), plus
             data/derived/full-corpus/{build_summary.md, reconciliation_fy_ic.csv,
             spot_check_api_50.csv}.

Corpus columns: every unified column (values as read), then
  SUBPROJECT_ID, PARENT_APPLICATION_IDS   from the bulk ExPORTER project files
      (subproject_links.load_subproject_links; filled for the core projects
      that have a sub-project record in scope; parents = records of the same
      core project and FY without a SUBPROJECT_ID, ";"-joined)
  IS_SUBPROJECT, SUBPROJECT_RELATION, OWN_UNIT, SCREEN_UNIT_ID
      (subproject_links.pool_records: the core project, or
      "core / SUBPROJECT_ID" for a sub-project record whose abstract is not
      the same as its parent award-year's). Units are formed after API
      recovery: a record whose abstract was recovered is compared by its
      recovered text (apply_recovered); every other record by its bulk text.
  ABSTRACT_TEXT      usable bulk text as read from RePORTER_PRJABS_C_FY*.zip;
                     else usable RePORTER API text (NUL bytes removed); else
                     the bulk text as read (possibly blank or a placeholder)
  ABSTRACT_SOURCE    exporter_bulk | reporter_api | none (no usable text)
  ABSTRACT_USABLE, ABSTRACT_UNUSABLE_REASON
                     inspect_task.record_to_sample on the corpus row
  BULK_UNUSABLE_REASON, API_STATE, API_UNUSABLE_REASON
                     the bulk verdict and, where bulk was unusable, the API's
  ABSTRACT_HASH      sha256 of scripts.abstract_text.normalize(ABSTRACT_TEXT);
                     blank when the abstract is unusable
  AWARD_NOTICE_DATE  from RePORTER_PRJ_C_FY*.csv, as YYYY-MM-DD; blank when
                     the bulk file has none
  SCREEN_ABSTRACT    True on the one record per unit whose abstract Step 0
                     screens (screen_records): the unit's latest fiscal year
                     with a usable abstract; within that year, the latest
                     award record: latest AWARD_NOTICE_DATE (a blank date ranks
                     below any date), then highest APPLICATION_ID (as an
                     integer). False elsewhere; units with no usable abstract
                     have no screen record.

Inputs: run bash scripts/download-dataset.sh in the checkout used as --root
for the unified and pilot CSVs. Supply annual project CSVs and abstract zips
via --abs-dir (default ~/Downloads). Historical recovery checks ship with
this script in data/pr58_recovery_checks.csv.

--last-fy FY (default 2024) reads data/nih_biomarker_unified_2004-<FY>.csv and
writes data/nih_biomarker_corpus_2004-<FY>.csv. For FY other than 2024 the
reports go to data/derived/full-corpus-<FY>/ and the recovery files are named
corpus_13IC_<FY>_api_recovery*, so the 2004-2024 outputs are never replaced.
The paths above are the 2024 defaults.

Usage (from a checkout or worktree, data under --root):
    python scripts/build_corpus.py inventory --root <checkout>
    python scripts/build_corpus.py recover --root <checkout>
    python scripts/build_corpus.py build --root <checkout>
    python scripts/build_corpus.py build --root <checkout> --last-fy 2025
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from inspect_task import record_to_sample
from scripts.abstract_text import normalize
from scripts.compare_abstract_sources import (
    attach_bulk_text,
    bulk_unusable_reason,
    load_api_texts,
)
from scripts.recover_abstracts import FIELDS as RECOVERY_FIELDS
from scripts.recover_abstracts import _table, recovery_row, recovery_summary
from scripts.reporter_api import normalize_int
from scripts.sample_grants import load_grants
from scripts.subproject_links import (
    abstract_key,
    load_subproject_links,
    pool_records,
    subproject_relations,
)

ICS = "AG AI AR CA DA DK EB ES GM HD HL MH NS".split()
YEARS = range(2004, 2025)
UNIFIED = "data/nih_biomarker_unified_2004-2024.csv"
CORPUS = "data/nih_biomarker_corpus_2004-2024.csv"
PILOT = "data/pilot_sample_12IC_tiered_seed42.csv"
RECOVERY_DIR = "data/derived/abstract-recovery"
CACHE = f"{RECOVERY_DIR}/reporter_api_cache.json"
PR58_CHECKS = Path(__file__).resolve().parents[1] / "data/pr58_recovery_checks.csv"
OUT_DIR = "data/derived/full-corpus"
RECOVERY_STEM = "corpus_13IC"
SOURCES = ("exporter_bulk", "reporter_api", "none")
ADDED = (
    "SUBPROJECT_ID", "PARENT_APPLICATION_IDS", "IS_SUBPROJECT",
    "SUBPROJECT_RELATION", "OWN_UNIT", "SCREEN_UNIT_ID", "ABSTRACT_TEXT",
    "ABSTRACT_SOURCE", "ABSTRACT_USABLE", "ABSTRACT_UNUSABLE_REASON",
    "BULK_UNUSABLE_REASON", "API_STATE", "API_UNUSABLE_REASON", "ABSTRACT_HASH",
    "AWARD_NOTICE_DATE", "SCREEN_ABSTRACT",
)  # fmt: skip
SPOT_N, SPOT_SEED = 50, 42


# ---------------------------------------------------------------------------
# Pure pieces (unit-tested)
# ---------------------------------------------------------------------------


def abstract_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def usability(app_id: str, title: str, text: str) -> tuple[bool, str]:
    """(usable, reason) exactly as inspect_task.record_to_sample decides it."""
    md = record_to_sample(
        {"APPLICATION_ID": app_id, "PROJECT_TITLE": title, "ABSTRACT_TEXT": text}
    ).metadata
    return bool(md["has_abstract"]), md.get("abstract_unusable", "")


NOT_FETCHED = object()


def abstract_fields(work: dict, api_raw=NOT_FETCHED) -> dict:
    """Abstract columns for one record.

    work: APPLICATION_ID, FY, PROJECT_TITLE, ABSTRACT_TEXT (bulk, as read).
    api_raw: the cached API text (None = no API record); only consulted when
    the bulk abstract is unusable, where it must be given.
    """
    bulk = work.get("ABSTRACT_TEXT") or ""
    b_reason = bulk_unusable_reason(work)
    out = {"BULK_UNUSABLE_REASON": b_reason, "API_STATE": "", "API_UNUSABLE_REASON": ""}
    text, source = bulk, "exporter_bulk"
    if b_reason:
        if api_raw is NOT_FETCHED:
            raise KeyError(f"no API lookup for {work['APPLICATION_ID']}")
        rec = recovery_row(work, b_reason, api_raw)
        out["API_STATE"] = rec["api_state"]
        out["API_UNUSABLE_REASON"] = rec["api_unusable_reason"]
        text, source = (rec["api_text"], "reporter_api") if rec["api_usable"] else (bulk, "none")  # fmt: skip
    usable, reason = usability(
        work["APPLICATION_ID"], work.get("PROJECT_TITLE", ""), text
    )
    out.update(
        ABSTRACT_TEXT=text,
        ABSTRACT_SOURCE=source,
        ABSTRACT_USABLE=str(usable),
        ABSTRACT_UNUSABLE_REASON=reason,
        ABSTRACT_HASH=abstract_hash(text) if usable else "",
    )
    return out


def reconciliation(rows: list[dict]) -> pd.DataFrame:
    """Records per FY x institute: usable from bulk, recovered, still unusable."""
    df = pd.DataFrame(
        {
            "FY": [int(r["FY"]) for r in rows],
            "IC": [r["ADMINISTERING_IC"].strip() for r in rows],
            "src": [r["ABSTRACT_SOURCE"] for r in rows],
        }
    )
    t = pd.crosstab([df["FY"], df["IC"]], df["src"]).reindex(
        columns=SOURCES, fill_value=0
    )
    t = t.rename(
        columns={
            "exporter_bulk": "usable_bulk",
            "reporter_api": "recovered_api",
            "none": "still_unusable",
        }
    )
    t.insert(0, "records", df.groupby(["FY", "IC"]).size())
    t = t.reset_index()
    t.columns.name = None
    return t


def reconciliation_ok(table: pd.DataFrame, n_records: int) -> tuple[bool, str]:
    parts = table["usable_bulk"] + table["recovered_api"] + table["still_unusable"]
    bad = int((parts != table["records"]).sum())
    total = int(table["records"].sum())
    ok = bad == 0 and total == n_records
    return ok, f"{bad} cells whose parts do not add up; total {total} of {n_records}"


def distinct_pairs(rows: list[dict]) -> int:
    """(SCREEN_UNIT_ID, ABSTRACT_HASH) pairs over usable records.

    The number of distinct abstracts within units: what Dimensions 1-3 grade
    later. Not the Step 0 count, which is one per screenable unit
    (screen_records)."""
    return len({(r["SCREEN_UNIT_ID"], r["ABSTRACT_HASH"]) for r in rows if r["ABSTRACT_USABLE"] == "True"})  # fmt: skip


def recovered_texts(rows: list[dict]) -> dict[str, str]:
    """APPLICATION_ID -> text for the records whose abstract came from the API."""
    return {
        r["APPLICATION_ID"]: r["ABSTRACT_TEXT"]
        for r in rows
        if r["ABSTRACT_SOURCE"] == "reporter_api"
    }


def apply_recovered(links: pd.DataFrame, texts: dict[str, str]) -> pd.DataFrame:
    """A copy of links whose abstract_key is the recovered text's, where recovered."""
    out = links.copy()
    hit = out["app_id"].astype(str).isin(texts)
    rec = out.loc[hit, "app_id"].astype(str).map(texts)
    out.loc[hit, "abstract_key"] = abstract_key(rec).to_numpy()
    return out


_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})(T\d{2}:\d{2}:\d{2})?")


def award_date(raw) -> str:
    """AWARD_NOTICE_DATE as YYYY-MM-DD ('' when blank); any other form raises."""
    s = (raw or "").strip() if isinstance(raw, str) or raw is None else str(raw)
    if not s:
        return ""
    m = _DATE.fullmatch(s)
    if not m:
        raise ValueError(f"unexpected AWARD_NOTICE_DATE {raw!r}")
    return m.group(1)


def _latest_year(rows: list[dict]) -> dict[str, list[dict]]:
    """Unit -> its usable records in the latest fiscal year with any."""
    by_unit = defaultdict(list)
    for r in rows:
        if r["ABSTRACT_USABLE"] == "True":
            by_unit[r["SCREEN_UNIT_ID"]].append(r)
    out = {}
    for unit, rs in by_unit.items():
        fy = max(int(r["FY"]) for r in rs)
        out[unit] = [r for r in rs if int(r["FY"]) == fy]
    return out


def _award_order(r: dict) -> tuple:
    d = r["AWARD_NOTICE_DATE"]
    return (bool(d), d, int(r["APPLICATION_ID"]))


def screen_records(rows: list[dict]) -> dict[str, str]:
    """Unit -> APPLICATION_ID of the record whose abstract Step 0 screens.

    The unit's latest fiscal year with a usable abstract; within it, the
    latest award record: latest AWARD_NOTICE_DATE (blank ranks below any
    date), then highest APPLICATION_ID. Units with no usable abstract are
    absent."""
    return {
        u: max(rs, key=_award_order)["APPLICATION_ID"]
        for u, rs in _latest_year(rows).items()
    }


def tie_break_kinds(rows: list[dict], chosen: dict[str, str]) -> dict[str, str]:
    """For units whose latest usable year has >1 distinct abstract: what decided."""
    out = {}
    for u, rs in _latest_year(rows).items():
        if len({r["ABSTRACT_HASH"] for r in rs}) < 2:
            continue
        top = max(r["AWARD_NOTICE_DATE"] for r in rs)
        if not top:
            out[u] = "application ID (no award notice date)"
        elif sum(r["AWARD_NOTICE_DATE"] == top for r in rs) == 1:
            out[u] = "award notice date"
        else:
            out[u] = "application ID after a date tie"
    return out


def completeness(corpus_ids: list[str], scope_ids: list[str]) -> tuple[bool, str]:
    dup = len(corpus_ids) - len(set(corpus_ids))
    missing = len(set(scope_ids) - set(corpus_ids))
    extra = len(set(corpus_ids) - set(scope_ids))
    ok = not dup and not missing and not extra and len(corpus_ids) == len(scope_ids)
    return (
        ok,
        f"{len(corpus_ids)} rows; {dup} duplicated, {missing} missing, {extra} added",
    )


def spot_check(rows: list[dict], n: int = SPOT_N, seed: int = SPOT_SEED) -> list[dict]:
    pool = sorted(
        (r for r in rows if r["ABSTRACT_SOURCE"] == "reporter_api"),
        key=lambda r: int(r["APPLICATION_ID"]),
    )
    pick = random.Random(seed).sample(pool, min(n, len(pool)))
    return [
        {
            "APPLICATION_ID": r["APPLICATION_ID"],
            "FY": r["FY"],
            "ADMINISTERING_IC": r["ADMINISTERING_IC"],
            "ACTIVITY": r["ACTIVITY"],
            "PROJECT_TITLE": r["PROJECT_TITLE"],
            "BULK_UNUSABLE_REASON": r["BULK_UNUSABLE_REASON"],
            "API_TEXT": r["ABSTRACT_TEXT"],
            "REVIEWER_NOTE": "",
        }
        for r in sorted(pick, key=lambda r: (int(r["FY"]), int(r["APPLICATION_ID"])))
    ]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def read_header(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8") as f:
        return next(csv.reader(f))


def load_scope(root: Path, abs_dir: Path) -> tuple[list[dict], list[dict]]:
    """(scope rows as read, work rows with bulk text). Same order."""
    csv.field_size_limit(sys.maxsize)
    scope = load_grants(root / UNIFIED, ICS)
    work = []
    for r in scope:
        app = str(normalize_int(r["APPLICATION_ID"], "application ID"))
        if app != r["APPLICATION_ID"].strip():
            sys.exit(f"APPLICATION_ID not a plain integer: {r['APPLICATION_ID']!r}")
        work.append(
            {
                "APPLICATION_ID": app,
                "FY": normalize_int(r["FY"], "fiscal year"),
                "PROJECT_TITLE": r.get("PROJECT_TITLE", ""),
                "ADMINISTERING_IC": r["ADMINISTERING_IC"].strip(),
            }
        )
    attach_bulk_text(work, abs_dir)
    return scope, work


def load_links(scope: list[dict], root: Path, abs_dir: Path) -> pd.DataFrame:
    """Bulk sub-project links for the scope (subproject_links, cached)."""
    return load_subproject_links(root, pool_records(pd.DataFrame(scope), ICS), abs_dir)


def unit_fields(
    scope: list[dict], links: pd.DataFrame, recovered: dict[str, str] | None = None
) -> tuple[list[dict], pd.DataFrame]:
    """Sub-project link and unit columns per scope row (same order), and links.

    recovered: APPLICATION_ID -> API text (recovered_texts); those records are
    compared with their parents by that text instead of the bulk text, so
    units are formed after recovery. Without it, units use bulk text only.
    """
    df = pd.DataFrame(scope)
    if recovered:
        links = apply_recovered(links, recovered)
    pool = pool_records(df, ICS, subproject_relations(links))
    if len(pool) != len(scope) or list(pool["app_id"]) != [
        r["APPLICATION_ID"] for r in scope
    ]:
        sys.exit("pool_records does not keep the scope's records in order")
    sub_id = dict(zip(links["app_id"], links["subproject_id"]))
    par = links[links["subproject_id"] == ""]
    parents = par.groupby(["core", "fy"])["app_id"].agg(
        lambda s: ";".join(sorted(s, key=int))
    )
    parents = parents.to_dict()
    out = []
    for p in pool.itertuples(index=False):
        sid = sub_id.get(p.app_id, "")
        is_child = bool(sid) or bool(p.is_sub)
        out.append(
            {
                "SUBPROJECT_ID": sid,
                "PARENT_APPLICATION_IDS": parents.get((p.core, int(p.fy)), "")
                if is_child
                else "",
                "IS_SUBPROJECT": str(bool(p.is_sub)),
                "SUBPROJECT_RELATION": p.relation,
                "OWN_UNIT": str(bool(p.own_unit)),
                "SCREEN_UNIT_ID": str(p.unit_id),
            }
        )
    return out, links


def load_award_dates(abs_dir: Path, work: list[dict]) -> dict[str, str]:
    """APPLICATION_ID -> award_date(AWARD_NOTICE_DATE) from the bulk project files."""
    by_fy = defaultdict(set)
    for w in work:
        by_fy[int(w["FY"])].add(w["APPLICATION_ID"])
    out = {}
    for fy in sorted(by_fy):
        b = pd.read_csv(
            abs_dir / f"RePORTER_PRJ_C_FY{fy}.csv",
            usecols=["APPLICATION_ID", "AWARD_NOTICE_DATE"],
            dtype=str,
            encoding="latin-1",
            keep_default_na=False,
        )
        for app, d in zip(b["APPLICATION_ID"].str.strip(), b["AWARD_NOTICE_DATE"]):
            if app in by_fy[fy]:
                out[app] = award_date(d)
    return out


def load_cache(root: Path) -> dict:
    path = root / CACHE
    return json.loads(path.read_text()) if path.exists() else {}


# ---------------------------------------------------------------------------
# Step 1: inventory
# ---------------------------------------------------------------------------


def file_inventory(abs_dir: Path) -> tuple[list[list], list[str]]:
    body, missing = [], []
    for fy in YEARS:
        cells = [fy]
        for pat in ("RePORTER_PRJ_C_FY{}.csv", "RePORTER_PRJABS_C_FY{}.zip"):
            name = pat.format(fy)
            ok = (abs_dir / name).exists()
            cells.append("present" if ok else "MISSING")
            if not ok:
                missing.append(name)
        body.append(cells)
    return body, missing


def fy_ic_table(rows: list[dict], key=lambda r: 1) -> tuple[list[str], list[list]]:
    c = Counter((int(r["FY"]), r["ADMINISTERING_IC"].strip()) for r in rows)
    head = ["FY", *ICS, "all"]
    body = []
    for fy in sorted({k[0] for k in c}):
        cells = [c[(fy, ic)] for ic in ICS]
        body.append([fy, *cells, sum(cells)])
    tot = [sum(row[i] for row in body) for i in range(1, len(head))]
    return head, body + [["all", *tot]]


def unit_stats(rows: list[dict], units: list[dict]) -> list[str]:
    own = {u["SCREEN_UNIT_ID"] for u in units if u["OWN_UNIT"] == "True"}
    rel = Counter(
        u["SUBPROJECT_RELATION"] for u in units if u["IS_SUBPROJECT"] == "True"
    )
    cross = Counter((u["IS_SUBPROJECT"], bool(u["SUBPROJECT_ID"])) for u in units)
    cores = {r["CORE_PROJECT_NUM"].strip() for r in rows}
    core_units = {u["SCREEN_UNIT_ID"] for u in units if u["OWN_UNIT"] != "True"}
    return [
        f"- core projects (grants): {len(cores)}",
        f"- screening units: {len(core_units | own)} = {len(core_units)} grant "
        f"units + {len(own)} own-unit sub-projects; {len(cores - core_units)} "
        "grants appear in scope only through own-unit sub-project records",
        f"- sub-project records (IS_SUBPROJECT): {sum(rel.values())}; relation to "
        "the parent award-year's abstract: "
        + ", ".join(f"{k}: {v}" for k, v in sorted(rel.items())),
        f"- own-unit sub-project records: {sum(u['OWN_UNIT'] == 'True' for u in units)}",
        "- IS_SUBPROJECT (cost rule) x has SUBPROJECT_ID (bulk files): "
        + ", ".join(f"{a}/{b}: {v}" for (a, b), v in sorted(cross.items())),
    ]


def cmd_inventory(root: Path, abs_dir: Path) -> None:
    files, missing = file_inventory(abs_dir)
    scope, work = load_scope(root, abs_dir)
    units, _ = unit_fields(scope, load_links(scope, root, abs_dir))
    for w in work:
        w["_reason"] = bulk_unusable_reason(w)
    reasons = sorted({w["_reason"] for w in work} - {""})
    by_fy = defaultdict(list)
    for w in work:
        by_fy[w["FY"]].append(w)
    rbody = []
    for label, ws in [(str(fy), by_fy[fy]) for fy in sorted(by_fy)] + [("all", work)]:
        c = Counter(w["_reason"] for w in ws)
        rbody.append([label, len(ws), len(ws) - c[""], *(c[x] for x in reasons)])
    pairs = {
        (u["SCREEN_UNIT_ID"], abstract_hash(w["ABSTRACT_TEXT"]))
        for u, w in zip(units, work)
        if not w["_reason"]
    }
    head, body = fy_ic_table(scope)
    lines = [
        "# Full corpus, Step 1: inventory (no API calls)",
        "",
        f"Scope: `{UNIFIED}`, institutes {', '.join(ICS)}, after "
        "`sample_grants.load_grants`'s P30 rule.",
        "",
        f"- records: {len(scope)}",
        *unit_stats(scope, units),
        f"- distinct (unit, bulk abstract hash) pairs among usable bulk abstracts "
        f"(before API recovery): {len(pairs)}",
        "",
        f"## Bulk files in `{abs_dir}`",
        "",
        "Missing: " + (", ".join(missing) if missing else "none"),
        "",
        *_table(["FY", "RePORTER_PRJ_C csv", "RePORTER_PRJABS_C zip"], files),
        "",
        "## Records per FY x institute",
        "",
        *_table(head, body),
        "",
        "## Unusable bulk abstracts per FY by reason",
        "",
        "Rule: `compare_abstract_sources.bulk_unusable_reason` (mirrors "
        "`inspect_task.record_to_sample`).",
        "",
        *_table(["FY", "records", "unusable", *reasons], rbody),
    ]
    out = root / OUT_DIR / "inventory.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    print(out)


# ---------------------------------------------------------------------------
# Step 2: recover
# ---------------------------------------------------------------------------


def cmd_recover(root: Path, abs_dir: Path, batch_size: int) -> None:
    _, work = load_scope(root, abs_dir)
    bad = [(w, why) for w in work if (why := bulk_unusable_reason(w))]
    api = load_api_texts(
        [w["APPLICATION_ID"] for w, _ in bad], root / CACHE, batch_size
    )
    rec = [recovery_row(w, why, api[w["APPLICATION_ID"]]) for w, why in bad]
    out = root / OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    csv_out = out / f"{RECOVERY_STEM}_api_recovery.csv"
    with csv_out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=RECOVERY_FIELDS)
        w.writeheader()
        w.writerows(rec)
    md = out / f"{RECOVERY_STEM}_api_recovery_summary.md"
    md.write_text(recovery_summary(RECOVERY_STEM, root / UNIFIED, len(work), rec))
    print(csv_out, md, sep="\n")


# ---------------------------------------------------------------------------
# Steps 3-4: build and check
# ---------------------------------------------------------------------------


def read_csv_rows(path: Path) -> list[dict]:
    csv.field_size_limit(sys.maxsize)
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def check_precedence(
    corpus: list[dict], work: list[dict], cache: dict
) -> tuple[bool, str]:
    """Independent of the corpus's own reason columns: recompute from bulk."""
    bad = Counter()
    for r, w in zip(corpus, work):
        if not bulk_unusable_reason(w):
            if (
                r["ABSTRACT_SOURCE"] != "exporter_bulk"
                or r["ABSTRACT_TEXT"] != w["ABSTRACT_TEXT"]
            ):
                bad["usable bulk replaced"] += 1
        elif r["ABSTRACT_SOURCE"] == "exporter_bulk":
            bad["unusable bulk labelled exporter_bulk"] += 1
        elif r["ABSTRACT_SOURCE"] == "reporter_api":
            if r["ABSTRACT_TEXT"] != (cache.get(w["APPLICATION_ID"]) or "").replace(
                "\x00", ""
            ):
                bad["API text differs from cache"] += 1
        elif r["ABSTRACT_TEXT"] != w["ABSTRACT_TEXT"]:
            bad["source none but text not bulk"] += 1
    return not bad, ", ".join(f"{k}: {v}" for k, v in bad.items()) or "0 violations"


def check_usability(corpus: list[dict]) -> tuple[bool, str]:
    bad = 0
    for r in corpus:
        s = record_to_sample(r).metadata
        same = str(bool(s["has_abstract"])) == r["ABSTRACT_USABLE"]
        same &= s.get("abstract_unusable", "") == r["ABSTRACT_UNUSABLE_REASON"]
        same &= (r["ABSTRACT_SOURCE"] != "none") == bool(s["has_abstract"])
        same &= bool(r["ABSTRACT_HASH"]) == bool(s["has_abstract"])
        bad += not same
    return not bad, f"{bad} records disagree with record_to_sample / source / hash"


def recovery_checks(name: str) -> dict[str, str]:
    """Frozen #58 application IDs and exact text digests, blank if unusable."""
    rows = [r for r in read_csv_rows(PR58_CHECKS) if r["sample"] == name]
    checks = {r["application_id"]: r["api_text_sha256"] for r in rows}
    if not checks or len(checks) != len(rows):
        raise ValueError(f"Missing or duplicate {name} controls in {PR58_CHECKS}")
    return checks


def matches_recovery(row: dict, expected: str) -> bool:
    # Unlike ABSTRACT_HASH, this preserves all whitespace in the recovered text.
    return row["ABSTRACT_SOURCE"] == "reporter_api" and (
        hashlib.sha256(row["ABSTRACT_TEXT"].encode("utf-8")).hexdigest() == expected
    )


def check_pilot(root: Path, by_id: dict) -> tuple[bool, str]:
    pilot = read_csv_rows(root / PILOT)
    ids = [str(normalize_int(p["APPLICATION_ID"])) for p in pilot]
    out_of_scope = sum(i not in by_id for i in ids)
    text_bad = reason_bad = n_usable = 0
    for p, i in zip(pilot, ids):
        r = by_id.get(i)
        if r is None:
            continue
        why = bulk_unusable_reason(p)
        if not why:
            n_usable += 1
            ok = r["ABSTRACT_SOURCE"] == "exporter_bulk"
            text_bad += not (ok and r["ABSTRACT_TEXT"] == p["ABSTRACT_TEXT"])
        else:
            reason_bad += r["BULK_UNUSABLE_REASON"] != why
    rec = recovery_checks("pilot")
    api_bad = n_rec = 0
    for app, expected in rec.items():
        r = by_id.get(app)
        if expected:
            n_rec += 1
            api_bad += r is None or not matches_recovery(r, expected)
        else:
            api_bad += bool(r and r["ABSTRACT_USABLE"] == "True")
    ok = len(pilot) == 20644 and not (out_of_scope or text_bad or reason_bad or api_bad)
    return ok, (
        f"{len(pilot)} pilot records, {out_of_scope} out of scope; "
        f"{n_usable} usable bulk texts, {text_bad} differ; "
        f"{reason_bad} unusable-reason mismatches; #58 recovery rows {len(rec)} "
        f"({n_rec} recovered), {api_bad} disagree"
    )


def check_pr58_other(by_id: dict, name: str) -> tuple[bool, str]:
    rec = recovery_checks(name)
    out = bulk_here = bad = compared = 0
    for app, expected in rec.items():
        r = by_id.get(app)
        if r is None:
            out += 1
        elif not expected:
            continue
        elif r["BULK_UNUSABLE_REASON"] == "":
            bulk_here += 1  # usable in this corpus's bulk text: bulk takes precedence
        else:
            compared += 1
            bad += not matches_recovery(r, expected)
    return not bad, (
        f"{len(rec)} #58 rows, {out} out of scope; {compared} recovered texts "
        f"compared, {bad} differ; {bulk_here} recovered there but usable in bulk here"
    )


def check_own_units(corpus: list[dict]) -> tuple[bool, str, int]:
    """No own-unit sub-project record's abstract equals an in-scope parent's.

    Compares by abstract_key (whitespace collapsed, the unit rule's key) of the
    corpus text, over usable records. Also returns the number of own-unit
    records whose ABSTRACT_HASH (normalize) equals a parent's: a residue the
    unit rule does not treat as the same abstract.
    """
    # Compare only years with usable own-unit records. Collapse whitespace
    # independently of the link cache, without building a Series per record.
    children = [
        r for r in corpus if r["OWN_UNIT"] == "True" and r["ABSTRACT_USABLE"] == "True"
    ]
    par_key = {(r["CORE_PROJECT_NUM"], r["FY"]): set() for r in children}
    par_hash = defaultdict(set)
    for r in corpus:
        k = (r["CORE_PROJECT_NUM"], r["FY"])
        if k not in par_key or r["SUBPROJECT_ID"] or r["IS_SUBPROJECT"] == "True":
            continue
        if r["ABSTRACT_USABLE"] == "True":
            par_key[k].add(" ".join(r["ABSTRACT_TEXT"].split()))
            par_hash[k].add(r["ABSTRACT_HASH"])
    bad = residue = 0
    for r in children:
        k = (r["CORE_PROJECT_NUM"], r["FY"])
        if " ".join(r["ABSTRACT_TEXT"].split()) in par_key[k]:
            bad += 1
        elif r["ABSTRACT_HASH"] in par_hash.get(k, ()):
            residue += 1
    return not bad, f"{bad} own-unit records equal a parent's abstract", residue


def recovery_unit_lines(before: list[dict], corpus: list[dict]) -> list[str]:
    """Records whose unit changed when units were formed after recovery."""
    moved = Counter()
    rel = Counter()
    units_before = {u["SCREEN_UNIT_ID"] for u in before}
    for b, r in zip(before, corpus):
        if b["SUBPROJECT_RELATION"] != r["SUBPROJECT_RELATION"]:
            rel[(b["SUBPROJECT_RELATION"], r["SUBPROJECT_RELATION"])] += 1
        if b["OWN_UNIT"] != r["OWN_UNIT"]:
            moved["folded into the grant unit" if r["OWN_UNIT"] == "False" else "split out as own unit"] += 1  # fmt: skip
    units_after = {r["SCREEN_UNIT_ID"] for r in corpus}
    return [
        "- units formed after API recovery; against units from bulk text alone: "
        f"{len(units_before)} units before, {len(units_after)} after "
        f"({len(units_before - units_after)} removed, {len(units_after - units_before)} added); "
        "sub-project records "
        + (", ".join(f"{k}: {v}" for k, v in sorted(moved.items())) or "unchanged")
        + "; relation changes "
        + (
            ", ".join(f"{a} -> {b}: {v}" for (a, b), v in sorted(rel.items())) or "none"
        ),
    ]


def screen_lines(corpus: list[dict]) -> list[str]:
    """Tie-break counts for units with >1 distinct abstract in their latest year."""
    chosen = screen_records(corpus)
    kinds = tie_break_kinds(corpus, chosen)
    by_id = {r["APPLICATION_ID"]: r for r in corpus}
    types = Counter(
        by_id[chosen[u]]["APPLICATION_TYPE"].strip() or "blank" for u in kinds
    )
    dated = sum(bool(r["AWARD_NOTICE_DATE"]) for r in corpus)
    return [
        f"- records with an AWARD_NOTICE_DATE in the bulk project files: {dated} "
        f"of {len(corpus)}",
        f"- units whose latest usable fiscal year has more than one distinct "
        f"abstract: {len(kinds)}; screened record chosen by "
        + ", ".join(f"{k}: {v}" for k, v in sorted(Counter(kinds.values()).items()))
        + "; APPLICATION_TYPE of the chosen record: "
        + ", ".join(f"{k}: {v}" for k, v in sorted(types.items())),
    ]


def build_rows(root: Path, abs_dir: Path):
    """Abstracts first (bulk, else API), then units from those abstracts.

    Also returns the units formed from bulk text alone (before recovery), for
    the summary's count of records that recovery moved between units.
    """
    header = read_header(root / UNIFIED)
    scope, work = load_scope(root, abs_dir)
    cache = load_cache(root)
    need = [w["APPLICATION_ID"] for w in work if bulk_unusable_reason(w)]
    missing = [a for a in need if a not in cache]
    if missing:
        sys.exit(f"{len(missing)} unusable records not in {CACHE}; run `recover` first")
    abstracts = []
    for w in work:
        api = cache[w["APPLICATION_ID"]] if bulk_unusable_reason(w) else NOT_FETCHED
        abstracts.append(
            {"APPLICATION_ID": w["APPLICATION_ID"], **abstract_fields(w, api)}
        )
    links = load_links(scope, root, abs_dir)
    before, _ = unit_fields(scope, links)
    units, _ = unit_fields(scope, links, recovered_texts(abstracts))
    dates = load_award_dates(abs_dir, work)
    corpus = []
    for r, w, u, a in zip(scope, work, units, abstracts):
        corpus.append(
            {
                **{c: r.get(c, "") for c in header},
                **u,
                **{k: v for k, v in a.items() if k != "APPLICATION_ID"},
                "AWARD_NOTICE_DATE": dates.get(w["APPLICATION_ID"], ""),
            }
        )
    chosen = set(screen_records(corpus).values())
    for r in corpus:
        r["SCREEN_ABSTRACT"] = str(r["APPLICATION_ID"] in chosen)
    return header, scope, work, cache, corpus, before


def cmd_build(root: Path, abs_dir: Path) -> int:
    header, scope, work, cache, corpus, before = build_rows(root, abs_dir)
    fields = [*header, *ADDED]
    out = root / CORPUS
    tmp = out.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(corpus)
    written = read_csv_rows(tmp)
    by_id = {r["APPLICATION_ID"]: r for r in written}
    scope_ids = [r["APPLICATION_ID"] for r in scope]

    checks = []
    unified_ids = [r["APPLICATION_ID"] for r in read_csv_rows(root / UNIFIED)]
    dup_unified = len(unified_ids) - len(set(unified_ids))
    checks.append(
        (
            "unified APPLICATION_IDs unique",
            dup_unified == 0,
            f"{dup_unified} duplicated",
        )
    )
    checks.append(
        (
            "completeness",
            *completeness([r["APPLICATION_ID"] for r in written], scope_ids),
        )
    )
    changed = sum(
        any(a[c] != b.get(c, "") for c in header) for a, b in zip(written, scope)
    )
    checks.append(("unified columns unchanged", changed == 0, f"{changed} rows differ from the unified file"))  # fmt: skip
    checks.append(("precedence", *check_precedence(written, work, cache)))
    checks.append(("usability rule = record_to_sample", *check_usability(written)))
    checks.append(("pilot reproduction", *check_pilot(root, by_id)))
    for name in ("nci", "niehs"):
        checks.append((f"#58 {name} recovered texts", *check_pr58_other(by_id, name)))
    rec_csv = root / OUT_DIR / f"{RECOVERY_STEM}_api_recovery.csv"
    n_rec = (
        sum(x["api_usable"] == "1" for x in read_csv_rows(rec_csv))
        if rec_csv.exists()
        else -1
    )
    n_api = sum(r["ABSTRACT_SOURCE"] == "reporter_api" for r in written)
    checks.append(("recovered = recovery CSV", n_rec == n_api, f"corpus {n_api}, {rec_csv.name} {n_rec}"))  # fmt: skip
    table = reconciliation(written)
    checks.append(("reconciliation adds up", *reconciliation_ok(table, len(scope))))
    units_ok = all(r["SCREEN_UNIT_ID"] for r in written)
    checks.append(("every record has a SCREEN_UNIT_ID", units_ok, ""))

    n_pairs = distinct_pairs(written)
    all_units = {r["SCREEN_UNIT_ID"] for r in written}
    usable_units = {
        r["SCREEN_UNIT_ID"] for r in written if r["ABSTRACT_USABLE"] == "True"
    }
    flagged = Counter(r["SCREEN_UNIT_ID"] for r in written if r["SCREEN_ABSTRACT"] == "True")  # fmt: skip
    screen_ok = set(flagged) == usable_units and set(flagged.values()) <= {1}
    checks.append(("one screen record per screenable unit", screen_ok, f"{len(flagged)} units flagged, {len(usable_units)} screenable, {sum(v > 1 for v in flagged.values())} with more than one"))  # fmt: skip
    same_ok, same_detail, hash_residue = check_own_units(written)
    checks.append(("no own-unit sub-project has its parent's abstract", same_ok, same_detail))  # fmt: skip
    src = Counter(r["ABSTRACT_SOURCE"] for r in written)
    tot = table[["records", "usable_bulk", "recovered_api", "still_unusable"]].sum()
    passed = all(ok for _, ok, _ in checks)

    od = root / OUT_DIR
    od.mkdir(parents=True, exist_ok=True)
    table.to_csv(od / "reconciliation_fy_ic.csv", index=False)
    fy = table.groupby("FY")[
        ["records", "usable_bulk", "recovered_api", "still_unusable"]
    ].sum()
    fy_body = [[i, *row] for i, row in zip(fy.index, fy.to_numpy().tolist())]
    fy_body.append(["all", *tot.tolist()])
    spot = spot_check(written)
    with (od / "spot_check_api_50.csv").open("w", newline="", encoding="utf-8") as f:
        sw = csv.DictWriter(f, fieldnames=list(spot[0]) if spot else ["APPLICATION_ID"])
        sw.writeheader()
        sw.writerows(spot)
    lines = [
        "# Full corpus, Steps 3-4: build summary",
        "",
        f"Corpus: `{CORPUS}` ({'written' if passed else 'NOT written: a check failed'}).",
        "",
        f"- records: {len(written)}; sources: "
        + ", ".join(f"{s}: {src[s]}" for s in SOURCES),
        *unit_stats(written, written),
        f"- units with no usable abstract in any record (not screenable): "
        f"{len(all_units - usable_units)}",
        f"- screenable units (Step 0 calls: one per unit, on its most recent "
        f"usable abstract): {len(usable_units)}",
        f"- distinct (SCREEN_UNIT_ID, ABSTRACT_HASH) pairs over usable records "
        f"(distinct abstracts within units, for Dimensions 1-3 grading): {n_pairs}",
        *recovery_unit_lines(before, written),
        *screen_lines(written),
        f"- own-unit sub-project records with usable text whose ABSTRACT_HASH "
        f"equals an in-scope parent record's of the same award-year (normalised "
        f"text equal, whitespace-collapsed text not): {hash_residue}",
        "",
        "## Checks",
        "",
        *_table(
            ["check", "result", "detail"],
            [[n, "pass" if ok else "FAIL", d] for n, ok, d in checks],
        ),  # fmt: skip
        "",
        "## Reconciliation by FY (per FY x institute in reconciliation_fy_ic.csv)",
        "",
        *_table(
            ["FY", "records", "usable bulk", "recovered API", "still unusable"], fy_body
        ),
    ]
    (od / "build_summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    if not passed:
        tmp.unlink()
        return 1
    os.replace(tmp, out)
    print(out)
    return 0


def set_last_fy(fy: int) -> None:
    """Point the module at data/nih_biomarker_{unified,corpus}_2004-<fy>.csv.
    Outputs for a year other than 2024 go to data/derived/full-corpus-<fy>/ and
    the recovery files get a _<fy> suffix (corpus_13IC_<fy>), so existing files are never replaced."""
    global YEARS, UNIFIED, CORPUS, OUT_DIR, RECOVERY_STEM
    YEARS = range(2004, fy + 1)
    UNIFIED = f"data/nih_biomarker_unified_2004-{fy}.csv"
    CORPUS = f"data/nih_biomarker_corpus_2004-{fy}.csv"
    if fy == 2024:
        OUT_DIR = "data/derived/full-corpus"
        RECOVERY_STEM = "corpus_13IC"
    else:
        OUT_DIR = f"data/derived/full-corpus-{fy}"
        RECOVERY_STEM = f"corpus_13IC_{fy}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["inventory", "recover", "build"])
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--abs-dir", type=Path, default=Path.home() / "Downloads")
    ap.add_argument("--batch-size", type=int, default=500, help="IDs per API request")
    ap.add_argument(
        "--last-fy",
        type=int,
        default=2024,
        help="last fiscal year; reads data/nih_biomarker_unified_2004-<FY>.csv and writes "
        "data/nih_biomarker_corpus_2004-<FY>.csv (outputs under data/derived/full-corpus-<FY>/ "
        "when not 2024, so the 2004-2024 corpus is never overwritten)",
    )
    a = ap.parse_args(argv)
    set_last_fy(a.last_fy)
    if a.command == "inventory":
        cmd_inventory(a.root, a.abs_dir)
    elif a.command == "recover":
        cmd_recover(a.root, a.abs_dir, a.batch_size)
    else:
        return cmd_build(a.root, a.abs_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
