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
