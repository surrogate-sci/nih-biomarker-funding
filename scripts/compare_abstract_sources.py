"""Compare dataset abstracts (ExPORTER bulk text) with the RePORTER API text.

Reads a dataset CSV (APPLICATION_ID, FY, ABSTRACT_TEXT), optionally keeps one
fiscal year and/or the application IDs listed in a file, fetches the same grants
from the RePORTER API, and writes to --out-dir:

  <name>_compare.csv   one row per grant: category, quality counts for both
                       sources, restored characters, a short example
  <name>_summary.md    counts and examples
  <name>_api.json      the raw API texts; reused on a rerun, so the API is
                       queried once per grant set

Inputs are never written to.

Usage:
    python scripts/compare_abstract_sources.py data/nci_sample_v31_seed42.csv \
        --fy 2008 --out-dir /tmp/abstract-sources --name nci_fy2008
"""

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.abstract_text import CATEGORIES, Abstract, biomarker_like, compare
from scripts.reporter_api import fetch_abstracts

QUALITY_FIELDS = (
    "unreadable_tokens",
    "substituted_qmarks",
    "replacement_chars",
    "inverted_qmarks",
    "nul_chars",
    "empty",
    "placeholder",
)


def load_bulk(path: Path, fy: int | None, ids: set[str] | None) -> list[Abstract]:
    """Abstracts from the dataset CSV, filtered by year and ID; empty text skipped."""
    csv.field_size_limit(sys.maxsize)
    out = []
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            ab = Abstract.from_bulk_row(row)
            if fy is not None and ab.fiscal_year != fy:
                continue
            if ids is not None and ab.appl_id not in ids:
                continue
            if ab.text:
                out.append(ab)
    return out


def load_api_texts(ids: list[str], cache: Path, batch_size: int) -> dict[str, str]:
    """API texts for ids, from the cache file when it covers them all."""
    cached = json.loads(cache.read_text()) if cache.exists() else {}
    missing = [a for a in ids if a not in cached]
    if missing:
        print(f"fetching {len(missing)} abstracts from the API", file=sys.stderr)
        fetched = fetch_abstracts(missing, batch_size=batch_size)
        for a in missing:  # record not-found IDs as None so reruns skip them
            cached[a] = fetched.get(a)
        cache.write_text(json.dumps(cached, ensure_ascii=False, indent=1))
    return {a: cached[a] for a in ids if cached.get(a) is not None}


def compare_rows(bulk: list[Abstract], api_texts: dict[str, str]) -> list[dict]:
    rows = []
    for b in bulk:
        row = {"APPLICATION_ID": b.appl_id, "FY": b.fiscal_year}
        bq = b.quality()
        row.update({f"bulk_{k}": int(getattr(bq, k)) for k in QUALITY_FIELDS})
        if b.appl_id not in api_texts:
            row["category"] = "api_missing"
            rows.append(row)
            continue
        a = Abstract.from_api(b.appl_id, api_texts[b.appl_id], b.fiscal_year)
        aq = a.quality()
        row.update({f"api_{k}": int(getattr(aq, k)) for k in QUALITY_FIELDS})
        if aq.empty:
            row["category"] = "api_empty"
            rows.append(row)
            continue
        c = compare(b, a)
        row.update(
            category=c.category,
            n_restored=len(c.restored),
            restored_chars=c.restored_chars,
            biomarker_like_tokens=" | ".join(biomarker_like(c.restored)),
            example_bulk=c.example_bulk,
            example_api=c.example_api,
        )
        rows.append(row)
    return rows


def summarize(name: str, source: Path, rows: list[dict]) -> str:
    n = len(rows)
    cats = Counter(r["category"] for r in rows)
    with_api = [r for r in rows if "api_empty" in r]

    def count(prefix, key, rs):
        return sum(1 for r in rs if r.get(f"{prefix}_{key}")), sum(
            r.get(f"{prefix}_{key}", 0) for r in rs
        )

    lines = [
        f"# {name}",
        "",
        f"Source: `{source}`. Grants with a bulk abstract: {n}; "
        f"found in the API with text: {sum(1 for r in with_api if not r['api_empty'])}.",
        "",
        "## Categories",
        "",
        "| category | grants |",
        "|---|---|",
    ]
    for c in (*CATEGORIES, "api_empty", "api_missing"):
        lines.append(f"| {c} | {cats.get(c, 0)} |")
    lines += ["", "## Damage counts (grants with any / total occurrences)", ""]
    lines += ["| marker | bulk | API |", "|---|---|---|"]
    for k in QUALITY_FIELDS:
        bg, bt = count("bulk", k, rows)
        ag, at = count("api", k, with_api)
        lines.append(f"| {k} | {bg} / {bt} | {ag} / {at} |")
    restored = Counter()
    for r in rows:
        restored.update(r.get("restored_chars", ""))
    lines += [
        "",
        "## Restored characters (grants containing each)",
        "",
        ", ".join(f"`{c}` (U+{ord(c):04X}) {k}" for c, k in restored.most_common())
        or "none",
        "",
        "## Restored symbol inside a biomarker-like name or threshold",
        "",
        "Heuristic: a restored Greek letter in a token that also has an ASCII "
        "letter or digit, or a restored ≥/≤/± followed by a number.",
        "",
    ]
    hits = [r for r in rows if r.get("biomarker_like_tokens")]
    lines += [f"- {r['APPLICATION_ID']}: {r['biomarker_like_tokens']}" for r in hits]
    lines += [f"\n{len(hits)} grants.", "", "## Examples", ""]
    shown = 0
    for cat in ("symbols_restored", "tokens_removed", "other_difference"):
        for r in [r for r in rows if r["category"] == cat][:2]:
            if shown == 5:
                break
            lines += [
                f"**{r['APPLICATION_ID']}** ({cat})",
                "",
                f"- bulk: `{r['example_bulk']}`",
                f"- API:  `{r['example_api']}`",
                "",
            ]
            shown += 1
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--name", help="output file prefix (default: dataset stem)")
    ap.add_argument("--fy", type=int, help="keep one fiscal year")
    ap.add_argument("--ids-from", type=Path, help="file of application IDs")
    ap.add_argument("--batch-size", type=int, default=100)
    args = ap.parse_args(argv)

    name = args.name or args.dataset.stem + (f"_fy{args.fy}" if args.fy else "")
    outputs = [
        args.out_dir / f"{name}{s}"
        for s in ("_compare.csv", "_summary.md", "_api.json")
    ]
    inputs = {p.resolve() for p in (args.dataset, args.ids_from) if p}
    if any(p.resolve() in inputs for p in outputs):
        sys.exit("refusing to write over an input file")

    ids = None
    if args.ids_from:
        ids = set(args.ids_from.read_text().split())
    bulk = load_bulk(args.dataset, args.fy, ids)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    api_texts = load_api_texts([b.appl_id for b in bulk], outputs[2], args.batch_size)
    rows = compare_rows(bulk, api_texts)

    fields = list(dict.fromkeys(k for r in rows for k in r))
    with outputs[0].open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    outputs[1].write_text(summarize(name, args.dataset, rows))
    print("\n".join(str(p) for p in outputs))


if __name__ == "__main__":
    main()
