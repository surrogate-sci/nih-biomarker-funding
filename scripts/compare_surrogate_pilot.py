"""Reconcile a surrogate/proxy retrieval run with the January 1 pilot, by award record.

Reads the augmented-union manifest written by
`create_unified_dataset.py --augment-from ...` (it names the hit table and the
annual run manifest) and a pilot directory holding nih_award_matches.csv
(bulk-only search), nih_awards_with_api.csv (including API recovery) and
benchmark.csv. Writes to --out-dir:

  pilot_reconciliation.csv   one row per award record whose presence, fields
                             or tier groups differ, per view (bulk_only,
                             with_api), with a cause where one can be assigned
  pilot_reconciliation.md    acceptance checks: pilot value vs this run

Causes for records only in the pilot: with --raw-dir the record's bulk
abstract is re-read from RePORTER_PRJABS_C_FY{fy}.zip, and the script reports
whether this run judged it unusable (only usable text is searched) or whether
UTF-8 and Latin-1 decoding disagree. Records only in this run whose evidence
is API abstract text get "api_text".

The pilot files are local comparison inputs only; no pipeline step reads them.

Usage:
    python scripts/compare_surrogate_pilot.py \
        --aug-manifest data/derived/surrogate-124-v1/augmented_manifest.json \
        --pilot-dir logs/2027-01-01_surrogate-keyword-expansion/tiers-124 \
        --raw-dir ~/Downloads --out-dir data/derived/surrogate-124-v1/reconciliation
"""

import argparse
import csv
import io
import json
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.compare_abstract_sources import bulk_unusable_reason
from scripts.keyword_terms import surrogate_matches

FIELDS = ("title", "abstract", "phr", "terms")


def read_csv(path: Path):
    csv.field_size_limit(sys.maxsize)
    with open(path, newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def mine_views(hits_path: Path) -> tuple[dict, dict, dict]:
    """{key: {field: set(groups)}} for the run including API text and for the
    bulk-only view (API abstract evidence removed), plus the hit rows."""
    with_api, bulk, rows = {}, {}, {}
    for h in read_csv(hits_path):
        key = (h["APPLICATION_ID"], int(h["FY"]))
        ev = json.loads(h["SURROGATE_EVIDENCE"])
        by_field = {f: {rid.split(".")[0] for rid in ev[f]} for f in ev}
        with_api[key] = by_field
        rows[key] = h
        b = {
            f: g
            for f, g in by_field.items()
            if not (f == "abstract" and h["ABSTRACT_SOURCE"] == "reporter_api")
        }
        if b:
            bulk[key] = b
    return with_api, bulk, rows


def pilot_view(path: Path) -> dict:
    out = {}
    for r in read_csv(path):
        key = (r["application"], int(r["fy"]))
        if r["matches"]:
            m = json.loads(r["matches"])
            out[key] = {f: set(m[f]) for f in m}
        else:  # older rows: field list and flags only
            groups = set(r["flags"].split("|"))
            out[key] = {f: set(groups) for f in r["fields"].split("|")}
    return out


def groups(view_row: dict) -> set:
    return {g for gs in view_row.values() for g in gs}


def bulk_texts(raw_dir: Path, fy: int, ids: set) -> dict:
    """{id: (utf8 text, latin1 text)} for the requested IDs of one year."""
    out = {}
    with zipfile.ZipFile(raw_dir / f"RePORTER_PRJABS_C_FY{fy}.zip") as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        raw = z.read(name)
    for enc in ("utf-8", "latin-1"):
        text = io.StringIO(raw.decode(enc, errors="replace"), newline="")
        for r in csv.DictReader(text):
            a = (r.get("APPLICATION_ID") or "").strip()
            if a in ids:
                out.setdefault(a, {})[enc] = r.get("ABSTRACT_TEXT") or ""
    return out


def pilot_only_cause(key, pilot_row, titles, texts) -> str:
    if "abstract" not in pilot_row:
        return "metadata_only_in_pilot"
    t = texts.get(key[0], {})
    utf8, latin1 = t.get("utf-8", ""), t.get("latin-1", "")
    reason = bulk_unusable_reason(
        {"ABSTRACT_TEXT": utf8.strip(), "PROJECT_TITLE": titles.get(key, "")}
    )
    if reason:
        return f"bulk_text_unusable:{reason}"
    if bool(surrogate_matches(utf8)) != bool(surrogate_matches(latin1)):
        return "decoding"
    return "unexplained"


def compare(view: str, mine: dict, pilot: dict, rows: dict, titles, texts_by_key):
    diffs = []
    for key in sorted(set(mine) | set(pilot), key=lambda k: (k[1], int(k[0]))):
        m, p = mine.get(key), pilot.get(key)
        if m is not None and p is not None:
            if set(m) == set(p) and groups(m) == groups(p):
                continue
            kind, cause = "fields_or_groups_differ", ""
            if (
                set(p) - set(m) == {"abstract"}
                and rows[key]["ABSTRACT_USABLE"] != "True"
            ):
                cause = f"bulk_text_unusable:{rows[key]['BULK_UNUSABLE_REASON']}"
            elif "abstract" in m and rows[key]["ABSTRACT_SOURCE"] == "reporter_api":
                cause = "api_text"
        elif m is not None:
            kind = "only_this_run"
            h = rows[key]
            cause = (
                "api_text"
                if set(m) == {"abstract"} and h["ABSTRACT_SOURCE"] == "reporter_api"
                else "unexplained"
            )
        else:
            kind = "only_pilot"
            cause = pilot_only_cause(key, p, titles, texts_by_key)
        diffs.append(
            {
                "view": view,
                "application_id": key[0],
                "fy": key[1],
                "kind": kind,
                "cause": cause,
                "this_run_fields": "|".join(f for f in FIELDS if m and f in m),
                "pilot_fields": "|".join(f for f in FIELDS if p and f in p),
                "this_run_groups": "|".join(sorted(groups(m))) if m else "",
                "pilot_groups": "|".join(sorted(groups(p))) if p else "",
            }
        )
    return diffs


def core_counts(view: dict, core_of: dict, base_keys: set, base_cores: set) -> dict:
    tiers = defaultdict(set)
    for key, row in view.items():
        tiers[core_of[key]].update(g[0] for g in groups(row))
    new = [k for k in view if k not in base_keys]
    return {
        "records": len(view),
        "cores": len(tiers),
        "tier1": sum("1" in t for t in tiers.values()),
        "tier2": sum("2" in t for t in tiers.values()),
        "tier4": sum("4" in t for t in tiers.values()),
        "new_records": len(new),
        "new_cores": len(set(tiers) - base_cores),
        "union": len(base_keys) + len(new),
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--aug-manifest", type=Path, required=True)
    ap.add_argument("--pilot-dir", type=Path, required=True)
    ap.add_argument("--raw-dir", type=Path)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args(argv)

    aug = json.loads(args.aug_manifest.read_text())
    run = json.loads(Path(aug["run_manifest"]).read_text())
    with_api, bulk, rows = mine_views(Path(aug["outputs"]["hits"]))
    pilot_bulk = pilot_view(args.pilot_dir / "nih_award_matches.csv")
    pilot_api = pilot_view(args.pilot_dir / "nih_awards_with_api.csv")

    core_of, titles = {}, {}
    for name in ("nih_award_matches.csv", "nih_awards_with_api.csv"):
        for r in read_csv(args.pilot_dir / name):
            core_of[(r["application"], int(r["fy"]))] = r["core"]
            titles[(r["application"], int(r["fy"]))] = r["title"]
    for key, h in rows.items():
        core_of[key] = h["CORE_ID"]
        titles[key] = h["PROJECT_TITLE"]

    base_keys, base_cores = set(), set()
    for r in read_csv(Path(aug["baseline"]["path"])):
        base_keys.add((r["APPLICATION_ID"].strip(), int(r["FY"])))
        base_cores.add(r["CORE_PROJECT_NUM"].strip() or r["APPLICATION_ID"].strip())

    only_pilot = (set(pilot_bulk) - set(bulk)) | (set(pilot_api) - set(with_api))
    texts: dict = {}
    if args.raw_dir:
        by_fy = defaultdict(set)
        for app, fy in only_pilot:
            by_fy[fy].add(app)
        for fy, ids in by_fy.items():
            texts.update(bulk_texts(args.raw_dir, fy, ids))

    diffs = compare("bulk_only", bulk, pilot_bulk, rows, titles, texts)
    diffs += compare("with_api", with_api, pilot_api, rows, titles, texts)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    cols = ["view", "application_id", "fy", "kind", "cause", "this_run_fields",
            "pilot_fields", "this_run_groups", "pilot_groups"]  # fmt: skip
    with open(args.out_dir / "pilot_reconciliation.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(diffs)

    ys = run["years"].values()
    raw_n = sum(y.get("raw_records", 0) for y in ys)
    nih_n = sum(y.get("nih_records", 0) for y in ys)
    mb = core_counts(bulk, core_of, base_keys, base_cores)
    ma = core_counts(with_api, core_of, base_keys, base_cores)
    pb = core_counts(pilot_bulk, core_of, base_keys, base_cores)
    pa = core_counts(pilot_api, core_of, base_keys, base_cores)
    bench = list(read_csv(args.pilot_dir / "benchmark.csv"))
    ta_apps = {k[0] for k, v in with_api.items() if "title" in v or "abstract" in v}
    bench_mine = sum(r["application"] in ta_apps for r in bench)
    bench_pilot = sum(bool(r["flags"]) for r in bench)

    def row(label, p, m):
        return f"| {label} | {p} | {m} |"

    lines = [
        "# Surrogate/proxy retrieval: reconciliation with the January 1 pilot",
        "",
        f"This run: `{aug['outputs']['hits']}` (search {aug['surrogate_search_version']}, "
        f"code {aug['code_commit'][:10]}). Pilot: `{args.pilot_dir}`. Counts below are "
        "recomputed from the pilot's record files with this run's core definition.",
        "",
        "| Check | Pilot | This run |",
        "|---|---:|---:|",
        row(
            "ExPORTER award records / NIH-administered",
            "1,801,497 / 1,683,303",
            f"{raw_n:,} / {nih_n:,}",
        ),
        row(
            "Bulk only: matched records / cores",
            f"{pb['records']:,} / {pb['cores']:,}",
            f"{mb['records']:,} / {mb['cores']:,}",
        ),
        row(
            "Bulk only: cores with Tier 1 / 2 / 4",
            f"{pb['tier1']:,} / {pb['tier2']:,} / {pb['tier4']:,}",
            f"{mb['tier1']:,} / {mb['tier2']:,} / {mb['tier4']:,}",
        ),
        row(
            "Bulk only: new records / new cores vs baseline",
            f"{pb['new_records']:,} / {pb['new_cores']:,}",
            f"{mb['new_records']:,} / {mb['new_cores']:,}",
        ),
        row("Bulk only: union", f"{pb['union']:,}", f"{mb['union']:,}"),
        row(
            "With API: matched records / cores",
            f"{pa['records']:,} / {pa['cores']:,}",
            f"{ma['records']:,} / {ma['cores']:,}",
        ),
        row(
            "With API: cores with Tier 1 / 2 / 4",
            f"{pa['tier1']:,} / {pa['tier2']:,} / {pa['tier4']:,}",
            f"{ma['tier1']:,} / {ma['tier2']:,} / {ma['tier4']:,}",
        ),
        row(
            "With API: new records / new cores vs baseline",
            f"{pa['new_records']:,} / {pa['new_cores']:,}",
            f"{ma['new_records']:,} / {ma['new_cores']:,}",
        ),
        row("With API: union", f"{pa['union']:,}", f"{ma['union']:,}"),
        row(
            "108 development examples with a title/abstract match",
            f"{bench_pilot}",
            f"{bench_mine} (application matched in any FY)",
        ),
        "",
        "## Record-level differences",
        "",
        "| View | Kind | Cause | Records |",
        "|---|---|---|---:|",
    ]
    counter = defaultdict(int)
    for d in diffs:
        counter[(d["view"], d["kind"], d["cause"])] += 1
    lines += [
        f"| {v} | {k} | {c or '-'} | {n} |" for (v, k, c), n in sorted(counter.items())
    ]
    if not diffs:
        lines.append("| - | none | - | 0 |")
    (args.out_dir / "pilot_reconciliation.md").write_text("\n".join(lines) + "\n")
    print(args.out_dir / "pilot_reconciliation.md")


if __name__ == "__main__":
    main()
