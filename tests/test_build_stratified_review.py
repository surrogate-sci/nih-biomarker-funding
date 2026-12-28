"""Tests for scripts/build_stratified_review.py (no model calls, no .eval files)."""

import unittest

from scripts.build_stratified_review import (
    CO_CODES,
    SURROGACY_CODES,
    build_html,
    stratified_sample,
    stratum_counts,
    strata_keys,
)


def g(p, s=None):
    return {"dim1_primary": p, "dim1_secondary": s}


class StrataKeysTest(unittest.TestCase):
    def k(self, old, new):
        return strata_keys(old, new, SURROGACY_CODES, CO_CODES)

    def test_surrogacy_with_co_secondary(self):
        self.assertEqual(
            self.k(
                g("efficacy_biomarker"), g("surrogate_candidate", "efficacy_biomarker")
            ),
            ("surrogate_candidate + efficacy_biomarker", "efficacy_biomarker"),
        )

    def test_surrogacy_without_secondary(self):
        self.assertEqual(
            self.k(g("diagnostic"), g("surrogate_intermediate"))[0],
            "surrogate_intermediate + none",
        )

    def test_surrogacy_with_other_secondary_is_outside(self):
        self.assertIsNone(self.k(g("x"), g("surrogate_candidate", "safety"))[0])

    def test_co_use_only(self):
        self.assertEqual(
            self.k(g("monitoring"), g("monitoring", "diagnostic"))[0], "monitoring only"
        )

    def test_old_outside_strata(self):
        self.assertEqual(
            self.k(g("safety"), g("diagnostic")), ("diagnostic only", None)
        )


class SampleTest(unittest.TestCase):
    def setUp(self):
        self.keys = {}
        n = 0
        for nk, ok, count in [
            ("surrogate_candidate + efficacy_biomarker", "efficacy_biomarker", 10),
            ("surrogate_endpoint + pharmacodynamic", "surrogate_endpoint", 2),
            ("diagnostic only", "diagnostic", 8),
            (None, "monitoring", 6),
        ]:
            for _ in range(count):
                self.keys[f"id{n:03d}"] = (nk, ok)
                n += 1

    def test_caps_and_small_strata_and_old_topup(self):
        sel = stratified_sample(self.keys, k=3, seed=1)
        c = stratum_counts(self.keys, sel)
        self.assertEqual(
            c["new"]["surrogate_candidate + efficacy_biomarker"]["sampled"], 3
        )
        self.assertEqual(c["new"]["surrogate_endpoint + pharmacodynamic"]["sampled"], 2)
        self.assertEqual(c["new"]["diagnostic only"]["sampled"], 3)
        # old-only stratum is topped up from grants outside the new strata
        self.assertEqual(c["old"]["monitoring"]["sampled"], 3)
        self.assertEqual(len(sel), len(set(sel)))

    def test_deterministic(self):
        self.assertEqual(
            stratified_sample(self.keys, 3, 7), stratified_sample(self.keys, 3, 7)
        )


class HtmlTest(unittest.TestCase):
    def test_script_breakout_escaped(self):
        rec = {
            "id": "1",
            "fy": "2020",
            "ic": "CA",
            "title": "</script><b>x",
            "abstract": "a",
            "old": g("diagnostic"),
            "new": g("diagnostic"),
        }
        page = build_html(
            [rec], {"d1": [], "d2": [], "d3": []}, "k", {"old": "o", "new": "n"}, "t"
        )
        self.assertNotIn("</script><b>", page)


if __name__ == "__main__":
    unittest.main()
