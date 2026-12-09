"""Inspect task that grades grants through the Antigravity CLI (``agy -p``).

Same dataset loader and scorer as ``inspect_task.py``; only the transport
differs. Each grant runs in a fresh ``agy`` conversation in an empty working
directory, billed to the signed-in Antigravity subscription quota.

Differences from ``inspect_task.py`` that affect comparability:
- agy cannot replace its own agent system prompt, so the rubric system prompt
  and the user message are sent together as one user prompt, on top of
  Antigravity's prompt (~10K extra input tokens per grant).
- The model's effort level is part of the agy model id (e.g. gemini-4-neon-high).

After every grant the solver records ``agy usage --json`` quota fractions in
sample metadata, so quota use can be read off the log as a time series.

Usage (needs to run outside Claude Code's sandbox: agy writes to ~/.gemini):
    inspect eval inspect_agy_task.py --model mockllm/model \
        -T dataset_path=data/nci_sample_v31_seed42.csv -T agy_model=gemini-4-neon-high \
        --sample-shuffle 42 --limit 100 --max-samples 4 --log-dir logs/<folder>/
"""

import asyncio
import json
import tempfile
import time

from inspect_ai import Task, task
from inspect_ai.dataset import csv_dataset
from inspect_ai.model import ModelOutput, ModelUsage
from inspect_ai.solver import TaskState, solver

from inspect_task import record_to_sample, rubric_scorer
from scripts.grader_prompt import build_system_prompt, load_rubric

AGY = "agy"


async def _run(*args: str, cwd: str | None = None, timeout: float | None = None):
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None, b"", b"timeout"
    return proc.returncode, out, err


async def _quota_snapshot() -> dict:
    code, out, _ = await _run(AGY, "usage", "--json", timeout=60)
    if code != 0:
        return {"error": f"agy usage exit {code}"}
    try:
        groups = json.loads(out)["command"]["data"]["groups"]
    except (ValueError, KeyError):
        return {"error": "unparseable agy usage output"}
    snap = {"time": time.time()}
    for g in groups:
        for b in g.get("buckets", []):
            snap[b["id"]] = {
                "remaining_fraction": b.get("remaining_fraction"),
                "reset_time": b.get("reset_time"),
            }
    return snap


@solver
def agy_solver(agy_model: str, timeout_s: int = 600, track_quota: bool = True):
    system_prompt = build_system_prompt(load_rubric())

    async def solve(state: TaskState, generate_fn) -> TaskState:
        prompt = f"{system_prompt}\n\n---\n\n{state.input_text}"
        with tempfile.TemporaryDirectory(prefix="agy-grade-") as wd:
            code, out, err = await _run(
                AGY,
                "-p",
                prompt,
                "--model",
                agy_model,
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--sandbox",
                "--print-timeout",
                f"{timeout_s}s",
                cwd=wd,
                timeout=timeout_s + 60,
            )

        meta: dict = {"agy_model": agy_model, "exit_code": code}
        response = ""
        try:
            result = json.loads(out)
            response = result.get("response") or ""
            meta.update(
                conversation_id=result.get("conversation_id"),
                status=result.get("status"),
                duration_seconds=result.get("duration_seconds"),
                num_turns=result.get("num_turns"),
                usage=result.get("usage"),
            )
        except ValueError:
            meta["stdout_tail"] = out.decode("utf-8", "replace")[-2000:]
        meta["stderr_tail"] = err.decode("utf-8", "replace")[-2000:]

        output = ModelOutput.from_content(model=f"agy/{agy_model}", content=response)
        u = meta.get("usage") or {}
        if u:
            output.usage = ModelUsage(
                input_tokens=u.get("input_tokens", 0),
                output_tokens=u.get("output_tokens", 0),
                total_tokens=u.get("total_tokens", 0),
                input_tokens_cache_read=u.get("cache_read_tokens"),
                reasoning_tokens=u.get("thinking_tokens"),
            )
        state.output = output
        if track_quota:
            meta["quota_after"] = await _quota_snapshot()
        state.metadata["agy"] = meta
        return state

    return solve


@task
def biomarker_grading_agy(
    dataset_path: str = "data/nci_sample_v31_seed42.csv",
    agy_model: str = "gemini-4-neon-high",
    timeout_s: int = 600,
) -> Task:
    return Task(
        dataset=csv_dataset(
            csv_file=dataset_path,
            sample_fields=record_to_sample,
        ).filter(lambda s: bool((s.metadata or {}).get("has_abstract"))),
        solver=agy_solver(agy_model=agy_model, timeout_s=timeout_s),
        scorer=rubric_scorer(),
        metadata={
            "transport": "agy -p; fresh conversation per grant; empty cwd; "
            "rubric system prompt + user template combined in one user prompt",
            "agy_model": agy_model,
        },
    )
