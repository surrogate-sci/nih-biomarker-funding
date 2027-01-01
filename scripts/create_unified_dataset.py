#!/usr/bin/env python3
"""
Create unified biomarker dataset by combining all filtered years and removing extraneous columns.

This script:
1. Reads keyword-match CSV files (biomarker_FY*.csv) and abstract-match CSV files
   (biomarker_abstract_FY*.csv)
2. Tags each grant with MATCH_SOURCE (keywords_only or abstract_only)
3. Deduplicates by (APPLICATION_ID, FY) — keyword rows take precedence
4. Keeps only analytically useful columns
5. Combines into a single unified CSV

Usage:
    python3 scripts/create_unified_dataset.py

Opt-in augmented union (surrogate/proxy search, version 124-v1): reads an
explicit frozen baseline and the exact annual surrogate_FY*.csv files listed
in <surrogate-dir>/run_manifest.json, and writes OUTPUT plus, beside it,
<stem>_hits.csv (every matched award record), <stem>_cores.csv (one row per
core project) and <stem>_manifest.json. The baseline is never written.

    python3 scripts/create_unified_dataset.py \
        --augment-from data/nih_biomarker_unified_2004-2025.csv \
        --surrogate-dir data/derived/surrogate-124-v1/hits \
        --output data/derived/surrogate-124-v1/augmented.csv
"""

import argparse
import csv
import hashlib
import json
import logging
import subprocess
import pandas as pd
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import sys


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure logging with appropriate level."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger(__name__)


# Columns to keep in unified dataset
COLUMNS_TO_KEEP = [
    # Identifiers
    "APPLICATION_ID",
    "FY",
    "CORE_PROJECT_NUM",
    # Text content for analysis
    "PROJECT_TITLE",
    # PROJECT_TERMS - removed (too large, avg 1346 chars)
    # PHR - removed (29.7% empty, verbose)
    # Funding amounts
    "TOTAL_COST",
    "DIRECT_COST_AMT",
    "INDIRECT_COST_AMT",
    "TOTAL_COST_SUB_PROJECT",
    # Institute information
    "ADMINISTERING_IC",
    "IC_NAME",
    "FUNDING_ICs",
    # Timeline
    "PROJECT_START",
    "PROJECT_END",
    # People
    "PI_NAMEs",
    # Organization/Location
    "ORG_NAME",
    "ORG_STATE",
    "ORG_CITY",
    "ORG_COUNTRY",
    # Grant type
    "ACTIVITY",
    "APPLICATION_TYPE",
    "FUNDING_MECHANISM",
    # Categorization
    "NIH_SPENDING_CATS",
    "STUDY_SECTION",
    "STUDY_SECTION_NAME",
    # Our classification
    "EXPLICIT_BIOMARKER",
    "MATCHED_CORE_TERMS",
    "MATCHED_EXPANDED_TERMS",
    "MATCHED_TERMS",
    "PRIMARY_TERM",
    "MATCH_SOURCE",
]


def _read_and_tag(
    file_path: Path,
    match_source: str,
    logger: logging.Logger,
) -> pd.DataFrame | None:
    """Read a filtered CSV, tag with MATCH_SOURCE, and keep only COLUMNS_TO_KEEP."""
    year_str = file_path.stem.replace("biomarker_abstract_FY", "").replace(
        "biomarker_FY", ""
    )
    label = f"FY{year_str} ({match_source})"
    logger.info(f"  Reading {label}...")

    try:
        df = pd.read_csv(file_path)
        df["MATCH_SOURCE"] = match_source

        existing_cols = [col for col in COLUMNS_TO_KEEP if col in df.columns]
        missing_cols = [
            col
            for col in COLUMNS_TO_KEEP
            if col not in df.columns and col != "MATCH_SOURCE"
        ]

        if missing_cols:
            logger.warning(f"    {label}: Missing columns: {missing_cols}")

        df_filtered = df[existing_cols].copy()
        logger.info(f"    {label}: {len(df_filtered):,} rows")
        return df_filtered

    except Exception as e:
        logger.error(f"    {label}: Error reading file: {e}")
        return None


def combine_filtered_years(
    filtered_dir: Path,
    output_path: Path,
    logger: logging.Logger,
) -> None:
    """Combine keyword-match and abstract-match files into unified dataset.

    Keyword files (biomarker_FY*.csv) are tagged MATCH_SOURCE='keywords_only'.
    Abstract files (biomarker_abstract_FY*.csv) are tagged MATCH_SOURCE='abstract_only'.
    Deduplication by (APPLICATION_ID, FY) keeps keyword rows over abstract rows.
    """

    # Find keyword-match files in keywords/ subdir (required)
    kw_dir = filtered_dir / "keywords"
    kw_pattern = "biomarker_FY*.csv"
    if kw_dir.exists():
        kw_files = sorted(kw_dir.glob(kw_pattern))
    else:
        # Fallback: flat layout (exclude abstract files)
        kw_files = sorted(
            f for f in filtered_dir.glob(kw_pattern) if "abstract" not in f.name
        )

    if not kw_files:
        logger.error(
            f"No keyword files found matching {kw_pattern} in {kw_dir if kw_dir.exists() else filtered_dir}"
        )
        sys.exit(1)

    # Find abstract-match files in abstracts/ subdir (optional)
    abs_dir = filtered_dir / "abstracts"
    abs_pattern = "biomarker_abstract_FY*.csv"
    if abs_dir.exists():
        abs_files = sorted(abs_dir.glob(abs_pattern))
    else:
        # Fallback: flat layout
        abs_files = sorted(filtered_dir.glob(abs_pattern))

    logger.info(f"Found {len(kw_files)} keyword files, {len(abs_files)} abstract files")

    all_data: list[pd.DataFrame] = []

    # Read keyword files
    for file_path in kw_files:
        df = _read_and_tag(file_path, "keywords_only", logger)
        if df is not None:
            all_data.append(df)

    # Read abstract files
    for file_path in abs_files:
        df = _read_and_tag(file_path, "abstract_only", logger)
        if df is not None:
            all_data.append(df)

    if not all_data:
        logger.error("No data was successfully loaded!")
        sys.exit(1)

    # Combine all files
    logger.info(f"\nCombining {len(all_data)} files...")
    combined_df = pd.concat(all_data, ignore_index=True)
    pre_dedup = len(combined_df)

    # Deduplicate by (APPLICATION_ID, FY) — keyword rows take precedence.
    # Sort so keywords_only comes before abstract_only, then drop duplicates
    # keeping first occurrence.
    source_order = {"keywords_only": 0, "abstract_only": 1}
    combined_df["_sort_key"] = combined_df["MATCH_SOURCE"].map(source_order)
    combined_df.sort_values("_sort_key", inplace=True)
    combined_df.drop_duplicates(
        subset=["APPLICATION_ID", "FY"], keep="first", inplace=True
    )
    combined_df.drop(columns=["_sort_key"], inplace=True)
    combined_df.sort_values(["FY", "APPLICATION_ID"], inplace=True)
    combined_df.reset_index(drop=True, inplace=True)

    dupes_removed = pre_dedup - len(combined_df)
    if dupes_removed > 0:
        logger.info(
            f"Removed {dupes_removed:,} duplicate (APPLICATION_ID, FY) rows "
            f"(keyword rows kept over abstract rows)"
        )

    # Report MATCH_SOURCE breakdown
    source_counts = combined_df["MATCH_SOURCE"].value_counts()
    logger.info("\nMATCH_SOURCE breakdown:")
    for source, count in source_counts.items():
        logger.info(f"  {source}: {count:,}")

    logger.info(
        f"\nCombined dataset: {len(combined_df):,} rows, "
        f"{len(combined_df.columns)} columns"
    )

    # Save unified dataset
    logger.info(f"Saving unified dataset to: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    combined_df.to_csv(output_path, index=False)

    file_size_mb = output_path.stat().st_size / (1024 * 1024)
    logger.info(f"Unified dataset saved: {file_size_mb:.1f} MB")

    # Print column list
    logger.info(f"\nColumns in unified dataset ({len(combined_df.columns)}):")
    for i, col in enumerate(combined_df.columns, 1):
        logger.info(f"  {i:2d}. {col}")


# ---------------------------------------------------------------------------
# Opt-in augmented union
# ---------------------------------------------------------------------------

LEGACY_MATCH_COLUMNS = (
    "EXPLICIT_BIOMARKER", "MATCHED_CORE_TERMS", "MATCHED_EXPANDED_TERMS",
    "MATCHED_TERMS", "PRIMARY_TERM", "MATCH_SOURCE",
)  # fmt: skip
UNION_ADDED_COLUMNS = (
    "IN_LEGACY_UNION", "SURROGATE_TIERS", "SURROGATE_EVIDENCE",
    "SURROGATE_SEARCH_VERSION", "SURROGATE_FIELDS", "SURROGATE_HIT_WITHOUT_API",
)  # fmt: skip
CORE_COLUMNS = (
    "CORE_ID", "CORE_TIERS", "CORE_GROUPS", "CORE_FIELDS", "MATCHED_RECORDS",
    "NEW_AWARD_RECORDS", "IN_LEGACY_UNION_CORE", "HIT_WITHOUT_API", "FIRST_FY",
    "LAST_FY", "ADMINISTERING_ICS", "IN_ORIGINAL_13IC", "SUBPROJECT_IDS",
    "RECORDS_WITHOUT_USABLE_ABSTRACT", "TRIGGERING_RECORDS",
)  # fmt: skip


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _key(app: str, fy) -> tuple[str, int]:
    app = str(app).strip()
    if app.endswith(".0"):
        app = app[:-2]
    fy = str(fy).strip()
    if fy.endswith(".0"):
        fy = fy[:-2]
    return app, int(fy)


def _read_keyed(path: Path, what: str) -> tuple[list[str], dict, int]:
    """(header, {key: row} in file order, identical duplicates dropped).
    A key that repeats with different values raises ValueError."""
    csv.field_size_limit(sys.maxsize)
    out: dict = {}
    dropped = 0
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = list(reader.fieldnames or [])
        for row in reader:
            k = _key(row["APPLICATION_ID"], row["FY"])
            if k in out:
                if out[k] != row:
                    raise ValueError(f"{what} {path}: conflicting rows for {k}")
                dropped += 1
                continue
            out[k] = row
    return header, out, dropped


def _annual_files(surrogate_dir: Path) -> tuple[dict, dict[int, Path]]:
    manifest_path = surrogate_dir / "run_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"no run manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text())
    if not manifest.get("complete"):
        raise ValueError(f"{manifest_path}: the annual run is not complete")
    files = {}
    for fy in manifest["requested_years"]:
        path = surrogate_dir / f"surrogate_FY{fy}.csv"
        if not path.exists():
            raise FileNotFoundError(f"FY{fy} requested but missing: {path}")
        want = (manifest["years"][str(fy)].get("output") or {}).get("sha256")
        if want and _sha256(path) != want:
            raise ValueError(f"{path} changed since the annual run (sha256)")
        files[int(fy)] = path
    extra = sorted(
        p.name
        for p in surrogate_dir.glob("surrogate_FY*.csv")
        if p not in files.values()
    )
    if extra:
        raise ValueError(f"annual files not in the run manifest: {extra}")
    return manifest, files


def _core(row: dict) -> str:
    return (row.get("CORE_PROJECT_NUM") or "").strip() or _key(
        row["APPLICATION_ID"], 0
    )[0]


def _code_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            cwd=Path(__file__).resolve().parent, check=True,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.CalledProcessError):
        return ""


def _write_csv(path: Path, header, rows) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(header), extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def augment_union(base_path: Path, surrogate_dir: Path, output_path: Path) -> dict:
    """Outer join of a frozen baseline with the surrogate hit tables on
    (APPLICATION_ID as string, FY as integer). Baseline rows keep every value
    as read; additions carry their project metadata and empty legacy match
    fields. Returns the summary also written to <stem>_manifest.json."""
    base_path, surrogate_dir = Path(base_path), Path(surrogate_dir)
    output_path = Path(output_path)
    if output_path.resolve() == base_path.resolve():
        raise ValueError("refusing to write the augmented union over the baseline")
    stem = output_path.with_suffix("")
    hits_path = Path(f"{stem}_hits.csv")
    cores_path = Path(f"{stem}_cores.csv")
    manifest_path = Path(f"{stem}_manifest.json")
    for p in (hits_path, cores_path, manifest_path):
        if p.resolve() == base_path.resolve():
            raise ValueError(f"refusing to write {p} over the baseline")

    run, files = _annual_files(surrogate_dir)
    base_header, base, base_dups = _read_keyed(base_path, "baseline")
    base_cores = {_core(r) for r in base.values()}

    hits: dict = {}
    hit_header: list[str] = []
    annual = {}
    for fy, path in sorted(files.items()):
        header, rows, dups = _read_keyed(path, "hit table")
        if dups:
            raise ValueError(f"{path}: {dups} duplicate rows")
        hit_header = hit_header or header
        clash = set(rows) & set(hits)
        if clash:
            raise ValueError(
                f"{path}: keys already seen in another year: {sorted(clash)[:5]}"
            )
        hits.update(rows)
        annual[str(fy)] = {
            "path": str(path),
            "sha256": _sha256(path),
            "records": len(rows),
        }

    # Hit table with the overlap flag.
    hit_rows = []
    for k, h in hits.items():
        hit_rows.append({**h, "IN_LEGACY_UNION": str(k in base)})

    # Union: baseline order, then additions by (FY, application ID).
    out_header = base_header + [c for c in UNION_ADDED_COLUMNS if c not in base_header]

    def surrogate_cols(h):
        if h is None:
            return dict.fromkeys(UNION_ADDED_COLUMNS[1:], "")
        return {
            "SURROGATE_TIERS": h["SURROGATE_TIERS"],
            "SURROGATE_EVIDENCE": h["SURROGATE_EVIDENCE"],
            "SURROGATE_SEARCH_VERSION": h["SURROGATE_SEARCH_VERSION"],
            "SURROGATE_FIELDS": h["SURROGATE_FIELDS"],
            "SURROGATE_HIT_WITHOUT_API": h["HIT_WITHOUT_API"],
        }

    union = []
    for k, row in base.items():
        union.append({**row, "IN_LEGACY_UNION": "True", **surrogate_cols(hits.get(k))})
    new_keys = sorted(
        (k for k in hits if k not in base), key=lambda k: (k[1], int(k[0]))
    )
    for k in new_keys:
        h = hits[k]
        row = {c: h.get(c, "") for c in base_header}
        for c in LEGACY_MATCH_COLUMNS:
            if c in row:
                row[c] = ""
        row.update(IN_LEGACY_UNION="False", **surrogate_cols(h))
        union.append(row)

    # Core summary: every triggering award record, tiers across years.
    by_core: dict[str, list] = defaultdict(list)
    for k, h in hits.items():
        by_core[h["CORE_ID"]].append((k, h))
    cores = []
    for core, items in sorted(by_core.items()):
        items.sort(key=lambda kh: (kh[0][1], int(kh[0][0])))
        hs = [h for _, h in items]
        split = lambda col: sorted({x for h in hs for x in h[col].split("|") if x})  # noqa: E731
        cores.append(
            {
                "CORE_ID": core,
                "CORE_TIERS": "|".join(split("SURROGATE_TIERS")),
                "CORE_GROUPS": "|".join(split("SURROGATE_GROUPS")),
                "CORE_FIELDS": "|".join(split("SURROGATE_FIELDS")),
                "MATCHED_RECORDS": len(hs),
                "NEW_AWARD_RECORDS": sum(k not in base for k, _ in items),
                "IN_LEGACY_UNION_CORE": str(core in base_cores),
                "HIT_WITHOUT_API": str(any(h["HIT_WITHOUT_API"] == "True" for h in hs)),
                "FIRST_FY": items[0][0][1],
                "LAST_FY": items[-1][0][1],
                "ADMINISTERING_ICS": "|".join(
                    sorted({h["ADMINISTERING_IC"] for h in hs})
                ),
                "IN_ORIGINAL_13IC": str(
                    any(h["IN_ORIGINAL_13IC"] == "True" for h in hs)
                ),
                "SUBPROJECT_IDS": "|".join(
                    sorted({h["SUBPROJECT_ID"] for h in hs} - {""})
                ),
                "RECORDS_WITHOUT_USABLE_ABSTRACT": sum(
                    h["ABSTRACT_USABLE"] != "True" for h in hs
                ),
                "TRIGGERING_RECORDS": ";".join(f"{k[0]}:{k[1]}" for k, _ in items),
            }
        )

    def bulk_tiers(h: dict) -> set:
        """Tiers without evidence from API abstract text."""
        ev = json.loads(h["SURROGATE_EVIDENCE"])
        if h["ABSTRACT_SOURCE"] == "reporter_api":
            ev.pop("abstract", None)
        return {rid[0] for hits_ in ev.values() for rid in hits_}

    def counts(selected: dict, bulk: bool = False) -> dict:
        core_tiers: dict[str, set] = defaultdict(set)
        for h in selected.values():
            core_tiers[h["CORE_ID"]].update(
                bulk_tiers(h)
                if bulk
                else {t for t in h["SURROGATE_TIERS"].split("|") if t}
            )
        new = [k for k in selected if k not in base]
        return {
            "matched_records": len(selected),
            "matched_cores": len(core_tiers),
            "cores_by_tier": {
                t: sum(t in v for v in core_tiers.values()) for t in "124"
            },
            "new_award_records": len(new),
            "new_cores": len(set(core_tiers) - base_cores),
            "union_records": len(base) + len(new),
        }

    bulk_only = {k: h for k, h in hits.items() if h["HIT_WITHOUT_API"] == "True"}
    summary = {
        **counts(hits),
        "baseline_records": len(base),
        "baseline_identical_duplicates_dropped": base_dups,
        "baseline_records_matched": sum(k in base for k in hits),
        "matched_without_usable_abstract": sum(
            h["ABSTRACT_USABLE"] != "True" for h in hits.values()
        ),
        "matched_by_abstract_source": dict(
            Counter(h["ABSTRACT_SOURCE"] for h in hits.values())
        ),
        "api_only_records": len(hits) - len(bulk_only),
        "bulk_only": counts(bulk_only, bulk=True),
        "facility_title_records": sum(
            h["FACILITY_TITLE"] == "True" for h in hits.values()
        ),
        "p30_eligibility": dict(
            Counter(h["P30_ELIGIBILITY"] for h in hits.values() if h["P30_ELIGIBILITY"])
        ),
        "records_by_fy": {fy: a["records"] for fy, a in annual.items()},
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    _write_csv(output_path, out_header, union)
    _write_csv(hits_path, list(hit_header) + ["IN_LEGACY_UNION"], hit_rows)
    _write_csv(cores_path, CORE_COLUMNS, cores)
    manifest = {
        "created": datetime.now(timezone.utc).isoformat(),
        "code_commit": _code_commit(),
        "surrogate_search_version": run.get("surrogate_search_version"),
        "rules": run.get("rules"),
        "nih_codes_version": run.get("nih_codes_version"),
        "abstract_recovery": run.get("abstract_recovery"),
        "scope": "NIH-administered award records (all subprojects), FY"
        f"{min(files)}-{max(files)}; every NIH administering code in the run manifest",
        "baseline": {"path": str(base_path), "sha256": _sha256(base_path)},
        "run_manifest": str(surrogate_dir / "run_manifest.json"),
        "annual_files": annual,
        "annual_coverage": {
            fy: {k: v for k, v in st.items() if k not in ("output",)}
            for fy, st in run.get("years", {}).items()
        },
        "outputs": {
            "union": str(output_path),
            "hits": str(hits_path),
            "cores": str(cores_path),
        },
        "summary": summary,
    }
    manifest_path.write_text(json.dumps(manifest, indent=1))
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Create unified biomarker dataset from filtered year files"
    )
    parser.add_argument(
        "--filtered-dir",
        type=Path,
        default=Path("data/filtered"),
        help="Directory containing filtered biomarker CSV files (default: data/filtered)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output path for unified dataset (default: data/nih_biomarker_unified_2004-2024.csv)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )
    parser.add_argument(
        "--augment-from",
        type=Path,
        help="Frozen baseline union CSV (opt-in augmented mode; never written)",
    )
    parser.add_argument(
        "--surrogate-dir",
        type=Path,
        help="Directory with surrogate_FY*.csv and run_manifest.json",
    )

    args = parser.parse_args(argv)

    # Setup
    logger = setup_logging(args.verbose)

    if args.augment_from or args.surrogate_dir:
        if not (args.augment_from and args.surrogate_dir and args.output):
            parser.error(
                "augmented mode needs --augment-from, --surrogate-dir and --output"
            )
        summary = augment_union(args.augment_from, args.surrogate_dir, args.output)
        logger.info(json.dumps(summary, indent=1))
        return
    if args.output is None:
        args.output = Path("data/nih_biomarker_unified_2004-2024.csv")

    # Check filtered directory exists
    if not args.filtered_dir.exists():
        logger.error(f"Filtered directory not found: {args.filtered_dir}")
        sys.exit(1)

    logger.info(f"Reading filtered data from: {args.filtered_dir}")
    logger.info(f"Output will be saved to: {args.output}")
    logger.info(f"Keeping {len(COLUMNS_TO_KEEP)} columns (removing extraneous columns)")

    # Combine years
    combine_filtered_years(args.filtered_dir, args.output, logger)

    logger.info("\nUnified dataset creation complete!")


if __name__ == "__main__":
    main()
