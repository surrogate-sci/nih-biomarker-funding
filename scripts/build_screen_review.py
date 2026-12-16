"""Build a Step 0 review set: grants an earlier grader screened out, regraded by a second grader.

Offline data assembly; no model calls. Every grant in the regrade run was
graded `disease_non_biomarker` by the earlier grader (Astra). The regrade
(Luna) splits them into two groups:

  A "moved"   Luna valid and Luna primary != disease_non_biomarker (all kept).
  B "stayed"  Luna valid and Luna primary == disease_non_biomarker; a seeded
              random sample (default 100) as a false-negative check.

Invalid Luna rows belong to neither group and are listed in the provenance file.

Outputs (in --out-dir, which must not already hold an .eval):
  <stamp>_dnb-rescreen-review_<id>.eval   one sample per grant (Inspect lists
      samples by id; filter or sort on target/score in the viewer).
      input = title + abstract; target = group; output and score = Luna's
      grade; Astra's grade and explanation in sample metadata.
  dnb_rescreen_review.html                standalone feedback page with
      localStorage autosave and CSV export.
  review_provenance.json                  inputs, counts, exclusions.

Usage:
    .venv/bin/python scripts/build_screen_review.py \\
        --luna-results logs/2026-12-15_dnb-retest-5734_pi-luna/results.jsonl \\
        --luna-queue logs/2026-12-15_dnb-retest-5734_pi-luna/queue.jsonl \\
        --luna-schema logs/2026-12-15_dnb-retest-5734_pi-luna/schema.json \\
        --astra-pilot-eval logs/2026-12-04_pilot-20427_codex-astra_inspect/scored/<file>.eval \\
        --astra-niehs-results logs/2026-12-08_niehs-7581_codex-astra/results.jsonl \\
        --out-dir logs/2026-12-16_dnb-rescreen-review-496/
"""

from __future__ import annotations

import argparse
import collections
import html
import json
import os
import random
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    from scripts.import_cli_results import read_jsonl, sha256
except ImportError:  # run directly as scripts/build_screen_review.py
    from import_cli_results import read_jsonl, sha256

DNB = "disease_non_biomarker"
NIEHS_SOURCE = "niehs_dec8_dnb"
DEFAULT_SEED = 20261216
DEFAULT_N_STAYED = 100
GROUP_MOVED = "moved"
GROUP_STAYED = "stayed"
GROUP_LABELS = {
    GROUP_MOVED: "A: moved (Astra disease_non_biomarker, Luna other code)",
    GROUP_STAYED: "B: stayed (both disease_non_biomarker; false-negative check)",
}
LUNA_MODEL = "openai/gpt-6-luna"
ASTRA_MODEL = "codex/gpt-6-astra"


# ---------------------------------------------------------------------------
# Joining and grouping (pure functions; tested with fixture rows)
# ---------------------------------------------------------------------------


def luna_primary(row: dict) -> str | None:
    return ((row.get("grade") or {}).get("biomarker_use") or {}).get("primary")


def join_luna(results: list[dict], queue: list[dict]) -> list[dict]:
    """Attach title and abstract from the queue to each Luna result row."""
    by_id = {q["application_id"]: q for q in queue}
    ids = [r["application_id"] for r in results]
    dupes = sorted(i for i, n in collections.Counter(ids).items() if n > 1)
    if dupes:
        raise ValueError(f"Duplicate application_id in Luna results: {dupes[:5]}")
    missing = sorted(set(ids) - set(by_id))
    if missing:
        raise ValueError(f"Luna results missing from queue: {missing[:5]}")
    return [
        {
            **r,
            "title": by_id[r["application_id"]]["title"],
            "abstract": by_id[r["application_id"]]["abstract"],
        }
        for r in results
    ]


def split_groups(
    rows: list[dict], n_stayed: int, seed: int
) -> tuple[list[dict], list[dict], list[dict]]:
    """Return (moved, stayed_sample, invalid).

    moved: every valid row whose Luna primary is not disease_non_biomarker,
    sorted by (Luna primary, application_id).
    stayed_sample: `n_stayed` rows drawn with random.Random(seed) from the
    valid disease_non_biomarker rows sorted by application_id, so the draw
    does not depend on file order; returned sorted by application_id.
    """
    invalid = [r for r in rows if not r.get("valid") or luna_primary(r) is None]
    valid = [r for r in rows if r.get("valid") and luna_primary(r) is not None]
    moved = sorted(
        (r for r in valid if luna_primary(r) != DNB),
        key=lambda r: (luna_primary(r), r["application_id"]),
    )
    pool = sorted(
        (r for r in valid if luna_primary(r) == DNB),
        key=lambda r: r["application_id"],
    )
    if n_stayed > len(pool):
        raise ValueError(f"Asked for {n_stayed} stayed rows; only {len(pool)} exist")
    stayed = sorted(
        random.Random(seed).sample(pool, n_stayed), key=lambda r: r["application_id"]
    )
    return moved, stayed, invalid


def astra_from_score_metadata(meta: dict) -> dict:
    """Convert rubric_scorer score metadata into the grade shape used by Luna."""
    return {
        "biomarker_use": {
            "primary": meta.get("dim1_primary"),
            "secondary": meta.get("dim1_secondary"),
        },
        "research_design": {
            "primary": meta.get("dim2_primary"),
            "secondary": meta.get("dim2_secondary"),
        },
        "evidence_strength": {"code": meta.get("dim3_code")},
        "key_phrases": meta.get("key_phrases") or [],
        "reasoning": meta.get("reasoning"),
    }


def astra_from_niehs(rows: list[dict]) -> dict[str, dict]:
    """application_id -> grade, using the latest valid attempt per grant."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("valid") and r.get("grade"):
            out[r["application_id"]] = r["grade"]
    return out


def load_astra_pilot(eval_path: Path, ids: list[str]) -> dict[str, dict]:
    """application_id -> grade from the scored pilot log, reading only `ids`."""
    from inspect_ai.log import read_eval_log_sample

    out: dict[str, dict] = {}
    for ident in ids:
        s = read_eval_log_sample(eval_path, id=ident)
        score = (s.scores or {}).get("rubric_scorer")
        if score is None or not score.metadata:
            raise ValueError(f"No rubric_scorer metadata for pilot sample {ident}")
        out[ident] = astra_from_score_metadata(score.metadata)
    return out


def attach_astra(rows: list[dict], astra: dict[str, dict]) -> list[dict]:
    """Add the Astra grade to each row; fail if missing or not disease_non_biomarker."""
    out = []
    problems = []
    for r in rows:
        grade = astra.get(r["application_id"])
        if grade is None:
            problems.append(f"{r['application_id']}: no Astra grade")
            continue
        primary = (grade.get("biomarker_use") or {}).get("primary")
        if primary != DNB:
            problems.append(f"{r['application_id']}: Astra primary {primary!r}")
            continue
        out.append({**r, "astra_grade": grade})
    if problems:
        raise ValueError("Astra join failed: " + "; ".join(problems[:10]))
    return out


def review_record(row: dict, group: str) -> dict:
    """Flatten one joined row into the record used by both outputs."""
    luna = row["grade"]
    astra = row["astra_grade"]
    return {
        "application_id": row["application_id"],
        "group": group,
        "ic": row.get("ic"),
        "fy": row.get("fy"),
        "source": row.get("source"),
        "title": row["title"],
        "abstract": row["abstract"],
        "astra_primary": astra["biomarker_use"].get("primary"),
        "astra_secondary": astra["biomarker_use"].get("secondary"),
        "astra_reasoning": astra.get("reasoning"),
        "astra_key_phrases": astra.get("key_phrases") or [],
        "luna_primary": luna["biomarker_use"].get("primary"),
        "luna_secondary": luna["biomarker_use"].get("secondary"),
        "luna_research_design": (luna.get("research_design") or {}).get("primary"),
        "luna_evidence_strength": (luna.get("evidence_strength") or {}).get("code"),
        "luna_reasoning": luna.get("reasoning"),
        "luna_key_phrases": luna.get("key_phrases") or [],
        "luna_grade": luna,
        "astra_grade": astra,
    }


# ---------------------------------------------------------------------------
# Inspect log (same EvalLog construction as scripts/import_cli_results.py)
# ---------------------------------------------------------------------------


def sample_input(rec: dict) -> str:
    return f"Title: {rec['title']}\n\nAbstract: {rec['abstract']}"


def build_eval_log(records: list[dict], provenance: dict):
    import inspect_ai
    from inspect_ai.dataset import Sample
    from inspect_ai.event import SampleInitEvent
    from inspect_ai.log import (
        EvalConfig,
        EvalDataset,
        EvalLog,
        EvalPlan,
        EvalPlanStep,
        EvalResults,
        EvalSample,
        EvalSpec,
        EvalStats,
    )
    from inspect_ai.model import (
        ChatCompletionChoice,
        ChatMessageAssistant,
        ChatMessageUser,
        ModelOutput,
    )
    from inspect_ai.scorer import Score

    now = datetime.now(timezone.utc)
    run_id = uuid.uuid4().hex[:22]
    samples = []
    for rec in records:
        prompt = sample_input(rec)
        response = json.dumps(rec["luna_grade"], indent=2)
        user = ChatMessageUser(content=prompt, source="input")
        assistant = ChatMessageAssistant(
            content=response, model=LUNA_MODEL, source="generate"
        )
        output = ModelOutput(
            model=LUNA_MODEL,
            choices=[ChatCompletionChoice(message=assistant, stop_reason="unknown")],
            metadata={"transport": "offline import of saved Luna grade"},
        )
        target = GROUP_LABELS[rec["group"]]
        metadata = {
            "group": rec["group"],
            "application_id": rec["application_id"],
            "ic": rec["ic"],
            "fy": rec["fy"],
            "source": rec["source"],
            "project_title": rec["title"],
            "luna_primary": rec["luna_primary"],
            "luna_secondary": rec["luna_secondary"],
            "luna_research_design": rec["luna_research_design"],
            "luna_evidence_strength": rec["luna_evidence_strength"],
            "luna_reasoning": rec["luna_reasoning"],
            "luna_key_phrases": rec["luna_key_phrases"],
            "astra_primary": rec["astra_primary"],
            "astra_secondary": rec["astra_secondary"],
            "astra_reasoning": rec["astra_reasoning"],
            "astra_key_phrases": rec["astra_key_phrases"],
            "astra_grade": rec["astra_grade"],
        }
        score = Score(
            value=rec["luna_primary"],
            answer=rec["luna_primary"],
            explanation=rec["luna_reasoning"],
            metadata={
                "luna_secondary": rec["luna_secondary"],
                "luna_key_phrases": rec["luna_key_phrases"],
                "astra_primary": rec["astra_primary"],
                "astra_reasoning": rec["astra_reasoning"],
                "astra_key_phrases": rec["astra_key_phrases"],
            },
        )
        init = Sample(
            id=rec["application_id"], input=prompt, target=target, metadata=metadata
        )
        samples.append(
            EvalSample(
                id=rec["application_id"],
                epoch=1,
                input=prompt,
                target=target,
                description=rec["title"],
                messages=[user, assistant],
                output=output,
                scores={"luna_dim1": score},
                metadata=metadata,
                events=[SampleInitEvent(timestamp=now, sample=init)],
            )
        )

    log = EvalLog(
        status="success",
        eval=EvalSpec(
            created=now.isoformat(),
            run_id=run_id,
            eval_id=run_id,
            task_id=run_id,
            task="dnb_rescreen_review",
            task_display_name="Step 0 rescreen review (Astra DNB vs Luna)",
            task_description=(
                "Offline review set; no model calls. Output and score are Luna's "
                "saved grade; Astra's December grade is in sample metadata."
            ),
            task_args={},
            dataset=EvalDataset(
                name="dnb_rescreen_review",
                location=provenance["inputs"]["luna_results"],
                samples=len(samples),
                sample_ids=[s.id for s in samples],
                shuffled=False,
            ),
            model=LUNA_MODEL,
            config=EvalConfig(epochs=1, log_samples=True),
            packages={"inspect_ai": inspect_ai.__version__},
            metadata=provenance,
            tags=["review", "offline-import", "dnb-rescreen"],
        ),
        plan=EvalPlan(
            name="offline_review_import",
            steps=[EvalPlanStep(solver="import_saved_grades", params={})],
        ),
        stats=EvalStats(started_at=now.isoformat(), completed_at=now.isoformat()),
        results=EvalResults(
            total_samples=len(samples),
            completed_samples=len(samples),
            logged_samples=len(samples),
        ),
        samples=samples,
    )
    return log, run_id, now


# ---------------------------------------------------------------------------
# Feedback HTML
# ---------------------------------------------------------------------------


def html_record(rec: dict) -> dict:
    keep = (
        "application_id",
        "group",
        "ic",
        "fy",
        "source",
        "title",
        "abstract",
        "astra_primary",
        "astra_secondary",
        "astra_reasoning",
        "astra_key_phrases",
        "luna_primary",
        "luna_secondary",
        "luna_research_design",
        "luna_evidence_strength",
        "luna_reasoning",
        "luna_key_phrases",
    )
    return {k: rec[k] for k in keep}


def embed_json(obj) -> str:
    """JSON safe to place inside a <script> element."""
    return (
        json.dumps(obj)
        .replace("</", "<\\/")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def build_html(records: list[dict], codes: list[str], storage_key: str) -> str:
    return (
        HTML_TEMPLATE.replace("__TITLE__", html.escape(PAGE_TITLE))
        .replace("__DATA__", embed_json([html_record(r) for r in records]))
        .replace("__CODES__", embed_json(codes))
        .replace("__STORAGE_KEY__", embed_json(storage_key))
    )


def schema_codes(schema: dict) -> list[str]:
    enum = schema["properties"]["biomarker_use"]["properties"]["primary"]["enum"]
    return [c for c in enum if c]


PAGE_TITLE = "Step 0 rescreen review: Astra (Dec) vs Luna (rubric PR #68)"

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__TITLE__</title>
<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: #f5f5f5; color: #222; line-height: 1.5; }
.container { max-width: 1200px; margin: 0 auto; padding: 20px; }
h1 { font-size: 1.3rem; margin-bottom: 6px; }
.subtitle { color: #555; font-size: 0.9rem; margin-bottom: 12px; }
.tabs { display: flex; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; align-items: center; }
.tab { padding: 8px 14px; border: 1px solid #bbb; border-radius: 4px; background: #fff; cursor: pointer; font-size: 0.9rem; }
.tab.active { background: #0072B2; color: #fff; border-color: #0072B2; }
.toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; font-size: 0.85rem; }
.toolbar select { padding: 4px; }
.progress { background: #ddd; border-radius: 4px; height: 8px; margin-bottom: 14px; }
.progress-bar { background: #009E73; height: 100%; border-radius: 4px; }
.card { background: #fff; border-radius: 8px; padding: 20px; margin-bottom: 14px; box-shadow: 0 1px 3px rgba(0,0,0,0.12); }
.meta { color: #666; font-size: 0.85rem; margin: 4px 0 10px; }
.meta span { margin-right: 14px; }
.abstract { background: #fafafa; border-left: 3px solid #0072B2; padding: 14px; font-size: 0.95rem; white-space: pre-wrap; }
mark { background: #ffe08a; padding: 0 1px; }
.side { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-top: 14px; }
.grader { border: 1px solid #ddd; border-radius: 6px; padding: 12px; font-size: 0.9rem; }
.grader h3 { font-size: 0.95rem; margin-bottom: 6px; }
.code { font-family: ui-monospace, Menlo, monospace; font-weight: 600; }
.grader ul { margin: 6px 0 0 18px; color: #444; font-size: 0.85rem; }
.unmatched { color: #a33; font-size: 0.8rem; margin-top: 6px; }
.form { margin-top: 14px; display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.form .full { grid-column: 1 / -1; }
.form label { font-size: 0.8rem; font-weight: 600; color: #444; display: block; margin-bottom: 3px; }
.verdicts label { font-weight: normal; font-size: 0.9rem; margin-right: 14px; display: inline; }
.form input[type=text], .form textarea { width: 100%; padding: 6px; border: 1px solid #ccc; border-radius: 4px; font-size: 0.9rem; }
.actions { display: flex; gap: 8px; align-items: center; margin-top: 14px; }
.btn { padding: 8px 18px; border: none; border-radius: 4px; font-size: 0.9rem; cursor: pointer; font-weight: 600; background: #0072B2; color: #fff; }
.btn:disabled { background: #bbb; cursor: not-allowed; }
.btn-export { background: #E69F00; }
.saved { color: #009E73; font-size: 0.85rem; }
.list { font-size: 0.82rem; max-height: 220px; overflow-y: auto; background: #fff; border-radius: 6px; padding: 6px 10px; margin-bottom: 14px; box-shadow: 0 1px 3px rgba(0,0,0,0.12); }
.list a { display: inline-block; margin: 2px 6px 2px 0; color: #0072B2; text-decoration: none; }
.list a.done { color: #009E73; }
.list a.current { font-weight: 700; text-decoration: underline; }
</style>
</head>
<body>
<div class="container">
  <h1>__TITLE__</h1>
  <p class="subtitle">Every grant here was graded <span class="code">disease_non_biomarker</span> by Astra in December (old rubric). Pick a verdict, optionally type the correct Dim 1 code and a comment. Answers save automatically in this browser; use Export CSV to keep a file.</p>
  <div class="tabs" id="tabs"></div>
  <div class="toolbar">
    <label>Luna code: <select id="code-filter"></select></label>
    <label><input type="checkbox" id="only-open"> only unanswered</label>
    <span id="count-label"></span>
    <span style="flex-grow:1"></span>
    <button class="btn btn-export" onclick="exportCSV()">Export CSV</button>
  </div>
  <div class="progress"><div class="progress-bar" id="progress-bar" style="width:0%"></div></div>
  <div class="list" id="list"></div>
  <div class="card" id="card">
    <div style="display:flex; justify-content:space-between; align-items:baseline;">
      <h2 id="counter" style="font-size:1rem;"></h2>
      <span class="meta" id="ident"></span>
    </div>
    <h3 id="title" style="margin: 6px 0;"></h3>
    <div class="meta" id="meta"></div>
    <div class="abstract" id="abstract"></div>
    <div class="side">
      <div class="grader" id="astra"></div>
      <div class="grader" id="luna"></div>
    </div>
    <div class="form">
      <div class="full verdicts">
        <label style="font-weight:600; margin-right:10px;">Verdict:</label>
        <label data-groups="moved"><input type="radio" name="verdict" value="astra_right"> Astra right</label>
        <label data-groups="moved"><input type="radio" name="verdict" value="luna_right"> Luna right</label>
        <label data-groups="stayed"><input type="radio" name="verdict" value="both_right"> Both right (same code)</label>
        <label data-groups="moved stayed"><input type="radio" name="verdict" value="both_wrong"> Both wrong</label>
        <label data-groups="moved stayed"><input type="radio" name="verdict" value="unsure"> Unsure</label>
      </div>
      <div>
        <label for="correct-code">Correct Dim 1 code (optional)</label>
        <input type="text" id="correct-code" list="code-list" placeholder="type or pick a code">
        <datalist id="code-list"></datalist>
      </div>
      <div></div>
      <div class="full">
        <label for="comment">Comment (optional)</label>
        <textarea id="comment" rows="3"></textarea>
      </div>
    </div>
    <div class="actions">
      <button class="btn" id="btn-prev" onclick="move(-1)">Previous</button>
      <button class="btn" id="btn-next" onclick="move(1)">Next</button>
      <span class="saved" id="saved"></span>
    </div>
  </div>
</div>
<script>
const DATA = __DATA__;
const CODES = __CODES__;
const STORAGE_KEY = __STORAGE_KEY__;
const GROUPS = [
  {key: "moved", label: "A: moved (Luna not disease_non_biomarker)"},
  {key: "stayed", label: "B: stayed (false-negative check)"},
];

let answers = {};
try { answers = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}") || {}; } catch (e) { answers = {}; }
function persist() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(answers)); } catch (e) {}
}

let group = "moved";
let visible = [];
let pos = 0;

function esc(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
function isAnswered(id) {
  const a = answers[id];
  return !!(a && (a.verdict || a.correct_code || a.comment));
}

// Highlight key phrases in the abstract. Matching ignores case and treats any
// run of whitespace as equal. Returns {html, unmatched}.
function highlight(text, phrases) {
  const ranges = [];
  const unmatched = [];
  phrases.forEach(p => {
    const words = String(p || "").trim().split(/\s+/).filter(Boolean);
    if (!words.length) return;
    const pattern = words.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
    const re = new RegExp(pattern, "gi");
    let m, hit = false;
    while ((m = re.exec(text)) !== null) {
      ranges.push([m.index, m.index + m[0].length]);
      hit = true;
      if (m[0].length === 0) re.lastIndex++;
    }
    if (!hit) unmatched.push(p);
  });
  ranges.sort((a, b) => a[0] - b[0]);
  const merged = [];
  ranges.forEach(r => {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([r[0], r[1]]);
  });
  let out = "", at = 0;
  merged.forEach(r => {
    out += esc(text.slice(at, r[0])) + "<mark>" + esc(text.slice(r[0], r[1])) + "</mark>";
    at = r[1];
  });
  out += esc(text.slice(at));
  return {html: out, unmatched: unmatched};
}

function graderHtml(name, primary, secondary, extra, reasoning, phrases, unmatched) {
  let h = "<h3>" + esc(name) + "</h3>";
  h += "<div>Dim 1: <span class='code'>" + esc(primary || "(none)") + "</span>";
  if (secondary) h += " &middot; secondary <span class='code'>" + esc(secondary) + "</span>";
  h += "</div>";
  if (extra) h += "<div style='font-size:0.85rem;color:#555;'>" + extra + "</div>";
  h += "<p style='margin-top:6px;'>" + esc(reasoning || "") + "</p>";
  if (phrases.length) {
    h += "<div style='margin-top:6px;font-size:0.8rem;font-weight:600;'>Key phrases</div><ul>";
    phrases.forEach(p => { h += "<li>" + esc(p) + "</li>"; });
    h += "</ul>";
  }
  if (unmatched && unmatched.length) {
    h += "<div class='unmatched'>Not found verbatim in the abstract: " + unmatched.map(esc).join(" | ") + "</div>";
  }
  return h;
}

function buildTabs() {
  const el = document.getElementById("tabs");
  el.innerHTML = "";
  GROUPS.forEach(g => {
    const items = DATA.filter(d => d.group === g.key);
    const done = items.filter(d => isAnswered(d.application_id)).length;
    const b = document.createElement("button");
    b.className = "tab" + (g.key === group ? " active" : "");
    b.textContent = g.label + " (" + done + "/" + items.length + ")";
    b.onclick = () => { group = g.key; document.getElementById("code-filter").value = ""; refresh(0); };
    el.appendChild(b);
  });
}

function buildCodeFilter() {
  const sel = document.getElementById("code-filter");
  const current = sel.value;
  const counts = {};
  DATA.filter(d => d.group === group).forEach(d => { counts[d.luna_primary] = (counts[d.luna_primary] || 0) + 1; });
  sel.innerHTML = "<option value=''>all</option>";
  Object.keys(counts).sort().forEach(c => {
    const o = document.createElement("option");
    o.value = c; o.textContent = c + " (" + counts[c] + ")";
    sel.appendChild(o);
  });
  sel.value = counts[current] ? current : "";
}

function refresh(newPos) {
  buildTabs();
  buildCodeFilter();
  const code = document.getElementById("code-filter").value;
  const onlyOpen = document.getElementById("only-open").checked;
  visible = DATA.filter(d => d.group === group && (!code || d.luna_primary === code) && (!onlyOpen || !isAnswered(d.application_id)));
  pos = Math.max(0, Math.min(newPos, visible.length - 1));
  show();
}

function renderList() {
  const el = document.getElementById("list");
  el.innerHTML = "";
  visible.forEach((d, i) => {
    const a = document.createElement("a");
    a.href = "#";
    a.textContent = d.application_id + " " + d.luna_primary;
    a.className = (isAnswered(d.application_id) ? "done " : "") + (i === pos ? "current" : "");
    a.onclick = (e) => { e.preventDefault(); pos = i; show(); };
    el.appendChild(a);
  });
}

function show() {
  const all = DATA.filter(d => d.group === group);
  const done = all.filter(d => isAnswered(d.application_id)).length;
  document.getElementById("progress-bar").style.width = (all.length ? 100 * done / all.length : 0) + "%";
  document.getElementById("count-label").textContent = visible.length + " shown, " + done + " of " + all.length + " in this tab answered";
  renderList();
  const card = document.getElementById("card");
  if (!visible.length) { card.style.display = "none"; return; }
  card.style.display = "";
  const d = visible[pos];
  document.getElementById("counter").textContent = "Grant " + (pos + 1) + " of " + visible.length;
  document.getElementById("ident").textContent = "Application " + d.application_id;
  document.getElementById("title").textContent = d.title;
  document.getElementById("meta").innerHTML = "<span>IC: " + esc(d.ic) + "</span><span>FY" + esc(d.fy) + "</span><span>Source: " + esc(d.source) + "</span>";
  const hl = highlight(d.abstract || "", d.luna_key_phrases || []);
  document.getElementById("abstract").innerHTML = hl.html;
  document.getElementById("astra").innerHTML = graderHtml("Astra (December, old rubric)", d.astra_primary, d.astra_secondary, "", d.astra_reasoning, d.astra_key_phrases || [], null);
  const extra = "Dim 2: <span class='code'>" + esc(d.luna_research_design || "(none)") + "</span> &middot; Dim 3: <span class='code'>" + esc(d.luna_evidence_strength || "(none)") + "</span>";
  document.getElementById("luna").innerHTML = graderHtml("Luna (new rubric; key phrases highlighted)", d.luna_primary, d.luna_secondary, extra, d.luna_reasoning, d.luna_key_phrases || [], hl.unmatched);
  const a = answers[d.application_id] || {};
  document.querySelectorAll("input[name=verdict]").forEach(r => { r.checked = (r.value === a.verdict); });
  // Group B: both graders gave the same code, so one "both right" option replaces Astra/Luna right.
  document.querySelectorAll(".verdicts label[data-groups]").forEach(l => {
    l.style.display = l.getAttribute("data-groups").split(" ").includes(d.group) ? "" : "none";
  });
  document.getElementById("correct-code").value = a.correct_code || "";
  document.getElementById("comment").value = a.comment || "";
  document.getElementById("saved").textContent = isAnswered(d.application_id) ? "saved " + (a.updated_at || "") : "";
  document.getElementById("btn-prev").disabled = pos === 0;
  document.getElementById("btn-next").disabled = pos === visible.length - 1;
}

function save() {
  if (!visible.length) return;
  const d = visible[pos];
  const checked = document.querySelector("input[name=verdict]:checked");
  answers[d.application_id] = {
    verdict: checked ? checked.value : "",
    correct_code: document.getElementById("correct-code").value.trim(),
    comment: document.getElementById("comment").value,
    updated_at: new Date().toISOString(),
  };
  persist();
  document.getElementById("saved").textContent = "saved " + answers[d.application_id].updated_at;
  buildTabs();
  const all = DATA.filter(x => x.group === group);
  const done = all.filter(x => isAnswered(x.application_id)).length;
  document.getElementById("progress-bar").style.width = (all.length ? 100 * done / all.length : 0) + "%";
  const links = document.getElementById("list").children;
  if (links[pos]) links[pos].className = (isAnswered(d.application_id) ? "done " : "") + "current";
}

function move(step) {
  pos = Math.max(0, Math.min(pos + step, visible.length - 1));
  show();
  window.scrollTo(0, 0);
}

function exportCSV() {
  const cols = ["application_id", "group", "ic", "fy", "source", "title", "astra_primary", "astra_secondary", "luna_primary", "luna_secondary", "verdict", "correct_code", "comment", "updated_at"];
  const q = (s) => '"' + String(s == null ? "" : s).replace(/"/g, '""') + '"';
  let csv = cols.join(",") + "\n";
  DATA.forEach(d => {
    const a = answers[d.application_id] || {};
    const row = Object.assign({}, d, a);
    csv += cols.map(c => q(row[c])).join(",") + "\n";
  });
  const blob = new Blob([csv], {type: "text/csv;charset=utf-8;"});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "dnb_rescreen_review_answers.csv";
  link.click();
  URL.revokeObjectURL(url);
}

document.querySelectorAll("input[name=verdict]").forEach(r => r.addEventListener("change", save));
document.getElementById("correct-code").addEventListener("input", save);
document.getElementById("comment").addEventListener("input", save);
document.getElementById("code-filter").addEventListener("change", () => refresh(0));
document.getElementById("only-open").addEventListener("change", () => refresh(0));
const dl = document.getElementById("code-list");
CODES.forEach(c => { const o = document.createElement("option"); o.value = c; dl.appendChild(o); });
refresh(0);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--luna-results", type=Path, required=True)
    ap.add_argument("--luna-queue", type=Path, required=True)
    ap.add_argument(
        "--luna-schema",
        type=Path,
        required=True,
        help="schema.json of the Luna run; its Dim 1 enum fills the code picker",
    )
    ap.add_argument("--astra-pilot-eval", type=Path, required=True)
    ap.add_argument("--astra-niehs-results", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--n-stayed", type=int, default=DEFAULT_N_STAYED)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument(
        "--path-root",
        type=Path,
        default=Path.cwd(),
        help="Paths in provenance are relative to this",
    )
    args = ap.parse_args(argv)

    out = args.out_dir
    if out.exists() and list(out.glob("*.eval")):
        ap.error(f"{out} already holds .eval files; use a new folder")
    root = args.path_root.resolve()

    def rel(p: Path) -> str:
        return os.path.relpath(p.resolve(), root)

    rows = join_luna(read_jsonl(args.luna_results), read_jsonl(args.luna_queue))
    moved, stayed, invalid = split_groups(rows, args.n_stayed, args.seed)
    selected = moved + stayed

    niehs = astra_from_niehs(read_jsonl(args.astra_niehs_results))
    pilot_ids = [
        r["application_id"] for r in selected if r.get("source") != NIEHS_SOURCE
    ]
    print(f"Reading {len(pilot_ids)} Astra pilot samples ...", file=sys.stderr)
    astra = {**load_astra_pilot(args.astra_pilot_eval, pilot_ids)}
    for r in selected:
        if r.get("source") == NIEHS_SOURCE:
            if r["application_id"] in niehs:
                astra[r["application_id"]] = niehs[r["application_id"]]
    moved = attach_astra(moved, astra)
    stayed = attach_astra(stayed, astra)
    records = [review_record(r, GROUP_MOVED) for r in moved] + [
        review_record(r, GROUP_STAYED) for r in stayed
    ]

    counts = {
        "luna_rows": len(rows),
        "luna_invalid": len(invalid),
        "moved": len(moved),
        "stayed_pool": sum(
            1 for r in rows if r.get("valid") and luna_primary(r) == DNB
        ),
        "stayed_sampled": len(stayed),
        "moved_by_luna_primary": dict(
            sorted(
                collections.Counter(
                    r["luna_primary"] for r in records if r["group"] == GROUP_MOVED
                ).items()
            )
        ),
        "by_source": {
            g: dict(
                collections.Counter(r["source"] for r in records if r["group"] == g)
            )
            for g in (GROUP_MOVED, GROUP_STAYED)
        },
    }
    schema = json.loads(args.luna_schema.read_text())
    provenance = {
        "builder": "scripts/build_screen_review.py",
        "builder_sha256": sha256(Path(__file__).read_text()),
        "inputs": {
            "luna_results": rel(args.luna_results),
            "luna_queue": rel(args.luna_queue),
            "luna_schema": rel(args.luna_schema),
            "astra_pilot_eval": rel(args.astra_pilot_eval),
            "astra_niehs_results": rel(args.astra_niehs_results),
        },
        "selection": {
            "moved": "Luna valid and Luna biomarker_use.primary != disease_non_biomarker; all kept",
            "stayed": (
                f"random.Random({args.seed}).sample of {args.n_stayed} from Luna valid "
                "disease_non_biomarker rows sorted by application_id"
            ),
            "invalid_excluded": [
                {"application_id": r["application_id"], "error": r.get("error")}
                for r in invalid
            ],
        },
        "astra_source": {
            "pilot": "rubric_scorer score metadata (dim1_primary, key_phrases, reasoning)",
            "niehs": "grade field of the latest valid row per application_id",
        },
        "counts": counts,
    }

    out.mkdir(parents=True, exist_ok=True)
    from inspect_ai.log import read_eval_log, write_eval_log

    log, run_id, now = build_eval_log(records, provenance)
    stamp = now.strftime("%Y-%m-%dT%H-%M-%S+00-00")
    eval_path = out / f"{stamp}_dnb-rescreen-review_{run_id}.eval"
    write_eval_log(log, eval_path)
    back = read_eval_log(eval_path)
    if len(back.samples or []) != len(records):
        raise RuntimeError(
            f"Read back {len(back.samples or [])} samples, expected {len(records)}"
        )

    storage_key = f"dnb_rescreen_review_v1_{out.resolve().name}"
    html_path = out / "dnb_rescreen_review.html"
    html_path.write_text(
        build_html(records, schema_codes(schema), storage_key), encoding="utf-8"
    )

    provenance["outputs"] = {
        "eval": rel(eval_path),
        "html": rel(html_path),
        "html_storage_key": storage_key,
        "eval_samples_read_back": len(back.samples or []),
    }
    (out / "review_provenance.json").write_text(json.dumps(provenance, indent=2))
    print(json.dumps({"outputs": provenance["outputs"], "counts": counts}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
