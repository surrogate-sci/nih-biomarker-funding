"""Per-grant grade table from Inspect ``.eval`` logs.

Reads each sample's scorer metadata (codes for all three dimensions, primary
and secondary) plus the grant's institute and fiscal year, and records why a
grant has no valid grade (``content_filter`` refusal, unparseable output,
invalid codes). Nothing is dropped: invalid rows are kept with a ``status``.

Reading a large log is slow (the 20,427-grant Astra log takes minutes), so
``load_grades`` caches each log's table as CSV next to a fingerprint of the
log file and reuses it until the log changes.

    python3 scripts/eval_grades.py LOG.eval --label opus --out grades.csv
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

COLUMNS = [
    "label",
    "sample_id",
    "ic",
    "fy",
    "status",
    "stop_reason",
    "dim1_primary",
    "dim1_secondary",
    "dim2_primary",
    "dim2_secondary",
    "dim3_code",
]


def row_from_sample(sample, label: str) -> dict:
    """One table row from an Inspect ``EvalSample`` (or any object shaped like it)."""
    md = sample.metadata or {}
    scores = list((sample.scores or {}).values())
    score = scores[0] if scores else None
    smd = (score.metadata or {}) if score else {}
    value = score.value if score else None
    stop_reason = getattr(getattr(sample, "output", None), "stop_reason", None)

    if isinstance(value, dict) and value.get("valid_codes") == 1.0:
        status = "valid"
    elif stop_reason == "content_filter":
        status = "refused"
    elif isinstance(value, dict) and value.get("valid_json") == 1.0:
        status = "invalid_codes"
    elif score is None:
        status = "unscored"
    else:
        status = "unparseable"

    row = {
        "label": label,
        "sample_id": str(sample.id),
        "ic": md.get("ic", ""),
        "fy": md.get("fy", ""),
        "status": status,
        "stop_reason": stop_reason or "",
    }
    for col in COLUMNS[6:]:
        v = smd.get(col) if status == "valid" else None
        row[col] = "" if v is None else str(v)
    return row


def read_log(path: Path, label: str) -> list[dict]:
    from inspect_ai.log import read_eval_log_samples

    return [
        row_from_sample(s, label)
        for s in read_eval_log_samples(str(path), all_samples_required=False)
    ]


def _fingerprint(path: Path) -> str:
    st = path.stat()
    return hashlib.sha256(
        f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()
    ).hexdigest()[:16]


def load_grades(logs: dict[str, Path], cache_dir: Path) -> list[dict]:
    """Rows for every log in ``logs`` ({label: path}), using a CSV cache."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for label, path in logs.items():
        path = Path(path)
        cache = cache_dir / f"{label}__{_fingerprint(path)}.csv"
        if cache.exists():
            with cache.open(newline="") as f:
                rows.extend(csv.DictReader(f))
            continue
        got = read_log(path, label)
        tmp = cache.with_suffix(".tmp")
        with tmp.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(got)
        tmp.rename(cache)
        (cache_dir / f"{label}__{_fingerprint(path)}.json").write_text(
            json.dumps({"log": str(path), "rows": len(got)}, indent=2)
        )
        rows.extend(got)
    return rows


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("log", type=Path)
    p.add_argument("--label", required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    rows = read_log(a.log, a.label)
    with a.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"{len(rows)} rows -> {a.out} {counts}")


if __name__ == "__main__":
    main()
