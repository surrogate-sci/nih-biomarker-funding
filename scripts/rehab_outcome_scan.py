"""Find NIH grants about outcome measurement in neurological rehabilitation, across all of NIH.

Offline; no model calls. Scans the full RePORTER project files (every institute,
FY2004 onward) joined to their abstracts. A record qualifies when its title or
abstract has all three of:

  1. a rehabilitation term (REHAB);
  2. a neurological condition (CONDITION);
  3. at least one outcome-measure term (OUTCOME groups: impairment, activity,
     participation, general).

Term lists were approved by Manjari on Dec 28, 2026. For each qualifying record
the script records which terms matched, whether the record is in the biomarker
pool (the corpus CSV), and whether it uses marker language.

Outputs (in --out-dir, which must be empty or absent):
  rehab_outcome_records.csv   one row per qualifying record
  summary.md                  counts: overall, in/out of pool, by institute and
                              year, marker language, and a seeded sample of
                              out-of-pool titles
  provenance.json             inputs, term lists, counts

Usage:
    .venv/bin/python scripts/rehab_outcome_scan.py \\
        --raw-dir ~/Downloads --corpus data/nih_biomarker_corpus_2004-2025.csv \\
        --out-dir logs/2026-12-28_rehab-outcome-scan/
"""

from __future__ import annotations

import argparse
import collections
import csv
import io
import json
import random
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

POOL_ICS = (
    "AG",
    "AI",
    "AR",
    "CA",
    "DA",
    "DK",
    "EB",
    "ES",
    "GM",
    "HD",
    "HL",
    "MH",
    "NS",
)

REHAB = (
    r"\b(?:neuro)?rehabilitat\w*",
    r"\bphysical therap(?:y|ies|ist)\b",
    r"\boccupational therap(?:y|ies|ist)\b",
    r"\bmotor (?:re)?training\b",
    r"\bconstraint[- ]induced\b",
    r"\brobot(?:ic)?[- ]assisted\b",
    r"\bgait training\b",
    r"\btask[- ]specific training\b",
)
CONDITION = (
    r"\bstrokes?\b",
    r"\bspinal cord injur(?:y|ies)\b",
    r"\btraumatic brain injur(?:y|ies)\b",
    r"\bcerebral palsy\b",
    r"\bmultiple sclerosis\b",
    r"\bparkinson'?s?\b",
)
OUTCOME = {
    "impairment": (
        r"\bfugl[- ]meyer\b",
        r"\bnihss\b",
        r"\bnih stroke scale\b",
        r"\bmotricity index\b",
        r"\bgrip strength\b",
        r"\bkinematics?\b",
        r"\bmovement quality\b",
        r"\bquality of movement\b",
        r"\bmotor[- ]evoked potentials?\b",
        r"\bcorticospinal tract\b",
    ),
    "activity": (
        r"\baction research arm test\b",
        r"\bwolf motor function\b",
        r"\bbox and block\b",
        r"\bgait speed\b",
        r"\bwalking speed\b",
        r"\b(?:10|ten)[- ]?(?:m|meter|metre)[- ]walk",
        r"\b(?:6|six)[- ]?(?:min|minute)[- ]walk",
        r"\bberg balance\b",
    ),
    "participation": (
        r"\bmodified rankin\b",
        r"\bbarthel\b",
        r"\bfunctional independence measure\b",
        r"\bstroke impact scale\b",
        r"\bmotor activity log\b",
        r"\bacceleromet\w*",
        r"\breal[- ]world (?:use|function\w*|arm use|activity|performance)\b",
    ),
    "general": (
        r"\boutcome measures?\b",
        r"\bfunctional outcomes?\b",
        r"\bmotor recovery\b",
        r"\bfunctional recovery\b",
    ),
}
MARKER = r"\b(?:bio)?markers?\b"
MARKER_PHRASES = {
    "biomarker/marker of or for recovery": r"\b(?:bio)?markers? (?:of|for) (?:\w+ )?recovery\b",
    "recovery biomarker/marker": r"\brecovery (?:bio)?markers?\b",
    "biomarker/marker of or for rehabilitation": r"\b(?:bio)?markers? (?:of|for) (?:\w+ )?rehabilitation\b",
    "predictor of recovery": r"\bpredictors? of (?:\w+ )?recovery\b",
    "recovery potential": r"\brecovery potential\b",
    "surrogate": r"\bsurrogat\w*",
    "intermediate endpoint/outcome/marker": r"\bintermediate[- ](?:end ?points?|outcomes?|(?:bio)?markers?)\b",
}


def _compile(pats):
    return [re.compile(p, re.I) for p in pats]


_REHAB, _COND = _compile(REHAB), _compile(CONDITION)
_OUT = {g: _compile(p) for g, p in OUTCOME.items()}
_MARKER = re.compile(MARKER, re.I)
_PHRASES = {k: re.compile(p, re.I) for k, p in MARKER_PHRASES.items()}


def _hits(regs, text):
    return sorted({m.group(0).lower() for r in regs for m in r.finditer(text)})


def classify(text: str) -> dict | None:
    """Matched terms when the text qualifies (all three groups present), else None."""
    rehab = _hits(_REHAB, text)
    if not rehab:
        return None
    cond = _hits(_COND, text)
    if not cond:
        return None
    out = {g: _hits(r, text) for g, r in _OUT.items()}
    if not any(out.values()):
        return None
    return {
        "rehab": rehab,
        "condition": cond,
        **{f"outcome_{g}": v for g, v in out.items()},
        "marker": bool(_MARKER.search(text)),
        "phrases": [k for k, r in _PHRASES.items() if r.search(text)],
    }


def read_abstracts(zip_path: Path) -> dict[str, str]:
    csv.field_size_limit(sys.maxsize)
    out: dict[str, str] = {}
    with zipfile.ZipFile(zip_path) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(name) as f:
            for r in csv.DictReader(
                io.TextIOWrapper(f, encoding="latin-1", newline="")
            ):
                out[str(r.get("APPLICATION_ID", "")).strip()] = (
                    r.get("ABSTRACT_TEXT") or ""
                )
    return out


def read_projects(csv_path: Path):
    csv.field_size_limit(sys.maxsize)
    with open(csv_path, encoding="latin-1", newline="") as f:
        for r in csv.DictReader(f):
            yield r


def pool_ids(corpus: Path) -> set[str]:
    csv.field_size_limit(sys.maxsize)
    with open(corpus, encoding="utf-8", newline="") as f:
        return {str(r["APPLICATION_ID"]).strip() for r in csv.DictReader(f)}


def scan(raw_dir: Path, years: list[int], pool: set[str]) -> tuple[list[dict], dict]:
    rows, scanned = [], collections.Counter()
    for y in years:
        prj = raw_dir / f"RePORTER_PRJ_C_FY{y}.csv"
        abz = raw_dir / f"RePORTER_PRJABS_C_FY{y}.zip"
        if not prj.exists() or not abz.exists():
            print(
                f"FY{y}: missing {prj.name if not prj.exists() else abz.name}; skipped"
            )
            continue
        abstracts = read_abstracts(abz)
        for r in read_projects(prj):
            scanned[y] += 1
            aid = str(r.get("APPLICATION_ID", "")).strip()
            title = r.get("PROJECT_TITLE") or ""
            c = classify(f"{title} {abstracts.get(aid, '')}")
            if c is None:
                continue
            ic = (r.get("ADMINISTERING_IC") or "").strip()
            rows.append(
                {
                    "application_id": aid,
                    "fy": y,
                    "ic": ic,
                    "core_project_num": r.get("CORE_PROJECT_NUM", ""),
                    "activity": r.get("ACTIVITY", ""),
                    "title": title,
                    "has_abstract": aid in abstracts,
                    "in_pool": aid in pool,
                    "pool_ic": ic in POOL_ICS,
                    "marker": c["marker"],
                    "phrases": "; ".join(c["phrases"]),
                    "rehab_terms": "; ".join(c["rehab"]),
                    "condition_terms": "; ".join(c["condition"]),
                    **{
                        k: "; ".join(v)
                        for k, v in c.items()
                        if k.startswith("outcome_")
                    },
                }
            )
        print(f"FY{y}: scanned {scanned[y]}, qualifying so far {len(rows)}")
    return rows, dict(scanned)


def _status(r: dict) -> str:
    if r["in_pool"]:
        return "in pool"
    return (
        "outside pool, pool institute"
        if r["pool_ic"]
        else "outside pool, other institute"
    )


def summarize(rows: list[dict], scanned: dict, seed: int) -> str:
    n = len(rows)
    cores = lambda rs: len({r["core_project_num"] for r in rs})  # noqa: E731
    by_status = collections.defaultdict(list)
    for r in rows:
        by_status[_status(r)].append(r)
    lines = [
        "# Outcome measurement in neurological rehabilitation: NIH grants, all institutes",
        "",
        f"Records scanned: {sum(scanned.values()):,} (FY{min(scanned)}–FY{max(scanned)}). "
        f"Qualifying records: {n:,} ({cores(rows):,} core projects).",
        "",
        "| Where | Records | Core projects | Use 'marker'/'biomarker' |",
        "|---|---|---|---|",
    ]
    for s in (
        "in pool",
        "outside pool, pool institute",
        "outside pool, other institute",
    ):
        rs = by_status.get(s, [])
        m = sum(r["marker"] for r in rs)
        lines.append(
            f"| {s} | {len(rs):,} | {cores(rs):,} | {m:,} ({m / len(rs):.0%}) |"
            if rs
            else f"| {s} | 0 | 0 | 0 |"
        )
    lines += [
        "",
        "## Marker phrasings among qualifying records",
        "",
        "| Phrase | In pool | Outside pool |",
        "|---|---|---|",
    ]
    for k in MARKER_PHRASES:
        a = sum(k in r["phrases"].split("; ") for r in rows if r["in_pool"])
        b = sum(k in r["phrases"].split("; ") for r in rows if not r["in_pool"])
        lines.append(f"| {k} | {a:,} | {b:,} |")
    lines += [
        "",
        "## By administering institute (records)",
        "",
        "| IC | In pool | Outside pool |",
        "|---|---|---|",
    ]
    ic = collections.Counter((r["ic"], r["in_pool"]) for r in rows)
    for code in sorted(
        {r["ic"] for r in rows}, key=lambda c: -(ic[(c, True)] + ic[(c, False)])
    ):
        lines.append(f"| {code} | {ic[(code, True)]:,} | {ic[(code, False)]:,} |")
    lines += [
        "",
        "## By fiscal year (records)",
        "",
        "| FY | In pool | Outside pool |",
        "|---|---|---|",
    ]
    fy = collections.Counter((r["fy"], r["in_pool"]) for r in rows)
    for y in sorted({r["fy"] for r in rows}):
        lines.append(f"| {y} | {fy[(y, True)]:,} | {fy[(y, False)]:,} |")
    lines += [
        "",
        "## Outcome-term groups (records may match several)",
        "",
        "| Group | In pool | Outside pool |",
        "|---|---|---|",
    ]
    for g in OUTCOME:
        a = sum(bool(r[f"outcome_{g}"]) for r in rows if r["in_pool"])
        b = sum(bool(r[f"outcome_{g}"]) for r in rows if not r["in_pool"])
        lines.append(f"| {g} | {a:,} | {b:,} |")
    out = [r for r in rows if not r["in_pool"]]
    rng = random.Random(seed)
    sample = rng.sample(out, min(25, len(out)))
    lines += ["", f"## Random sample of 25 outside-pool titles (seed {seed})", ""]
    lines += [
        f"- {r['application_id']} FY{r['fy']} {r['ic']}: {r['title']}" for r in sample
    ]
    return "\n".join(lines) + "\n"


def screen_queue(records_csv: Path, raw_dir: Path) -> list[dict]:
    """One Step 0 queue row per outside-pool core project: its latest-FY record
    that has an abstract (same fields as the December screen queues)."""
    csv.field_size_limit(sys.maxsize)
    with open(records_csv, encoding="utf-8", newline="") as f:
        rows = [
            r
            for r in csv.DictReader(f)
            if r["in_pool"] == "False" and r["has_abstract"] == "True"
        ]
    latest: dict[str, dict] = {}
    for r in rows:
        key = r["core_project_num"] or r["application_id"]
        if key not in latest or int(r["fy"]) > int(latest[key]["fy"]):
            latest[key] = r
    by_year = collections.defaultdict(list)
    for r in latest.values():
        by_year[int(r["fy"])].append(r)
    out = []
    for y in sorted(by_year):
        abstracts = read_abstracts(raw_dir / f"RePORTER_PRJABS_C_FY{y}.zip")
        for r in sorted(by_year[y], key=lambda x: x["application_id"]):
            out.append(
                {
                    "application_id": r["application_id"],
                    "unit_id": r["core_project_num"] or r["application_id"],
                    "title": r["title"],
                    "abstract": abstracts[r["application_id"]],
                    "fy": r["fy"],
                    "ic": r["ic"],
                    "source": "rehab_outcome_scan_outside_pool",
                }
            )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--raw-dir", type=Path, required=True)
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--years", default="2004-2025")
    ap.add_argument("--seed", type=int, default=20261228)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument(
        "--screen-queue-from",
        type=Path,
        help="instead of scanning: write queue.jsonl for the Step 0 screen from this "
        "rehab_outcome_records.csv (one row per outside-pool core project) into --out-dir",
    )
    a = ap.parse_args(argv)
    if a.screen_queue_from:
        if a.out_dir.exists() and (a.out_dir / "queue.jsonl").exists():
            ap.error(f"{a.out_dir / 'queue.jsonl'} exists")
        a.out_dir.mkdir(parents=True, exist_ok=True)
        q = screen_queue(a.screen_queue_from, a.raw_dir.expanduser())
        with open(a.out_dir / "queue.jsonl", "w", encoding="utf-8") as f:
            for r in q:
                f.write(json.dumps(r) + "\n")
        print(f"{len(q)} core projects -> {a.out_dir / 'queue.jsonl'}")
        return 0
    if a.out_dir.exists() and any(a.out_dir.iterdir()):
        ap.error(f"{a.out_dir} is not empty")
    y0, y1 = (int(x) for x in a.years.split("-"))
    rows, scanned = scan(
        a.raw_dir.expanduser(), list(range(y0, y1 + 1)), pool_ids(a.corpus)
    )
    a.out_dir.mkdir(parents=True, exist_ok=True)
    if rows:
        with open(
            a.out_dir / "rehab_outcome_records.csv", "w", newline="", encoding="utf-8"
        ) as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    (a.out_dir / "summary.md").write_text(
        summarize(rows, scanned, a.seed), encoding="utf-8"
    )
    prov = {
        "built_at": datetime.now(timezone.utc).isoformat(),
        "raw_dir": str(a.raw_dir),
        "corpus": str(a.corpus),
        "years_scanned": scanned,
        "terms": {
            "rehab": REHAB,
            "condition": CONDITION,
            "outcome": OUTCOME,
            "marker": MARKER,
            "phrases": MARKER_PHRASES,
        },
        "pool_ics": POOL_ICS,
        "n_qualifying": len(rows),
    }
    (a.out_dir / "provenance.json").write_text(
        json.dumps(prov, indent=2), encoding="utf-8"
    )
    print(f"{len(rows)} qualifying records -> {a.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
