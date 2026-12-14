"""Fetch RePORTER API abstracts for grants whose bulk abstract is unusable.

For each dataset CSV, finds every grant whose bulk abstract the grader cannot
use (compare_abstract_sources.bulk_unusable_reason, which mirrors
inspect_task.record_to_sample: missing, empty, placeholder, title_only),
fetches those grants from the RePORTER API, and writes to --out-dir:

  <stem>_api_recovery.csv          one row per unusable grant: application_id,
                                   fy, ic, source, bulk_unusable_reason,
                                   api_state, api_usable, api_unusable_reason,
                                   api_text
  <stem>_api_recovery_summary.md   per-FY counts: unusable in bulk, recovered,
                                   still unusable (by API state / reason)
  reporter_api_cache.json          API texts shared by all datasets; written
                                   after every API batch

With --count-only, nothing is fetched: per-FY counts of unusable bulk abstracts
go to <stem>_bulk_unusable_counts.md. Datasets without an ABSTRACT_TEXT column
get their bulk text from the RePORTER_PRJABS_C_FY{year}.zip files (--abs-dir).

Usage:
    python scripts/recover_abstracts.py data/nci_sample_v31_seed42.csv \
        data/pilot_sample_12IC_tiered_seed42.csv --out-dir data/derived
    python scripts/recover_abstracts.py data/nih_biomarker_unified_2004-2024.csv \
        --abs-dir ~/Downloads --out-dir data/derived --count-only
"""

import argparse
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inspect_task import unusable_abstract_reason
from scripts.abstract_text import normalize
from scripts.compare_abstract_sources import (
    attach_bulk_text,
    bulk_unusable_reason,
    load_api_texts,
    read_rows,
)

CACHE_NAME = "reporter_api_cache.json"
FIELDS = (
    "application_id", "fy", "ic", "source", "bulk_unusable_reason", "api_state",
    "api_usable", "api_unusable_reason", "api_text",
)  # fmt: skip


def unusable_rows(rows: list[dict]) -> list[tuple[dict, str]]:
    """(row, reason) for every row whose bulk abstract is unusable."""
    out = []
    for r in rows:
        reason = bulk_unusable_reason(r)
        if reason:
            out.append((r, reason))
    return out


def recovery_row(row: dict, reason: str, api_raw: str | None) -> dict:
    text = normalize(api_raw) if api_raw is not None else ""
    if api_raw is None:
        state, api_reason = "not_returned", "not_returned"
    else:
        state = "text" if text else "empty_record"
        api_reason = (
            "missing" if not text
            else unusable_abstract_reason(text, row.get("PROJECT_TITLE", "")) or ""
        )  # fmt: skip
    return {
        "application_id": row["APPLICATION_ID"],
        "fy": row["FY"],
        "ic": row.get("ADMINISTERING_IC", ""),
        "source": "reporter_api",
        "bulk_unusable_reason": reason,
        "api_state": state,
        "api_usable": int(not api_reason),
        "api_unusable_reason": api_reason,
        "api_text": (api_raw or "").replace("\x00", ""),
    }


def _table(head: list[str], body: list[list]) -> list[str]:
    return [
        "| " + " | ".join(head) + " |",
        "|" + "---|" * len(head),
        *("| " + " | ".join(str(c) for c in row) + " |" for row in body),
    ]


def recovery_summary(name: str, source: Path, n_rows: int, rec: list[dict]) -> str:
    by_fy: dict[int, list[dict]] = defaultdict(list)
    for r in rec:
        by_fy[r["fy"]].append(r)
    still = sorted({r["api_unusable_reason"] for r in rec if not r["api_usable"]})
    reasons = sorted({r["bulk_unusable_reason"] for r in rec})
    head = ["FY", "unusable in bulk", "recovered from API", "still unusable"]
    head += [f"still: {s}" for s in still]
    body = []
    for label, rs in [(str(fy), by_fy[fy]) for fy in sorted(by_fy)] + [("all", rec)]:
        ok = sum(r["api_usable"] for r in rs)
        c = Counter(r["api_unusable_reason"] for r in rs if not r["api_usable"])
        body.append([label, len(rs), ok, len(rs) - ok, *(c[s] for s in still)])
    by_reason = [
        [
            b,
            sum(r["bulk_unusable_reason"] == b for r in rec),
            sum(r["bulk_unusable_reason"] == b and r["api_usable"] for r in rec),
        ]
        for b in reasons
    ]
    lines = [
        f"# {name}: API recovery of unusable bulk abstracts",
        "",
        f"Dataset: `{source}` ({n_rows} grants). Unusable as in "
        "`inspect_task.record_to_sample`; the API text is judged with the same "
        "`unusable_abstract_reason` and the grant title (blank API text counts "
        'as "missing"; "not_returned" = no API record).',
        "",
        "## By fiscal year",
        "",
        *_table(head, body),
        "",
        "## By bulk reason",
        "",
        *_table(["bulk reason", "grants", "recovered from API"], by_reason),
    ]
    return "\n".join(lines) + "\n"


def count_summary(name: str, source: Path, rows: list[dict]) -> str:
    by_fy: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_fy[r["FY"]].append(r)
    reasons = {r["_reason"] for r in rows} - {""}
    reasons = sorted(reasons)
    body = []
    for label, rs in [(str(fy), by_fy[fy]) for fy in sorted(by_fy)] + [("all", rows)]:
        c = Counter(r["_reason"] for r in rs)
        body.append([label, len(rs), len(rs) - c[""], *(c[x] for x in reasons)])
    lines = [
        f"# {name}: unusable bulk abstracts (count only, no API calls)",
        "",
        f"Dataset: `{source}`. Unusable as in `inspect_task.record_to_sample`.",
        "",
        *_table(["FY", "grants", "unusable", *reasons], body),
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("datasets", type=Path, nargs="+")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--abs-dir", type=Path, help="dir with RePORTER_PRJABS zips")
    ap.add_argument("--batch-size", type=int, default=100, help="IDs per request")
    ap.add_argument("--count-only", action="store_true", help="no API calls")
    args = ap.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    for path in args.datasets:
        rows = read_rows(path)
        attach_bulk_text(rows, args.abs_dir)
        if args.count_only:
            for r in rows:
                r["_reason"] = bulk_unusable_reason(r)
            out = args.out_dir / f"{path.stem}_bulk_unusable_counts.md"
            out.write_text(count_summary(path.stem, path, rows))
            print(out)
            continue
        bad = unusable_rows(rows)
        api = load_api_texts(
            [r["APPLICATION_ID"] for r, _ in bad],
            args.out_dir / CACHE_NAME,
            args.batch_size,
        )
        rec = [recovery_row(r, why, api[r["APPLICATION_ID"]]) for r, why in bad]
        csv_out = args.out_dir / f"{path.stem}_api_recovery.csv"
        with csv_out.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rec)
        md_out = args.out_dir / f"{path.stem}_api_recovery_summary.md"
        md_out.write_text(recovery_summary(path.stem, path, len(rows), rec))
        print(csv_out, md_out, sep="\n")


if __name__ == "__main__":
    main()
