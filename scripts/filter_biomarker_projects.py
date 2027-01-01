#!/usr/bin/env python3
"""
Download and filter NIH ExPORTER data for biomarker-related projects.

This script downloads NIH ExPORTER CSV files and filters them for projects containing
biomarker-related terminology in their project titles and terms.
"""

import argparse
import csv
import json
import logging
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Set, Dict, List
import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from scripts.keyword_terms import (
        CORE_BIOMARKER_TERMS,
        EXPANDED_BIOMARKER_TERMS,
        FACILITY_TITLE_PATTERNS,
        contains_biomarker_terms,
        find_matching_terms,
        is_facility_grant,
        primary_term,
    )
except ImportError:
    from keyword_terms import (
        CORE_BIOMARKER_TERMS,
        EXPANDED_BIOMARKER_TERMS,
        FACILITY_TITLE_PATTERNS,
        contains_biomarker_terms,
        find_matching_terms,
        is_facility_grant,
        primary_term,
    )

# Default term set
BIOMARKER_TERMS = EXPANDED_BIOMARKER_TERMS


# Facility grant screening - exclude infrastructure/admin sub-projects
# These are center components (cores, shared resources) not independent research.
# Note: center grants themselves (P30, P50) ARE often biomarker work.
FACILITY_TITLE_PATTERNS = [
    r"\bAdministrative Core\b",
    r"\bBiostatistics Core\b",
    r"\bBioinformatics Core\b",
    r"\bData Core\b",
    r"\bShared Resource\b",
    r"\bShared Facility\b",
    r"\bInformatics Core\b",
    r"\bStatistics Core\b",
    r"\bBiorepository Core\b",
    r"\bTissue Procurement\b",
    r"\bCore [A-Z]:",  # e.g., "Core C: Biostatistics and Bioinformatics Core"
]


# NIH ExPORTER CSV download base URL
# Note: SciOP mirrors NIH ExPORTER data - we'll use the official source
NIH_EXPORTER_BASE_URL = "https://exporter.nih.gov/CSVs/final/"


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger(__name__)


def download_file(
    url: str, output_path: Path, logger: logging.Logger, max_retries: int = 4
) -> bool:
    """
    Download a file with exponential backoff retry logic.

    Args:
        url: URL to download
        output_path: Path to save the file
        logger: Logger instance
        max_retries: Maximum number of retry attempts

    Returns:
        True if download successful, False otherwise
    """
    backoff_times = [2, 4, 8, 16]  # Exponential backoff in seconds

    for attempt in range(max_retries):
        try:
            logger.info(f"Downloading {url} (attempt {attempt + 1}/{max_retries})...")
            response = requests.get(url, stream=True, timeout=60)
            response.raise_for_status()

            # Get file size if available
            total_size = int(response.headers.get("content-length", 0))

            # Download with progress
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "wb") as f:
                downloaded = 0
                chunk_size = 8192
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_size > 0:
                            percent = (downloaded / total_size) * 100
                            logger.debug(f"Progress: {percent:.1f}%")

            logger.info(f"Successfully downloaded to {output_path}")
            return True

        except requests.exceptions.RequestException as e:
            logger.warning(f"Download attempt {attempt + 1} failed: {e}")
            if attempt < max_retries - 1:
                wait_time = backoff_times[attempt]
                logger.info(f"Waiting {wait_time}s before retry...")
                time.sleep(wait_time)
            else:
                logger.error(f"Failed to download {url} after {max_retries} attempts")
                return False

    return False


def filter_projects_csv(
    input_path: Path,
    output_path: Path,
    logger: logging.Logger,
    search_terms: List[str],
    text_columns: List[str] = None,
    project_id_column: str = "APPLICATION_ID",
    fy_column: str = "FY",
) -> Dict[str, int]:
    """
    Filter a projects CSV file for biomarker-related terms.

    Args:
        input_path: Path to input CSV
        output_path: Path to output CSV
        logger: Logger instance
        search_terms: Terms to search for
        text_columns: Columns to search (default: PROJECT_TITLE, PROJECT_TERMS)
        project_id_column: Column to use for deduplication (default: APPLICATION_ID)
        fy_column: Fiscal year column for multi-year deduplication (default: FY)

    Returns:
        Statistics dictionary
    """
    if text_columns is None:
        text_columns = ["PROJECT_TITLE", "PROJECT_TERMS"]

    logger.info(f"Filtering {input_path}...")
    logger.info(f"Searching columns: {', '.join(text_columns)}")
    logger.info(f"Search terms: {', '.join(search_terms)}")
    logger.info(f"Deduplication key: ({project_id_column}, {fy_column})")

    stats = {
        "total_rows": 0,
        "matched_rows": 0,
        "facility_excluded": 0,
        "unique_projects": 0,
        "duplicates_removed": 0,
    }

    # Track unique (APPLICATION_ID, FY) combinations to preserve yearly funding
    seen_records: Set = set()

    try:
        with open(input_path, "r", encoding="utf-8", errors="ignore") as infile:
            reader = csv.DictReader(infile)

            # Validate columns exist
            if reader.fieldnames is None:
                logger.error("CSV file has no headers")
                return stats

            available_text_cols = [
                col for col in text_columns if col in reader.fieldnames
            ]
            if not available_text_cols:
                logger.warning(
                    f"None of the specified text columns found. Available: {reader.fieldnames}"
                )
                logger.info("Will search all text columns")
                available_text_cols = list(reader.fieldnames)
            else:
                logger.info(f"Found columns: {', '.join(available_text_cols)}")

            if project_id_column not in reader.fieldnames:
                logger.error(
                    f"Project ID column '{project_id_column}' not found in CSV"
                )
                return stats

            # Write filtered output
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w", newline="", encoding="utf-8") as outfile:
                # Add classification columns
                output_fieldnames = list(reader.fieldnames) + [
                    "EXPLICIT_BIOMARKER",
                    "MATCHED_CORE_TERMS",
                    "MATCHED_EXPANDED_TERMS",
                    "MATCHED_TERMS",
                    "PRIMARY_TERM",
                ]
                writer = csv.DictWriter(outfile, fieldnames=output_fieldnames)
                writer.writeheader()

                for row in reader:
                    stats["total_rows"] += 1

                    # Collect all matching terms across text columns
                    all_matched = []
                    for col in available_text_cols:
                        col_text = row.get(col, "")
                        if col_text:
                            all_matched.extend(
                                find_matching_terms(col_text, search_terms)
                            )

                    # Deduplicate matched terms while preserving order
                    seen_terms = set()
                    unique_matched = []
                    for t in all_matched:
                        if t not in seen_terms:
                            seen_terms.add(t)
                            unique_matched.append(t)

                    if unique_matched:
                        # Screen out facility/infrastructure grants
                        title = row.get("PROJECT_TITLE", "")
                        if is_facility_grant(title):
                            stats["facility_excluded"] += 1
                            continue

                        stats["matched_rows"] += 1

                        # Separate core vs expanded-only matches
                        core_set = set(CORE_BIOMARKER_TERMS)
                        core_matched = [t for t in unique_matched if t in core_set]
                        expanded_matched = [
                            t for t in unique_matched if t not in core_set
                        ]
                        is_explicit = len(core_matched) > 0

                        # Add classification columns
                        row["EXPLICIT_BIOMARKER"] = "TRUE" if is_explicit else "FALSE"
                        row["MATCHED_CORE_TERMS"] = ";".join(core_matched)
                        row["MATCHED_EXPANDED_TERMS"] = ";".join(expanded_matched)
                        row["MATCHED_TERMS"] = ";".join(unique_matched)
                        row["PRIMARY_TERM"] = primary_term(unique_matched)

                        # Deduplicate by (APPLICATION_ID, FY) to preserve yearly funding records
                        project_id = row.get(project_id_column, "")
                        fiscal_year = row.get(fy_column, "")

                        # Create composite key to track unique project-year combinations
                        unique_key = (
                            (project_id, fiscal_year) if fiscal_year else project_id
                        )

                        if project_id and unique_key not in seen_records:
                            seen_records.add(unique_key)
                            writer.writerow(row)
                            stats["unique_projects"] += 1
                        elif project_id:
                            stats["duplicates_removed"] += 1

                    # Progress reporting
                    if stats["total_rows"] % 10000 == 0:
                        logger.info(
                            f"Processed {stats['total_rows']:,} rows, found {stats['matched_rows']:,} matches..."
                        )

        logger.info("Filtering complete:")
        logger.info(f"  Total rows processed: {stats['total_rows']:,}")
        logger.info(f"  Rows matching terms: {stats['matched_rows']:,}")
        logger.info(f"  Facility grants excluded: {stats['facility_excluded']:,}")
        logger.info(f"  Unique project-year records kept: {stats['unique_projects']:,}")
        logger.info(f"  Duplicates removed: {stats['duplicates_removed']:,}")
        logger.info(f"  Output saved to: {output_path}")

    except FileNotFoundError:
        logger.error(f"Input file not found: {input_path}")
    except Exception as e:
        logger.error(f"Error filtering CSV: {e}", exc_info=True)

    return stats


def filter_abstracts_csv(
    projects_path: Path,
    abstracts_path: Path,
    output_path: Path,
    logger: logging.Logger,
    search_terms: List[str],
) -> Dict[str, int]:
    """
    Filter abstracts CSV by joining with already-filtered projects.

    Args:
        projects_path: Path to filtered projects CSV
        abstracts_path: Path to input abstracts CSV
        output_path: Path to output abstracts CSV
        logger: Logger instance
        search_terms: Additional terms to search in abstract text

    Returns:
        Statistics dictionary
    """
    logger.info(f"Loading filtered project IDs from {projects_path}...")

    # Load project IDs from filtered projects
    project_ids: Set[str] = set()
    try:
        with open(projects_path, "r", encoding="utf-8", errors="ignore") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if "APPLICATION_ID" in row:
                    project_ids.add(row["APPLICATION_ID"])
    except Exception as e:
        logger.error(f"Error reading projects file: {e}")
        return {"total_rows": 0, "matched_rows": 0}

    logger.info(f"Loaded {len(project_ids):,} project IDs")
    logger.info(f"Filtering abstracts from {abstracts_path}...")

    stats = {"total_rows": 0, "matched_rows": 0, "additional_matches": 0}

    try:
        with open(abstracts_path, "r", encoding="utf-8", errors="ignore") as infile:
            reader = csv.DictReader(infile)

            if reader.fieldnames is None:
                logger.error("Abstracts CSV has no headers")
                return stats

            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w", newline="", encoding="utf-8") as outfile:
                writer = csv.DictWriter(outfile, fieldnames=reader.fieldnames)
                writer.writeheader()

                for row in reader:
                    stats["total_rows"] += 1

                    app_id = row.get("APPLICATION_ID", "")

                    # Keep if in filtered projects OR contains biomarker terms
                    in_projects = app_id in project_ids
                    has_term = contains_biomarker_terms(
                        row.get("ABSTRACT_TEXT", ""), search_terms
                    )

                    if in_projects or has_term:
                        writer.writerow(row)
                        stats["matched_rows"] += 1

                        if has_term and not in_projects:
                            stats["additional_matches"] += 1

                    if stats["total_rows"] % 10000 == 0:
                        logger.info(f"Processed {stats['total_rows']:,} abstracts...")

        logger.info("Abstract filtering complete:")
        logger.info(f"  Total abstracts: {stats['total_rows']:,}")
        logger.info(f"  Abstracts kept: {stats['matched_rows']:,}")
        logger.info(
            f"  Additional matches from abstract text: {stats['additional_matches']:,}"
        )

    except FileNotFoundError:
        logger.error(f"Abstracts file not found: {abstracts_path}")
    except Exception as e:
        logger.error(f"Error filtering abstracts: {e}", exc_info=True)

    return stats


# ---------------------------------------------------------------------------
# Surrogate and proxy retrieval over every NIH award record (annual pass)
# ---------------------------------------------------------------------------
# Separate from filter_projects_csv, which is unchanged. Plan:
# docs/superpowers/plans/2027-01-01-surrogate-keyword-retrieval.md (Task 2b).

# Administering codes treated as NIH for the January 1, 2027 local bulk snapshot
# (FY2004-2025). Version the set when it changes.
NIH_CODES_VERSION = "nih-codes-2027-01-01"
NIH_ADMINISTERING_CODES = frozenset(
    "AA AG AI AO AR AT BC CA CL CM CN CP CT DA DC DE DK EB ES EY GM HB HC HD HG "
    "HL HR HV LM MD MH NR NS OD PC RG RR SC TR TW WH".split()
)
# The original 13-institute cohort (scripts/build_corpus.py ICS).
ORIGINAL_13_ICS = frozenset("AG AI AR CA DA DK EB ES GM HD HL MH NS".split())

SEARCH_FIELDS = (
    ("title", "PROJECT_TITLE", False),
    ("abstract", "SEARCH_ABSTRACT_TEXT", False),
    ("phr", "PHR", False),
    ("terms", "PROJECT_TERMS", True),
)
METADATA_FIELDS = ("title", "phr", "terms")

# Project columns carried into surrogate_FY*.csv (the union's columns that
# come from the raw project file, plus the subproject ID).
SURROGATE_PROJECT_COLUMNS = (
    "APPLICATION_ID", "FY", "CORE_PROJECT_NUM", "SUBPROJECT_ID", "PROJECT_TITLE",
    "TOTAL_COST", "DIRECT_COST_AMT", "INDIRECT_COST_AMT", "TOTAL_COST_SUB_PROJECT",
    "ADMINISTERING_IC", "IC_NAME", "FUNDING_ICs", "PROJECT_START", "PROJECT_END",
    "PI_NAMEs", "ORG_NAME", "ORG_STATE", "ORG_CITY", "ORG_COUNTRY", "ACTIVITY",
    "APPLICATION_TYPE", "FUNDING_MECHANISM", "NIH_SPENDING_CATS", "STUDY_SECTION",
    "STUDY_SECTION_NAME",
)  # fmt: skip
ABSTRACT_COLUMNS = (
    "ABSTRACT_TEXT", "ABSTRACT_SOURCE", "ABSTRACT_USABLE", "ABSTRACT_UNUSABLE_REASON",
    "BULK_UNUSABLE_REASON", "API_STATE", "API_UNUSABLE_REASON", "ABSTRACT_HASH",
)  # fmt: skip
SURROGATE_ADDED_COLUMNS = (
    "CORE_ID", "IN_ORIGINAL_13IC", "FACILITY_TITLE", "P30_ELIGIBILITY",
    "SURROGATE_TIERS", "SURROGATE_GROUPS", "SURROGATE_FIELDS", "SURROGATE_EVIDENCE",
    "METADATA_HIT", "ABSTRACT_HIT", "HIT_WITHOUT_API", "SURROGATE_SEARCH_VERSION",
    *ABSTRACT_COLUMNS,
)  # fmt: skip
SURROGATE_COLUMNS = SURROGATE_PROJECT_COLUMNS + SURROGATE_ADDED_COLUMNS


@dataclass
class SurrogateYear:
    """NIH records of one fiscal year with their bulk abstract attached."""

    fy: int
    rows: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    ic_codes: dict = field(default_factory=dict)  # code -> Counter(IC_NAME)
    spending_cats_available: bool = True
    abstract_zip_missing: bool = False


def _clean(v) -> str:
    return (v or "").strip()


def load_surrogate_year(
    project_csv: Path, abstract_dir: Path, fy: int
) -> SurrogateYear:
    """Read one raw project CSV and its abstract zip (UTF-8, undecodable
    bytes replaced, never dropped). Keeps NIH-administered records, including
    subprojects, before any keyword, facility, P30 or institute restriction.
    A missing zip leaves rows empty and sets abstract_zip_missing."""
    from scripts.abstract_loader import load_abstracts_for_year

    csv.field_size_limit(sys.maxsize)
    year = SurrogateYear(fy=fy)
    zip_path = Path(abstract_dir) / f"RePORTER_PRJABS_C_FY{fy}.zip"
    if not zip_path.exists():
        year.abstract_zip_missing = True
        return year
    abstracts = load_abstracts_for_year(fy, abstract_dir)
    codes: dict[str, Counter] = defaultdict(Counter)
    st = Counter(raw_records=0, non_nih_excluded=0, duplicate_records=0)
    seen: set = set()
    all_ids: set = set()
    any_cats = False
    with open(project_csv, encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.DictReader(f):
            st["raw_records"] += 1
            all_ids.add(_clean(row.get("APPLICATION_ID")).removesuffix(".0"))
            ic = _clean(row.get("ADMINISTERING_IC"))
            codes[ic][_clean(row.get("IC_NAME"))] += 1
            any_cats = any_cats or bool(_clean(row.get("NIH_SPENDING_CATS")))
            if ic not in NIH_ADMINISTERING_CODES:
                st["non_nih_excluded"] += 1
                continue
            app = _clean(row.get("APPLICATION_ID"))
            if app.endswith(".0"):
                app = app[:-2]
            row["APPLICATION_ID"] = app
            key = (app, fy)
            if key in seen:
                st["duplicate_records"] += 1
                continue
            seen.add(key)
            row["FY"] = fy
            row["ABSTRACT_TEXT"] = abstracts.get(app, "")
            year.rows.append(row)
    st["nih_records"] = len(year.rows)
    st["abstracts_in_zip"] = len(abstracts)
    st["abstracts_without_project"] = sum(1 for a in abstracts if a not in all_ids)
    year.stats = dict(st)
    year.ic_codes = codes
    year.spending_cats_available = any_cats
    return year


def p30_eligibility(row: dict, spending_cats_available: bool) -> str:
    """Audit value for the legacy P30 rule (sample_grants.load_grants): blank
    for non-P30 records; "clinical" when NIH_SPENDING_CATS contains
    "clinical"; "spending_category_unavailable" when the fiscal year has no
    spending categories on any record; else "not_clinical"."""
    if _clean(row.get("ACTIVITY")) != "P30":
        return ""
    if "clinical" in (row.get("NIH_SPENDING_CATS") or "").lower():
        return "clinical"
    if not spending_cats_available:
        return "spending_category_unavailable"
    return "not_clinical"


def surrogate_evidence(row: dict) -> dict[str, dict[str, list[str]]]:
    """{field: {rule_id: phrases}} for the four fields, each searched alone."""
    from scripts.keyword_terms import surrogate_rule_matches

    ev = {}
    for name, col, indexed in SEARCH_FIELDS:
        hits = surrogate_rule_matches(row.get(col) or "", indexed=indexed)
        if hits:
            ev[name] = hits
    return ev


def write_surrogate_year(
    project_csv: Path,
    abstract_dir: Path,
    fy: int,
    output_dir: Path,
    api_texts: dict,
    *,
    loaded: SurrogateYear | None = None,
) -> dict[str, int]:
    """Write output_dir/surrogate_FY{fy}.csv (one row per matched NIH award
    record), ic_codes_FY{fy}.csv and coverage_FY{fy}.json; return the counts.

    api_texts: recover_abstracts.recover_for_search() for this year. Only
    usable abstract text is searched; metadata is always searched. The year is
    complete only when its zip exists and no unusable abstract is pending.
    """
    from scripts.keyword_terms import SURROGATE_SEARCH_VERSION
    from scripts.recover_abstracts import coverage_counts, search_abstract_fields

    year = loaded or load_surrogate_year(project_csv, abstract_dir, fy)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stats: dict = {"fy": fy, "abstract_zip_missing": int(year.abstract_zip_missing)}
    if year.abstract_zip_missing:
        stats["complete"] = 0
        (output_dir / f"coverage_FY{fy}.json").write_text(json.dumps(stats, indent=1))
        return stats
    stats.update(year.stats)
    stats["spending_cats_available"] = int(year.spending_cats_available)

    resolved, out_rows = [], []
    c = Counter()
    for row in year.rows:
        ab = search_abstract_fields(row, api_texts)
        resolved.append(ab)
        for name, col, _ in SEARCH_FIELDS:
            if col != "SEARCH_ABSTRACT_TEXT" and not _clean(row.get(col)):
                c[f"missing_{name}"] += 1
        if not ab["SEARCH_ABSTRACT_TEXT"]:
            c["missing_abstract"] += 1
        merged = {**row, **ab}
        ev = surrogate_evidence(merged)
        if not ev:
            continue
        meta_hit = any(f in ev for f in METADATA_FIELDS)
        abs_hit = "abstract" in ev
        from_api = ab["ABSTRACT_SOURCE"] == "reporter_api"
        without_api = meta_hit or (abs_hit and not from_api)
        c["matched_records"] += 1
        if abs_hit and from_api:
            c["api_abstract_hits"] += 1
            c[
                "api_abstract_hits_on_metadata_flagged"
                if meta_hit
                else "api_only_matches"
            ] += 1
        groups = sorted({rid.split(".", 1)[0] for hits in ev.values() for rid in hits})
        out = {k: _clean(str(row.get(k, ""))) for k in SURROGATE_PROJECT_COLUMNS}
        out["PROJECT_TITLE"] = row.get("PROJECT_TITLE") or ""
        out.update(
            CORE_ID=_clean(row.get("CORE_PROJECT_NUM")) or row["APPLICATION_ID"],
            IN_ORIGINAL_13IC=str(
                _clean(row.get("ADMINISTERING_IC")) in ORIGINAL_13_ICS
            ),
            FACILITY_TITLE=str(is_facility_grant(row.get("PROJECT_TITLE") or "")),
            P30_ELIGIBILITY=p30_eligibility(row, year.spending_cats_available),
            SURROGATE_TIERS="|".join(sorted({g[0] for g in groups})),
            SURROGATE_GROUPS="|".join(groups),
            SURROGATE_FIELDS="|".join(ev),
            SURROGATE_EVIDENCE=json.dumps(ev, ensure_ascii=False),
            METADATA_HIT=str(meta_hit),
            ABSTRACT_HIT=str(abs_hit),
            HIT_WITHOUT_API=str(without_api),
            SURROGATE_SEARCH_VERSION=SURROGATE_SEARCH_VERSION,
        )
        for k in ABSTRACT_COLUMNS:
            out[k] = ab[k]
        out_rows.append(out)

    with (output_dir / f"surrogate_FY{fy}.csv").open(
        "w", newline="", encoding="utf-8"
    ) as f:
        w = csv.DictWriter(f, fieldnames=SURROGATE_COLUMNS)
        w.writeheader()
        w.writerows(out_rows)
    with (output_dir / f"ic_codes_FY{fy}.csv").open(
        "w", newline="", encoding="utf-8"
    ) as f:
        w = csv.writer(f)
        w.writerow(["ADMINISTERING_IC", "IC_NAME", "records", "nih", "codes_version"])
        for code in sorted(year.ic_codes):
            for name, n in sorted(year.ic_codes[code].items()):
                w.writerow(
                    [code, name, n, code in NIH_ADMINISTERING_CODES, NIH_CODES_VERSION]
                )
    cov = coverage_counts(resolved)
    stats.update(cov)
    for k in ("matched_records", "api_abstract_hits", "api_only_matches",
              "api_abstract_hits_on_metadata_flagged", "missing_title", "missing_phr",
              "missing_terms", "missing_abstract"):  # fmt: skip
        stats[k] = c[k]
    stats["non_nih_excluded"] = year.stats.get("non_nih_excluded", 0)
    stats["non_nih_codes"] = sorted(
        code for code in year.ic_codes if code not in NIH_ADMINISTERING_CODES
    )
    stats["complete"] = int(cov["pending"] == 0)
    (output_dir / f"coverage_FY{fy}.json").write_text(json.dumps(stats, indent=1))
    return stats


def main():
    parser = argparse.ArgumentParser(
        description="Download and filter NIH Reporter data for biomarker-related projects",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Filter existing local CSV file
  %(prog)s --input-csv data/raw/RePORTER_PRJ_C_FY2023.csv --output data/filtered/biomarker_projects_2023.csv

  # Download and filter a specific year
  %(prog)s --year 2023 --output data/filtered/biomarker_projects_2023.csv

  # Use custom search terms
  %(prog)s --input-csv data/raw/projects.csv --terms "biomarker" "diagnostic marker" --output filtered.csv

  # Download projects CSV for 2023 (you'll need to specify the exact filename from NIH ExPORTER)
  %(prog)s --download-url https://exporter.nih.gov/CSVs/final/RePORTER_PRJ_C_FY2023.zip --output biomarkers_2023.csv
        """,
    )

    # Input options
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument(
        "--input-csv",
        type=Path,
        help="Path to local projects CSV file to filter",
    )
    input_group.add_argument(
        "--download-url",
        type=str,
        help="URL to download NIH ExPORTER CSV/ZIP file",
    )
    input_group.add_argument(
        "--year",
        type=int,
        help="Fiscal year to download (e.g., 2023). Will construct download URL.",
    )

    # Output options
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=Path("data/filtered/biomarker_projects.csv"),
        help="Output CSV file path (default: data/filtered/biomarker_projects.csv)",
    )

    # Filtering options
    parser.add_argument(
        "--term-set",
        choices=["core", "expanded"],
        default="expanded",
        help="Predefined term set: 'core' (4 terms, high confidence) or 'expanded' (10 terms, broader coverage) (default: expanded)",
    )

    parser.add_argument(
        "--terms",
        nargs="+",
        default=None,
        help="Custom search terms (overrides --term-set if provided)",
    )

    parser.add_argument(
        "--columns",
        nargs="+",
        default=["PROJECT_TITLE", "PROJECT_TERMS"],
        help="Columns to search (default: PROJECT_TITLE, PROJECT_TERMS)",
    )

    parser.add_argument(
        "--id-column",
        default="APPLICATION_ID",
        help="Column name for project ID deduplication (default: APPLICATION_ID)",
    )

    # Optional abstracts filtering
    parser.add_argument(
        "--abstracts-csv",
        type=Path,
        help="Path to abstracts CSV file to filter (optional)",
    )

    parser.add_argument(
        "--abstracts-output",
        type=Path,
        help="Output path for filtered abstracts (default: same dir as --output)",
    )

    # General options
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data/raw"),
        help="Directory for downloaded files (default: data/raw)",
    )

    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose logging",
    )

    args = parser.parse_args()
    logger = setup_logging(args.verbose)

    # Determine input CSV path
    input_csv_path = None

    if args.input_csv:
        input_csv_path = args.input_csv
        if not input_csv_path.exists():
            logger.error(f"Input file not found: {input_csv_path}")
            sys.exit(1)

    elif args.download_url:
        # Download from URL
        filename = args.download_url.split("/")[-1]
        download_path = args.data_dir / filename

        if download_file(args.download_url, download_path, logger):
            # Handle ZIP files if needed
            if download_path.suffix == ".zip":
                logger.info(
                    "ZIP file support not yet implemented. Please extract manually."
                )
                logger.info(f"Extract {download_path} and re-run with --input-csv")
                sys.exit(1)
            input_csv_path = download_path
        else:
            logger.error("Download failed")
            sys.exit(1)

    elif args.year:
        # Construct URL for fiscal year
        # Note: This is a placeholder - actual NIH ExPORTER URLs may vary
        logger.warning("Year-based download is experimental.")
        logger.info("For accurate downloads, visit: https://reporter.nih.gov/exporter")
        logger.info(f"Download the Projects CSV for FY{args.year} manually")
        logger.info(
            f"Then run: {sys.argv[0]} --input-csv <downloaded-file> --output {args.output}"
        )
        sys.exit(1)

    # Select search terms
    if args.terms:
        # Custom terms provided
        search_terms = args.terms
    elif args.term_set == "core":
        search_terms = CORE_BIOMARKER_TERMS
    else:  # expanded
        search_terms = EXPANDED_BIOMARKER_TERMS

    logger.info(f"Using term set: {'custom' if args.terms else args.term_set}")
    logger.info(f"Search terms: {', '.join(search_terms)}")

    # Filter projects
    if input_csv_path:
        stats = filter_projects_csv(
            input_csv_path,
            args.output,
            logger,
            search_terms,
            args.columns,
            args.id_column,
        )

        # Filter abstracts if provided
        if args.abstracts_csv:
            if not args.abstracts_csv.exists():
                logger.error(f"Abstracts file not found: {args.abstracts_csv}")
            else:
                abstracts_output = args.abstracts_output or (
                    args.output.parent / f"{args.output.stem}_abstracts.csv"
                )
                filter_abstracts_csv(
                    args.output,
                    args.abstracts_csv,
                    abstracts_output,
                    logger,
                    args.terms,
                )

        if stats["unique_projects"] > 0:
            logger.info(
                f"✓ Success! Filtered {stats['unique_projects']:,} unique biomarker project-year records"
            )
        else:
            logger.warning(
                "No matching projects found. Check your search terms and input data."
            )


if __name__ == "__main__":
    main()
