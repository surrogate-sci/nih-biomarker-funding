#!/usr/bin/env python3
"""
Batch processor for NIH ExPORTER biomarker filtering across multiple fiscal years.

This script automates:
1. Downloading NIH ExPORTER CSV files by fiscal year
2. Filtering each year for biomarker-related projects
3. Generating summary statistics for each year

Usage:
    # Process fiscal years 2020-2024 with expanded term set
    python3 scripts/process_all_years.py --start-year 2020 --end-year 2024

    # Process with core term set (higher precision)
    python3 scripts/process_all_years.py --start-year 2020 --end-year 2024 --term-set core

    # Skip download if files already exist locally
    python3 scripts/process_all_years.py --start-year 2020 --end-year 2024 --skip-download

    # Use existing downloads from ~/Downloads
    python3 scripts/process_all_years.py --start-year 2004 --end-year 2023 --skip-download --raw-dir ~/Downloads

    # Also run the versioned surrogate/proxy search over every NIH record
    # (abstract recovery is cache-only unless --abstract-recovery fetch)
    python3 scripts/process_all_years.py --start-year 2004 --end-year 2025 --skip-download \
        --raw-dir ~/Downloads --filtered-dir data/derived/surrogate-124-v1/legacy \
        --surrogate-output-dir data/derived/surrogate-124-v1/hits \
        --abstract-recovery fetch --recovery-cache data/derived/surrogate-124-v1/recovery
"""

import argparse
import csv
import hashlib
import json
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Dict
import pandas as pd
import zipfile
import time
import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Existing API caches consulted before fetching (read only, when present).
DEFAULT_RECOVERY_SEEDS = (
    Path("data/derived/abstract-recovery/reporter_api_cache.json"),
    Path(
        "logs/2027-01-01_surrogate-keyword-expansion/tiers-124/recovery/reporter_api_cache.json"
    ),
)


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure logging with appropriate level."""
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
    """Download a file with exponential backoff retry logic."""
    for attempt in range(max_retries):
        try:
            logger.info(f"Downloading {url} (attempt {attempt + 1}/{max_retries})...")
            response = requests.get(url, stream=True, timeout=300)
            response.raise_for_status()

            output_path.parent.mkdir(parents=True, exist_ok=True)

            total_size = int(response.headers.get("content-length", 0))
            downloaded = 0

            with open(output_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if (
                            total_size > 0 and downloaded % (10 * 1024 * 1024) == 0
                        ):  # Log every 10MB
                            logger.debug(
                                f"Downloaded {downloaded / (1024 * 1024):.1f} MB / {total_size / (1024 * 1024):.1f} MB"
                            )

            logger.info(
                f"Successfully downloaded {output_path.name} ({output_path.stat().st_size / (1024 * 1024):.1f} MB)"
            )
            return True

        except Exception as e:
            wait_time = 2**attempt
            if attempt < max_retries - 1:
                logger.warning(f"Download failed: {e}. Retrying in {wait_time}s...")
                time.sleep(wait_time)
            else:
                logger.error(f"Download failed after {max_retries} attempts: {e}")
                return False

    return False


def extract_zip(
    zip_path: Path, extract_dir: Path, logger: logging.Logger
) -> List[Path]:
    """Extract a ZIP file and return paths to extracted CSV files."""
    logger.info(f"Extracting {zip_path.name}...")
    extracted_files = []

    try:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            # Get list of CSV files in the ZIP
            csv_files = [f for f in zip_ref.namelist() if f.endswith(".csv")]

            for csv_file in csv_files:
                extract_path = extract_dir / csv_file
                zip_ref.extract(csv_file, extract_dir)
                extracted_files.append(extract_path)
                logger.info(
                    f"  Extracted: {csv_file} ({extract_path.stat().st_size / (1024 * 1024):.1f} MB)"
                )

        return extracted_files
    except Exception as e:
        logger.error(f"Failed to extract {zip_path}: {e}")
        return []


def process_fiscal_year(
    year: int,
    raw_dir: Path,
    filtered_dir: Path,
    logger: logging.Logger,
    skip_download: bool = False,
    verbose: bool = False,
    term_set: str = "expanded",
) -> Dict[str, any]:
    """
    Process a single fiscal year: download, extract, and filter.

    Returns dict with statistics about the processing.
    """
    logger.info("=" * 80)
    logger.info(f"Processing fiscal year {year}...")
    logger.info("=" * 80)

    # Define paths
    zip_path = raw_dir / f"RePORTER_PRJ_C_FY{year}.zip"
    csv_filename = f"RePORTER_PRJ_C_FY{year}.csv"
    csv_path = raw_dir / csv_filename
    # Output to keywords/ subdirectory so create_unified_dataset.py finds them
    keywords_dir = filtered_dir / "keywords"
    keywords_dir.mkdir(parents=True, exist_ok=True)
    filtered_path = keywords_dir / f"biomarker_FY{year}.csv"

    # Download if needed
    if not skip_download or not csv_path.exists():
        if not csv_path.exists():
            if not zip_path.exists():
                # Download ZIP file from NIH ExPORTER
                url = f"https://exporter.nih.gov/CSVs/final/RePORTER_PRJ_C_FY{year}.zip"
                logger.info(f"Downloading FY{year} from NIH ExPORTER...")
                if not download_file(url, zip_path, logger):
                    return {
                        "year": year,
                        "success": False,
                        "error": "Download failed",
                    }
            else:
                logger.info(f"Using existing ZIP: {zip_path}")

            # Extract ZIP file
            extracted_files = extract_zip(zip_path, raw_dir, logger)
            if not extracted_files:
                return {
                    "year": year,
                    "success": False,
                    "error": "ZIP extraction failed",
                }

            # Find the projects CSV
            csv_path = next((f for f in extracted_files if "PRJ_C" in f.name), None)
            if not csv_path or not csv_path.exists():
                logger.error(
                    f"Projects CSV not found in extracted files: {extracted_files}"
                )
                return {
                    "year": year,
                    "success": False,
                    "error": "Projects CSV not found in ZIP",
                }
        else:
            logger.info(f"Using existing CSV: {csv_path}")
    else:
        logger.info(f"Skipping download, using existing file: {csv_path}")

    # Verify CSV exists
    if not csv_path.exists():
        logger.error(f"CSV file not found: {csv_path}")
        return {
            "year": year,
            "success": False,
            "error": "CSV file not found",
        }

    # Filter using the existing filter script via subprocess
    logger.info(
        f"Filtering FY{year} for biomarker projects using '{term_set}' term set..."
    )
    filter_script = Path(__file__).parent / "filter_biomarker_projects.py"

    cmd = [
        "python3",
        str(filter_script),
        "--input-csv",
        str(csv_path),
        "--output",
        str(filtered_path),
        "--term-set",
        term_set,
    ]

    if verbose:
        cmd.append("--verbose")

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        logger.debug(result.stdout)

        # Parse statistics from the filtered CSV
        if filtered_path.exists():
            df = pd.read_csv(filtered_path)
            matched_projects = len(df)

            # Get total from original (just read first few lines to get header)
            total_projects = sum(1 for _ in open(csv_path)) - 1  # Subtract header

            return {
                "year": year,
                "success": True,
                "filtered_path": filtered_path,
                "matched_projects": matched_projects,
                "total_projects": total_projects,
            }
        else:
            logger.error(f"Filtered output not created: {filtered_path}")
            return {
                "year": year,
                "success": False,
                "error": "Filtered output not created",
            }

    except subprocess.CalledProcessError as e:
        logger.error(f"Filter script failed: {e.stderr}")
        return {
            "year": year,
            "success": False,
            "error": f"Filter script failed: {e.stderr[:200]}",
        }
    except Exception as e:
        logger.error(f"Failed to filter FY{year}: {e}")
        return {
            "year": year,
            "success": False,
            "error": str(e),
        }


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_info(path: Path) -> dict:
    if not path.exists():
        return {"path": str(path), "exists": False}
    st = path.stat()
    return {
        "path": str(path),
        "exists": True,
        "bytes": st.st_size,
        "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
        "sha256": _sha256(path),
    }


def _code_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            cwd=Path(__file__).resolve().parent, check=True,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.CalledProcessError):
        return ""


def run_surrogate_pass(
    years,
    raw_dir: Path,
    output_dir: Path,
    cache_dir: Path,
    mode: str,
    seeds,
    post=None,
    sleep=None,
    logger: logging.Logger | None = None,
) -> dict:
    """Versioned surrogate/proxy search over every NIH record of each year.

    Per year: read the raw project CSV and abstract zip, recover unusable
    abstracts (recover_abstracts.recover_for_search; "fetch" calls the
    RePORTER API, "cache-only" never does), then search and write
    surrogate_FY{fy}.csv. Writes coverage_by_fy.csv and run_manifest.json.
    The run is complete only if every requested year is.
    """
    from scripts.filter_biomarker_projects import (
        NIH_CODES_VERSION,
        load_surrogate_year,
        write_surrogate_year,
    )
    from scripts.keyword_terms import SURROGATE_RULES, SURROGATE_SEARCH_VERSION
    from scripts.recover_abstracts import (
        COVERAGE_FIELDS,
        load_search_cache,
        recover_for_search,
        seed_search_cache,
    )

    log = logger or logging.getLogger(__name__)
    output_dir, cache_dir = Path(output_dir), Path(cache_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    seed_manifest = seed_search_cache(cache_dir, [Path(s) for s in seeds])
    kw = {}
    if post is not None:
        kw["post"] = post
    if sleep is not None:
        kw["sleep"] = sleep
    per_year: dict[str, dict] = {}
    inputs: dict[str, dict] = {}
    for fy in years:
        project_csv = Path(raw_dir) / f"RePORTER_PRJ_C_FY{fy}.csv"
        zip_path = Path(raw_dir) / f"RePORTER_PRJABS_C_FY{fy}.zip"
        inputs[str(fy)] = {
            "projects": _file_info(project_csv),
            "abstracts": _file_info(zip_path),
        }
        if not project_csv.exists():
            log.error(f"FY{fy}: project CSV missing: {project_csv}")
            per_year[str(fy)] = {"fy": fy, "complete": 0, "project_csv_missing": 1}
            continue
        log.info(f"FY{fy}: surrogate search ({mode})")
        loaded = load_surrogate_year(project_csv, raw_dir, fy)
        api = {}
        if not loaded.abstract_zip_missing:
            api = recover_for_search(loaded.rows, cache_dir, mode, **kw)
        stats = write_surrogate_year(
            project_csv, raw_dir, fy, output_dir, api, loaded=loaded
        )
        out_csv = output_dir / f"surrogate_FY{fy}.csv"
        if out_csv.exists():
            stats["output"] = _file_info(out_csv)
        per_year[str(fy)] = stats
        log.info(
            f"FY{fy}: {stats.get('nih_records', 0):,} NIH records, "
            f"{stats.get('matched_records', 0):,} matched, pending {stats.get('pending', 0)}"
        )

    cov_cols = ["fy", "complete", "abstract_zip_missing", "raw_records", "non_nih_excluded",
                *COVERAGE_FIELDS, "matched_records", "api_abstract_hits", "api_only_matches",
                "api_abstract_hits_on_metadata_flagged", "missing_title", "missing_phr",
                "missing_terms", "missing_abstract", "abstracts_without_project",
                "duplicate_records", "spending_cats_available"]  # fmt: skip
    with (output_dir / "coverage_by_fy.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cov_cols, extrasaction="ignore")
        w.writeheader()
        for fy in years:
            w.writerow({k: per_year[str(fy)].get(k, 0) for k in cov_cols})
    manifest = {
        "created": datetime.now(timezone.utc).isoformat(),
        "code_commit": _code_commit(),
        "surrogate_search_version": SURROGATE_SEARCH_VERSION,
        "rules": {
            r.rule_id: {"pattern": r.pattern, "partner": r.partner}
            for r in SURROGATE_RULES
        },
        "nih_codes_version": NIH_CODES_VERSION,
        "abstract_recovery": mode,
        "recovery_cache": str(cache_dir),
        "recovery_cache_keys": len(load_search_cache(cache_dir)),
        "recovery_seed": seed_manifest,
        "requested_years": [int(y) for y in years],
        "inputs": inputs,
        "years": per_year,
        "complete": all(per_year[str(fy)].get("complete") for fy in years),
    }
    (output_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest


def main():
    parser = argparse.ArgumentParser(
        description="Batch process NIH ExPORTER data for biomarker projects across multiple fiscal years"
    )
    parser.add_argument(
        "--start-year",
        type=int,
        required=True,
        help="First fiscal year to process (e.g., 2020)",
    )
    parser.add_argument(
        "--end-year",
        type=int,
        required=True,
        help="Last fiscal year to process (e.g., 2024)",
    )
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=Path("data/raw"),
        help="Directory for raw downloaded files (default: data/raw)",
    )
    parser.add_argument(
        "--filtered-dir",
        type=Path,
        default=Path("data/filtered"),
        help="Directory for filtered output files (default: data/filtered)",
    )
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help="Skip download if CSV files already exist locally",
    )
    parser.add_argument(
        "--term-set",
        choices=["core", "expanded"],
        default="expanded",
        help="Biomarker term set: 'core' (4 terms) or 'expanded' (10 terms, includes core) (default: expanded). When using expanded, both counts are tracked.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )
    parser.add_argument(
        "--surrogate-output-dir",
        type=Path,
        help="Also run the versioned surrogate/proxy search over every NIH "
        "record and write surrogate_FY*.csv here (legacy outputs unchanged)",
    )
    parser.add_argument(
        "--abstract-recovery",
        choices=["fetch", "cache-only"],
        default="cache-only",
        help="RePORTER API recovery of unusable abstracts for the surrogate "
        "search: cache-only (default, no network) or fetch",
    )
    parser.add_argument(
        "--recovery-cache",
        type=Path,
        help="Versioned API cache directory (default: <surrogate-output-dir>/../recovery)",
    )
    parser.add_argument(
        "--recovery-seed",
        type=Path,
        action="append",
        help="Existing API cache JSON to freeze into a new recovery cache "
        "(repeatable; default: the shared cache and the January 1 pilot snapshot, when present)",
    )

    args = parser.parse_args()

    # Setup
    logger = setup_logging(args.verbose)

    # Validate year range
    if args.start_year > args.end_year:
        logger.error("Start year must be <= end year")
        sys.exit(1)

    # Create directories
    args.raw_dir.mkdir(parents=True, exist_ok=True)
    args.filtered_dir.mkdir(parents=True, exist_ok=True)

    logger.info(f"Processing fiscal years {args.start_year} through {args.end_year}")
    logger.info(f"Term set: {args.term_set}")
    logger.info(f"Raw data directory: {args.raw_dir}")
    logger.info(f"Filtered data directory: {args.filtered_dir}")

    # Process each fiscal year
    years = range(args.start_year, args.end_year + 1)
    year_stats = []

    for year in years:
        stats = process_fiscal_year(
            year=year,
            raw_dir=args.raw_dir,
            filtered_dir=args.filtered_dir,
            logger=logger,
            skip_download=args.skip_download,
            verbose=args.verbose,
            term_set=args.term_set,
        )
        year_stats.append(stats)

    if args.surrogate_output_dir:
        cache = args.recovery_cache or args.surrogate_output_dir.parent / "recovery"
        seeds = args.recovery_seed or [p for p in DEFAULT_RECOVERY_SEEDS if p.exists()]
        manifest = run_surrogate_pass(
            list(years), args.raw_dir, args.surrogate_output_dir, cache,
            args.abstract_recovery, seeds, logger=logger,
        )  # fmt: skip
        status = (
            "complete" if manifest["complete"] else "INCOMPLETE (see run_manifest.json)"
        )
        logger.info(f"Surrogate search {status}: {args.surrogate_output_dir}")

    # Check if any years succeeded
    successful_years = [s for s in year_stats if s["success"]]
    if not successful_years:
        logger.error("No fiscal years were successfully processed!")
        sys.exit(1)

    logger.info(
        f"Successfully processed {len(successful_years)}/{len(years)} fiscal years"
    )

    logger.info("Processing complete!")
    logger.info(f"Filtered data saved to: {args.filtered_dir}")
    logger.info("")
    logger.info("To generate summary report and visualizations, run:")
    logger.info("  python3 scripts/generate_summary.py")


if __name__ == "__main__":
    main()
