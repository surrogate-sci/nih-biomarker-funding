"""unit_sample_tables.unit_dollars: sub-project costs move to their own units."""

import pandas as pd

from scripts.unit_sample_tables import unit_dollars
import unittest

from scripts import unit_sample_tables as ut


def test_unit_dollars_moves_own_unit_subproject_cost_off_the_parent():
    c = pd.DataFrame(
        {
            "APPLICATION_ID": [1, 2, 3, 4],
            "TOTAL_COST": [100.0, None, None, None],
            "TOTAL_COST_SUB_PROJECT": [None, 30.0, 20.0, 5.0],
            "IS_SUBPROJECT": [False, True, True, True],
            "OWN_UNIT": [False, True, False, True],
            "PARENT_APPLICATION_IDS": ["", "1", "1", "9"],
            "SCREEN_UNIT_ID": ["P", "P / 1", "P", "Q / 1"],
        }
    )
    d = unit_dollars(c)
    assert d["P"] == 70.0  # parent 100 minus own-unit sub 30; non-own sub 20 is inside the parent
    assert d["P / 1"] == 30.0
    assert d["Q / 1"] == 5.0  # parent not in corpus: keeps its own cost


class RatioIVWTest(unittest.TestCase):
    def test_ratio_share_and_ivw(self):
        rec = pd.DataFrame(
            {
                "ic": ["CA"] * 4,
                "unit_id": ["a", "b", "c", "c"],
                "counted": [True] * 4,
                "dollars": [10.0, 30.0, 20.0, 40.0],
                "step0": [ut.br.BIOMARKER, "not_applicable", ut.br.BIOMARKER, ut.br.BIOMARKER],
            }
        )
        r = ut.ratio_share(rec).iloc[0]
        self.assertEqual(r["n"], 3)  # grant c's two records are one cluster
        self.assertAlmostEqual(r["share"], 70 / 100)
        resid = [10 - 0.7 * 10, 0 - 0.7 * 30, 60 - 0.7 * 60]
        self.assertAlmostEqual(r["var"], 3 / 2 * sum(e**2 for e in resid) / 100**2)
        a = pd.DataFrame({"ic": ["CA", "ES"], "share": [0.6, 0.5], "var": [0.01, 0.02], "n": [5, 5]})
        b = pd.DataFrame({"ic": ["CA"], "share": [0.4], "var": [0.03], "n": [5]})
        c = ut.ivw_combine({"luna": a, "astra": b}).set_index("ic")
        self.assertAlmostEqual(c.loc["CA", "share"], (0.6 / 0.01 + 0.4 / 0.03) / (1 / 0.01 + 1 / 0.03))
        self.assertAlmostEqual(c.loc["CA", "se"], (1 / 0.01 + 1 / 0.03) ** -0.5)
        self.assertAlmostEqual(c.loc["ES", "share"], 0.5)  # one run only
