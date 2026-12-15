import math
import unittest

import numpy as np

from scripts import agreement as ag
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


class TestJaccard(unittest.TestCase):
    def test_sets(self):
        self.assertEqual(ag.jaccard({"a", "b"}, {"a", "b"}), 1.0)
        self.assertEqual(ag.jaccard(["a", "b"], ["b", "c"]), 1 / 3)
        self.assertEqual(ag.jaccard(["a"], ["b"]), 0.0)
        self.assertEqual(ag.jaccard(["a", "b"], ["a"]), 0.5)

    def test_order_and_repeats_do_not_matter(self):
        self.assertEqual(ag.jaccard(("a", "b"), ("b", "a", "a")), 1.0)

    def test_nulls_are_dropped(self):
        self.assertEqual(ag.jaccard(("a", None), ("a", "")), 1.0)
        self.assertEqual(ag.jaccard(("a", float("nan")), ("a", "b")), 0.5)

    def test_empty_sets(self):
        self.assertEqual(ag.jaccard([], []), 1.0)  # the same (no) codes
        self.assertEqual(ag.jaccard([None, ""], []), 1.0)
        self.assertEqual(ag.jaccard(["a"], [None]), 0.0)


class TestGorodkinRK(unittest.TestCase):
    def test_perfect_agreement_is_one(self):
        self.assertAlmostEqual(ag.gorodkin_rk(np.diag([5, 3, 2])), 1.0)

    def test_hand_computed(self):
        # n = 6, trace = 4, row = col = (3, 3):
        # (4*6 - 18) / sqrt((36 - 18) * (36 - 18)) = 6 / 18
        self.assertAlmostEqual(ag.gorodkin_rk([[2, 1], [1, 2]]), 1 / 3)
        # three codes: n = 9, trace = 8, row = (3, 3, 3), col = (4, 2, 3)
        # (8*9 - 27) / sqrt((81 - 27) * (81 - 29)) = 45 / sqrt(54 * 52)
        t = [[3, 0, 0], [1, 2, 0], [0, 0, 3]]
        self.assertAlmostEqual(ag.gorodkin_rk(t), 45 / math.sqrt(54 * 52))

    def test_two_codes_equals_the_phi_coefficient(self):
        t = np.array([[40, 10], [5, 45]])
        phi = (40 * 45 - 10 * 5) / math.sqrt(50 * 50 * 45 * 55)
        self.assertAlmostEqual(ag.gorodkin_rk(t), phi)

    def test_transpose_gives_the_same_value(self):
        t = np.array([[7, 2, 0], [1, 4, 3], [0, 0, 5]])
        self.assertAlmostEqual(ag.gorodkin_rk(t), ag.gorodkin_rk(t.T))

    def test_independence_is_zero_and_one_code_is_undefined(self):
        self.assertAlmostEqual(ag.gorodkin_rk(np.outer([2, 3], [4, 1])), 0.0)
        self.assertTrue(math.isnan(ag.gorodkin_rk([[5, 0], [0, 0]])))
        self.assertTrue(math.isnan(ag.gorodkin_rk(np.zeros((2, 2)))))


class TestClusterBootstrap(unittest.TestCase):
    MEAN = {"mean": lambda v: v[0] / v[1]}

    def test_resamples_grants_not_pairs(self):
        # grant A: 10 pairs with Jaccard 1; grant B: 1 pair with Jaccard 0.
        # Drawing 2 grants gives AA, AB or BB, so a replicate's mean can only
        # be 1, 10/11 or 0. Resampling the 11 pairs would give other values.
        x = np.array([[10.0, 10.0], [0.0, 1.0]])
        seen = set()
        ag.cluster_bootstrap(
            x,
            {"mean": lambda v: seen.add(round(v[0] / v[1], 9)) or v[0] / v[1]},
            n_boot=200,
        )
        self.assertEqual(seen, {0.0, round(10 / 11, 9), 1.0})

    def test_one_grant_gives_no_spread(self):
        r = ag.cluster_bootstrap(np.array([[3.0, 4.0]]), self.MEAN, n_boot=50)["mean"]
        self.assertEqual((r["estimate"], r["lo"], r["hi"]), (0.75, 0.75, 0.75))

    def test_fixed_seed_and_undefined_replicates(self):
        x = np.array([[1.0, 1.0], [0.0, 1.0], [2.0, 3.0], [0.0, 0.0]])
        a = ag.cluster_bootstrap(x, self.MEAN, n_boot=300, seed=7)["mean"]
        b = ag.cluster_bootstrap(x, self.MEAN, n_boot=300, seed=7)["mean"]
        self.assertEqual(a, b)
        self.assertAlmostEqual(a["estimate"], 3 / 5)
        self.assertLessEqual(a["lo"], a["hi"])
        # one grant has no pairs: a quarter of the replicates draw it twice
        nan = {"mean": lambda v: v[0] / v[1] if v[1] else math.nan}
        r = ag.cluster_bootstrap(x[[0, 3]], nan, n_boot=300, seed=7)["mean"]
        self.assertTrue(0.1 < r["undefined_share"] < 0.4)
        self.assertEqual((r["lo"], r["hi"]), (1.0, 1.0))


if __name__ == "__main__":
    unittest.main()
