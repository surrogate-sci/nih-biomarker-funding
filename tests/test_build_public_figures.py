"""Public figures draw rubric categories one by one, never merged."""

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from scripts import biomarker_report as br
from scripts import build_public_figures as bp


def _grants(order):
    designs = order[2]
    rows = []
    for i, inst in enumerate(["CA", "HL", "AG"]):
        for j, d in enumerate(designs[: 4 + 2 * i]):  # not every design in every institute
            rows.append(
                {
                    "unit": f"{inst}{j}",
                    "institute": inst,
                    "weight": 1.0 + j,
                    "dim2_primary": d,
                    "dim1_primary": "diagnostic" if j % 2 else "prognostic_risk",
                }
            )
    return pd.DataFrame(rows)


class TestDesignsAreNeverMerged(unittest.TestCase):
    def setUp(self):
        self.order = br.rubric_order()
        self._out = bp.OUT
        self.tmp = tempfile.TemporaryDirectory()
        bp.OUT = Path(self.tmp.name)

    def tearDown(self):
        bp.OUT = self._out
        self.tmp.cleanup()

    def test_design_figure_has_one_panel_per_rubric_design(self):
        designs = self.order[2]
        self.assertEqual(len(designs), 10)
        f = bp.by_institute_panels(
            _grants(self.order),
            {"CA": "Cancer", "HL": "Heart/Lung/Blood", "AG": "Aging"},
            "dim2_primary",
            designs,
            "7_design_by_institute",
            "Research design, by institute",
            "research design",
            rank=False,
            ncols=5,
            show_n=True,
        )
        # all ten, in RUBRIC.md order, none left out, none standing for a group
        self.assertEqual(f["panels"], [br.label(d) for d in designs])
        self.assertEqual(f["left_out"], [])
        self.assertEqual(list(dict.fromkeys(f["data"]["dim2_primary"])), designs)
        self.assertNotIn("Experimental", f["panels"])
        self.assertNotIn("Observational", f["panels"])
        self.assertTrue((bp.OUT / "7_design_by_institute.png").exists())

    def test_small_categories_are_named_when_left_out(self):
        g = _grants(self.order)
        f = bp.by_institute_panels(
            g, {"CA": "Cancer", "HL": "Heart", "AG": "Aging"}, "dim2_primary",
            self.order[2], "x", "t", "research design", min_share=0.05,
        )
        self.assertEqual(
            set(f["panels"]) | set(f["left_out"]), {br.label(d) for d in self.order[2]}
        )

    def test_design_within_use_has_one_panel_per_design(self):
        g = _grants(self.order)
        g.loc[g.index[:3], "dim1_primary"] = "surrogate_endpoint"
        f = bp.by_institute_panels(
            g,
            {c: br.label(c) for c in ("diagnostic", "prognostic_risk", "surrogate_endpoint")},
            "dim2_primary",
            self.order[2],
            "2_intended_use_by_design",
            "t",
            "research design",
            rank=False,
            ncols=5,
            show_n=True,
            row_col="dim1_primary",
            pooled_label="All intended uses",
            row_n=True,
            keep=br.ALWAYS_SHOWN,
        )
        self.assertEqual(f["panels"], [br.label(d) for d in self.order[2]])
        # fewer than MIN_DENOM graded: no shares, except the use that is always shown
        self.assertEqual(set(f["rows_not_shown"]), {br.label("diagnostic"), br.label("prognostic_risk")})
        shown = f["data"][f["data"]["dim1_primary"] == "surrogate_endpoint"]
        self.assertAlmostEqual(shown["share"].sum(), 1.0)

    def test_no_plain_name_stands_for_a_group(self):
        uses = set(br.dim1_use_codes(self.order))
        self.assertLessEqual(set(bp.PLAIN_USE), uses)  # one rubric category each
        self.assertFalse([k for k in bp.PLAIN_USE if k.endswith("*")])
        names = list(bp.PLAIN_USE.values())
        self.assertEqual(len(names), len(set(names)))
        for gone in ("Prognosis", "Predicting treatment response", "Stratification", "Quantitative methods"):
            self.assertNotIn(gone, names)

    def test_design_figures_are_not_stacked_bars_of_merged_designs(self):
        src = Path(bp.__file__).read_text()
        self.assertNotIn("code_families", src)
        self.assertNotIn("_family", src)


if __name__ == "__main__":
    unittest.main()
