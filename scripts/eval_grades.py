"""Per-grant grade table from Inspect ``.eval`` logs.

Reads each sample's scorer metadata (codes for all three dimensions, primary
and secondary) plus the grant's institute and fiscal year, and records why a
grant has no valid grade (``content_filter`` refusal, unparseable output,
invalid codes). Nothing is dropped: invalid rows are kept with a ``status``.

Reading a large log is slow (the 20,427-grant Astra log takes minutes), so
``load_grades`` caches each log's table as CSV next to a fingerprint of the
log file and reuses it until the log changes.

CLI runners (Codex, Pi) write one JSON record per attempt to ``results.jsonl``
instead of an Inspect log. ``read_results_jsonl`` turns those into the same
columns, re-checking each grade's codes with the Inspect scorer's own code
validation so both sources use one definition of "valid". Only grades and
status are kept; per-call accounting fields in the records are not read.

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


_DIM_FIELDS = (
    ("dim1_primary", "biomarker_use", "primary"),
    ("dim1_secondary", "biomarker_use", "secondary"),
    ("dim2_primary", "research_design", "primary"),
    ("dim2_secondary", "research_design", "secondary"),
    ("dim3_code", "evidence_strength", "code"),
)


def _default_validate(grade: dict) -> list[str]:
    """Apply the Inspect scorer's code aliases and code check to ``grade``."""
    from inspect_task import _apply_code_aliases, _validate_codes

    _apply_code_aliases(grade)
    return _validate_codes(grade)


def row_from_jsonl(rec: dict, label: str, validate=_default_validate) -> dict:
    """One table row from a CLI runner's ``results.jsonl`` record.

    ``validate(grade) -> list of invalid dimensions`` (may rewrite aliases in
    place). Status is ``valid`` when the runner accepted the grade and every
    code passes ``validate``; ``invalid_codes`` when the runner accepted it but
    a code fails, or the runner rejected it for its codes; ``timeout`` when the
    runner recorded a timeout; ``runner_error`` for any other rejection.
    """
    grade = rec.get("grade") if isinstance(rec.get("grade"), dict) else None
    error = str(rec.get("error") or "")
    if rec.get("valid") and grade is not None:
        grade = json.loads(json.dumps(grade))  # never mutate the caller's record
        status = "invalid_codes" if validate(grade) else "valid"
    elif "timeout" in error:
        status = "timeout"
    elif "dimension" in error.lower():
        status = "invalid_codes"
    else:
        status = "runner_error"
    row = {
        "label": label,
        "sample_id": str(rec.get("application_id", "")),
        "ic": str(rec.get("ic") or ""),
        "fy": str(rec.get("fy") or ""),
        "status": status,
        "stop_reason": str(rec.get("stop_reason") or ""),
    }
    for col, block, field in _DIM_FIELDS:
        v = None
        if status == "valid":
            v = (grade.get(block) or {}).get(field)
            if isinstance(v, str) and v.strip().lower() in {"", "null", "none"}:
                v = None
        row[col] = "" if v is None else str(v)
    return row


def read_results_jsonl(
    path: Path, label: str, validate=_default_validate
) -> list[dict]:
    """Rows for a ``results.jsonl``: one per grant, latest valid attempt first.

    A grant with several attempts keeps its last valid one; if none is valid,
    its last attempt.
    """
    best: dict[str, dict] = {}
    with Path(path).open() as f:
        for line in f:
            if not line.strip():
                continue
            row = row_from_jsonl(json.loads(line), label, validate)
            prev = best.get(row["sample_id"])
            if prev is None or row["status"] == "valid" or prev["status"] != "valid":
                best[row["sample_id"]] = row
    return list(best.values())


def _fingerprint(path: Path) -> str:
    st = path.stat()
    return hashlib.sha256(
        f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()
    ).hexdigest()[:16]


def load_grades(logs: dict[str, Path], cache_dir: Path) -> list[dict]:
    """Rows for every log in ``logs`` ({label: path}); ``.eval`` logs use a CSV cache."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for label, path in logs.items():
        path = Path(path)
        if path.suffix == ".jsonl":  # fast to read; no cache needed
            rows.extend(read_results_jsonl(path, label))
            continue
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
