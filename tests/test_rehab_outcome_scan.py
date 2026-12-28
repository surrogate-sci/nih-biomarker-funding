"""Tests for scripts/rehab_outcome_scan.py term matching (no data files)."""

import unittest

from scripts.rehab_outcome_scan import classify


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


if __name__ == "__main__":
    unittest.main()
