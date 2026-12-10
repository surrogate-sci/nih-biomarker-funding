"""Compare ExPORTER bulk abstracts with RePORTER API abstracts, whole text.

Draws a seeded sample of grants from a dataset CSV (equal number per fiscal
year, drawn before any abstract lookup, so grants with no bulk abstract are
included), takes each grant's bulk abstract (the CSV's ABSTRACT_TEXT column if
present, otherwise the RePORTER_PRJABS_C_FY{year}.zip files in --abs-dir),
fetches the same grants from the RePORTER API, and writes to --out-dir:

  <name>_compare.csv   one row per grant: coverage, similarity, lengths,
                       truncation (see docs/plans/2026-12-10-abstract-source-comparison.md)
  <name>_summary.md    counts and quantiles by fiscal year and overall
  <name>_api.json      API texts (null = no record returned); written after every
                       API batch and reused on a rerun

Inputs are never written to.

Usage:
    python scripts/compare_abstract_sources.py \
        data/nih_biomarker_unified_2004-2024.csv --n 2100 --seed 42 \
        --abs-dir ~/Downloads --out-dir /tmp/abstract-sources
"""

import argparse
import csv
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inspect_task import unusable_abstract_reason
from scripts.abstract_loader import load_abstracts_for_year
from scripts.abstract_text import Abstract, token_similarity, truncation
from scripts.reporter_api import iter_abstract_batches, normalize_int

COVERAGE = (
    "both_usable",
    "bulk_only_usable",
    "bulk_unusable_api_usable",
    "neither_usable",
    "api_not_returned",
)
TRUNCATION = ("bulk_prefix_of_api", "api_prefix_of_bulk")
QUANTILES = (("min", 0.0), ("p10", 0.1), ("p25", 0.25), ("median", 0.5),
             ("p75", 0.75), ("p90", 0.9), ("max", 1.0))  # fmt: skip


def read_rows(path: Path) -> list[dict]:
    csv.field_size_limit(sys.maxsize)
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["APPLICATION_ID"] = str(normalize_int(r["APPLICATION_ID"], "application ID"))
        r["FY"] = normalize_int(r["FY"], "fiscal year")
    return rows


def sample_rows(rows: list[dict], n: int, seed: int) -> list[dict]:
    """n rows split evenly across fiscal years (remainder to the earliest years).

    Rows are sorted by application ID within a year first, so the sample depends
    only on the rows and the seed. A year with fewer rows than its share
    contributes all of its rows.
    """
    by_fy: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_fy[r["FY"]].append(r)
    years = sorted(by_fy)
    if n < len(years):
        raise ValueError(f"--n {n} is smaller than the {len(years)} fiscal years")
    base, extra = divmod(n, len(years))
    rng = random.Random(seed)
    out = []
    for i, fy in enumerate(years):
        pool = sorted(by_fy[fy], key=lambda r: int(r["APPLICATION_ID"]))
        k = min(len(pool), base + (1 if i < extra else 0))
        out.extend(rng.sample(pool, k))
    return out


def attach_bulk_text(rows: list[dict], abs_dir: Path | None) -> None:
    """Set ABSTRACT_TEXT from the zips when the CSV has no such column.

    A grant absent from its year's zip gets "" (empty in bulk). A missing zip
    stops the run rather than turning a whole year into empty abstracts.
    """
    if rows and "ABSTRACT_TEXT" in rows[0]:
        return
    if abs_dir is None:
        sys.exit("dataset has no ABSTRACT_TEXT column; pass --abs-dir")
    for fy in sorted({r["FY"] for r in rows}):
        zip_path = abs_dir / f"RePORTER_PRJABS_C_FY{fy}.zip"
        if not zip_path.exists():
            sys.exit(f"abstract zip missing: {zip_path}")
        texts = load_abstracts_for_year(fy, abs_dir)
        if not texts:
            sys.exit(f"no abstracts read from {zip_path}")
        for r in rows:
            if r["FY"] == fy:
                r["ABSTRACT_TEXT"] = texts.get(r["APPLICATION_ID"], "")


def write_json_atomic(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def load_api_texts(
    ids: list[str], cache: Path, batch_size: int, fetch=iter_abstract_batches
) -> dict[str, str | None]:
    """API text per ID (None = no record). The cache is rewritten after every
    batch, so a failure keeps every batch fetched before it."""
    cached = json.loads(cache.read_text()) if cache.exists() else {}
    missing = [a for a in ids if a not in cached]
    if missing:
        print(f"fetching {len(missing)} abstracts from the API", file=sys.stderr)
        for group in fetch(missing, batch_size=batch_size):
            cached.update(group)
            write_json_atomic(cache, cached)
    return {a: cached.get(a) for a in ids}


def compare_row(row: dict, api_raw: str | None) -> dict:
    title = row.get("PROJECT_TITLE", "")
    b = Abstract.from_bulk_row(row).text
    out = {
        "APPLICATION_ID": row["APPLICATION_ID"],
        "FY": row["FY"],
        "bulk_unusable": unusable_abstract_reason(b, title) or "",
        "bulk_chars": len(b),
        "bulk_words": len(b.split()),
    }
    if api_raw is None:
        out.update(api_state="not_returned", coverage="api_not_returned")
        return out
    a = Abstract.from_api(row["APPLICATION_ID"], api_raw, row["FY"]).text
    out.update(
        api_state="text" if a else "empty_record",
        api_unusable=unusable_abstract_reason(a, title) or "",
        api_chars=len(a),
        api_words=len(a.split()),
        delta_chars=len(a) - len(b),
        delta_words=len(a.split()) - len(b.split()),
        identical=int(bool(a) and a == b),
        truncation=truncation(b, a),
    )
    bulk_ok, api_ok = not out["bulk_unusable"], not out["api_unusable"]
    out["coverage"] = (
        "both_usable" if bulk_ok and api_ok
        else "bulk_only_usable" if bulk_ok
        else "bulk_unusable_api_usable" if api_ok
        else "neither_usable"
    )  # fmt: skip
    out["similarity"] = round(token_similarity(b, a), 4) if bulk_ok and api_ok else ""
    return out


def quantile(values: list[float], q: float) -> float:
    """Linear interpolation between order statistics."""
    v = sorted(values)
    pos = q * (len(v) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _fmt(x) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


def _quantile_table(groups, key: str) -> list[str]:
    head = "| FY | n | " + " | ".join(q for q, _ in QUANTILES) + " |"
    lines = [head, "|" + "---|" * (len(QUANTILES) + 2)]
    for label, rs in groups:
        vals = [float(r[key]) for r in rs if r.get(key, "") != ""]
        cells = [_fmt(quantile(vals, q)) if vals else "" for _, q in QUANTILES]
        lines.append(f"| {label} | {len(vals)} | " + " | ".join(cells) + " |")
    return lines


def summarize(name: str, source: Path, seed: int, rows: list[dict]) -> str:
    by_fy: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_fy[r["FY"]].append(r)
    groups = [(str(fy), by_fy[fy]) for fy in sorted(by_fy)] + [("all", rows)]

    lines = [
        f"# {name}",
        "",
        f"Frame: `{source}`. Sample: {len(rows)} grants, seed {seed}, equal "
        "number per fiscal year. Texts normalized as in "
        "`scripts/abstract_text.normalize`. Usability is "
        "`inspect_task.unusable_abstract_reason` with the grant title.",
        "",
        "## Coverage and exact agreement (grant counts)",
        "",
        "`api_empty_record`: the API returned the grant with no abstract text.",
        "",
    ]
    cols = [*COVERAGE, "api_empty_record", "identical", *TRUNCATION]
    lines += ["| FY | n | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 2)]
    for label, rs in groups:
        c = Counter(r["coverage"] for r in rs)
        c["api_empty_record"] = sum(r.get("api_state") == "empty_record" for r in rs)
        c["identical"] = sum(int(r.get("identical", 0)) for r in rs)
        c.update(r.get("truncation") for r in rs if r.get("truncation"))
        lines.append(
            f"| {label} | {len(rs)} | " + " | ".join(str(c[k]) for k in cols) + " |"
        )

    reasons = Counter(
        (r["bulk_unusable"] or "usable", r.get("api_unusable", "") or "usable")
        for r in rows
        if r["coverage"] != "api_not_returned"
    )
    lines += ["", "## Usability reasons, bulk x API (all years)", ""]
    lines += ["| bulk | API | grants |", "|---|---|---|"]
    lines += [f"| {b} | {a} | {k} |" for (b, a), k in sorted(reasons.items())]

    lines += [
        "",
        "## Whole-text similarity (both sides usable)",
        "",
        "Token-level `difflib.SequenceMatcher` ratio; see "
        "`scripts/abstract_text.token_similarity`.",
        "",
        *_quantile_table(groups, "similarity"),
        "",
        "## Length delta, API minus bulk, characters (API record returned)",
        "",
        *_quantile_table(groups, "delta_chars"),
        "",
        "## Length delta, API minus bulk, words (API record returned)",
        "",
        *_quantile_table(groups, "delta_words"),
    ]
    return "\n".join(lines) + "\n"


FIELDS = (
    "APPLICATION_ID", "FY", "coverage", "api_state", "bulk_unusable",
    "api_unusable", "identical", "similarity", "truncation", "bulk_chars",
    "api_chars", "delta_chars", "bulk_words", "api_words", "delta_words",
)  # fmt: skip


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--n", type=int, required=True, help="grants to sample")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--abs-dir", type=Path, help="dir with RePORTER_PRJABS zips")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--name", help="output file prefix")
    ap.add_argument("--batch-size", type=int, default=100, help="IDs per request")
    args = ap.parse_args(argv)

    name = args.name or f"{args.dataset.stem}_n{args.n}_seed{args.seed}"
    outputs = [
        args.out_dir / f"{name}{s}"
        for s in ("_compare.csv", "_summary.md", "_api.json")
    ]
    if any(p.resolve() == args.dataset.resolve() for p in outputs):
        sys.exit("refusing to write over an input file")

    rows = sample_rows(read_rows(args.dataset), args.n, args.seed)
    attach_bulk_text(rows, args.abs_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    api = load_api_texts(
        [r["APPLICATION_ID"] for r in rows], outputs[2], args.batch_size
    )
    out = [compare_row(r, api[r["APPLICATION_ID"]]) for r in rows]

    with outputs[0].open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(out)
    outputs[1].write_text(summarize(name, args.dataset, args.seed, out))
    print("\n".join(str(p) for p in outputs))


if __name__ == "__main__":
    main()
