"""Build a blind labelling page from a sample stratified by surrogacy codes and the uses that co-occur with them.

Offline data assembly; no model calls. Two `.eval` logs grade the same grants
under two rubrics (an "old" and a "new" run). Strata (see ``strata_keys``):

  new run: each surrogacy primary code paired with its secondary code, when the
           secondary is one of the co-occurring uses or empty; and each
           co-occurring use as primary with no surrogacy code.
  old run: the old primary, when it is a co-occurring use or a surrogacy code.

  1. Draw up to k seeded-random grants from each new-run stratum.
  2. Top up each old-run stratum to k, counting grants already selected.

A grant counts toward both its old and its new code. Grants listed in
--exclude-csv (already labelled) are never drawn.

The page shows grants in a seeded shuffled order, so the stratum is not visible.
The reviewer enters her own codes first; both runs' codes and reasoning are
revealed only after she saves her label for that grant. Labels autosave in the
browser (localStorage) and export as CSV.

Outputs (in --out-dir, which must be empty or absent):
  stratified_review.html     standalone labelling page
  sample.csv                 the sampled grants with both runs' codes
  review_provenance.json     inputs (with sha256), seed, k, counts per stratum

Usage:
    .venv/bin/python scripts/build_stratified_review.py \\
        --old-eval logs/<baseline>.eval --new-eval logs/<trial>.eval \\
        --grants-csv data/full_rubric_queue_surrogate_census_2004-2025.csv \\
        --rubric <path to the new run's RUBRIC.md> \\
        --exclude-csv data/grader_calibration_examples.csv \\
        --k 4 --out-dir logs/2026-12-28_surrogacy-trial-stratified-review/
"""

from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import html
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from inspect_task import NULL_DIM23_CODES, parse_rubric_codes  # noqa: E402

DEFAULT_SEED = 20261228
DEFAULT_K = 3
ID_COLUMNS = ("APPLICATION_ID", "UNIT_ID")
GRADE_KEYS = (
    "dim1_primary",
    "dim1_secondary",
    "dim2_primary",
    "dim2_secondary",
    "dim3_code",
    "reasoning",
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_grades(eval_path: Path) -> dict[str, dict]:
    """Grant id -> grade fields, for samples whose scorer metadata has a primary code."""
    from inspect_ai.log import read_eval_log

    log = read_eval_log(str(eval_path))
    out: dict[str, dict] = {}
    for s in log.samples or []:
        score = (s.scores or {}).get("rubric_scorer")
        meta = (score.metadata or {}) if score else {}
        if not meta.get("dim1_primary") or meta.get("invalid_codes"):
            continue
        out[str(s.id)] = {k: meta.get(k) for k in GRADE_KEYS}
    return out


def read_csv_rows(path: Path) -> list[dict]:
    csv.field_size_limit(sys.maxsize)
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def row_ids(row: dict) -> set[str]:
    return {str(row[c]).strip() for c in ID_COLUMNS if row.get(c)}


SURROGACY_CODES = (
    "surrogate_candidate",
    "surrogate_intermediate",
    "surrogate_endpoint",
)
CO_CODES = (
    "efficacy_biomarker",
    "prognostic_risk",
    "pharmacodynamic",
    "monitoring",
    "susceptibility_risk",
    "diagnostic",
)


def strata_keys(
    old: dict, new: dict, surrogacy: tuple[str, ...], co: tuple[str, ...]
) -> tuple[str | None, str | None]:
    """(new-run stratum, old-run stratum) for one grant; None when outside the strata.

    New-run strata: a surrogacy primary paired with its secondary code when the
    secondary is a co-occurring use or empty ("<surrogacy> + <secondary|none>"),
    or a co-occurring use as primary with no surrogacy code ("<code> only").
    Old-run strata: the old primary when it is a co-occurring use or a surrogacy code.
    """
    np_, ns = new["dim1_primary"], new["dim1_secondary"]
    if np_ in surrogacy and (ns in co or not ns):
        nk = f"{np_} + {ns or 'none'}"
    elif np_ in co and ns not in surrogacy:
        nk = f"{np_} only"
    else:
        nk = None
    op = old["dim1_primary"]
    ok = op if (op in co or op in surrogacy) else None
    return nk, ok


def stratified_sample(
    keys: dict[str, tuple[str | None, str | None]], k: int, seed: int
) -> list[str]:
    """Up to k seeded-random grants per new-run stratum, then top up each
    old-run stratum to k, counting grants already selected. keys maps
    id -> (new stratum, old stratum). Deterministic for a given seed."""
    rng = random.Random(seed)
    ids = sorted(keys)
    selected: list[str] = []
    chosen: set[str] = set()

    def fill(which: int) -> None:
        for stratum in sorted({v[which] for v in keys.values() if v[which]}):
            have = sum(1 for i in chosen if keys[i][which] == stratum)
            pool = [i for i in ids if keys[i][which] == stratum and i not in chosen]
            rng.shuffle(pool)
            for i in pool[: max(0, k - have)]:
                chosen.add(i)
                selected.append(i)

    fill(0)  # new-run strata first
    fill(1)  # then top up old-run strata
    return selected


def stratum_counts(
    keys: dict[str, tuple[str | None, str | None]], selected: list[str]
) -> dict:
    out = {}
    for which, name in ((0, "new"), (1, "old")):
        avail = collections.Counter(v[which] for v in keys.values() if v[which])
        got = collections.Counter(keys[i][which] for i in selected if keys[i][which])
        out[name] = {
            c: {"available": avail[c], "sampled": got[c]} for c in sorted(avail)
        }
    return out


def embed_json(obj) -> str:
    return (
        json.dumps(obj)
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>__TITLE__</title>
<style>
body{font-family:system-ui,-apple-system,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#222;line-height:1.5}
header{position:sticky;top:0;background:#fff;padding:.5rem 0;border-bottom:1px solid #ddd;z-index:1}
.card{border:1px solid #ccc;border-radius:6px;padding:1rem 1.25rem;margin:1.25rem 0}
.card.done{border-color:#0072B2}
.meta{color:#555;font-size:.9rem}
.abstract{white-space:pre-wrap;font-size:.95rem}
label{display:inline-block;margin:.25rem 1rem .25rem 0;font-size:.9rem}
select,textarea{font:inherit;font-size:.9rem}
textarea{width:100%;min-height:3rem}
.reveal{background:#f6f6f6;border-radius:4px;padding:.75rem;margin-top:.75rem;font-size:.9rem}
.reveal table{border-collapse:collapse;width:100%}
.reveal td,.reveal th{border-bottom:1px solid #ddd;padding:.25rem .5rem;text-align:left;vertical-align:top}
button{font:inherit;padding:.3rem .8rem;cursor:pointer}
</style></head><body>
<header><strong>__TITLE__</strong> &middot; <span id="progress"></span>
&middot; <button id="export">Export CSV</button>
<div class="meta">Enter your codes first. The two grader runs' codes are shown only after you save. Labels autosave in this browser.</div></header>
<main id="cards"></main>
<script>
const DATA=__DATA__, CODES=__CODES__, KEY=__STORAGE_KEY__, NULL23=__NULL23__, RUNS=__RUNS__;
let store={}; try{store=JSON.parse(localStorage.getItem(KEY)||"{}")}catch(e){store={}}
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const opts=(list,blank)=>(blank?`<option value="">${blank}</option>`:`<option value="">choose…</option>`)+list.map(c=>`<option>${esc(c)}</option>`).join("");
function save(){localStorage.setItem(KEY,JSON.stringify(store));progress()}
function progress(){const n=DATA.filter(d=>store[d.id]&&store[d.id].saved).length;document.getElementById("progress").textContent=`${n} / ${DATA.length} labelled`}
function reveal(d){const r=(g)=>`<td>${esc(g.dim1_primary)}</td><td>${esc(g.dim1_secondary)}</td><td>${esc(g.dim2_primary)}${g.dim2_secondary?" / "+esc(g.dim2_secondary):""}</td><td>${esc(g.dim3_code)}</td>`;
 return `<div class="reveal"><table><tr><th>run</th><th>D1 primary</th><th>D1 secondary</th><th>D2</th><th>D3</th></tr>
 <tr><td>${esc(RUNS.old)}</td>${r(d.old)}</tr><tr><td>${esc(RUNS.new)}</td>${r(d.new)}</tr></table>
 <p><strong>${esc(RUNS.old)} reasoning:</strong> ${esc(d.old.reasoning)}</p><p><strong>${esc(RUNS.new)} reasoning:</strong> ${esc(d.new.reasoning)}</p></div>`}
function card(d,idx){const s=store[d.id]||{};const el=document.createElement("div");el.className="card"+(s.saved?" done":"");
 el.innerHTML=`<div class="meta">#${idx+1} &middot; ${esc(d.id)} &middot; FY${esc(d.fy)} &middot; ${esc(d.ic)}</div>
 <h3>${esc(d.title)}</h3><div class="abstract">${esc(d.abstract)}</div>
 <div><label>D1 primary <select data-f="d1p">${opts(CODES.d1)}</select></label>
 <label>D1 secondary <select data-f="d1s">${opts(CODES.d1,"(none)")}</select></label>
 <label>D2 primary <select data-f="d2p">${opts(CODES.d2,"(none)")}</select></label>
 <label>D2 secondary <select data-f="d2s">${opts(CODES.d2,"(none)")}</select></label>
 <label>D3 <select data-f="d3">${opts(CODES.d3,"(none)")}</select></label>
 <label><input type="checkbox" data-f="unsure"> unsure</label></div>
 <textarea data-f="comment" placeholder="comment (optional)"></textarea>
 <div><button data-act="save">${s.saved?"Update label":"Save label and show grader codes"}</button></div>
 <div class="rv">${s.saved?reveal(d):""}</div>`;
 el.querySelectorAll("[data-f]").forEach(i=>{const v=s[i.dataset.f];if(i.type==="checkbox")i.checked=!!v;else if(v!=null)i.value=v;
  i.addEventListener("change",()=>{const t=store[d.id]=store[d.id]||{};t[i.dataset.f]=i.type==="checkbox"?i.checked:i.value;save()})});
 el.querySelector("[data-act=save]").addEventListener("click",()=>{const t=store[d.id]=store[d.id]||{};
  el.querySelectorAll("[data-f]").forEach(i=>{t[i.dataset.f]=i.type==="checkbox"?i.checked:i.value});
  if(!t.d1p){alert("Choose a Dimension 1 primary code first.");return}
  if(NULL23.includes(t.d1p)&&(t.d2p||t.d2s||t.d3)){if(!confirm(t.d1p+" normally has no Dimension 2 or 3 codes. Save anyway?"))return}
  t.saved=true;t.saved_at=new Date().toISOString();save();el.classList.add("done");el.querySelector(".rv").innerHTML=reveal(d);
  el.querySelector("[data-act=save]").textContent="Update label"});
 return el}
const root=document.getElementById("cards");DATA.forEach((d,i)=>root.appendChild(card(d,i)));progress();
document.getElementById("export").addEventListener("click",()=>{const cols=["id","d1p","d1s","d2p","d2s","d3","unsure","comment","saved_at"];
 const q=v=>'"'+String(v??"").replace(/"/g,'""')+'"';
 const rows=[cols.join(",")].concat(DATA.filter(d=>store[d.id]&&store[d.id].saved).map(d=>{const s=store[d.id];return [d.id,s.d1p,s.d1s,s.d2p,s.d2s,s.d3,s.unsure?1:0,s.comment,s.saved_at].map(q).join(",")}));
 const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([rows.join("\n")],{type:"text/csv"}));a.download=KEY+".csv";a.click()});
</script></body></html>
"""


def build_html(
    records: list[dict], codes: dict, storage_key: str, runs: dict, title: str
) -> str:
    return (
        HTML_TEMPLATE.replace("__TITLE__", html.escape(title))
        .replace("__DATA__", embed_json(records))
        .replace("__CODES__", embed_json(codes))
        .replace("__STORAGE_KEY__", embed_json(storage_key))
        .replace("__NULL23__", embed_json(sorted(NULL_DIM23_CODES)))
        .replace("__RUNS__", embed_json(runs))
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--old-eval", type=Path, required=True)
    ap.add_argument("--new-eval", type=Path, required=True)
    ap.add_argument("--grants-csv", type=Path, required=True)
    ap.add_argument(
        "--rubric",
        type=Path,
        required=True,
        help="RUBRIC.md whose codes the reviewer chooses from",
    )
    ap.add_argument("--exclude-csv", type=Path, action="append", default=[])
    ap.add_argument("--k", type=int, default=DEFAULT_K)
    ap.add_argument("--surrogacy-codes", default=",".join(SURROGACY_CODES))
    ap.add_argument("--co-codes", default=",".join(CO_CODES))
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--old-label", default="old rubric")
    ap.add_argument("--new-label", default="new rubric")
    ap.add_argument("--title", default="Stratified labelling sample")
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(argv)

    if a.out_dir.exists() and any(a.out_dir.iterdir()):
        ap.error(f"{a.out_dir} is not empty; write to a new folder")

    old, new = read_grades(a.old_eval), read_grades(a.new_eval)
    grants = {}
    for r in read_csv_rows(a.grants_csv):
        for i in row_ids(r):
            grants[i] = r
    excluded: set[str] = set()
    for p in a.exclude_csv:
        for r in read_csv_rows(p):
            excluded |= row_ids(r)

    common = sorted(old.keys() & new.keys() & grants.keys())
    pool = [i for i in common if i not in excluded]
    surrogacy, co = tuple(a.surrogacy_codes.split(",")), tuple(a.co_codes.split(","))
    keys = {i: strata_keys(old[i], new[i], surrogacy, co) for i in pool}
    selected = stratified_sample(keys, a.k, a.seed)
    shown = list(selected)
    random.Random(a.seed + 1).shuffle(shown)

    records = []
    for i in shown:
        g = grants[i]
        records.append(
            {
                "id": i,
                "fy": g.get("FY") or g.get("YEAR", ""),
                "ic": g.get("ADMINISTERING_IC", ""),
                "title": g.get("PROJECT_TITLE", ""),
                "abstract": g.get("ABSTRACT_TEXT", ""),
                "old": old[i],
                "new": new[i],
            }
        )

    rc = parse_rubric_codes(a.rubric)
    codes = {
        "d1": sorted(rc.get(1, set())),
        "d2": sorted(rc.get(2, set())),
        "d3": sorted(rc.get(3, set())),
    }
    storage_key = f"stratified-review-{a.out_dir.name}"
    runs = {"old": a.old_label, "new": a.new_label}

    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "stratified_review.html").write_text(
        build_html(records, codes, storage_key, runs, a.title), encoding="utf-8"
    )
    with open(a.out_dir / "sample.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "page_order",
                "id",
                "fy",
                "ic",
                "old_d1_primary",
                "old_d1_secondary",
                "new_d1_primary",
                "new_d1_secondary",
            ]
        )
        for n, r in enumerate(records, 1):
            w.writerow(
                [
                    n,
                    r["id"],
                    r["fy"],
                    r["ic"],
                    r["old"]["dim1_primary"],
                    r["old"]["dim1_secondary"],
                    r["new"]["dim1_primary"],
                    r["new"]["dim1_secondary"],
                ]
            )
    prov = {
        "built_at": datetime.now(timezone.utc).isoformat(),
        "inputs": {
            name: {"path": str(p), "sha256": sha256(p)}
            for name, p in [
                ("old_eval", a.old_eval),
                ("new_eval", a.new_eval),
                ("grants_csv", a.grants_csv),
                ("rubric", a.rubric),
            ]
        },
        "exclude_csv": [{"path": str(p), "sha256": sha256(p)} for p in a.exclude_csv],
        "runs": runs,
        "seed": a.seed,
        "k": a.k,
        "n_common": len(common),
        "n_excluded": len(common) - len(pool),
        "n_sampled": len(selected),
        "surrogacy_codes": list(surrogacy),
        "co_codes": list(co),
        "strata": stratum_counts(keys, selected),
    }
    (a.out_dir / "review_provenance.json").write_text(
        json.dumps(prov, indent=2), encoding="utf-8"
    )
    print(
        f"sampled {len(selected)} of {len(pool)} grants ({len(common) - len(pool)} excluded) -> {a.out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
