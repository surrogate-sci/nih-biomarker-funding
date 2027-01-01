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
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inspect_task import record_to_sample, unusable_abstract_reason
from scripts.abstract_text import normalize
from scripts.compare_abstract_sources import (
    attach_bulk_text,
    bulk_unusable_reason,
    load_api_texts,
    read_rows,
)
from scripts.reporter_api import (
    MAX_RECORDS,
    NonRetryableError,
    _post,
    iter_abstract_batches,
    normalize_int,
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


# ---------------------------------------------------------------------------
# Recovery before surrogate retrieval (all NIH records, per annual batch)
# ---------------------------------------------------------------------------
# Versioned cache directory layout:
#   seed.json            frozen merge of the source caches (seed_search_cache)
#   seed_manifest.json   their paths, sizes, sha256, mtimes and key counts
#   batches/*.json       one file per completed API request group, written
#                        atomically; values: text, "" (record without
#                        abstract) or null (no API record)
# A key absent from every file was never queried.

SEARCH_MODES = ("fetch", "cache-only")


class MalformedApiResponse(NonRetryableError):
    """The API answered with something that is not a valid search page."""


class IncompleteApiPage(NonRetryableError):
    """The API reported more records than its pages delivered."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def seed_search_cache(cache_dir: Path, sources: list[Path]) -> dict:
    """Freeze the source caches into cache_dir/seed.json (once).

    Sources are only read. Keys present in more than one source must carry the
    same value, otherwise ValueError. If a seed already exists it is kept
    unchanged (the snapshot is frozen) and its manifest is returned.
    """
    cache_dir = Path(cache_dir)
    seed, manifest_path = cache_dir / "seed.json", cache_dir / "seed_manifest.json"
    if seed.exists() and manifest_path.exists():
        return json.loads(manifest_path.read_text())
    merged: dict[str, str | None] = {}
    info, missing = [], []
    for src in map(Path, sources):
        if not src.exists():
            missing.append(str(src))
            continue
        data = json.loads(src.read_text())
        clash = [k for k, v in data.items() if k in merged and merged[k] != v]
        if clash:
            raise ValueError(
                f"{src} disagrees with earlier sources on {len(clash)} IDs, "
                f"e.g. {clash[:5]}"
            )
        merged.update(data)
        st = src.stat()
        info.append(
            {
                "path": str(src),
                "bytes": st.st_size,
                "sha256": _sha256(src),
                "modified": datetime.fromtimestamp(
                    st.st_mtime, timezone.utc
                ).isoformat(),
                "keys": len(data),
            }
        )
    manifest = {
        "frozen_at": datetime.now(timezone.utc).isoformat(),
        "sources": info,
        "missing_sources": missing,
        "keys": len(merged),
    }
    _write_json_atomic(seed, merged)
    manifest["seed_sha256"] = _sha256(seed)
    _write_json_atomic(manifest_path, manifest)
    return manifest


def load_search_cache(cache_dir: Path) -> dict[str, str | None]:
    """Seed plus every completed batch (later batches never contradict:
    a key is fetched only when absent)."""
    cache_dir = Path(cache_dir)
    out: dict[str, str | None] = {}
    seed = cache_dir / "seed.json"
    if seed.exists():
        out.update(json.loads(seed.read_text()))
    for p in sorted((cache_dir / "batches").glob("*.json")):
        out.update(json.loads(p.read_text()))
    return out


def _validating_post(post):
    """Wrap a RePORTER `post` so malformed or short pages raise instead of
    looking like "no record"."""

    def checked(appl_ids: list[int], offset: int, limit: int) -> dict:
        data = post(appl_ids, offset, limit)
        if not isinstance(data, dict):
            raise MalformedApiResponse(f"response is {type(data).__name__}")
        results, meta = data.get("results"), data.get("meta")
        total = meta.get("total") if isinstance(meta, dict) else None
        if not isinstance(results, list) or not isinstance(total, int):
            raise MalformedApiResponse(f"no results/meta.total: {str(data)[:200]}")
        asked = {int(a) for a in appl_ids}
        for rec in results:
            try:
                got = normalize_int(rec.get("appl_id"), "application ID")
            except (AttributeError, ValueError) as err:
                raise MalformedApiResponse(f"bad record {str(rec)[:200]}") from err
            if got not in asked:
                raise MalformedApiResponse(f"unrequested application ID {got}")
        if offset + len(results) > total:
            raise MalformedApiResponse("more records than meta.total")
        if not results and offset < total:
            raise IncompleteApiPage(
                f"empty page at offset {offset} of {total} for {len(asked)} IDs"
            )
        return data

    return checked


def search_key(row: dict) -> str:
    return str(normalize_int(row["APPLICATION_ID"], "application ID"))


def recover_for_search(
    rows: Iterable[dict],
    cache_dir: Path,
    mode: str,
    *,
    post=_post,
    sleep=time.sleep,
    batch_size: int = MAX_RECORDS,
) -> dict[str, str | None]:
    """API results for every row whose bulk abstract is unusable.

    rows: APPLICATION_ID, FY, PROJECT_TITLE, ABSTRACT_TEXT (bulk text as read,
    "" when the annual zip has none). Returns {application ID: raw API text}
    for the unusable rows whose ID is in the cache after this call: None = no
    API record, "" = a record without abstract text. IDs that were never
    queried (cache-only mode) are absent. "fetch" requests the absent IDs
    (<= batch_size per request, one rate-limited stream) and persists each
    completed group before the next; a failure leaves earlier groups cached.
    """
    if mode not in SEARCH_MODES:
        raise ValueError(f"mode must be one of {SEARCH_MODES}, got {mode!r}")
    cache_dir = Path(cache_dir)
    wanted = list(dict.fromkeys(search_key(r) for r in rows if bulk_unusable_reason(r)))
    if not wanted:
        return {}
    cached = load_search_cache(cache_dir)
    missing = [a for a in wanted if a not in cached]
    if missing and mode == "fetch":
        print(f"fetching {len(missing)} abstracts from the API", file=sys.stderr)
        for group in iter_abstract_batches(
            missing, batch_size=batch_size, post=_validating_post(post), sleep=sleep
        ):
            keys = sorted(group, key=int)
            name = hashlib.sha256(",".join(keys).encode()).hexdigest()[:16]
            _write_json_atomic(cache_dir / "batches" / f"batch_{name}.json", group)
            cached.update(group)
    return {a: cached[a] for a in wanted if a in cached}


def search_abstract_fields(row: dict, api_texts: dict[str, str | None]) -> dict:
    """abstract_fields() for one record, plus SEARCH_ABSTRACT_TEXT (the text to
    search: the chosen abstract when usable, else ""). A record whose bulk text
    is unusable and whose ID was never queried gets API_STATE "pending"."""
    if bulk_unusable_reason(row):
        key = search_key(row)
        if key not in api_texts:
            out = abstract_fields(row, None)
            out.update(
                API_STATE="pending",
                API_UNUSABLE_REASON="",
                ABSTRACT_SOURCE="none",
            )
        else:
            out = abstract_fields(row, api_texts[key])
    else:
        out = abstract_fields(row)
    out["SEARCH_ABSTRACT_TEXT"] = (
        out["ABSTRACT_TEXT"] if out["ABSTRACT_USABLE"] == "True" else ""
    )
    return out


COVERAGE_FIELDS = (
    "records", "usable_bulk", "bulk_unusable", "attempted_recovery", "usable_api",
    "api_empty", "api_not_returned", "api_unusable_text", "pending", "no_usable_text",
)  # fmt: skip


def coverage_counts(rows: Iterable[dict]) -> dict[str, int]:
    """Coverage ledger counts over resolved rows (search_abstract_fields output)."""
    c = dict.fromkeys(COVERAGE_FIELDS, 0)
    for r in rows:
        c["records"] += 1
        src, state = r["ABSTRACT_SOURCE"], r["API_STATE"]
        if not r["BULK_UNUSABLE_REASON"]:
            c["usable_bulk"] += src == "exporter_bulk"
        else:
            c["bulk_unusable"] += 1
            if state == "pending":
                c["pending"] += 1
            else:
                c["attempted_recovery"] += 1
                if src == "reporter_api":
                    c["usable_api"] += 1
                elif state == "empty_record":
                    c["api_empty"] += 1
                elif state == "not_returned":
                    c["api_not_returned"] += 1
                else:
                    c["api_unusable_text"] += 1
        if src == "none":
            c["no_usable_text"] += 1
    return c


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
