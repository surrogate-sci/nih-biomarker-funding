# Multi-provider Inspect grading harness — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One Inspect task (`inspect_task.py`) grades grants with any model, billed either per token (Inspect's built-in `anthropic/`, `google/`, `openai/` providers) or to a subscription (`agy/`, `codex/`, later `pi/` providers that run the vendor CLI), so that switching provider means changing only `--model`.

**Architecture:** Subscription CLIs become Inspect **model providers** (`ModelAPI` subclasses registered with `@modelapi`), not separate tasks. Inspect resolves `--model` before it imports the task file, so the providers live in a small installed package (`grant_grading`) exposed through an `inspect_ai` entry point. A shared base class turns the chat messages into one CLI call in an empty temp directory, logs the call as a `ModelCall`, and maps the CLI's token counts to `ModelUsage`. Run bookkeeping (manifest row, cross-run agreement) moves from inline snippets into two scripts.

**Tech Stack:** Python 3.11 `.venv` (uv), inspect-ai ≥ 0.3.294, `agy` 1.5.23 (Antigravity), `codex` CLI (ChatGPT.app bundle), unittest.

**Replaces:** `inspect_agy_task.py` (uncommitted smoke-test task, 2026-12-03) and the ad-hoc Codex runner behind `logs/2026-11-06_pilot-20427_codex-astra_90min/`.

---

## Design decisions (settled)

| Decision | Choice | Why |
|---|---|---|
| Where CLI transports plug in | `@modelapi` provider | Same task, solver and scorer for every arm; correct model name in the log header; `eval-set` over mixed providers works |
| How providers are registered | `[project.entry-points.inspect_ai]` in a new `pyproject.toml`, editable install with `--no-deps` | Inspect calls `resolve_models()` before `resolve_tasks()` (`inspect_ai/_eval/eval.py:2082`), so a provider imported by the task file is registered too late |
| System prompt for CLIs | `agy`: rubric system prompt + user message joined into one prompt (agy cannot replace its agent prompt). `codex`: same, unless Task 4's probe finds a supported instructions override. `pi`: real system prompt via `--system-prompt` | Recorded per call in `ModelCall.request["prompt_mode"]` so analyses can separate arms |
| Effort | API arms: always pass `--reasoning-effort` explicitly. agy: effort is in the model id (`gemini-4-neon-high`). codex: `-c model_reasoning_effort=<config.reasoning_effort>` | Nov 6 runs mixed Opus-medium and Sonnet-high defaults |
| Quota | agy provider reads `agy usage --json` after each call and stores bucket fractions in `ModelCall.response["quota_after"]` | Quota use per grant can be read off the `.eval` |
| Failures | Quota/auth errors are **not** retried (fail the sample); timeouts are retried by Inspect's normal sample retry | A weekly quota error should stop a run, not spin |
| Budget | Every subscription-CLI run needs a token budget, checked before it starts and during it (Task 4b). The cap is agreed per run and kept outside the repo | A long run must not exceed what was agreed for it |
| pi | Deferred (Task 7, optional): `pi` is not on PATH; rigorbench's `run_pi_judge.sh` is the reference | YAGNI until a pi arm is requested |

## File structure

| Path | Responsibility |
|---|---|
| `pyproject.toml` (create) | Minimal package metadata + `inspect_ai` entry point; no dependency list (the `.venv` already has them) |
| `grant_grading/__init__.py` (create) | Empty |
| `grant_grading/_registry.py` (create) | Imports the provider modules so `@modelapi` runs |
| `grant_grading/providers/cli_base.py` (create) | `CLIModelAPI`: message flattening, subprocess in temp dir, timeout, `ModelCall`, usage mapping |
| `grant_grading/providers/agy.py` (create) | `agy/<model-id>` provider + quota snapshot |
| `grant_grading/providers/codex.py` (create) | `codex/<model>` provider |
| `tests/fixtures/fake_cli.py` (create) | Stand-in executable that prints canned agy/codex output; lets tests run with no quota |
| `tests/test_cli_providers.py` (create) | Provider unit tests + `inspect eval` end-to-end with the fake CLI |
| `scripts/append_manifest.py` (create) | Reads one `.eval`, appends a `logs/manifest.csv` row (replaces inline snippets) |
| `scripts/compare_runs.py` (create) | Per-dimension agreement between `.eval` logs, matched by sample id |
| `tests/test_run_scripts.py` (create) | Tests for the two scripts on a tiny synthetic `.eval` |
| `inspect_agy_task.py` (delete) | Superseded |
| `.claude/skills/grading-run/SKILL.md` (modify) | Commands for API vs subscription arms; the two scripts |
| `AGENTS.md` (modify) | Provider table + new key files |

---

### Task 0: Environment (needs Manjari's OK; do not run while any grading run is in progress)

**Files:** none in git; `.venv` only.

- [ ] **Step 1: Check nothing is running**

Run: `pgrep -fl "inspect eval" || echo none`
Expected: `none`

- [ ] **Step 2: Upgrade Inspect and add ecosystem packages into the existing venv (no venv rebuild)**

```bash
uv pip install --python .venv/bin/python -U "inspect-ai==0.3.294" "inspect-scout==0.7.0" pandas
```

- [ ] **Step 3: Verify the existing tests still pass**

Run: `.venv/bin/python -m unittest tests.test_inspect_task -v`
Expected: same result as before the upgrade (4 tests need the gitignored pilot CSV; they pass on `main` where it exists).

- [ ] **Step 4: Pin the floor in requirements.txt**

Change `inspect-ai>=0.3.200` to `inspect-ai>=0.3.294` and add `inspect-scout>=0.7.0` and `pandas`.

- [ ] **Step 5: Commit**

```bash
git add requirements.txt
git commit -m "env: require inspect-ai 0.3.294, add inspect-scout and pandas"
```

---

### Task 1: Package skeleton and entry point

**Files:**
- Create: `pyproject.toml`, `grant_grading/__init__.py`, `grant_grading/_registry.py`, `grant_grading/providers/__init__.py`
- Test: `tests/test_cli_providers.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_cli_providers.py
import subprocess
import sys
import unittest


class TestRegistration(unittest.TestCase):
    def test_entry_point_registers_providers(self):
        # Fresh interpreter: proves registration comes from the entry point,
        # not from an import in this test process.
        code = (
            "from inspect_ai._util.entrypoints import ensure_entry_points;"
            "ensure_entry_points();"
            "from inspect_ai._util.registry import registry_find;"
            "names={i.name.split('/')[-1] for i in registry_find(lambda i: i.type=='modelapi')};"
            "print('agy' in names, 'codex' in names)"
        )
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "True True", out.stderr)
```

- [ ] **Step 2: Run it to see it fail**

Run: `.venv/bin/python -m unittest tests.test_cli_providers -v`
Expected: FAIL (`False False`)

- [ ] **Step 3: Create the package**

```toml
# pyproject.toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "grant-grading"
version = "0.1.0"
requires-python = ">=3.11"

[tool.setuptools]
packages = ["grant_grading", "grant_grading.providers"]

[project.entry-points.inspect_ai]
grant_grading = "grant_grading._registry"
```

```python
# grant_grading/__init__.py
```

```python
# grant_grading/providers/__init__.py
```

```python
# grant_grading/_registry.py
"""Imported by Inspect through the `inspect_ai` entry point."""

from grant_grading.providers import agy, codex  # noqa: F401
```

Create placeholder-free stubs so the import works now; Tasks 2–4 fill them in:

```python
# grant_grading/providers/agy.py
from inspect_ai.model import modelapi

from grant_grading.providers.cli_base import CLIModelAPI


@modelapi(name="agy")
def agy():
    return AgyAPI


class AgyAPI(CLIModelAPI):
    pass
```

```python
# grant_grading/providers/codex.py
from inspect_ai.model import modelapi

from grant_grading.providers.cli_base import CLIModelAPI


@modelapi(name="codex")
def codex():
    return CodexAPI


class CodexAPI(CLIModelAPI):
    pass
```

```python
# grant_grading/providers/cli_base.py
from inspect_ai.model import ModelAPI


class CLIModelAPI(ModelAPI):
    pass
```

- [ ] **Step 4: Editable install without touching dependencies**

Run: `uv pip install --python .venv/bin/python --no-deps -e .`

- [ ] **Step 5: Run the test**

Run: `.venv/bin/python -m unittest tests.test_cli_providers -v`
Expected: PASS. If it fails because `registry_find` sees nothing until a lookup, change the test to call `from inspect_ai.model import get_model; get_model("agy/x")` inside a `try` and assert no "not found" error, and record which call triggers entry-point loading in a comment.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml grant_grading tests/test_cli_providers.py
git commit -m "grade: grant_grading package with inspect_ai entry point for CLI providers"
```

---

### Task 2: Shared CLI base class

**Files:**
- Modify: `grant_grading/providers/cli_base.py`
- Create: `tests/fixtures/fake_cli.py`
- Test: `tests/test_cli_providers.py`

- [ ] **Step 1: Write the fake CLI**

```python
# tests/fixtures/fake_cli.py
"""Stand-in for agy/codex. Prints canned JSON; echoes argv and cwd for assertions.

FAKE_CLI_MODE=ok (default) | error | quota
"""

import json
import os
import sys

mode = os.environ.get("FAKE_CLI_MODE", "ok")
if len(sys.argv) > 1 and sys.argv[1] == "usage":
    print(json.dumps({"command": {"data": {"groups": [{"buckets": [
        {"id": "gemini-weekly", "remaining_fraction": 0.9, "reset_time": "2026-12-08T15:00:09Z"}
    ]}]}}}))
    sys.exit(0)
if mode == "quota":
    print("You have exhausted your quota on this model.", file=sys.stderr)
    sys.exit(1)
if mode == "error":
    sys.exit(2)
response = json.dumps({"biomarker_use": {"primary": "diagnostic", "secondary": None, "confidence": "high"},
                       "research_design": {"primary": "observational_cohort", "secondary": None, "confidence": "high"},
                       "evidence_strength": {"code": "correlational", "confidence": "high"},
                       "key_phrases": ["x"], "reasoning": "argv=" + json.dumps(sys.argv[1:3]) + " cwd=" + os.getcwd()})
print(json.dumps({"conversation_id": "fake", "status": "SUCCESS", "response": response,
                  "duration_seconds": 0.1, "num_turns": 1,
                  "usage": {"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 15,
                            "cache_read_tokens": 0, "total_tokens": 120}}))
```

- [ ] **Step 2: Write the failing tests**

```python
# append to tests/test_cli_providers.py
import asyncio
import os
from pathlib import Path

from inspect_ai.model import ChatMessageSystem, ChatMessageUser, GenerateConfig

from grant_grading.providers.cli_base import CLIModelAPI, flatten_messages

FAKE = [sys.executable, str(Path(__file__).parent / "fixtures" / "fake_cli.py")]


class EchoAPI(CLIModelAPI):
    def build_argv(self, prompt, config):
        return [*self.binary, "-p", prompt]

    def parse_output(self, stdout):
        import json
        d = json.loads(stdout)
        return d["response"], d["usage"], d


class TestFlatten(unittest.TestCase):
    def test_joins_system_and_user(self):
        msgs = [ChatMessageSystem(content="RUBRIC"), ChatMessageUser(content="GRANT")]
        self.assertEqual(flatten_messages(msgs), "RUBRIC\n\n---\n\nGRANT")


class TestCLIBase(unittest.TestCase):
    def run_generate(self, mode="ok"):
        os.environ["FAKE_CLI_MODE"] = mode
        api = EchoAPI("m", binary=FAKE)
        return asyncio.run(api.generate(
            [ChatMessageSystem(content="S"), ChatMessageUser(content="U")], [], "auto", GenerateConfig()))

    def test_ok_maps_usage_and_logs_call(self):
        output, call = self.run_generate()
        self.assertIn("biomarker_use", output.completion)
        self.assertEqual(output.usage.input_tokens, 100)
        self.assertEqual(output.usage.reasoning_tokens, 15)
        self.assertEqual(call.request["prompt_mode"], "system+user flattened")
        self.assertNotIn("nih-biomarker-funding", output.completion.split("cwd=")[1])

    def test_nonzero_exit_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_generate("error")
```

- [ ] **Step 3: Run to see them fail**

Run: `.venv/bin/python -m unittest tests.test_cli_providers -v`
Expected: FAIL (`ImportError: flatten_messages`)

- [ ] **Step 4: Implement**

```python
# grant_grading/providers/cli_base.py
"""Base class for model providers that call a vendor CLI on a subscription login."""

import asyncio
import hashlib
import tempfile
import time
from typing import Any

from inspect_ai.model import (
    ChatMessage,
    GenerateConfig,
    ModelAPI,
    ModelCall,
    ModelOutput,
    ModelUsage,
)
from inspect_ai.tool import ToolChoice, ToolInfo

SEPARATOR = "\n\n---\n\n"


def flatten_messages(messages: list[ChatMessage]) -> str:
    """System and user messages joined in order. Grading is single-turn."""
    return SEPARATOR.join(m.text for m in messages if m.role in ("system", "user"))


class CLIModelAPI(ModelAPI):
    prompt_mode = "system+user flattened"

    def __init__(
        self,
        model_name: str,
        base_url: str | None = None,
        api_key: str | None = None,
        config: GenerateConfig = GenerateConfig(),
        binary: list[str] | str | None = None,
        timeout_s: int = 600,
        **model_args: Any,
    ) -> None:
        super().__init__(model_name, base_url, api_key, [], config)
        self.binary = [binary] if isinstance(binary, str) else list(binary or self.default_binary())
        self.timeout_s = int(timeout_s)
        self.model_args = model_args

    # subclasses override
    def default_binary(self) -> list[str]:
        raise NotImplementedError

    def build_argv(self, prompt: str, config: GenerateConfig) -> list[str]:
        raise NotImplementedError

    def parse_output(self, stdout: bytes) -> tuple[str, dict, dict]:
        """Return (response_text, usage_dict, raw_result)."""
        raise NotImplementedError

    async def after_call(self) -> dict:
        """Extra data to log with the call (e.g. quota)."""
        return {}

    def max_connections(self) -> int:
        return 4

    async def generate(
        self,
        input: list[ChatMessage],
        tools: list[ToolInfo],
        tool_choice: ToolChoice,
        config: GenerateConfig,
    ) -> tuple[ModelOutput, ModelCall]:
        prompt = flatten_messages(input)
        argv = self.build_argv(prompt, config)
        logged_argv = [a if a != prompt else "<prompt>" for a in argv]
        request = {
            "argv": logged_argv,
            "prompt_mode": self.prompt_mode,
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "prompt": prompt,
        }
        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="grade-cli-") as wd:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=wd,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_s + 60)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise TimeoutError(f"{argv[0]} exceeded {self.timeout_s + 60}s")
        elapsed = time.monotonic() - start
        if proc.returncode != 0:
            raise RuntimeError(
                f"{argv[0]} exit {proc.returncode}: {err.decode('utf-8', 'replace')[-1500:]}"
            )
        text, usage, raw = self.parse_output(out)
        extra = await self.after_call()
        output = ModelOutput.from_content(model=self.model_name, content=text)
        output.usage = ModelUsage(
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            input_tokens_cache_read=usage.get("cache_read_tokens"),
            reasoning_tokens=usage.get("thinking_tokens"),
        )
        output.time = elapsed
        call = ModelCall.create(request=request, response={**raw, **extra}, time=elapsed)
        return output, call
```

- [ ] **Step 5: Run the tests**

Run: `.venv/bin/python -m unittest tests.test_cli_providers -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add grant_grading/providers/cli_base.py tests/fixtures/fake_cli.py tests/test_cli_providers.py
git commit -m "grade: CLIModelAPI base for subscription CLI providers"
```

---

### Task 3: `agy` provider

**Files:**
- Modify: `grant_grading/providers/agy.py`
- Test: `tests/test_cli_providers.py`

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_cli_providers.py
from grant_grading.providers.agy import AgyAPI


class TestAgy(unittest.TestCase):
    def test_argv_and_quota(self):
        os.environ["FAKE_CLI_MODE"] = "ok"
        api = AgyAPI("gemini-4-neon-high", binary=FAKE)
        argv = api.build_argv("P", GenerateConfig())
        self.assertEqual(argv[len(FAKE):len(FAKE) + 2], ["-p", "P"])
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-high")
        output, call = asyncio.run(api.generate(
            [ChatMessageUser(content="U")], [], "auto", GenerateConfig()))
        self.assertEqual(call.response["quota_after"]["gemini-weekly"]["remaining_fraction"], 0.9)

    def test_quota_error_not_retried(self):
        api = AgyAPI("gemini-4-neon-high", binary=FAKE)
        self.assertFalse(api.should_retry(RuntimeError("You have exhausted your quota")))
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/python -m unittest tests.test_cli_providers.TestAgy -v`
Expected: FAIL (`NotImplementedError`)

- [ ] **Step 3: Implement**

```python
# grant_grading/providers/agy.py
"""Antigravity CLI provider: `--model agy/<agy model id>` (effort is part of the id)."""

import asyncio
import json
import time

from inspect_ai.model import GenerateConfig, modelapi

from grant_grading.providers.cli_base import CLIModelAPI


@modelapi(name="agy")
def agy():
    return AgyAPI


class AgyAPI(CLIModelAPI):
    def default_binary(self) -> list[str]:
        return ["agy"]

    def build_argv(self, prompt: str, config: GenerateConfig) -> list[str]:
        return [
            *self.binary, "-p", prompt,
            "--model", self.model_name,
            "--output-format", "json",
            "--disable-slash-commands",
            "--sandbox",
            "--print-timeout", f"{self.timeout_s}s",
        ]

    def parse_output(self, stdout: bytes) -> tuple[str, dict, dict]:
        result = json.loads(stdout)
        if result.get("status") != "SUCCESS":
            raise RuntimeError(f"agy status {result.get('status')}")
        raw = {k: v for k, v in result.items() if k != "response"}
        return result.get("response") or "", result.get("usage") or {}, raw

    async def after_call(self) -> dict:
        proc = await asyncio.create_subprocess_exec(
            *self.binary, "usage", "--json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await proc.communicate()
        try:
            groups = json.loads(out)["command"]["data"]["groups"]
        except (ValueError, KeyError):
            return {"quota_after": {"error": "unparseable agy usage output"}}
        snap: dict = {"time": time.time()}
        for g in groups:
            for b in g.get("buckets", []):
                snap[b["id"]] = {"remaining_fraction": b.get("remaining_fraction"),
                                 "reset_time": b.get("reset_time")}
        return {"quota_after": snap}

    def should_retry(self, ex: Exception) -> bool:
        msg = str(ex).lower()
        if "quota" in msg or "prepaid" in msg or "auth" in msg:
            return False
        return isinstance(ex, TimeoutError)
```

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m unittest tests.test_cli_providers -v`
Expected: PASS

- [ ] **Step 5: End-to-end with the fake CLI (no quota)**

```bash
.venv/bin/inspect eval inspect_task.py --model agy/gemini-4-neon-high \
  -M binary="$(.venv/bin/python -c 'import sys;print(sys.executable)') tests/fixtures/fake_cli.py" \
  -T dataset_path=data/selective_v1_nci.csv --limit 2 --log-dir $TMPDIR/agy-fake/ --display plain
```

Expected: 2 samples, `valid_codes 1.000`, log header model `agy/gemini-4-neon-high`. If `-M binary=` with a space is split wrongly, pass a path to a two-line shell wrapper instead and note it in the provider docstring.

- [ ] **Step 6: Real check against the Dec 3 smoke test**

```bash
.venv/bin/inspect eval inspect_task.py --model agy/gemini-4-neon-high \
  -T dataset_path=data/nci_sample_v31_seed42.csv --sample-shuffle 42 --limit 3 \
  --max-connections 3 --log-dir logs/YYYY-MM-DD_nci-3_gemini-4-neon-high-agy_provider-check/
```

Expected: the same 3 sample ids as the first 3 of `logs/2026-12-03_nci-100_gemini-4-neon-high-agy_smoke-quota/`; valid codes; `ModelEvent.call.response.quota_after` present. Append the manifest row with `scripts/append_manifest.py` once Task 5 exists, or by hand before.

- [ ] **Step 7: Commit**

```bash
git add grant_grading/providers/agy.py tests/test_cli_providers.py
git commit -m "grade: agy model provider with per-call quota snapshot"
```

---

### Task 4: `codex` provider

**Files:**
- Modify: `grant_grading/providers/codex.py`
- Create: `tests/fixtures/codex_exec_sample.jsonl` (captured real output)
- Test: `tests/test_cli_providers.py`

- [ ] **Step 1: Capture one real `codex exec --json` transcript as the fixture (uses one Codex call)**

```bash
C=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
W=$(mktemp -d); cd $W
$C exec --ephemeral --skip-git-repo-check --ignore-user-config --ignore-rules \
  -s read-only -m gpt-6-astra -c model_reasoning_effort=high --json \
  -o $W/last.txt 'Reply with the JSON {"ok": true} and nothing else.' \
  > ~/Documents/Coding/Cloud/nih-biomarker-funding/tests/fixtures/codex_exec_sample.jsonl
cat $W/last.txt
```

Expected: `last.txt` holds `{"ok": true}`; the `.jsonl` has one event per line. Open it and note (a) the event type that carries token usage and its field names, (b) whether any config key replaces base instructions (`codex exec --help`, `codex --help`, docs in the ChatGPT.app bundle). Write both findings as a comment at the top of `codex.py`.

- [ ] **Step 2: Write the failing test using the captured fixture**

```python
# append to tests/test_cli_providers.py
from grant_grading.providers.codex import CodexAPI

FIXTURE = Path(__file__).parent / "fixtures" / "codex_exec_sample.jsonl"


class TestCodex(unittest.TestCase):
    def test_argv(self):
        api = CodexAPI("gpt-6-astra", binary=["codex"])
        argv = api.build_argv("P", GenerateConfig(reasoning_effort="high"))
        for flag in ["exec", "--ephemeral", "--skip-git-repo-check", "--json", "--ignore-user-config"]:
            self.assertIn(flag, argv)
        self.assertIn("model_reasoning_effort=high", argv)
        self.assertEqual(argv[-1], "P")

    def test_parse_fixture_has_usage(self):
        text, usage, raw = CodexAPI("gpt-6-astra", binary=["codex"]).parse_output(FIXTURE.read_bytes())
        self.assertIn("ok", text)
        self.assertGreater(usage["input_tokens"], 0)
```

- [ ] **Step 3: Run to see it fail**

Run: `.venv/bin/python -m unittest tests.test_cli_providers.TestCodex -v`
Expected: FAIL (`NotImplementedError`)

- [ ] **Step 4: Implement, using the event names found in Step 1**

```python
# grant_grading/providers/codex.py
"""Codex CLI provider: `--model codex/<model> --reasoning-effort <level>`.

Findings from tests/fixtures/codex_exec_sample.jsonl (fill in at Step 1):
  usage event type: <type>; fields: <names>
  base-instructions override: <key or "none found">
"""

import json

from inspect_ai.model import GenerateConfig, modelapi

from grant_grading.providers.cli_base import CLIModelAPI

CODEX_APP_BINARY = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"

# Event and field names come from the captured fixture (Step 1). Update both
# constants together if a Codex release changes them.
USAGE_EVENT = "turn.completed"
FINAL_MESSAGE_EVENT = "item.completed"


@modelapi(name="codex")
def codex():
    return CodexAPI


class CodexAPI(CLIModelAPI):
    def default_binary(self) -> list[str]:
        return [CODEX_APP_BINARY]

    def build_argv(self, prompt: str, config: GenerateConfig) -> list[str]:
        argv = [
            *self.binary, "exec", "--ephemeral", "--skip-git-repo-check",
            "--ignore-user-config", "--ignore-rules", "-s", "read-only",
            "-m", self.model_name, "--json",
        ]
        if config.reasoning_effort:
            argv += ["-c", f"model_reasoning_effort={config.reasoning_effort}"]
        return [*argv, prompt]

    def parse_output(self, stdout: bytes) -> tuple[str, dict, dict]:
        text, usage, events = "", {}, []
        for line in stdout.decode("utf-8", "replace").splitlines():
            if not line.strip():
                continue
            ev = json.loads(line)
            events.append(ev.get("type"))
            if ev.get("type") == FINAL_MESSAGE_EVENT:
                item = ev.get("item") or {}
                if item.get("type") == "agent_message":
                    text = item.get("text", text)
            if ev.get("type") == USAGE_EVENT:
                u = ev.get("usage") or {}
                usage = {
                    "input_tokens": u.get("input_tokens", 0),
                    "output_tokens": u.get("output_tokens", 0),
                    "cache_read_tokens": u.get("cached_input_tokens"),
                    "thinking_tokens": u.get("reasoning_output_tokens"),
                    "total_tokens": u.get("input_tokens", 0) + u.get("output_tokens", 0),
                }
        return text, usage, {"event_types": events}

    def should_retry(self, ex: Exception) -> bool:
        msg = str(ex).lower()
        if "usage limit" in msg or "quota" in msg or "auth" in msg:
            return False
        return isinstance(ex, TimeoutError)
```

If Step 1 showed different event or field names, change `USAGE_EVENT`, `FINAL_MESSAGE_EVENT` and the `u.get(...)` keys to match the fixture, so the test passes against real output.

- [ ] **Step 5: Run the tests**

Run: `.venv/bin/python -m unittest tests.test_cli_providers -v`
Expected: PASS

- [ ] **Step 6: Real 3-grant check against the Nov 6 Codex pilot (uses 3 Codex calls)**

```bash
.venv/bin/inspect eval inspect_task.py --model codex/gpt-6-astra --reasoning-effort high \
  -T dataset_path=data/pilot_sample_12IC_tiered_seed42.csv --sample-shuffle 42 --limit 3 \
  --max-connections 3 --log-dir logs/YYYY-MM-DD_pilot-3_gpt-6-astra-codex_provider-check/
```

Expected: valid codes. The Nov 6 Codex run shuffled with its own seed-42 code, not Inspect's, so the sample ids may differ; record that in the manifest row rather than forcing a match.

- [ ] **Step 7: Commit**

```bash
git add grant_grading/providers/codex.py tests/fixtures/codex_exec_sample.jsonl tests/test_cli_providers.py
git commit -m "grade: codex model provider"
```

---

### Task 4b: Run budget guard (required before any subscription-CLI run)

**Rule:** a subscription-CLI run may not exceed the budget agreed for it before it starts (kept in local agent configuration, not in the repo), and never more than the quota left at the time.

**Design:**
- `grant_grading/budget.py`: a `RunBudget` with `max_weekly_fraction` and an optional `max_tokens` (input + output). Both CLI providers update it after each call. When either limit is reached, it raises a non-retryable `BudgetExceeded`, which stops the eval rather than failing one sample.
- **Quota reading:**
  - agy: from `agy usage --json`.
  - Codex: from the CLI's rate-limit report if it exposes one (capture it in Task 4 Step 1). If it does not, `max_tokens` is required, set from a calibration smoke run that records tokens per grant.
- **Pre-flight:** project the full run's tokens and quota from the calibration rate. Refuse to start if the projection exceeds the budget; print the projection for approval.
- **No unattended resume after a limit:** a usage-limit or quota error, or 5 timeouts in a row, ends the run. Schedulers must not retry in the next quota window without a fresh OK.
- Keep quota readings in local, gitignored run files, not in the manifest.

**Tests:** using the fake CLI, (1) the guard raises once the projected or used budget passes the cap; (2) `BudgetExceeded` is not retried; (3) the pre-flight refuses a run whose projection exceeds the cap.

### Task 5: `scripts/append_manifest.py`

**Files:**
- Create: `scripts/append_manifest.py`
- Test: `tests/test_run_scripts.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_run_scripts.py
import csv
import tempfile
import unittest
from pathlib import Path

from inspect_ai import Task, eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.scorer import match

from scripts.append_manifest import FIELDS, manifest_row


def tiny_log(tmp: str):
    task = Task(dataset=[Sample(input="hi", target="Default", id="1")], scorer=match())
    return inspect_eval(task, model="mockllm/model", log_dir=tmp, display="none")[0]


class TestAppendManifest(unittest.TestCase):
    def test_row_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = tiny_log(tmp)
            row = manifest_row(Path(log.location), reason="test", rubric_version="abc1234")
            self.assertEqual(list(row), FIELDS)
            self.assertEqual(row["model"], "mockllm/model")
            self.assertEqual(row["n_samples"], "1")
            self.assertEqual(row["status"], "complete")
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/python -m unittest tests.test_run_scripts -v`
Expected: FAIL (`ModuleNotFoundError: scripts.append_manifest`)

- [ ] **Step 3: Implement**

```python
# scripts/append_manifest.py
"""Append one logs/manifest.csv row for an .eval log (schema: Issue #41).

Usage:
    python3 scripts/append_manifest.py <log.eval> --reason "..." [--rubric-version <sha>]
"""

import argparse
import csv
import subprocess
import sys
from pathlib import Path

from inspect_ai.log import read_eval_log

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / "logs" / "manifest.csv"
FIELDS = ["run_id", "timestamp", "log_path", "status", "reason", "model",
          "rubric_version", "dataset", "n_samples", "temperature"]


def _rubric_commit() -> str:
    out = subprocess.run(["git", "log", "-1", "--format=%h", "--", "data/RUBRIC.md"],
                         cwd=REPO, capture_output=True, text=True)
    return out.stdout.strip()


def manifest_row(log_path: Path, reason: str, rubric_version: str | None = None) -> dict:
    log = read_eval_log(str(log_path), header_only=True)
    status = {"success": "complete"}.get(log.status, log.status)
    try:
        rel = str(log_path.resolve().relative_to(REPO))
    except ValueError:
        rel = str(log_path)
    temperature = log.plan.config.temperature if log.plan and log.plan.config else None
    return {
        "run_id": log.eval.run_id,
        "timestamp": log.eval.created[:19],
        "log_path": rel,
        "status": status,
        "reason": reason,
        "model": log.eval.model,
        "rubric_version": rubric_version or _rubric_commit(),
        "dataset": Path(log.eval.dataset.location or "").name,
        "n_samples": str(log.results.total_samples if log.results else 0),
        "temperature": "" if temperature is None else str(temperature),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("log")
    p.add_argument("--reason", required=True)
    p.add_argument("--rubric-version")
    a = p.parse_args()
    row = manifest_row(Path(a.log), a.reason, a.rubric_version)
    with MANIFEST.open("a", newline="") as f:
        csv.DictWriter(f, fieldnames=FIELDS).writerow(row)
    print(",".join(row[k] for k in FIELDS[:4]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run the test**

Run: `.venv/bin/python -m unittest tests.test_run_scripts -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add scripts/append_manifest.py tests/test_run_scripts.py
git commit -m "grade: append_manifest script replaces hand-written manifest rows"
```

---

### Task 6: `scripts/compare_runs.py`

**Files:**
- Create: `scripts/compare_runs.py`
- Test: `tests/test_run_scripts.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_run_scripts.py
from scripts.compare_runs import agreement


class TestCompare(unittest.TestCase):
    def test_agreement_counts_matched_ids(self):
        a = {"1": {"dim1_primary": "x"}, "2": {"dim1_primary": "y"}, "3": {"dim1_primary": "z"}}
        b = {"1": {"dim1_primary": "x"}, "2": {"dim1_primary": "q"}}
        self.assertEqual(agreement(a, b, "dim1_primary"), (1, 2))
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/python -m unittest tests.test_run_scripts.TestCompare -v`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: Implement**

```python
# scripts/compare_runs.py
"""Pairwise agreement between graded .eval logs, matched by sample id.

Usage:
    python3 scripts/compare_runs.py NAME=path/to/a.eval NAME=path/to/b.eval [...]
Prints, per dimension, agreements / matched grants for each pair, and the count
of Step 0 exit codes (not_applicable, disease_non_biomarker) per run.
"""

import itertools
import sys

from inspect_ai.log import read_eval_log

DIMS = ["dim1_primary", "dim2_primary", "dim3_code"]
EXIT_CODES = {"not_applicable", "disease_non_biomarker"}


def load_codes(path: str) -> dict[str, dict]:
    log = read_eval_log(path)
    out = {}
    for s in log.samples or []:
        score = (s.scores or {}).get("rubric_scorer")
        if score and score.metadata:
            out[str(s.id)] = score.metadata
    return out


def agreement(a: dict, b: dict, dim: str) -> tuple[int, int]:
    ids = [i for i in a if i in b]
    return sum(a[i].get(dim) == b[i].get(dim) for i in ids), len(ids)


def main(argv: list[str]) -> int:
    runs = dict(arg.split("=", 1) for arg in argv)
    codes = {name: load_codes(path) for name, path in runs.items()}
    for name, c in codes.items():
        n_exit = sum(m.get("dim1_primary") in EXIT_CODES for m in c.values())
        print(f"{name}: {len(c)} graded, {n_exit} Step 0 exit codes")
    for dim in DIMS:
        print(f"\n{dim}")
        for x, y in itertools.combinations(codes, 2):
            agree, n = agreement(codes[x], codes[y], dim)
            print(f"  {x} = {y}: {agree}/{n}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

- [ ] **Step 4: Run the tests, then on the Dec 3 logs**

Run: `.venv/bin/python -m unittest tests.test_run_scripts -v` → PASS

Then:
```bash
C=logs/2026-11-09_nci-3718-niehs-320_opus-sonnet-5.5_consolidated
.venv/bin/python scripts/compare_runs.py \
  opus=$C/2026-11-06T19-12-37-00-00_biomarker-grading_WMhKp7XSZB9fKqnTcSPDe7.eval \
  sonnet=$C/2026-11-06T19-12-43-00-00_biomarker-grading_KMNwUYE8RSF95zPrGkWTuP.eval \
  neon_high=$(ls logs/2026-12-03_nci-100_gemini-4-neon-high-agy_smoke-quota/*.eval)
```
Expected: dim1 `neon_high = opus: 81/100`, `neon_high = sonnet: 82/100`, `opus = sonnet: 80/100` (the Dec 3 inline numbers).

- [ ] **Step 5: Commit**

```bash
git add scripts/compare_runs.py tests/test_run_scripts.py
git commit -m "grade: compare_runs script for cross-run agreement"
```

---

### Task 7 (optional, only if a pi arm is requested): `pi` provider

Reference: `../rigorbench/scripts/run_pi_judge.sh` (`--system-prompt` replaces pi's coding prompt; `--model`, `--thinking`; read/write tools only) and `../rigorbench/scripts/PI_TOOL_SURFACE.md`. Same shape as Task 3, with `prompt_mode = "system prompt"`: the system message goes to `--system-prompt` and only the user message is the prompt. Before writing it, Manjari decides where pi is installed for this repo (it is not on PATH).

---

### Task 8: Retire the smoke-test task, update docs

**Files:**
- Delete: `inspect_agy_task.py`
- Modify: `.claude/skills/grading-run/SKILL.md`, `AGENTS.md`

- [ ] **Step 1: Delete `inspect_agy_task.py`.** Its three Dec 3 logs stay valid; their manifest rows already say which file produced them.

- [ ] **Step 2: Add to the grading-run skill**, under the run commands:

```markdown
### Choosing a provider
| Arm | `--model` | Billing | Prompt | Notes |
|---|---|---|---|---|
| Claude API | `anthropic/claude-opus-5-5` + `--reasoning-effort medium` | per token | system + user | always pass effort explicitly |
| Gemini API | `google/<model>` + `--reasoning-effort ...` | per token | system + user | |
| Antigravity | `agy/gemini-4-neon-high` | subscription quota | flattened, on top of Antigravity's agent prompt | effort is in the id; run outside the Claude Code sandbox |
| Codex | `codex/gpt-6-astra` + `--reasoning-effort high` | subscription | flattened | |

Subscription arms measure model + vendor harness; keep them out of pooled API-arm analyses unless the harness effect has been measured.

After every run: `python3 scripts/append_manifest.py <log.eval> --reason "..."`.
Compare runs: `python3 scripts/compare_runs.py name=<log.eval> ...`.
```

- [ ] **Step 3: AGENTS.md**: add `grant_grading/` and the two scripts to Key Files; add one line under Provider notes: "Subscription CLIs (agy, codex) are Inspect providers in `grant_grading/`; install once with `uv pip install --python .venv/bin/python --no-deps -e .`".

- [ ] **Step 4: Run all tests**

Run: `.venv/bin/python -m unittest tests.test_cli_providers tests.test_run_scripts tests.test_inspect_task -v`
Expected: PASS (except the known gitignored-CSV cases in worktrees)

- [ ] **Step 5: Commit and open a PR** (refactor → PR per AGENTS.md)

```bash
git rm inspect_agy_task.py
git add .claude/skills/grading-run/SKILL.md AGENTS.md
git commit -m "grade: retire inspect_agy_task.py; document provider arms"
```

---

## Out of scope

- Inspect Scout scanners over these logs (separate plan once Task 0 installs Scout).
- `inspect-flow` run configs: revisit if run matrices grow beyond a few `eval-set` commands.
- Any change to `data/RUBRIC.md`, `scripts/grader_prompt.py` or the scorer.
- The full 3,718-grant agy or codex runs: each needs its own go-ahead on quota and must pass the Task 4b budget pre-flight.
