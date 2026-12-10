import math
import unittest

from scripts.agreement import (
    bootstrap_ci,
    cohen_kappa,
    kappa_max,
    krippendorff_alpha_nominal,
    per_code,
    stuart_maxwell,
)


def _expand(table, cats):
    """Rater label lists from a square count table."""
    a, b = [], []
    for i, ci in enumerate(cats):
        for j, cj in enumerate(cats):
            a += [ci] * table[i][j]
            b += [cj] * table[i][j]
    return a, b


# Hand-computed 3x3 example:
# po = 0.70, pe = 0.34  -> kappa = 0.36 / 0.66
T3 = [[25, 5, 0], [5, 25, 10], [0, 10, 20]]
CATS3 = ["x", "y", "z"]


class TestKappa(unittest.TestCase):
    def test_known_value(self):
        a, b = _expand(T3, CATS3)
        po = 70 / 100
        pe = (30 * 30 + 40 * 40 + 30 * 30) / 100**2
        self.assertAlmostEqual(cohen_kappa(a, b), (po - pe) / (1 - pe))

    def test_perfect_and_constant(self):
        self.assertAlmostEqual(cohen_kappa(list("abca"), list("abca")), 1.0)
        self.assertTrue(math.isnan(cohen_kappa(list("aaaa"), list("aaaa"))))

    def test_kappa_max_is_one_with_equal_marginals(self):
        a, b = _expand(T3, CATS3)  # symmetric table -> equal marginals
        self.assertAlmostEqual(kappa_max(a, b), 1.0)

    def test_kappa_max_below_one_with_unequal_marginals(self):
        a, b = list("aaab"), list("abbb")
        self.assertLess(kappa_max(a, b), 1.0)
        self.assertLessEqual(cohen_kappa(a, b), kappa_max(a, b))

    def test_alpha_equals_kappa_when_marginals_equal_large_n(self):
        a, b = _expand([[r * 50 for r in row] for row in T3], CATS3)
        self.assertAlmostEqual(krippendorff_alpha_nominal(a, b), cohen_kappa(a, b), 3)

    def test_per_code_binary_kappa_and_positive_agreement(self):
        a, b = _expand(T3, CATS3)
        x = next(r for r in per_code(a, b) if r["code"] == "x")
        self.assertEqual((x["n_rater_a"], x["n_rater_b"], x["n_both"]), (30, 30, 25))
        self.assertAlmostEqual(x["positive_agreement"], 50 / 60)
        ind_a = [v == "x" for v in a]
        ind_b = [v == "x" for v in b]
        self.assertAlmostEqual(x["kappa"], cohen_kappa(ind_a, ind_b))

    def test_stuart_maxwell_zero_for_symmetric_table(self):
        a, b = _expand(T3, CATS3)
        r = stuart_maxwell(a, b)
        self.assertAlmostEqual(r["statistic"], 0.0)
        self.assertEqual(r["df"], 2)

    def test_stuart_maxwell_detects_shift(self):
        a, b = _expand([[30, 20, 0], [0, 30, 0], [0, 0, 20]], CATS3)
        self.assertLess(stuart_maxwell(a, b)["p_value"], 0.001)

    def test_bootstrap_deterministic_and_brackets_estimate(self):
        a, b = _expand(T3, CATS3)
        s = ["g1"] * 50 + ["g2"] * 50
        r1 = bootstrap_ci(a, b, cohen_kappa, strata=s, n_boot=300, seed=1)
        r2 = bootstrap_ci(a, b, cohen_kappa, strata=s, n_boot=300, seed=1)
        self.assertEqual(r1, r2)
        self.assertLess(r1["lo"], r1["estimate"])
        self.assertGreater(r1["hi"], r1["estimate"])


if __name__ == "__main__":
    unittest.main()
