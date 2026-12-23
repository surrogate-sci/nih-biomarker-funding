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


class SurrogateKeywordGrantsTest(unittest.TestCase):
    def test_counts_unique_grants_per_year(self):
        import tempfile
        from pathlib import Path

        import pandas as pd

        rows = [
            # one grant, two records in 2020 (keyword field and phrase): counted once
            (1, 2020, "CA", "G1", "surrogate endpoint;biomarker", "", "T"),
            (2, 2020, "CA", "G1", "", "Uses a surrogate end point.", "T"),
            # explicit phrases: marker, biomarker (plural)
            (3, 2020, "CA", "G2", "biomarker", "a surrogate marker of response", "T"),
            (4, 2021, "CA", "G3", "", "", "Surrogate biomarkers for X"),
            # "surrogate" alone does not count
            (5, 2021, "CA", "G4", "biomarker", "a surrogate for disease", "T"),
        ]
        cols = ["APPLICATION_ID", "FY", "ADMINISTERING_IC", "SCREEN_UNIT_ID", "MATCHED_TERMS",
                "ABSTRACT_TEXT", "PROJECT_TITLE"]
        df = pd.DataFrame(rows, columns=cols).assign(
            SCREEN_ABSTRACT=True, TOTAL_COST=100.0, TOTAL_COST_SUB_PROJECT=None,
            IS_SUBPROJECT=False, OWN_UNIT=False, PARENT_APPLICATION_IDS=None,
        )
        with tempfile.TemporaryDirectory() as d:
            df.to_csv(Path(d) / "c.csv", index=False)
            out = ut.surrogate_keyword_grants(Path(d), "c.csv").set_index("FY")
        self.assertEqual(out.loc[2020, "grants"], 2)
        self.assertEqual(out.loc[2021, "grants"], 1)
        self.assertEqual(out.loc[2004, "grants"], 0)
        self.assertTrue(out.loc[2013, "gap_year"])
        self.assertFalse(out.loc[2020, "gap_year"])
        self.assertEqual(out.attrs["grants_ever"], 3)
        # dollars: every matching record's cost (G1 has two award records in 2020)
        self.assertEqual(out.loc[2020, "dollars"], 300.0)
        self.assertEqual(out.loc[2021, "dollars"], 100.0)
