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
  <name>_cosine.json   with --embed-model: embedding cosine per grant, the model,
                       tokens used and estimated cost; reused on a rerun

Inputs are never written to.

Usage:
    python scripts/compare_abstract_sources.py \
        data/nih_biomarker_unified_2004-2024.csv --n 1000 --seed 42 \
        --abs-dir ~/Downloads --out-dir data/derived \
        --embed-model text-embedding-3-small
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
from scripts.abstract_text import (
    Abstract,
    count_unreadable,
    diff_excerpts,
    token_similarity,
    truncation,
)
from scripts.embeddings import CostLimitExceeded, litellm_embed_fn, pair_cosines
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
    by_fy: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_fy[r["FY"]].append(r)
    for fy in sorted(by_fy):
        zip_path = abs_dir / f"RePORTER_PRJABS_C_FY{fy}.zip"
        if not zip_path.exists():
            sys.exit(f"abstract zip missing: {zip_path}")
        texts = load_abstracts_for_year(fy, abs_dir)
        if not texts:
            sys.exit(f"no abstracts read from {zip_path}")
        for r in by_fy[fy]:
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
        cache.parent.mkdir(parents=True, exist_ok=True)
        print(f"fetching {len(missing)} abstracts from the API", file=sys.stderr)
        for group in fetch(missing, batch_size=batch_size):
            cached.update(group)
            write_json_atomic(cache, cached)
    return {a: cached.get(a) for a in ids}


def bulk_unusable_reason(row: dict) -> str:
    """Why the grader could not use this row's bulk abstract ("" if usable).

    Mirrors inspect_task.record_to_sample: "missing" when there is no text
    (HAS_ABSTRACT == "False" if that column exists, else blank text), otherwise
    unusable_abstract_reason() with the grant title.
    """
    abstract = row.get("ABSTRACT_TEXT") or ""
    if "HAS_ABSTRACT" in row:
        has_text = row["HAS_ABSTRACT"] == "True"
    else:
        has_text = bool(abstract.strip())
    if not has_text:
        return "missing"
    return unusable_abstract_reason(abstract, row.get("PROJECT_TITLE", "")) or ""


def compare_row(row: dict, api_raw: str | None, texts: dict | None = None) -> dict:
    """Measures for one grant. If `texts` is given, the normalized (bulk, api)
    pair of a both-usable grant is stored in it under the application ID."""
    title = row.get("PROJECT_TITLE", "")
    b = Abstract.from_bulk_row(row).text
    out = {
        "APPLICATION_ID": row["APPLICATION_ID"],
        "FY": row["FY"],
        "bulk_unusable": bulk_unusable_reason(row),
        "bulk_unreadable_tokens": count_unreadable(row.get("ABSTRACT_TEXT")),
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
    out["similarity"] = ""
    if bulk_ok and api_ok:
        out["similarity"] = round(token_similarity(b, a), 4)
        out["rel_delta_chars"] = round(abs(len(a) - len(b)) / len(b), 4)
        if texts is not None:
            texts[row["APPLICATION_ID"]] = (b, a)
    return out


def add_cosines(
    rows: list[dict],
    texts: dict[str, tuple[str, str]],
    cache: Path,
    model: str,
    price_per_mtok: float,
    max_cost: float,
    max_pairs: int,
    embed=None,
) -> dict:
    """Embedding cosine for at most max_pairs both-usable grants (sample order).

    Identical pairs get cosine 1.0 without a request. Results are cached per
    model; returns the cache record (model, tokens, cost, cosines) and sets
    "cosine" on the chosen rows.
    """
    rec = json.loads(cache.read_text()) if cache.exists() else {}
    if rec.get("model") != model:
        rec = {"model": model, "tokens": 0, "cosine": {}}
    rec["price_per_mtok"] = price_per_mtok
    chosen = [r for r in rows if r["coverage"] == "both_usable"][:max_pairs]
    todo = {
        r["APPLICATION_ID"]: texts[r["APPLICATION_ID"]]
        for r in chosen
        if not r["identical"] and r["APPLICATION_ID"] not in rec["cosine"]
    }
    if todo:
        fn = embed or litellm_embed_fn(model)
        cos, tokens = pair_cosines(todo, fn, price_per_mtok, max_cost)
        rec["cosine"].update(cos)
        rec["tokens"] += tokens
    for r in chosen:
        if r["identical"]:
            rec["cosine"].setdefault(r["APPLICATION_ID"], 1.0)
        r["cosine"] = round(rec["cosine"][r["APPLICATION_ID"]], 6)
    rec["estimated_cost_usd"] = rec["tokens"] * price_per_mtok / 1e6
    write_json_atomic(cache, rec)
    return rec


def quantile(values: list[float], q: float) -> float:
    """Linear interpolation between order statistics."""
    v = sorted(values)
    pos = q * (len(v) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _fmt(x) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


def _quantile_table(groups, key: str, keep=lambda r: True) -> list[str]:
    head = "| FY | n | " + " | ".join(q for q, _ in QUANTILES) + " |"
    lines = [head, "|" + "---|" * (len(QUANTILES) + 2)]
    for label, rs in groups:
        vals = [float(r[key]) for r in rs if keep(r) and r.get(key, "") != ""]
        cells = [_fmt(quantile(vals, q)) if vals else "" for _, q in QUANTILES]
        lines.append(f"| {label} | {len(vals)} | " + " | ".join(cells) + " |")
    return lines


def _count_table(groups, cols: dict) -> list[str]:
    """cols: {column name: function(rows) -> count}."""
    lines = ["| FY | n | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 2)]
    for label, rs in groups:
        cells = " | ".join(str(f(rs)) for f in cols.values())
        lines.append(f"| {label} | {len(rs)} | {cells} |")
    return lines


def _lowest(rows, texts, key, k=10) -> list[str]:
    ranked = sorted(
        (r for r in rows if r.get(key, "") != ""),
        key=lambda r: (float(r[key]), r["APPLICATION_ID"]),
    )[:k]
    lines = ["| APPLICATION_ID | FY | cosine | difflib | delta chars | where they differ |",
             "|---|---|---|---|---|---|"]  # fmt: skip
    for r in ranked:
        b, a = texts[r["APPLICATION_ID"]]
        ex = diff_excerpts(b, a).replace("|", "/")
        lines.append(
            f"| {r['APPLICATION_ID']} | {r['FY']} | {r.get('cosine', '')} | "
            f"{r['similarity']} | {r['delta_chars']} | {ex} |"
        )
    return lines


def _both(r) -> bool:
    return r["coverage"] == "both_usable"


def _bulk_unusable_api_usable(r) -> bool:
    return r["coverage"] == "bulk_unusable_api_usable"


def summarize(
    name: str,
    source: Path,
    seed: int,
    rows: list[dict],
    texts: dict | None = None,
    embed_rec: dict | None = None,
) -> str:
    by_fy: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_fy[r["FY"]].append(r)
    groups = [(str(fy), by_fy[fy]) for fy in sorted(by_fy)] + [("all", rows)]

    lines = [
        f"# {name}",
        "",
        f"Frame: `{source}`. Sample: {len(rows)} grants, seed {seed}, equal "
        "number per fiscal year. Texts normalized as in "
        "`scripts/abstract_text.normalize`. Bulk usability as in "
        '`inspect_task.record_to_sample` ("missing" when there is no text, '
        "else `unusable_abstract_reason` with the grant title).",
        "",
        "## Coverage and exact agreement (grant counts)",
        "",
        "`api_empty_record`: the API returned the grant with no abstract text.",
        "",
    ]
    cols = {c: (lambda rs, c=c: sum(r["coverage"] == c for r in rs)) for c in COVERAGE}
    cols["api_empty_record"] = lambda rs: sum(
        r.get("api_state") == "empty_record" for r in rs
    )
    cols["identical"] = lambda rs: sum(int(r.get("identical", 0)) for r in rs)
    for t in TRUNCATION:
        cols[t] = lambda rs, t=t: sum(r.get("truncation") == t for r in rs)
    lines += _count_table(groups, cols)

    reasons = Counter(
        (r["bulk_unusable"] or "usable", r.get("api_unusable", "") or "usable")
        for r in rows
        if r["coverage"] != "api_not_returned"
    )
    lines += ["", "## Usability reasons, bulk x API (all years)", ""]
    lines += ["| bulk | API | grants |", "|---|---|---|"]
    lines += [f"| {b} | {a} | {k} |" for (b, a), k in sorted(reasons.items())]

    unreadable = {
        "grants with any": lambda rs: sum(r["bulk_unreadable_tokens"] > 0 for r in rs),
        "tokens": lambda rs: sum(r["bulk_unreadable_tokens"] for r in rs),
    }
    length_change = {
        "both usable": lambda rs: sum(_both(r) for r in rs),
        "not identical": lambda rs: sum(_both(r) and not r["identical"] for r in rs),
        "not identical and >10% length": lambda rs: sum(
            _both(r) and not r["identical"] and r["rel_delta_chars"] > 0.10 for r in rs
        ),
    }
    lines += [
        "",
        '## "[unreadable]" tokens in the bulk text',
        "",
        *_count_table(groups, unreadable),
        "",
        "## Both usable: not identical, and length differs by more than 10%",
        "",
        "Relative length difference = |API chars - bulk chars| / bulk chars "
        "(normalized texts). Not identical = normalized texts differ "
        "(equivalently, unrounded difflib similarity < 1).",
        "",
        *_count_table(groups, length_change),
        "",
        "## Whole-text similarity, difflib (both usable)",
        "",
        "Token-level `difflib.SequenceMatcher` ratio; see "
        "`scripts/abstract_text.token_similarity`.",
        "",
        *_quantile_table(groups, "similarity"),
    ]
    if embed_rec is not None:
        lines += [
            "",
            "## Embedding cosine similarity (both usable)",
            "",
            f"Model `{embed_rec['model']}` via the LiteLLM proxy. Identical "
            "pairs are set to 1 without a request. Tokens used: "
            f"{embed_rec['tokens']}; estimated cost "
            f"${embed_rec['estimated_cost_usd']:.4f} at "
            f"${embed_rec['price_per_mtok']} per million tokens (assumed price).",
            "",
            *_quantile_table(groups, "cosine"),
        ]
    for title, keep in (
        ("both usable", _both),
        ("bulk unusable, API usable", _bulk_unusable_api_usable),
    ):
        for unit in ("chars", "words"):
            lines += [
                "",
                f"## Length delta, API minus bulk, {unit} ({title})",
                "",
                *_quantile_table(groups, f"delta_{unit}", keep),
            ]
    if texts:
        key = "cosine" if embed_rec is not None else "similarity"
        lines += [
            "",
            "## 10 lowest-similarity grants (both usable)",
            "",
            f"Ranked by {key}, ties by application ID. Excerpts: up to three "
            "differing word regions with six words of context, bulk then API.",
            "",
            *_lowest(rows, texts, key),
        ]
    return "\n".join(lines) + "\n"


FIELDS = (
    "APPLICATION_ID", "FY", "coverage", "api_state", "bulk_unusable",
    "api_unusable", "identical", "similarity", "cosine", "truncation",
    "bulk_unreadable_tokens", "bulk_chars", "api_chars", "delta_chars",
    "rel_delta_chars", "bulk_words", "api_words", "delta_words",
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
    ap.add_argument("--embed-model", help="embedding model name on the proxy")
    ap.add_argument("--max-pairs", type=int, default=1000)
    ap.add_argument("--price-per-mtok", type=float, default=0.02,
                    help="assumed USD per million embedding tokens")  # fmt: skip
    ap.add_argument("--max-cost", type=float, default=1.0, help="USD; stop above")
    ap.add_argument("--env-file", type=Path, help=".env to load (default: repo root)")
    args = ap.parse_args(argv)

    name = args.name or f"{args.dataset.stem}_n{args.n}_seed{args.seed}"
    outputs = [
        args.out_dir / f"{name}{s}"
        for s in ("_compare.csv", "_summary.md", "_api.json", "_cosine.json")
    ]
    if any(p.resolve() == args.dataset.resolve() for p in outputs):
        sys.exit("refusing to write over an input file")

    rows = sample_rows(read_rows(args.dataset), args.n, args.seed)
    attach_bulk_text(rows, args.abs_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    api = load_api_texts(
        [r["APPLICATION_ID"] for r in rows], outputs[2], args.batch_size
    )
    texts: dict[str, tuple[str, str]] = {}
    out = [compare_row(r, api[r["APPLICATION_ID"]], texts) for r in rows]

    embed_rec = None
    if args.embed_model:
        from scripts.utils import load_env

        load_env(args.env_file)
        try:
            embed_rec = add_cosines(
                out, texts, outputs[3], args.embed_model, args.price_per_mtok,
                args.max_cost, args.max_pairs,
            )  # fmt: skip
        except CostLimitExceeded as e:
            sys.exit(f"stopped before embedding: {e}")
        except Exception as e:  # never echo the base URL or key
            status = getattr(e, "status_code", "")
            sys.exit(f"embedding request failed: {type(e).__name__} {status}")

    with outputs[0].open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(out)
    outputs[1].write_text(
        summarize(name, args.dataset, args.seed, out, texts, embed_rec)
    )
    print("\n".join(str(p) for p in outputs[: 4 if embed_rec else 3]))


if __name__ == "__main__":
    main()
