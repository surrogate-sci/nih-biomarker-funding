import unittest
from types import SimpleNamespace as NS

from scripts.eval_grades import row_from_sample


def _sample(value, stop="end_turn", smd=None, scored=True):
    score = NS(value=value, metadata=smd or {})
    return NS(
        id=123,
        metadata={"ic": "AI", "fy": "2022"},
        scores={"rubric_scorer": score} if scored else None,
        output=NS(stop_reason=stop),
    )


CODES = {
    "dim1_primary": "diagnostic",
    "dim1_secondary": None,
    "dim2_primary": "observational_cohort",
    "dim2_secondary": None,
    "dim3_code": "correlational",
}


class TestRowFromSample(unittest.TestCase):
    def test_valid_keeps_codes_and_blanks_nulls(self):
        r = row_from_sample(
            _sample({"valid_json": 1.0, "valid_codes": 1.0}, smd=CODES), "opus"
        )
        self.assertEqual(r["status"], "valid")
        self.assertEqual(r["sample_id"], "123")
        self.assertEqual((r["ic"], r["fy"]), ("AI", "2022"))
        self.assertEqual(r["dim1_primary"], "diagnostic")
        self.assertEqual(r["dim1_secondary"], "")

    def test_refusal(self):
        r = row_from_sample(
            _sample({"valid_json": 0.0, "valid_codes": 0.0}, stop="content_filter"),
            "opus",
        )
        self.assertEqual(r["status"], "refused")
        self.assertEqual(r["dim1_primary"], "")

    def test_unparseable_and_invalid_codes(self):
        self.assertEqual(
            row_from_sample(_sample({"valid_json": 0.0, "valid_codes": 0.0}), "x")[
                "status"
            ],
            "unparseable",
        )
        self.assertEqual(
            row_from_sample(
                _sample({"valid_json": 1.0, "valid_codes": 0.0}, smd=CODES), "x"
            )["status"],
            "invalid_codes",
        )

    def test_unscored(self):
        self.assertEqual(
            row_from_sample(_sample(None, scored=False), "x")["status"], "unscored"
        )


if __name__ == "__main__":
    unittest.main()


class TestJsonl(unittest.TestCase):
    def _rec(self, **kw):
        rec = {
            "application_id": "42",
            "ic": "CA",
            "fy": "2020",
            "valid": True,
            "usage": {"input_tokens": 1},
            "grade": {
                "biomarker_use": {"primary": "diagnostic", "secondary": "null"},
                "research_design": {
                    "primary": "observational_cohort",
                    "secondary": None,
                },
                "evidence_strength": {"code": "correlational"},
            },
        }
        rec.update(kw)
        return rec

    def test_valid_row(self):
        from scripts.eval_grades import COLUMNS, row_from_jsonl

        r = row_from_jsonl(self._rec(), "pi", validate=lambda g: [])
        self.assertEqual(list(r), COLUMNS)  # no accounting fields carried over
        self.assertEqual(r["status"], "valid")
        self.assertEqual(r["dim1_primary"], "diagnostic")
        self.assertEqual(r["dim1_secondary"], "")  # quoted null -> blank
        self.assertEqual(r["dim3_code"], "correlational")

    def test_scorer_check_overrides_runner(self):
        from scripts.eval_grades import row_from_jsonl

        r = row_from_jsonl(self._rec(), "pi", validate=lambda g: ["dim2"])
        self.assertEqual(r["status"], "invalid_codes")
        self.assertEqual(r["dim1_primary"], "")

    def test_runner_errors(self):
        from scripts.eval_grades import row_from_jsonl

        v = lambda g: []  # noqa: E731
        t = row_from_jsonl(
            self._rec(valid=False, grade=None, error="deadline_or_300_second_timeout"),
            "x",
            v,
        )
        d = row_from_jsonl(
            self._rec(
                valid=False,
                grade=None,
                error="Non-Step-0 grant must have dimensions 2 and 3",
            ),
            "x",
            v,
        )
        o = row_from_jsonl(
            self._rec(valid=False, grade=None, error="Refusing to overwrite"), "x", v
        )
        self.assertEqual(
            (t["status"], d["status"], o["status"]),
            ("timeout", "invalid_codes", "runner_error"),
        )

    def test_real_validator_and_aliases(self):
        from scripts.eval_grades import row_from_jsonl

        rec = self._rec()
        rec["grade"]["research_design"]["primary"] = "observational_cross_sectional"
        r = row_from_jsonl(rec, "x")  # default: the Inspect scorer's check
        self.assertEqual(r["status"], "valid")
        self.assertEqual(r["dim2_primary"], "observational_crosssectional")
        self.assertEqual(
            rec["grade"]["research_design"]["primary"], "observational_cross_sectional"
        )

    def test_read_keeps_latest_valid_attempt(self):
        import json
        import tempfile
        from pathlib import Path

        from scripts.eval_grades import read_results_jsonl

        recs = [
            self._rec(valid=False, grade=None, error="timeout"),
            self._rec(),
            self._rec(valid=False, grade=None, error="timeout"),
            self._rec(application_id="7", valid=False, grade=None, error="timeout"),
            self._rec(application_id="7", valid=False, grade=None, error="other"),
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "results.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
            rows = {
                r["sample_id"]: r
                for r in read_results_jsonl(p, "x", validate=lambda g: [])
            }
        self.assertEqual(rows["42"]["status"], "valid")
        self.assertEqual(rows["7"]["status"], "runner_error")
