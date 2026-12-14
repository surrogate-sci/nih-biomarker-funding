"""Tests for scripts/import_cli_results.py using tiny fake run folders (no real data, no network).

Fixtures (tests/fixtures/cli_import/):
- run_a: untagged file names, prompt files present.
- run_b: no prompt files (uses run_a's); batches 0-1 untagged, batch 2 tagged.
- 111: valid in run_a.
- 222: run_a timeout -> run_b batch 0 invalid (untagged) -> batch 1 never launched
  ("Refusing to overwrite") -> batch 2 valid (tagged).
- 333: never valid: run_a invalid with a wrong recorded prompt hash -> run_b batch 2 timeout.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts import import_cli_results as icr

FIX = Path(__file__).parent / "fixtures" / "cli_import"


def load_runs(root: Path = FIX):
    return [
        icr.load_run(root / "run_a", None),
        icr.load_run(root / "run_b", root / "run_a"),
    ]


class TestHelpers(unittest.TestCase):
    def test_usage_mapping_excludes_cache_from_input(self):
        raw = {
            "input_tokens": 1000,
            "cached_input_tokens": 400,
            "cache_write_input_tokens": 0,
            "output_tokens": 50,
            "reasoning_output_tokens": 20,
        }
        self.assertEqual(
            icr.usage_fields(raw),
            {
                "input_tokens": 600,
                "output_tokens": 50,
                "total_tokens": 1050,
                "input_tokens_cache_read": 400,
                "input_tokens_cache_write": 0,
                "reasoning_tokens": 20,
            },
        )

    def test_file_resolution_and_selection(self):
        by_id = icr.collect(load_runs())
        namings = {a.key: a.naming for atts in by_id.values() for a in atts}
        self.assertEqual(namings["run_a:1"], "untagged")
        self.assertEqual(namings["run_b:1"], "untagged")  # batch 0, tag dropped
        self.assertEqual(
            namings["run_b:2"], "none"
        )  # never launched; must not claim batch 0 files
        self.assertEqual(namings["run_b:3"], "tagged")
        self.assertEqual(icr.choose(by_id["222"]).key, "run_b:3")
        self.assertEqual(icr.choose(by_id["333"]).key, "run_b:4")
        self.assertFalse(any(a.problems for atts in by_id.values() for a in atts))

    def test_codex_version_first_token(self):
        self.assertEqual(load_runs()[1].codex_version, "0.2.0-test")


class TestBuildAndVerify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from inspect_ai.log import read_eval_log

        cls.tmp = Path(tempfile.mkdtemp())
        out = cls.tmp / "out"
        rc = icr.main(
            [
                "--queue",
                str(FIX / "queue.jsonl"),
                "--run",
                str(FIX / "run_a"),
                "--run",
                str(FIX / "run_b"),
                "--prompt-dir",
                str(FIX / "run_a"),
                "--out-dir",
                str(out),
                "--path-root",
                str(FIX),
            ]
        )
        assert rc == 0
        cls.eval_path = next(out.glob("*.eval"))
        cls.report = json.loads((out / "import_provenance.json").read_text())
        cls.log = read_eval_log(cls.eval_path)
        cls.samples = {s.id: s for s in cls.log.samples}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_one_sample_per_grant_and_status(self):
        self.assertEqual(sorted(self.samples), ["111", "222", "333"])
        self.assertEqual(self.log.status, "success")
        self.assertEqual(self.log.eval.model, icr.DEFAULT_MODEL)
        self.assertFalse(any(s.scores for s in self.log.samples))

    def test_counts_and_reasons(self):
        c = self.report["counts"]
        self.assertEqual(
            (
                c["grants"],
                c["valid"],
                c["invalid"],
                c["attempts"],
                c["attempt_timeouts"],
            ),
            (3, 2, 1, 7, 2),
        )
        self.assertEqual(self.report["invalid_by_reason"], {"timeout": 1})
        self.assertEqual(
            self.report["prompt_hash_mismatches"],
            [{"application_id": "333", "attempt": "run_a:3"}],
        )

    def test_retry_sample_uses_valid_attempt(self):
        s = self.samples["222"]
        self.assertIsNone(s.error)
        self.assertEqual(s.metadata["selected_batch"], 2)
        self.assertEqual(s.metadata["codex_cli_version"], "0.2.0-test")
        self.assertEqual(len(s.metadata["attempts"]), 4)
        self.assertEqual(
            s.output.completion, (FIX / "run_b/grants/222.b2.json").read_text()
        )
        self.assertEqual(s.output.usage.input_tokens, 300)
        self.assertEqual(s.output.usage.input_tokens_cache_read, 800)
        self.assertTrue(s.metadata["prompt_hash_match"])
        self.assertEqual(s.messages[0].role, "user")
        self.assertTrue(s.input.startswith(icr.DEFAULT_PREFIX + "Fake rubric"))

    def test_never_valid_is_error_sample(self):
        s = self.samples["333"]
        self.assertIsNotNone(s.error)
        self.assertEqual(s.output.completion, "")
        self.assertIsNone(s.output.usage)
        self.assertEqual(s.metadata["runner_error"], icr.TIMEOUT_ERROR)
        info = {e.source for e in s.events if e.event == "info"}
        self.assertTrue({"codex_cli_raw_events", "codex_cli_stderr"} <= info)

    def test_verify_passes(self):
        report = icr.verify(
            self.eval_path, FIX / "queue.jsonl", load_runs(), icr.DEFAULT_PREFIX
        )
        self.assertTrue(report["ok"], report["failures"])
        self.assertEqual(report["counts"]["samples"], 3)

    def test_verify_detects_changed_source(self):
        copy = self.tmp / "fix_copy"
        shutil.copytree(FIX, copy)
        (copy / "run_b/grants/222.b2.json").write_text('{"tampered": true}')
        report = icr.verify(
            self.eval_path, copy / "queue.jsonl", load_runs(copy), icr.DEFAULT_PREFIX
        )
        self.assertFalse(report["ok"])
        self.assertTrue(any("222" in f for f in report["failures"]))

    def test_rejects_selected_attempt_with_stale_response_file(self):
        # Swap the earlier attempt's response into the retry's file BEFORE import:
        # every value still matches its own source file, but the retry's events
        # record a different final agent message.
        copy = self.tmp / "stale_response"
        shutil.copytree(FIX, copy)
        stale = (copy / "run_b/grants/222.json").read_text()
        (copy / "run_b/grants/222.b2.json").write_text(stale)
        out = copy / "out"
        rc = icr.main(
            [
                "--queue",
                str(copy / "queue.jsonl"),
                "--run",
                str(copy / "run_a"),
                "--run",
                str(copy / "run_b"),
                "--prompt-dir",
                str(copy / "run_a"),
                "--out-dir",
                str(out),
                "--path-root",
                str(copy),
            ]
        )
        self.assertEqual(rc, 1)
        report = json.loads((out / "import_provenance.json").read_text())
        self.assertEqual(report["status"], "error")
        self.assertEqual(
            [r["attempt"] for r in report["rejected_selected_attempts"]], ["run_b:3"]
        )
        self.assertIn("run_b:3", [p["attempt"] for p in report["attempt_problems"]])
        from inspect_ai.log import read_eval_log

        eval_path = next(out.glob("*.eval"))
        s = {x.id: x for x in read_eval_log(eval_path).samples}["222"]
        self.assertIsNotNone(s.error)
        self.assertIn(icr.RESPONSE_MISMATCH, s.error.message)
        self.assertEqual(s.output.completion, "")
        self.assertNotIn(stale, [m.text for m in s.messages])
        self.assertEqual(len(s.metadata["attempts"]), 4)  # superseded attempts kept

        report = icr.verify(
            eval_path, copy / "queue.jsonl", load_runs(copy), icr.DEFAULT_PREFIX
        )
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("222" in f and icr.RESPONSE_MISMATCH in f for f in report["failures"]),
            report["failures"],
        )

    def test_verify_rejects_log_that_kept_stale_response(self):
        # A log built from clean sources, verified after the retry's response file
        # is replaced by the earlier attempt's: must fail on the agent-message check.
        copy = self.tmp / "stale_verify"
        shutil.copytree(FIX, copy)
        (copy / "run_b/grants/222.b2.json").write_text(
            (copy / "run_b/grants/222.json").read_text()
        )
        report = icr.verify(
            self.eval_path, copy / "queue.jsonl", load_runs(copy), icr.DEFAULT_PREFIX
        )
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("222" in f and icr.RESPONSE_MISMATCH in f for f in report["failures"]),
            report["failures"],
        )

    def test_refuses_existing_output_folder(self):
        with self.assertRaises(SystemExit):
            icr.main(
                [
                    "--queue",
                    str(FIX / "queue.jsonl"),
                    "--run",
                    str(FIX / "run_a"),
                    "--out-dir",
                    str(self.eval_path.parent),
                ]
            )


if __name__ == "__main__":
    unittest.main()
