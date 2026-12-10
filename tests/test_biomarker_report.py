import os
import unittest
from pathlib import Path

import pandas as pd

os.chdir(Path(__file__).resolve().parent.parent)  # inspect_task reads data/RUBRIC.md

from scripts import biomarker_report as br  # noqa: E402
from scripts import grading_report as gr  # noqa: E402

NAMES = {"CA": "NCI", "EB": "NIBIB"}
COLORS = {"NCI": "#0072B2", "NIBIB": "#44AA99"}


def _category(cats):
    return "Clinical" if "Clinical" in str(cats) else "Research"


def _toy():
    """Two institutes, one year. CA: pool 8, 4 sampled. EB: pool 3, 3 sampled."""
    unified = pd.DataFrame(
        {
            "APPLICATION_ID": range(1, 13),
            "FY": 2020,
            "ADMINISTERING_IC": ["CA"] * 9 + ["EB"] * 3,
            "ACTIVITY": ["R01"] * 7 + ["P30", "P30"] + ["R01"] * 3,
            # app 8: P30 with a clinical tag (kept); app 9: P30 without (dropped)
            "NIH_SPENDING_CATS": ["Clinical Research"] * 2
            + [""] * 5
            + ["Clinical Trials", "Cancer"]
            + [""] * 3,
            "TOTAL_COST_SUB_PROJECT": [None] * 3 + [500.0] + [None] * 8,
        }
    )
    sample = pd.DataFrame(
        {
            "APPLICATION_ID": ["1", "2", "3", "4", "10", "11", "12"],
            "FY": ["2020"] * 7,
            "ADMINISTERING_IC": ["CA"] * 4 + ["EB"] * 3,
            "TOTAL_COST": ["100", "300", "", "", "50", "50", ""],
            "HAS_ABSTRACT": ["True"] * 6 + ["False"],
        }
    )
    status = pd.DataFrame(
        {
            "APPLICATION_ID": sample["APPLICATION_ID"],
            "unusable": ["", "", "", "placeholder", "", "", "missing"],
        }
    )
    grades = pd.DataFrame(
        {
            "sample_id": ["1", "2", "3", "4", "10", "11"],
            "status": ["valid", "valid", "invalid_codes", "valid", "valid", "valid"],
            "dim1_primary": [
                "diagnostic",
                "not_applicable",
                "",
                "diagnostic",
                "monitoring",
                "diagnostic",
            ],
            "dim2_primary": [
                "observational_cohort",
                "",
                "",
                "experimental_rct",
                "experimental_rct",
                "experimental_rct",
            ],
            "dim3_code": [
                "correlational",
                "",
                "",
                "correlational",
                "experimental_weak",
                "correlational",
            ],
        }
    )
    return br.assemble_grants(sample, status, grades, unified, NAMES, _category)


class TestRubricOrder(unittest.TestCase):
    def test_same_codes_as_scorer_in_file_order(self):
        import inspect_task

        order = br.rubric_order()
        self.assertEqual(set(order[1]), inspect_task.VALID_DIM1)
        self.assertEqual(set(order[2]), inspect_task.VALID_DIM2)
        self.assertEqual(set(order[3]), inspect_task.VALID_DIM3)
        text = Path("data/RUBRIC.md").read_text()
        for codes in order.values():
            pos = [text.index(f"**`{c}`**") for c in codes]
            self.assertEqual(pos, sorted(pos))

    def test_use_codes_exclude_step0_exits(self):
        order = br.rubric_order()
        use = br.dim1_use_codes(order)
        self.assertEqual(len(use), len(order[1]) - 2)
        self.assertFalse(set(use) & set(gr.NULL_DIM23))


class TestSamplingDesign(unittest.TestCase):
    def test_pools_apply_p30_rule(self):
        g = _toy()
        pools = g.groupby("ic")["pool"].first().to_dict()
        self.assertEqual(pools, {"CA": 8, "EB": 3})

    def test_expected_cell_sizes(self):
        pools = pd.DataFrame(
            {
                "ic": ["CA", "CA", "HL", "HL", "EB", "EB"],
                "fy": [2020, 2021] * 3,
                "pool": [4000, 600, 15000, 10000, 1205, 30],
            }
        )
        e = br.expected_cell_sizes(pools).set_index(["ic", "fy"])
        self.assertEqual(e.loc[("CA", 2020), "expected"], 200)  # 5%
        self.assertEqual(e.loc[("CA", 2021), "expected"], 50)  # floor
        self.assertEqual(e.loc[("HL", 2020), "expected"], 1050)  # 7%, pool >= 20K
        self.assertEqual(
            e.loc[("EB", 2020), "expected"], 120
        )  # 10%, round half to even
        self.assertEqual(e.loc[("EB", 2021), "expected"], 30)  # capped at the pool

    def test_weights(self):
        g = _toy().set_index("app_id")
        # CA: grants 1 and 2 counted (3 invalid, 4 unusable abstract) -> 8 / 2
        self.assertEqual(g.loc["1", "weight"], 4.0)
        self.assertEqual(g.loc["3", "weight"], 0.0)
        self.assertEqual(g.loc["4", "weight"], 0.0)
        # EB: 10 and 11 counted (12 has no abstract) -> 3 / 2
        self.assertEqual(g.loc["10", "weight"], 1.5)
        self.assertAlmostEqual(g["weight"].sum(), 11.0)  # = sum of pools

    def test_sampler_rule_reproduces_the_pilot_sample(self):
        """N_h from the unified dataset must give the sample's cell sizes."""
        root = gr.data_root()
        sample_path = root / gr.SAMPLES["pilot_12ic"]["path"]
        unified_path = root / "data/nih_biomarker_unified_2004-2024.csv"
        if not (sample_path.exists() and unified_path.exists()):
            self.skipTest("pilot sample or unified dataset not on disk")
        s = pd.read_csv(sample_path, usecols=["FY", "ADMINISTERING_IC"])
        u = pd.read_csv(
            unified_path,
            usecols=["FY", "ADMINISTERING_IC", "ACTIVITY", "NIH_SPENDING_CATS"],
            low_memory=False,
        )
        pools = br.stratum_pools(u, sorted(s["ADMINISTERING_IC"].unique()))
        exp = br.expected_cell_sizes(pools).set_index(["ic", "fy"])["expected"]
        got = s.groupby(["ADMINISTERING_IC", "FY"]).size()
        got.index.names = ["ic", "fy"]
        self.assertEqual(len(got), len(exp))
        self.assertTrue((got.sort_index() == exp.sort_index()).all())


class TestGrantTable(unittest.TestCase):
    def test_accounting(self):
        t = br.accounting_table(_toy())
        self.assertEqual(t["grants"].tolist(), [7, 6, 5, 4, 3, 0, 1])

    def test_cost_falls_back_to_sub_project(self):
        g = _toy().set_index("app_id")
        self.assertEqual(g.loc["1", "cost_source"], "TOTAL_COST")
        self.assertEqual(g.loc["4", "cost"], 500.0)
        self.assertEqual(g.loc["4", "cost_source"], "TOTAL_COST_SUB_PROJECT")
        self.assertEqual(g.loc["3", "cost_source"], "none")

    def test_step0_and_category(self):
        g = _toy().set_index("app_id")
        self.assertEqual(g.loc["1", "step0"], br.BIOMARKER)
        self.assertEqual(g.loc["2", "step0"], "not_applicable")
        self.assertFalse(g.loc["2", "past_step0"])
        self.assertEqual(g.loc["1", "category"], "Clinical")
        self.assertEqual(g.loc["10", "category"], "Research")

    def test_period_label(self):
        self.assertEqual(br.period_label(2004, 2004), "FY2004-06")
        self.assertEqual(br.period_label(2006, 2004), "FY2004-06")
        self.assertEqual(br.period_label(2024, 2004), "FY2022-24")


class TestCells(unittest.TestCase):
    def setUp(self):
        g = _toy()
        self.past = g[g.past_step0]
        self.codes = ["diagnostic", "monitoring", "surrogate_endpoint"]

    def test_cells_complete_and_pooled(self):
        c = br.cell_table(self.past, {"dim1_primary": self.codes})
        self.assertEqual(len(c), 3 * 3)  # (2 institutes + pooled) x 1 year x 3 codes
        pooled = c[c.institute == br.POOLED].set_index("dim1_primary")
        self.assertEqual(pooled.loc["diagnostic", "w"], 4.0 + 1.5)
        self.assertEqual(pooled.loc["diagnostic", "n"], 2)
        self.assertEqual(pooled.loc["diagnostic", "wd"], 4.0 * 100 + 1.5 * 50)
        self.assertEqual(pooled.loc["surrogate_endpoint", "n"], 0)

    def test_incomplete_drops_empty_cells(self):
        c = br.cell_table(self.past, {"dim1_primary": self.codes}, complete=False)
        self.assertTrue((c.n > 0).all())

    def test_shares_are_weighted_and_hide_small_groups(self):
        c = br.cell_table(self.past, {"dim1_primary": self.codes})
        orig = br.MIN_DENOM
        try:
            br.MIN_DENOM = 3
            s = br.shares(c, "dim1_primary", ["institute"])
            self.assertEqual(set(s.institute), {br.POOLED})  # institutes have n < 3
            s = s.set_index("dim1_primary")
            self.assertAlmostEqual(s.loc["diagnostic", "share"], 5.5 / 7.0)
            self.assertAlmostEqual(s.loc["monitoring", "share"], 1.5 / 7.0)
        finally:
            br.MIN_DENOM = orig


class TestCharts(unittest.TestCase):
    def setUp(self):
        g = _toy()
        self.past = g[g.past_step0]
        self.d1 = ["diagnostic", "monitoring"]
        self.d2 = ["observational_cohort", "experimental_rct"]

    def test_charts_build(self):
        c = br.cell_table(self.past, {"dim1_primary": self.d1})
        br.dot_plot(c, "dim1_primary", self.d1, COLORS, "Dim 1").to_dict()
        cc = br.cell_table(
            self.past,
            {"dim1_primary": self.d1},
            extra={"category": ["Clinical", "Research"]},
        )
        br.category_dot_plot(
            cc,
            "dim1_primary",
            self.d1,
            {"Clinical": "#D55E00", "Research": "#0072B2"},
            "Dim 1",
            ["NCI", "NIBIB"],
        ).to_dict()
        m = br.cell_table(
            self.past,
            {"dim1_primary": self.d1, "dim2_primary": self.d2},
            complete=False,
        )
        br.cross_matrix(
            m,
            "dim1_primary",
            "dim2_primary",
            self.d1,
            self.d2,
            "Dim 1",
            "Dim 2",
            ["NCI", "NIBIB"],
        ).to_dict()

    def test_trend_computes_shares_before_faceting(self):
        c = br.cell_table(
            self.past, {"dim1_primary": self.d1}, by=("institute", "period")
        )
        spec = br.trend(
            c, "dim1_primary", self.d1, COLORS, "Dim 1", overlay=True
        ).to_dict()
        self.assertIn("facet", spec)
        self.assertTrue(any("joinaggregate" in t for t in spec["transform"]))
        self.assertNotIn("transform", spec["spec"])

    def test_only_colors_from_palette_and_placeholder(self):
        c = br.cell_table(self.past, {"dim1_primary": self.d1})
        spec = br.dot_plot(c, "dim1_primary", self.d1, COLORS, "Dim 1").to_dict()
        rng = spec["encoding"]["color"]["scale"]["range"]
        self.assertEqual(rng, [COLORS["NCI"], COLORS["NIBIB"], br.PLACEHOLDER_GREY])

    def test_chart_html_is_self_contained(self):
        c = br.cell_table(self.past, {"dim1_primary": self.d1})
        html = br.chart_html(
            br.dot_plot(c, "dim1_primary", self.d1, COLORS, "Dim 1"), "fig1"
        )
        self.assertIn('vegaEmbed("#fig1"', html)
        self.assertNotIn("<script src", html)
        bundle = br.vega_bundle_html()
        self.assertNotIn('src="http', bundle)
        self.assertIn("vegaEmbed", bundle)


class TestFamiliesAndOrder(unittest.TestCase):
    def test_families_follow_shared_first_word(self):
        codes = ["a_one", "solo", "a_two", "b_only", "methods_x"]
        fam = br.code_families(codes)
        self.assertEqual(fam["a_one"], "a_*")
        self.assertEqual(fam["a_two"], "a_*")
        self.assertEqual(fam["solo"], "solo")
        self.assertEqual(fam["b_only"], "b_only")
        self.assertEqual(
            br.family_order(codes, fam), ["a_*", "solo", "b_only", "methods_x"]
        )
        t = br.family_table(codes, fam)
        self.assertEqual(t.loc[0, "codes"], "a_one, a_two")

    def test_rubric_families(self):
        order = br.rubric_order()
        d1 = br.dim1_use_codes(order)
        fam1 = br.code_families(d1)
        multi = sorted({f for f in fam1.values() if f.endswith("_*")})
        self.assertEqual(
            multi, ["methods_*", "predictive_*", "prognostic_*", "stratification_*"]
        )
        self.assertEqual(fam1["susceptibility_risk"], "susceptibility_risk")
        fam2 = br.code_families(order[2])
        self.assertEqual(
            br.family_order(order[2], fam2),
            ["observational_*", "experimental_*", "methods_secondary_analysis"],
        )

    def test_dim3_order_keeps_rubric_order_with_unranked_last(self):
        order = br.rubric_order()
        d3 = br.dim3_order(order)
        self.assertEqual(set(d3), set(order[3]))
        self.assertEqual(d3[-1], "methods_for_causal")
        ranked = [c for c in order[3] if c not in br.DIM3_UNRANKED]
        self.assertEqual(d3[: len(ranked)], ranked)

    def test_add_families(self):
        g = br.add_families(_toy(), br.rubric_order()).set_index("app_id")
        self.assertEqual(g.loc["1", "dim1_family"], "diagnostic")
        self.assertEqual(g.loc["1", "dim2_family"], "observational_*")
        self.assertEqual(g.loc["2", "dim1_family"], "")  # Step 0 exit

    def test_dollar_bars_and_incomplete_trend_grid(self):
        g = _toy()
        past = g[g.past_step0]
        d1 = ["diagnostic", "monitoring", "safety"]
        spec = br.dollar_bars(
            br.cell_table(past, {"dim1_primary": d1}),
            "dim1_primary",
            d1,
            COLORS,
            "Dim 1",
        ).to_dict()
        self.assertTrue(
            any(
                "sum" in str(t.get("aggregate", ""))
                for t in spec["layer"][0]["transform"]
            )
        )
        c = br.cell_table(past, {"dim1_primary": d1}, by=("institute", "period"))
        t = br.trend(c, "dim1_primary", d1, COLORS, "Dim 1", columns=2).to_dict()
        self.assertEqual(t["resolve"]["scale"]["x"], "independent")


class TestUnitOfAnalysis(unittest.TestCase):
    def test_subproject_reconciliation(self):
        r = pd.DataFrame(
            {
                "CORE_PROJECT_NUM": ["P01A"] * 3 + ["P01B"] * 2 + ["R01C"],
                "FY": 2020,
                "ACTIVITY": ["P01"] * 5 + ["R01"],
                "SUBPROJECT_ID": [None, 1, 2, None, 1, None],
                "TOTAL_COST": [100.0, None, None, 100.0, None, 50.0],
                "TOTAL_COST_SUB_PROJECT": [None, 60.0, 40.0, None, 30.0, None],
            }
        )
        t = br.subproject_reconciliation(r).set_index("CORE_PROJECT_NUM")
        self.assertEqual(list(t.index), ["P01A", "P01B"])  # R01C has no sub-projects
        self.assertTrue(t.loc["P01A", "match"])
        self.assertAlmostEqual(t.loc["P01B", "ratio"], 0.3)
        self.assertFalse(t.loc["P01B", "match"])

    def test_core_project_consistency(self):
        c = pd.DataFrame(
            {
                "CORE_PROJECT_NUM": ["A", "A", "B", "B", "C"],
                "app_id": list("12345"),
                "fy": [2020, 2021, 2020, 2020, 2020],
                "is_sub": [False, False, True, True, False],
                "step0": ["x", "x", "x", "y", "x"],
                "dim1_primary": ["d", "e", "d", "d", "d"],
            }
        )
        t = br.core_project_consistency(c).set_index("CORE_PROJECT_NUM")
        self.assertEqual(list(t.index), ["A", "B"])
        self.assertFalse(t.loc["A", "step0_differs"])
        self.assertTrue(t.loc["A", "dim1_differs"])
        self.assertTrue(t.loc["B", "step0_differs"])


if __name__ == "__main__":
    unittest.main()
