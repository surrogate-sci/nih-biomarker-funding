"""Import saved CLI grading attempts (Codex `exec` runs) into one Inspect .eval log.

Offline: no model is instantiated and nothing is scored here. Score the result
afterwards with the project's standard command (see
.claude/skills/grading-run/SKILL.md):

    inspect score <log> --scorer inspect_task.py@rubric_scorer --action overwrite \
        --model mockllm/model --output-file <new path> </dev/null

`--model mockllm/model` is needed only because Inspect cannot construct the
header model (`codex/...` is not an Inspect provider); rubric_scorer makes no
model calls.

Inputs
------
--queue       JSONL with one row per grant: application_id, queue_index, title,
              abstract, fy, ic (the order the runner used).
--run DIR     One or more run folders, oldest first. Each holds a results file
              (all-results.jsonl if present, else results.jsonl), run.json, and
              grants/. Prompt files (system_prompt.txt, user_template.txt,
              schema.json) are read from the run folder, else from --prompt-dir.

Per-attempt files are resolved as grants/<id>.b<N>.<ext> (tagged, when the
record has a batch) then grants/<id>.<ext> (untagged). Records with a `source`
field (smoke calls) use <stem>_output.json / _events.jsonl / _stderr.log.
Records with no started_at never launched the CLI and get no files. The thread
id in each events file must match the record, which guards against two
attempts claiming the same untagged file.

Selection: one sample per application_id; the latest valid attempt, else the
latest attempt (as an error sample). Every attempt is kept in sample metadata.
A selected valid attempt whose response file disagrees with the last agent
message in its own events file is rejected: its response is not logged, the
sample becomes an error sample, the import status is "error" (exit 1), and the
attempt is listed under rejected_selected_attempts. The importer does not fall
back to an older valid attempt, which would substitute a superseded answer.

Verify with --verify <eval> (same --queue/--run arguments): re-reads sources
and checks every sample's selection, prompt hash, response, usage, CLI events
and stderr. Verification fails for any grant whose selected valid attempt has a
response that disagrees with its last agent message, however it was logged.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MODEL = "codex/gpt-6-astra"
# Preamble run_queue.py put before the rubric; part of the hashed prompt.
DEFAULT_PREFIX = (
    "This is a single-grant classification task. All required material is below. "
    "Do not use tools, browse, read files, or modify files. "
    "Return only the requested JSON.\n\n"
)
TIMEOUT_ERROR = "deadline_or_300_second_timeout"
RESPONSE_MISMATCH = "output_file_differs_from_last_agent_message"
TOOL_ITEM_TYPES = {"command_execution", "mcp_tool_call", "web_search"}
TRANSPORT = (
    "Codex CLI `codex exec`, one fresh ephemeral session per grant. The rubric "
    "(system_prompt.txt) and the grant (user_template.txt) were sent together "
    "in ONE user message after a short preamble, not as Inspect system/user "
    "roles. The sample input is that exact user message."
)
LIMITS = {
    "transcript_scope": "Exact submitted user prompt, the saved final JSON response, raw CLI events and stderr; imported offline.",
    "user_prompt_provenance": "Rebuilt from the run's prompt files and checked against each attempt's recorded prompt_sha256.",
    "codex_injected_instructions": "Not recorded; omitted, not reconstructed.",
    "reasoning_text": "Private reasoning was not saved. The response's own `reasoning` field is preserved verbatim.",
    "raw_provider_request_response": "Not recorded by the ephemeral CLI run.",
    "tools": "Tool schemas offered to the model were not recorded; the importer rejects attempts whose events show tool use.",
    "event_timestamps": "CLI events lack timestamps; imported events use the attempt's started_at/completed_at.",
    "token_scope": "CLI usage includes context absent from this transcript. Attempts without a completed turn have unknown usage, not zero.",
    "finish_reason": "Provider stop_reason was not exposed; choices use 'unknown'.",
}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def build_prompt(
    prefix: str, system: str, template: str, title: str, abstract: str
) -> str:
    """Rebuild the exact stdin prompt run_queue.py sent to the CLI."""
    return prefix + system + "\n\n" + template.format(title=title, abstract=abstract)


def usage_fields(raw: dict) -> dict:
    """Map Codex CLI usage to Inspect ModelUsage fields.

    Codex input_tokens includes cached input; Inspect input_tokens excludes
    cache reads/writes. total_tokens keeps all input plus output.
    """
    cached = raw.get("cached_input_tokens") or 0
    written = raw.get("cache_write_input_tokens") or 0
    return {
        "input_tokens": raw["input_tokens"] - cached - written,
        "output_tokens": raw["output_tokens"],
        "total_tokens": raw["input_tokens"] + raw["output_tokens"],
        "input_tokens_cache_read": raw.get("cached_input_tokens"),
        "input_tokens_cache_write": raw.get("cache_write_input_tokens"),
        "reasoning_tokens": raw.get("reasoning_output_tokens"),
    }


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


@dataclass
class Run:
    root: Path
    label: str
    results_path: Path
    meta: dict
    system: str
    template: str
    schema: dict | None
    prompt_dir: Path
    codex_version: str | None
    extra_meta: dict = field(default_factory=dict)


def load_run(root: Path, prompt_dir: Path | None) -> Run:
    root = root.resolve()
    results = next(
        (
            root / n
            for n in ("all-results.jsonl", "results.jsonl")
            if (root / n).exists()
        ),
        None,
    )
    if results is None:
        raise FileNotFoundError(f"No all-results.jsonl or results.jsonl in {root}")
    pdir = root if (root / "system_prompt.txt").exists() else prompt_dir
    if pdir is None or not (pdir / "system_prompt.txt").exists():
        raise FileNotFoundError(f"No prompt files for {root}; pass --prompt-dir")
    pdir = pdir.resolve()
    meta = (
        json.loads((root / "run.json").read_text())
        if (root / "run.json").exists()
        else {}
    )
    extra = {p.name: json.loads(p.read_text()) for p in sorted(root.glob("run-*.json"))}
    version = meta.get("codex_version")
    schema_path = pdir / "schema.json"
    return Run(
        root=root,
        label=root.name,
        results_path=results,
        meta=meta,
        system=(pdir / "system_prompt.txt").read_text(),
        template=(pdir / "user_template.txt").read_text(),
        schema=json.loads(schema_path.read_text()) if schema_path.exists() else None,
        prompt_dir=pdir,
        codex_version=version.split()[0] if version else None,
        extra_meta=extra,
    )


def resolve_files(run: Run, rec: dict) -> tuple[str, dict[str, Path | None]]:
    """Return (naming, {'events','stderr','output'}) for one attempt record."""
    if rec.get("source"):
        stem = rec["source"].removesuffix("_output.json")
        return "smoke", {
            "events": run.root / f"{stem}_events.jsonl",
            "stderr": run.root / f"{stem}_stderr.log",
            "output": run.root / rec["source"],
        }
    if "started_at" not in rec:
        return "none", {"events": None, "stderr": None, "output": None}
    ident, grants = rec["application_id"], run.root / "grants"
    exts = {"events": "events.jsonl", "stderr": "stderr.log", "output": "json"}
    if rec.get("batch") is not None:
        tagged = {k: grants / f"{ident}.b{rec['batch']}.{e}" for k, e in exts.items()}
        if tagged["events"].exists():
            return "tagged", tagged
    untagged = {k: grants / f"{ident}.{e}" for k, e in exts.items()}
    if untagged["events"].exists():
        return "untagged", untagged
    return "missing", {"events": None, "stderr": None, "output": None}


@dataclass
class Attempt:
    run: Run
    line: int
    rec: dict
    naming: str
    paths: dict[str, Path | None]
    events_text: str | None = None
    stderr_text: str | None = None
    output_text: str | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def ident(self) -> str:
        return self.rec["application_id"]

    @property
    def valid(self) -> bool:
        return bool(self.rec.get("valid"))

    @property
    def key(self) -> str:
        return f"{self.run.label}:{self.line}"

    def load(self) -> None:
        p = self.paths
        if p["events"] is not None:
            self.events_text = p["events"].read_text()
        if p["stderr"] is not None and p["stderr"].exists():
            self.stderr_text = p["stderr"].read_text()
        if p["output"] is not None and p["output"].exists():
            self.output_text = p["output"].read_text()
        events = self.cli_events()
        thread = next(
            (e.get("thread_id") for e in events if e.get("type") == "thread.started"),
            None,
        )
        if (
            self.events_text is not None
            and self.rec.get("thread_id")
            and thread != self.rec["thread_id"]
        ):
            self.problems.append("events_thread_id_mismatch")
        if any(e.get("item", {}).get("type") in TOOL_ITEM_TYPES for e in events):
            self.problems.append("tool_use_in_events")
        agent = self.agent_text()
        if (
            self.response
            and agent is not None
            and self.response.strip() != agent.strip()
        ):
            self.problems.append(RESPONSE_MISMATCH)
        done = self.turn_completed()
        if done and self.rec.get("usage") and done.get("usage") != self.rec["usage"]:
            self.problems.append("usage_differs_from_events")

    def cli_events(self) -> list[dict]:
        if not self.events_text:
            return []
        return [json.loads(x) for x in self.events_text.splitlines() if x.strip()]

    def agent_text(self) -> str | None:
        texts = [
            e["item"]["text"]
            for e in self.cli_events()
            if e.get("type") == "item.completed"
            and e.get("item", {}).get("type") == "agent_message"
        ]
        return texts[-1] if texts else None

    def turn_completed(self) -> dict | None:
        return next(
            (
                e
                for e in reversed(self.cli_events())
                if e.get("type") == "turn.completed"
            ),
            None,
        )

    @property
    def response(self) -> str | None:
        return (
            self.output_text if self.output_text and self.output_text.strip() else None
        )

    def summary(self, path_root: Path) -> dict:
        def rel(p: Path | None):
            return None if p is None else os.path.relpath(p, path_root)

        return {
            "run": self.run.label,
            "results_file": rel(self.run.results_path),
            "results_line": self.line,
            "batch": self.rec.get("batch"),
            "codex_cli_version": self.run.codex_version,
            "valid": self.valid,
            "error": self.rec.get("error"),
            "prompt_sha256": self.rec.get("prompt_sha256"),
            "usage": self.rec.get("usage"),
            "thread_id": self.rec.get("thread_id"),
            "returncode": self.rec.get("returncode"),
            "started_at": self.rec.get("started_at"),
            "completed_at": self.rec.get("completed_at"),
            "seconds": self.rec.get("seconds"),
            "file_naming": self.naming,
            "files": {k: rel(v) for k, v in self.paths.items()},
            "file_sha256": {
                "events": sha256(self.events_text)
                if self.events_text is not None
                else None,
                "stderr": sha256(self.stderr_text)
                if self.stderr_text is not None
                else None,
                "output": sha256(self.output_text)
                if self.output_text is not None
                else None,
            },
            "problems": self.problems,
        }


def collect(runs: list[Run]) -> dict[str, list[Attempt]]:
    """All attempts per application_id, oldest first (run order, then line order)."""
    by_id: dict[str, list[Attempt]] = collections.defaultdict(list)
    claimed: dict[Path, str] = {}
    for run in runs:
        for line, rec in enumerate(read_jsonl(run.results_path), start=1):
            naming, paths = resolve_files(run, rec)
            att = Attempt(run, line, rec, naming, paths)
            ev = paths["events"]
            if ev is not None and ev in claimed:
                att.problems.append(f"file_already_claimed_by:{claimed[ev]}")
                att.naming, att.paths = (
                    "conflict",
                    {"events": None, "stderr": None, "output": None},
                )
            elif ev is not None:
                claimed[ev] = att.key
            att.load()
            by_id[att.ident].append(att)
    return by_id


def choose(attempts: list[Attempt]) -> Attempt:
    valid = [a for a in attempts if a.valid]
    return (valid or attempts)[-1]


def rejection(att: Attempt) -> str | None:
    """Reason to reject a selected valid attempt, else None.

    A response file that disagrees with the attempt's own last agent message
    may belong to another attempt (e.g. a stale file from an earlier run).
    """
    if att.valid and RESPONSE_MISMATCH in att.problems:
        return (
            f"{RESPONSE_MISMATCH}: selected valid attempt {att.key} has a response "
            f"file ({att.paths['output']}) that disagrees with the last agent "
            "message in its events; response not imported"
        )
    return None


def attempt_prompt(att: Attempt, grant: dict, prefix: str) -> str:
    return build_prompt(
        prefix, att.run.system, att.run.template, grant["title"], grant["abstract"]
    )


def classify_failure(att: Attempt) -> str:
    err = att.rec.get("error") or "unknown"
    return "timeout" if err == TIMEOUT_ERROR else err


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def build_log(
    queue_path: Path,
    runs: list[Run],
    model: str,
    prefix: str,
    path_root: Path,
    dataset: str | None,
):
    import inspect_ai
    from inspect_ai.dataset import Sample
    from inspect_ai.event import ErrorEvent, InfoEvent, ModelEvent, SampleInitEvent
    from inspect_ai.log import (
        EvalConfig,
        EvalDataset,
        EvalError,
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
        GenerateConfig,
        ModelOutput,
        ModelUsage,
    )

    def rel(p: Path) -> str:
        return os.path.relpath(p, path_root)

    queue = read_jsonl(queue_path)
    by_id = collect(runs)
    unknown = sorted(set(by_id) - {g["application_id"] for g in queue})
    now = datetime.now(timezone.utc)
    run_id = uuid.uuid4().hex[:22]
    samples = []
    counts: collections.Counter = collections.Counter()
    failures: collections.Counter = collections.Counter()
    mismatches: list[dict] = []
    totals_selected: collections.Counter = collections.Counter()
    totals_all: collections.Counter = collections.Counter()
    problems: list[dict] = []
    missing: list[str] = []
    rejected: list[dict] = []

    for atts in by_id.values():
        for a in atts:
            counts["attempts"] += 1
            counts["attempt_timeouts"] += a.rec.get("error") == TIMEOUT_ERROR
            if a.rec.get("usage"):
                totals_all.update(a.rec["usage"])
            if a.problems:
                problems.append(
                    {
                        "attempt": a.key,
                        "application_id": a.ident,
                        "problems": a.problems,
                    }
                )

    for grant in queue:
        ident = grant["application_id"]
        atts = by_id.get(ident)
        if not atts:
            missing.append(ident)
            continue
        sel = choose(atts)
        prompt = attempt_prompt(sel, grant, prefix)
        rebuilt = sha256(prompt)
        hash_ok = rebuilt == sel.rec.get("prompt_sha256")
        for a in atts:
            if a.rec.get("prompt_sha256") and a.rec["prompt_sha256"] != sha256(
                attempt_prompt(a, grant, prefix)
            ):
                mismatches.append({"application_id": ident, "attempt": a.key})
        counts["grants"] += 1
        counts["multi_attempt_grants"] += len(atts) > 1
        reject = rejection(sel)
        response = None if reject else sel.response
        raw_usage = sel.rec.get("usage") if sel.turn_completed() else None
        usage = ModelUsage(**usage_fields(raw_usage)) if raw_usage else None
        if raw_usage:
            totals_selected.update(raw_usage)
        if reject:
            counts["rejected"] += 1
            rejected.append(
                {
                    "application_id": ident,
                    "attempt": sel.key,
                    "output": rel(sel.paths["output"]),
                    "reason": RESPONSE_MISMATCH,
                }
            )
            print(f"REJECTED {ident} {sel.key}: {reject}", file=sys.stderr)
            error = EvalError(message=reject, traceback="", traceback_ansi="")
        elif sel.valid:
            counts["valid"] += 1
            error = None
        else:
            counts["invalid"] += 1
            reason = classify_failure(sel)
            failures[reason] += 1
            error = EvalError(
                message=f"No valid attempt; latest attempt error: {sel.rec.get('error')}",
                traceback="",
                traceback_ansi="",
            )
        counts["with_response"] += response is not None

        started = sel.rec.get("started_at") or sel.rec.get("completed_at")
        completed = sel.rec.get("completed_at")
        t0 = datetime.fromisoformat(started) if started else now
        t1 = datetime.fromisoformat(completed) if completed else t0
        ev_meta = {
            "imported": True,
            "timestamp_source": "attempt started_at"
            if sel.rec.get("started_at")
            else "attempt completed_at; start unknown",
        }
        user = ChatMessageUser(
            content=prompt,
            source="input",
            metadata={"sha256": rebuilt, "hash_verified": hash_ok},
        )
        messages = [user]
        choices = []
        if response is not None:
            assistant = ChatMessageAssistant(
                content=response, model=model, source="generate"
            )
            messages.append(assistant)
            choices = [ChatCompletionChoice(message=assistant, stop_reason="unknown")]
        output = ModelOutput(
            model=model,
            choices=choices,
            usage=usage,
            time=sel.rec.get("seconds"),
            error=error.message if error else None,
            metadata={"transport": "Codex CLI; offline import"},
        )
        metadata = {
            "application_id": ident,
            "project_title": grant["title"],
            "fy": grant.get("fy"),
            "ic": grant.get("ic"),
            "queue_index": grant.get("queue_index"),
            "selection_rule": "latest valid attempt, else latest attempt",
            "selected_attempt": sel.key,
            "selected_run": sel.run.label,
            "selected_batch": sel.rec.get("batch"),
            "codex_cli_version": sel.run.codex_version,
            "runner_valid": sel.valid,
            "runner_error": sel.rec.get("error"),
            "prompt_sha256_recorded": sel.rec.get("prompt_sha256"),
            "prompt_sha256_rebuilt": rebuilt,
            "prompt_hash_match": hash_ok,
            "response_source_path": rel(sel.paths["output"])
            if response is not None
            else None,
            "exact_quotes": sel.rec.get("exact_quotes"),
            "attempt_count": len(atts),
            "attempts": [a.summary(path_root) for a in atts],
        }
        init = Sample(id=ident, input=prompt, target="", metadata=metadata)
        events = [
            SampleInitEvent(timestamp=t0, metadata=ev_meta, sample=init),
            InfoEvent(
                timestamp=t0,
                source="cli_import_transcript_limits",
                data=LIMITS,
                metadata=ev_meta,
            ),
            ModelEvent(
                timestamp=t0,
                completed=t1,
                model=model,
                input=[user],
                tools=[],
                tool_choice="auto",
                config=GenerateConfig(
                    reasoning_effort=sel.run.meta.get("reasoning_effort")
                ),
                output=output,
                error=error.message if error else None,
                metadata={
                    **ev_meta,
                    "input_scope": "Recorded user message only; CLI-injected messages and tool definitions unavailable",
                    "tools_field": "Empty because schemas were not captured",
                },
            ),
            InfoEvent(
                timestamp=t1,
                source="codex_cli_raw_events",
                data={
                    "path": rel(sel.paths["events"]) if sel.paths["events"] else None,
                    "jsonl": sel.events_text,
                    "events": sel.cli_events(),
                },
                metadata=ev_meta,
            ),
            InfoEvent(
                timestamp=t1,
                source="codex_cli_stderr",
                data={
                    "path": rel(sel.paths["stderr"]) if sel.paths["stderr"] else None,
                    "text": sel.stderr_text,
                },
                metadata=ev_meta,
            ),
        ]
        if error:
            events.append(
                ErrorEvent(timestamp=t1, error=error, metadata={"imported": True})
            )
        samples.append(
            EvalSample(
                id=ident,
                epoch=1,
                input=prompt,
                target="",
                description=grant["title"],
                messages=messages,
                output=output,
                scores=None,
                metadata=metadata,
                events=events,
                error=error,
                model_usage={model: usage} if usage else {},
                started_at=sel.rec.get("started_at"),
                completed_at=completed,
                total_time=sel.rec.get("seconds"),
                turn_count=1 if response is not None else None,
            )
        )

    counts["prompt_hash_mismatch_attempts"] = len(mismatches)
    counts["prompt_hash_mismatch_grants"] = len(
        {m["application_id"] for m in mismatches}
    )
    counts["missing_grants"] = len(missing)
    status = "success" if not missing and not rejected else "error"
    first = runs[0]
    dataset = dataset or first.meta.get("dataset", "")
    run_info = [
        {
            "label": r.label,
            "path": rel(r.root),
            "results_file": rel(r.results_path),
            "prompt_dir": rel(r.prompt_dir),
            "codex_cli_version": r.codex_version,
            "run_json": r.meta,
            "other_run_json": r.extra_meta,
            "prompt_sha256": {
                "system_prompt.txt": sha256(r.system),
                "user_template.txt": sha256(r.template),
            },
        }
        for r in runs
    ]
    selected_usage = (
        ModelUsage(**usage_fields(totals_selected)) if totals_selected else ModelUsage()
    )
    global_meta = {
        "imported_at": now.isoformat(),
        "importer": "scripts/import_cli_results.py",
        "importer_sha256": sha256(Path(__file__).read_text()),
        "transport": TRANSPORT,
        "prompt_prefix": prefix,
        "runs": run_info,
        "queue": rel(queue_path),
        "transcript_limitations": LIMITS,
        "counts": dict(counts),
        "invalid_by_reason": dict(failures),
        "requested_output_schema": first.schema,
        "usage_selected_attempts_cli": dict(totals_selected),
        "usage_all_attempts_cli": dict(totals_all),
        "scoring": "Not scored by the importer; run inspect score with inspect_task.py@rubric_scorer.",
    }
    log = EvalLog(
        status=status,
        eval=EvalSpec(
            created=now.isoformat(),
            run_id=run_id,
            eval_id=run_id,
            task_id=run_id,
            task="biomarker_grading",
            task_file="inspect_task.py",
            task_version=first.meta.get("rubric_version", 0),
            task_display_name="Biomarker grading — CLI import",
            task_description="Offline import of saved CLI grading attempts; one sample per grant.",
            task_args={"dataset_path": dataset},
            dataset=EvalDataset(
                name=Path(dataset).stem if dataset else queue_path.stem,
                location=dataset or rel(queue_path),
                samples=len(samples),
                sample_ids=[s.id for s in samples],
                shuffled=True,
            ),
            model=model,
            model_generate_config=GenerateConfig(
                reasoning_effort=first.meta.get("reasoning_effort")
            ),
            config=EvalConfig(
                epochs=1, log_samples=True, log_model_api=False, score_on_error=True
            ),
            packages={"inspect_ai": inspect_ai.__version__},
            metadata=global_meta,
            tags=["cli-import", "offline-import"],
        ),
        plan=EvalPlan(
            name="offline_cli_import",
            steps=[
                EvalPlanStep(
                    solver="import_saved_cli_attempts",
                    params={"runs": [r["path"] for r in run_info]},
                )
            ],
        ),
        stats=EvalStats(
            started_at=min((s.started_at for s in samples if s.started_at), default=""),
            completed_at=max(
                (s.completed_at for s in samples if s.completed_at), default=""
            ),
            model_usage={model: selected_usage},
        ),
        results=EvalResults(
            total_samples=len(samples),
            completed_samples=sum(s.error is None for s in samples),
            logged_samples=len(samples),
        ),
        samples=samples,
    )
    report = {
        "run_id": run_id,
        "created": now.isoformat(),
        "status": status,
        "counts": dict(counts),
        "invalid_by_reason": dict(failures),
        "prompt_hash_mismatches": mismatches,
        "attempt_problems": problems,
        "missing_grants": missing,
        "rejected_selected_attempts": rejected,
        "attempts_for_unknown_grants": unknown,
        "usage_selected_attempts_cli": dict(totals_selected),
        "usage_all_attempts_cli": dict(totals_all),
        "usage_selected_attempts_inspect": selected_usage.model_dump(),
        "runs": [
            {k: v for k, v in r.items() if k not in ("run_json", "other_run_json")}
            for r in run_info
        ],
    }
    return log, report


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------


def verify(eval_path: Path, queue_path: Path, runs: list[Run], prefix: str) -> dict:
    """Re-read the sources and check every sample. Returns a report; 'ok' is False on any failure."""
    from inspect_ai.log import read_eval_log, read_eval_log_samples

    queue = {g["application_id"]: g for g in read_jsonl(queue_path)}
    by_id = collect(runs)
    failures: list[str] = []
    counts: collections.Counter = collections.Counter()
    usage: collections.Counter = collections.Counter()
    seen: set[str] = set()

    def fail(ident, msg):
        failures.append(f"{ident}: {msg}")

    for s in read_eval_log_samples(
        eval_path, all_samples_required=False, resolve_attachments=True
    ):
        ident = str(s.id)
        if ident in seen:
            fail(ident, "duplicate sample")
        seen.add(ident)
        if ident not in queue or ident not in by_id:
            fail(ident, "not in queue or no attempts")
            continue
        atts = by_id[ident]
        sel = choose(atts)
        md = s.metadata
        if md.get("selected_attempt") != sel.key:
            fail(ident, f"selected {md.get('selected_attempt')} != {sel.key}")
        if len(md.get("attempts", [])) != len(atts):
            fail(ident, "attempt count differs")
        prompt = attempt_prompt(sel, queue[ident], prefix)
        text = s.messages[0].text
        if s.messages[0].role != "user" or any(m.role == "system" for m in s.messages):
            fail(ident, "message roles")
        if text != prompt or s.input != prompt:
            fail(ident, "prompt differs from rebuilt prompt")
        if sha256(text) == sel.rec.get("prompt_sha256"):
            counts["prompt_hash_verified"] += 1
        else:
            counts["prompt_hash_mismatch"] += 1
            if md.get("prompt_hash_match") is not False:
                fail(ident, "unreported prompt hash mismatch")
        reject = rejection(sel)
        if reject:
            fail(ident, reject)
            counts["rejected"] += 1
        elif sel.response is not None:
            if (
                s.output.completion != sel.response
                or s.messages[-1].text != sel.response
            ):
                fail(ident, "response differs from saved output file")
            counts["responses_verified"] += 1
        elif s.output.completion:
            fail(ident, "output present but source has none")
        raw = sel.rec.get("usage") if sel.turn_completed() else None
        u = s.output.usage
        if raw:
            expected = usage_fields(raw)
            got = {k: getattr(u, k) for k in expected} if u else None
            if got != expected:
                fail(ident, f"usage {got} != {expected}")
            else:
                counts["usage_verified"] += 1
                usage.update(raw)
        elif u is not None:
            fail(ident, "usage present but source has none")
        info = {e.source: e for e in s.events if e.event == "info"}
        if (
            info.get("codex_cli_raw_events") is None
            or info["codex_cli_raw_events"].data.get("jsonl") != sel.events_text
        ):
            fail(ident, "CLI events differ")
        if (
            info.get("codex_cli_stderr") is None
            or info["codex_cli_stderr"].data.get("text") != sel.stderr_text
        ):
            fail(ident, "stderr differs")
        if not reject:
            if bool(s.error) == sel.valid:
                fail(ident, "error state does not match validity")
            counts["valid" if sel.valid else "invalid"] += 1
        counts["samples"] += 1

    missing = set(queue) - seen
    if missing:
        failures.append(
            f"{len(missing)} queue grants missing, e.g. {sorted(missing)[:5]}"
        )
    header = read_eval_log(eval_path, header_only=True)
    return {
        "eval": str(eval_path),
        "ok": not failures,
        "status": header.status,
        "counts": dict(counts),
        "usage_cli": dict(usage),
        "failures": failures[:50],
        "n_failures": len(failures),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--queue", type=Path, required=True)
    ap.add_argument(
        "--run",
        type=Path,
        action="append",
        required=True,
        help="Run folder (repeat, oldest first)",
    )
    ap.add_argument(
        "--prompt-dir", type=Path, help="Prompt files for runs that lack them"
    )
    ap.add_argument(
        "--out-dir", type=Path, help="New folder for the .eval and provenance JSON"
    )
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument(
        "--dataset",
        help="Dataset path recorded in the header (default: first run.json 'dataset')",
    )
    ap.add_argument(
        "--path-root",
        type=Path,
        default=Path.cwd(),
        help="Paths in metadata are relative to this",
    )
    ap.add_argument(
        "--verify",
        type=Path,
        metavar="EVAL",
        help="Verify an existing log instead of importing",
    )
    args = ap.parse_args(argv)

    runs = [load_run(r, args.prompt_dir) for r in args.run]
    path_root = args.path_root.resolve()
    if args.verify:
        report = verify(args.verify, args.queue, runs, DEFAULT_PREFIX)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1

    if args.out_dir is None:
        ap.error("--out-dir is required when importing")
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    if list(out.glob("*.eval")):
        ap.error(f"{out} already holds .eval files; use a new folder")
    from inspect_ai.log import write_eval_log

    log, report = build_log(
        args.queue.resolve(), runs, args.model, DEFAULT_PREFIX, path_root, args.dataset
    )
    stamp = datetime.fromisoformat(report["created"]).strftime(
        "%Y-%m-%dT%H-%M-%S+00-00"
    )
    path = out / f"{stamp}_biomarker-grading-cli-import_{report['run_id']}.eval"
    write_eval_log(log, path)
    report["log_path"] = os.path.relpath(path, path_root)
    (out / "import_provenance.json").write_text(json.dumps(report, indent=2))
    print(
        json.dumps(
            {
                k: report[k]
                for k in ("log_path", "status", "counts", "invalid_by_reason")
            },
            indent=2,
        )
    )
    return 0 if report["status"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
