"""Draw a reproducible subsample of rows from an existing grant sample CSV.

Filters rows (institute, fiscal year, abstract present), then draws ``n`` rows
at random, optionally allocated across strata in proportion to each stratum's
share of the filtered rows (largest-remainder rounding). All columns are kept.

Example: 4,500 non-NCI pilot grants from FY2020-2024, proportional by institute

    python3 scripts/subsample_csv.py data/pilot_sample_12IC_tiered_seed42.csv \
        --exclude-ic CA --fy-min 2020 --fy-max 2024 --require-abstract \
        --n 4500 --strata ADMINISTERING_IC --seed 42 \
        --out data/pilot_nonCA_fy2020-2024_n4500_seed42.csv
"""

from __future__ import annotations

import argparse
import csv
import random
from collections import defaultdict
from pathlib import Path


def _has_abstract(row: dict) -> bool:
    flag = (row.get("HAS_ABSTRACT") or "").strip().lower()
    if flag in {"true", "1", "yes"}:
        return True
    if flag in {"false", "0", "no"}:
        return False
    return bool((row.get("ABSTRACT_TEXT") or "").strip())


def filter_rows(
    rows: list[dict],
    exclude_ic: set[str] = frozenset(),
    include_ic: set[str] = frozenset(),
    fy_min: int | None = None,
    fy_max: int | None = None,
    require_abstract: bool = False,
) -> list[dict]:
    out = []
    for r in rows:
        ic = r.get("ADMINISTERING_IC", "")
        if include_ic and ic not in include_ic:
            continue
        if ic in exclude_ic:
            continue
        fy = int(r["FY"]) if r.get("FY") else None
        if fy_min is not None and (fy is None or fy < fy_min):
            continue
        if fy_max is not None and (fy is None or fy > fy_max):
            continue
        if require_abstract and not _has_abstract(r):
            continue
        out.append(r)
    return out


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Split ``n`` across strata in proportion to ``sizes`` (largest remainder)."""
    total = sum(sizes.values())
    if n >= total:
        return dict(sizes)
    quotas = {k: n * v / total for k, v in sizes.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    leftover = n - sum(alloc.values())
    for k in sorted(quotas, key=lambda k: (-(quotas[k] - alloc[k]), k))[:leftover]:
        alloc[k] += 1
    return alloc


def subsample(
    rows: list[dict], n: int, seed: int, strata: str | None = None
) -> list[dict]:
    """Random subsample of ``n`` rows, proportional across ``strata`` if given.

    Output keeps the input order so the result is easy to diff.
    """
    rng = random.Random(seed)
    if n >= len(rows):
        return list(rows)
    if not strata:
        picked = set(rng.sample(range(len(rows)), n))
    else:
        groups: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(rows):
            groups[r.get(strata, "")].append(i)
        alloc = allocate({k: len(v) for k, v in groups.items()}, n)
        picked = set()
        for k in sorted(groups):
            picked.update(rng.sample(groups[k], alloc[k]))
    return [r for i, r in enumerate(rows) if i in picked]


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("input", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--n", type=int, required=True)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--strata", help="Column to allocate proportionally across")
    p.add_argument("--exclude-ic", action="append", default=[])
    p.add_argument("--include-ic", action="append", default=[])
    p.add_argument("--fy-min", type=int)
    p.add_argument("--fy-max", type=int)
    p.add_argument("--require-abstract", action="store_true")
    a = p.parse_args(argv)

    with a.input.open(newline="") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)
    kept = filter_rows(
        rows,
        exclude_ic=set(a.exclude_ic),
        include_ic=set(a.include_ic),
        fy_min=a.fy_min,
        fy_max=a.fy_max,
        require_abstract=a.require_abstract,
    )
    out = subsample(kept, a.n, a.seed, a.strata)
    with a.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(out)
    print(
        f"{len(rows)} rows -> {len(kept)} after filters -> {len(out)} written to {a.out}"
    )
    if a.strata:
        counts: dict[str, int] = defaultdict(int)
        for r in out:
            counts[r.get(a.strata, "")] += 1
        print(dict(sorted(counts.items())))


if __name__ == "__main__":
    main()
