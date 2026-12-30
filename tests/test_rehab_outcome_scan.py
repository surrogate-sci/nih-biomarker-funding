"""Tests for scripts/rehab_outcome_scan.py term matching (no data files)."""

import csv
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.rehab_outcome_scan import classify, screen_queue


class ClassifyTest(unittest.TestCase):
    def test_qualifies_with_all_three(self):
        c = classify(
            "Robot-assisted rehabilitation after stroke; outcomes are the Fugl-Meyer "
            "and gait speed, with biomarkers of motor recovery."
        )
        self.assertIsNotNone(c)
        self.assertIn("fugl-meyer", c["outcome_impairment"])
        self.assertIn("gait speed", c["outcome_activity"])
        self.assertTrue(c["marker"])
        self.assertIn("biomarker/marker of or for recovery", c["phrases"])

    def test_needs_condition(self):
        self.assertIsNone(classify("Cardiac rehabilitation improves walking speed."))

    def test_needs_rehab(self):
        self.assertIsNone(
            classify("Stroke outcomes measured by the modified Rankin scale.")
        )

    def test_needs_outcome(self):
        self.assertIsNone(classify("Rehabilitation services for multiple sclerosis."))

    def test_no_marker(self):
        c = classify(
            "Physical therapy for Parkinson's disease using the Berg Balance Scale."
        )
        self.assertIsNotNone(c)
        self.assertFalse(c["marker"])

    def test_mrs_abbreviation_not_matched(self):
        # MRS is also magnetic resonance spectroscopy; only "modified Rankin" counts
        self.assertIsNone(classify("Rehabilitation after stroke assessed with MRS."))

    def test_walk_test_variants(self):
        for t in ("10-meter walk test", "6-minute walk", "six minute walk"):
            c = classify(f"Gait training after spinal cord injury; {t}.")
            self.assertTrue(c and c["outcome_activity"], t)


class ScreenQueueTest(unittest.TestCase):
    def test_latest_record_per_outside_pool_project(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cols = [
                "application_id",
                "fy",
                "ic",
                "core_project_num",
                "title",
                "has_abstract",
                "in_pool",
            ]
            recs = [
                ["1", "2019", "HD", "R01X", "old", "True", "False"],
                ["2", "2021", "HD", "R01X", "new", "True", "False"],
                ["3", "2021", "NS", "R01Y", "in pool", "True", "True"],
                ["4", "2021", "NS", "R01Z", "no abstract", "False", "False"],
            ]
            with open(d / "r.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(recs)
            for y, rows in ((2019, [("1", "a1")]), (2021, [("2", "a2"), ("3", "a3")])):
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["APPLICATION_ID", "ABSTRACT_TEXT"])
                w.writerows(rows)
                with zipfile.ZipFile(d / f"RePORTER_PRJABS_C_FY{y}.zip", "w") as z:
                    z.writestr("x.csv", buf.getvalue())
            q = screen_queue(d / "r.csv", d)
            self.assertEqual(
                [(r["application_id"], r["abstract"]) for r in q], [("2", "a2")]
            )
            self.assertEqual(q[0]["unit_id"], "R01X")


if __name__ == "__main__":
    unittest.main()
