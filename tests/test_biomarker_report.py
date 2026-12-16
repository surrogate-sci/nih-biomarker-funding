import os
import unittest
from pathlib import Path

import pandas as pd

os.chdir(Path(__file__).resolve().parent.parent)  # inspect_task reads data/RUBRIC.md

from scripts import biomarker_report as br  # noqa: E402
from scripts import grading_report as gr  # noqa: E402

NAMES = {"CA": "NCI", "EB": "NIBIB"}
COLORS = {"NCI": "#0072B2", "NIBIB": "#44AA99"}
RAMP = ["#68BCFE", "#49A3E6", "#2C8ACC", "#0072B2", "#035789", "#023E63"]


def _category(cats):
    return "Clinical" if "Clinical" in str(cats) else "Research"


def _toy_unified():
    """Two institutes, one year. CA: pool 8, 4 sampled. EB: pool 3, 3 sampled.

    Core projects: apps 1 and 5 are one grant (A); app 4 is a sub-project of
    grant B, whose parent record (app 6) is in the pool; apps 10 and 11 are
    two records of grant E; every other app is its own grant.
    """
    return pd.DataFrame(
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
            "TOTAL_COST": [100.0, 300.0, None, None, 10.0, 900.0]
            + [10.0] * 3
            + [50.0, 50.0, None],
            "CORE_PROJECT_NUM": ["A", "c2", "c3", "B", "A", "B", "c7", "c8", "c9"]
            + ["E", "E", "c12"],
        }
    )


def _relations(relation=br.SAME):
    """App 4 (the toy's one sub-project record) against its parent."""
    return pd.DataFrame(
        {"app_id": ["4"], "subproject_id": ["0001"], "relation": [relation]}
    )


def _toy(relation=br.SAME):
    unified = _toy_unified()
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
    return br.assemble_grants(
        sample, status, grades, unified, NAMES, _category, _relations(relation)
    )


def _toy_pool(relation=br.SAME):
    return br.pool_records(_toy_unified(), ["CA", "EB"], _relations(relation))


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
        g = _toy()
        t = br.accounting_table(g, br.grant_period_rows(g, _toy_pool()))
        # 7 records ... 4 counted, in 3 units (3 grants, 0 sub-projects) =
        # 3 grant-periods (3, 0): 2 biomarker research, 1 exit
        self.assertEqual(t["count"].tolist(), [7, 6, 5, 4, 3, 3, 0, 3, 3, 0])

    def test_screening_funnel(self):
        g = _toy()
        pool = _toy_pool()
        tables = {
            "records": g,
            "grant_periods": br.grant_period_rows(g, pool),
            "pool": pool,
        }
        f = br.screening_funnel(tables).set_index("stage")
        first = f.iloc[0]
        # pool: 11 records in 8 grant-periods (A and E have two records each,
        # the rolled-in sub-project sits with B); dollars counted exactly
        self.assertEqual(first.n, 8)
        self.assertAlmostEqual(first.usd, pool["dollars"].sum())
        self.assertTrue(first.exact)
        self.assertEqual(f.iloc[1].n, 3)
        kept = f.loc[br.FUNNEL_STAGES[br.BIOMARKER]]
        out = f.loc[br.FUNNEL_STAGES["not_applicable"]]
        self.assertEqual((kept.n, out.n), (2, 1))
        self.assertAlmostEqual(f["share"].sum(), 1.0)
        self.assertAlmostEqual(f["est_n"].iloc[2:].sum(), f["est_n"].iloc[1])
        self.assertAlmostEqual(f["usd_share"].sum(), 1.0)
        # dollars: record weight x dollars; app 2 (not_applicable): 4 x 300
        self.assertAlmostEqual(out.usd, 1200.0)
        self.assertAlmostEqual(kept.usd, 4 * 100 + 1.5 * 50 + 1.5 * 50)

    def test_cost_falls_back_to_sub_project(self):
        g = _toy().set_index("app_id")
        self.assertEqual(g.loc["1", "cost_source"], "TOTAL_COST")
        self.assertEqual(g.loc["4", "cost"], 500.0)
        self.assertEqual(g.loc["4", "cost_source"], "TOTAL_COST_SUB_PROJECT")
        self.assertEqual(g.loc["3", "cost_source"], "none")

    def test_rolled_in_sub_project_has_no_dollars_when_parent_is_in_pool(self):
        g = _toy().set_index("app_id")
        self.assertTrue(g.loc["4", "is_sub"] and g.loc["4", "parent_in_pool"])
        self.assertFalse(g.loc["4", "own_unit"])
        self.assertEqual(g.loc["4", "unit_id"], "B")
        self.assertEqual(g.loc["4", "dollars"], 0.0)  # cost stays 500
        self.assertEqual(g.loc["1", "dollars"], 100.0)
        p = _toy_pool().set_index("app_id")
        self.assertEqual(p.loc["6", "dollars"], 900.0)  # parent sheds nothing
        self.assertFalse(p.loc["6", "parent_adjusted"])
        # the same sub-project keeps its dollars when no parent record exists
        u = _toy_unified()
        u.loc[u.APPLICATION_ID == 6, "TOTAL_COST"] = None
        p = br.pool_records(u, ["CA", "EB"], _relations()).set_index("app_id")
        self.assertFalse(p.loc["4", "parent_in_pool"])
        self.assertEqual(p.loc["4", "dollars"], 500.0)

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


class TestSubProjectUnits(unittest.TestCase):
    def test_relations_compare_with_the_parent_of_the_same_year(self):
        links = pd.DataFrame(
            {
                "app_id": list("123456789"),
                "core": ["P"] * 6 + ["Q"] * 3,
                "fy": [2020, 2020, 2020, 2020, 2021, 2021, 2020, 2020, 2020],
                # P 2020: two parent records (a supplement), three sub-projects
                "subproject_id": [
                    "",
                    "",
                    "0001",
                    "0002",
                    "",
                    "0001",
                    "",
                    "0001",
                    "0002",
                ],
                "abstract_key": ["x", "y", "y", "z", "z", "", "", "q", "q"],
            }
        )
        r = br.subproject_relations(links).set_index("app_id")["relation"]
        self.assertEqual(r["3"], br.SAME)  # equals one of the two parents
        self.assertEqual(r["4"], br.DIFFERS)  # 'z' is the parent's text in 2021 only
        self.assertEqual(r["6"], br.NOT_COMPARABLE)  # no abstract of its own
        self.assertEqual(r["8"], br.NOT_COMPARABLE)  # parent has no abstract
        self.assertEqual(sorted(r.index), ["3", "4", "6", "8", "9"])

    def test_own_abstract_makes_a_sub_project_its_own_unit(self):
        for relation in (br.DIFFERS, br.NOT_COMPARABLE):
            p = _toy_pool(relation).set_index("app_id")
            self.assertTrue(p.loc["4", "own_unit"])
            self.assertEqual(p.loc["4", "unit_id"], "B / 0001")
            self.assertEqual(p.loc["6", "unit_id"], "B")
        # a sub-project missing from the relations is its own unit too
        p = br.pool_records(_toy_unified(), ["CA", "EB"]).set_index("app_id")
        self.assertEqual(p.loc["4", "unit_id"], "B / record 4")
        self.assertEqual(p.loc["4", "relation"], br.NOT_COMPARABLE)
        self.assertEqual(p.loc["1", "relation"], "")

    def test_sub_unit_carries_its_cost_and_the_parent_sheds_it(self):
        p = _toy_pool(br.DIFFERS).set_index("app_id")
        self.assertEqual(p.loc["4", "dollars"], 500.0)
        self.assertEqual(p.loc["6", "dollars"], 400.0)  # 900 - 500
        self.assertTrue(p.loc["6", "parent_adjusted"])
        self.assertFalse(p.loc["6", "parent_clamped"])
        self.assertEqual(p.loc["4", "dollars_before"], 0.0)
        self.assertEqual(p.loc["6", "dollars_before"], 900.0)
        # nothing is counted twice: the pool's dollars are unchanged
        self.assertEqual(p["dollars"].sum(), p["dollars_before"].sum())
        g = _toy(br.DIFFERS).set_index("app_id")
        self.assertEqual(g.loc["4", "dollars"], 500.0)

    def test_parent_never_goes_below_zero(self):
        u = _toy_unified()
        u.loc[u.APPLICATION_ID == 6, "TOTAL_COST"] = 300.0  # less than the 500
        p = br.pool_records(u, ["CA", "EB"], _relations(br.DIFFERS)).set_index("app_id")
        self.assertEqual(p.loc["6", "dollars"], 0.0)
        self.assertTrue(p.loc["6", "parent_clamped"])
        self.assertEqual(p.loc["4", "dollars"], 500.0)

    def test_several_parent_records_shed_in_proportion(self):
        u = _toy_unified()
        u.loc[u.APPLICATION_ID == 7, ["CORE_PROJECT_NUM", "TOTAL_COST"]] = ["B", 100.0]
        p = br.pool_records(u, ["CA", "EB"], _relations(br.DIFFERS)).set_index("app_id")
        # parents 900 + 100 shed 500: each keeps half
        self.assertAlmostEqual(p.loc["6", "dollars"], 450.0)
        self.assertAlmostEqual(p.loc["7", "dollars"], 50.0)

    def test_sub_unit_has_its_own_inclusion_probability(self):
        r = _toy(br.DIFFERS)
        r.loc[r.app_id == "4", ["unusable", "counted"]] = ["", True]
        g = br.grant_period_rows(r, _toy_pool(br.DIFFERS)).set_index("app_id")
        # the sub-project has 1 of CA's 8 pool records, 4 drawn
        self.assertAlmostEqual(g.loc["4", "prob"], 0.5)
        self.assertTrue(g.loc["4", "own_unit"])
        self.assertEqual(g.loc["4", "unit"], "B / 0001 | FY2020-22")
        t = br.accounting_table(r, g.reset_index())["count"].tolist()
        self.assertEqual(t[4:10], [4, 3, 1, 4, 3, 1])  # units, then grant-periods

    def test_bulk_links_are_read_and_cached(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as d:
            raw, root = Path(d) / "raw", Path(d) / "root"
            raw.mkdir()
            pd.DataFrame(
                {
                    "APPLICATION_ID": ["6", "4", "99"],
                    "CORE_PROJECT_NUM": ["B", "B", "Z"],
                    "SUBPROJECT_ID": [None, "0001", None],
                }
            ).to_csv(raw / "RePORTER_PRJ_C_FY2020.csv", index=False)
            with zipfile.ZipFile(raw / "RePORTER_PRJABS_C_FY2020.zip", "w") as z:
                z.writestr(
                    "abs.csv",
                    "APPLICATION_ID,ABSTRACT_TEXT\n6,overall  aims\n4,overall aims\n",
                )
            pool = br.pool_records(_toy_unified(), ["CA", "EB"])
            links = br.load_subproject_links(root, pool, raw)
            self.assertEqual(sorted(links["app_id"]), ["4", "6"])  # core Z left out
            rel = br.subproject_relations(links).set_index("app_id")
            self.assertEqual(rel.loc["4", "relation"], br.SAME)  # whitespace only
            self.assertEqual(rel.loc["4", "subproject_id"], "0001")
            # second call reads the cache: the bulk files are no longer needed
            again = br.load_subproject_links(root, pool, Path(d) / "missing")
            self.assertEqual(
                br.subproject_relations(again).to_dict("list"),
                br.subproject_relations(links).to_dict("list"),
            )


class TestGrantPeriods(unittest.TestCase):
    def setUp(self):
        self.g = br.grant_period_rows(_toy(), _toy_pool()).set_index("app_id")

    def test_every_counted_record_is_kept_under_its_own_grade(self):
        self.assertEqual(sorted(self.g.index), ["1", "10", "11", "2"])
        # E: apps 10 (monitoring) and 11 (diagnostic) in one period: no
        # record is chosen, each carries half of the grant-period
        self.assertEqual(self.g.loc["10", "dim1_primary"], "monitoring")
        self.assertEqual(self.g.loc["11", "dim1_primary"], "diagnostic")
        self.assertEqual(self.g.loc["10", "unit"], self.g.loc["11", "unit"])
        self.assertEqual(self.g.loc["10", "frac"], 0.5)
        self.assertEqual(self.g.loc["1", "frac"], 1.0)
        self.assertEqual(self.g["unit"].nunique(), 3)

    def test_inclusion_probability_uses_all_pool_records(self):
        # A has 2 of CA's 8 pool records, 4 drawn: 1 - C(6,4)/C(8,4)
        self.assertAlmostEqual(self.g.loc["1", "prob"], 1 - 15 / 70)
        self.assertAlmostEqual(self.g.loc["2", "prob"], 0.5)
        self.assertAlmostEqual(self.g.loc["10", "prob"], 1.0)

    def test_weights_cover_sampled_units_without_a_counted_record(self):
        # CA sampled grants A, c2, c3, B (B has 2 pool records, like A);
        # counted A, c2
        factor = (14 / 11 * 2 + 4) / (14 / 11 + 2)
        self.assertAlmostEqual(self.g.loc["1", "weight"], 14 / 11 * factor)
        self.assertAlmostEqual(self.g.loc["2", "weight"], 2 * factor)
        # EB: sampled E and c12, counted E; E's weight 2 is split in two
        self.assertAlmostEqual(self.g.loc["10", "weight"], 1.0)
        self.assertAlmostEqual(self.g.loc["11", "weight"], 1.0)

    def test_a_grant_counts_in_each_period_it_has_a_record(self):
        r = _toy()
        r.loc[r.app_id == "11", ["fy", "period"]] = [2023, "FY2023-25"]
        pool = _toy_pool()
        pool.loc[pool.app_id == "11", "fy"] = 2023
        g = br.grant_period_rows(r, pool).set_index("app_id")
        self.assertNotEqual(g.loc["10", "unit"], g.loc["11", "unit"])
        self.assertEqual(g.loc["10", "frac"], 1.0)
        self.assertEqual(g.loc["11", "frac"], 1.0)

    def test_raw_counts_are_distinct_grant_periods(self):
        g = self.g.reset_index()
        t = br.share_table(
            g[g.past_step0], "dim1_primary", ["diagnostic", "monitoring"]
        ).set_index("dim1_primary")
        self.assertEqual(t.loc["diagnostic", "n"], 2)  # A and E
        self.assertEqual(t.loc["monitoring", "n"], 1)  # E
        self.assertEqual(t.loc["diagnostic", "n_denom"], 2)  # not 3
        w = 14 / 11 * 2
        self.assertAlmostEqual(t.loc["diagnostic", "w"], w + 1)
        self.assertAlmostEqual(t.loc["monitoring", "w"], 1.0)


class TestGradingPairs(unittest.TestCase):
    def setUp(self):
        # A: three fiscal years; B: biomarker research, then a Step 0 exit;
        # C: two records in one year; D: one record is a sub-project.
        self.r = pd.DataFrame(
            {
                "core": ["A", "A", "A", "B", "B", "C", "C", "D", "D"],
                "app_id": list("123456789"),
                "fy": [2011, 2010, 2012, 2010, 2011, 2010, 2010, 2010, 2011],
                "counted": True,
                "is_sub": [False] * 7 + [False, True],
                "own_unit": False,
                "unit_id": ["A", "A", "A", "B", "B", "C", "C", "D", "D"],
                "abstract_key": ["x", "x", "y", "p", "p", "q", "q", "s", "s"],
                "past_step0": [True, True, True, True, False, True, True, True, True],
                "step0": ["biomarker research"] * 4
                + ["not_applicable"]
                + ["biomarker research"] * 4,
                "dim1_primary": [
                    "monitoring",
                    "diagnostic",
                    "diagnostic",
                    "diagnostic",
                    "not_applicable",
                ]
                + ["diagnostic"] * 4,
                "dim1_secondary": [
                    "diagnostic",
                    "monitoring",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                ],
                "dim2_primary": ["observational_cohort"] * 4
                + [""]
                + ["observational_cohort"] * 4,
                "dim2_secondary": ["", "experimental_rct", "", "", "", "", "", "", ""],
                "dim3_code": ["correlational"] * 4 + [""] + ["correlational"] * 4,
            }
        )
        self.pairs = br.grading_pairs(self.r)

    def pair(self, core, fy_a, fy_b):
        p = self.pairs
        return p[(p.core == core) & (p.fy_a == fy_a) & (p.fy_b == fy_b)].iloc[0]

    def test_pairs_are_cross_year_and_skip_sub_projects(self):
        # A: 3 pairs; B: 1; C: same year, none; D: one record is a sub-project
        self.assertEqual(self.pairs["core"].tolist().count("A"), 3)
        self.assertEqual(sorted(set(self.pairs["core"])), ["A", "B"])
        self.assertEqual(int(self.pairs.same_abstract.sum()), 2)  # A 2010-11, B

    def test_sub_project_units_pair_with_themselves_only(self):
        r = self.r.copy()
        # D's 2011 record becomes a sub-project unit, with a 2012 record
        r.loc[r.app_id == "9", ["own_unit", "unit_id"]] = [True, "D / 0001"]
        more = r[r.app_id == "9"].assign(app_id="10", fy=2012, abstract_key="t")
        p = br.grading_pairs(pd.concat([r, more], ignore_index=True))
        d = p[p.core == "D"]
        self.assertEqual(len(d), 1)  # never the parent (2010) with the sub
        self.assertEqual(d.iloc[0].unit_id, "D / 0001")
        self.assertTrue(d.iloc[0].sub_unit)
        self.assertFalse(d.iloc[0].same_abstract)
        self.assertEqual(int(p.sub_unit.sum()), 1)
        t = br.pair_agreement_table(p, n_boot=20)
        row = t[(t.dim == "step0") & (t.kind == "changed")].iloc[0]
        self.assertEqual((row.pairs, row.grants, row.units), (3, 2, 2))

    def test_a_is_the_earlier_fiscal_year(self):
        self.assertTrue((self.pairs.fy_a < self.pairs.fy_b).all())
        p = self.pair("A", 2010, 2011)  # the 2010 record comes second in the data
        self.assertEqual((p.dim1_a, p.dim1_b), ("diagnostic", "monitoring"))

    def test_jaccard_uses_primary_and_secondary_sets(self):
        p = self.pair("A", 2010, 2011)  # {diag, monit} twice; primaries differ
        self.assertEqual(p.jaccard_dim1, 1.0)
        self.assertEqual(p.jaccard_dim2, 0.5)  # {cohort, rct} vs {cohort}
        self.assertEqual(p.jaccard_step0, 1.0)
        q = self.pair("A", 2010, 2012)  # {diag, monit} vs {diag}
        self.assertEqual(q.jaccard_dim1, 0.5)

    def test_dimensions_are_compared_only_where_both_screened_in(self):
        p = self.pair("B", 2010, 2011)  # biomarker research, then an exit
        self.assertFalse(p.both_biomarker)
        self.assertEqual(p.jaccard_step0, 0.0)  # screening agreement: all pairs
        for d in ("dim1", "dim2", "dim3"):
            self.assertTrue(pd.isna(p[f"jaccard_{d}"]))
        self.assertTrue(self.pair("A", 2010, 2011).both_biomarker)
        self.assertEqual(len(br.dimension_pairs(self.pairs, "step0")), 4)
        self.assertEqual(
            sorted(set(br.dimension_pairs(self.pairs, "dim1").core)), ["A"]
        )

    def test_agreement_table_gives_each_dimension_its_own_n(self):
        t = br.pair_agreement_table(self.pairs, n_boot=50).set_index(["dim", "kind"])
        # Step 0: all 4 pairs; Dimensions 1-3: A's 3 pairs (B's has an exit)
        self.assertEqual(
            tuple(t.loc[("step0", "identical"), ["pairs", "grants"]]), (2, 2)
        )
        self.assertEqual(
            tuple(t.loc[("step0", "changed"), ["pairs", "grants"]]), (2, 1)
        )
        for d in ("dim1", "dim2", "dim3"):
            self.assertEqual(
                tuple(t.loc[(d, "identical"), ["pairs", "grants"]]), (1, 1)
            )
            self.assertEqual(tuple(t.loc[(d, "changed"), ["pairs", "grants"]]), (2, 1))
        j = t["jaccard"]
        self.assertAlmostEqual(j["step0", "identical"], 0.5)  # A: 1, B: 0
        self.assertAlmostEqual(j["dim1", "identical"], 1.0)  # A 2010-11 only
        self.assertAlmostEqual(j["dim1", "changed"], 0.5)  # A: 0.5 and 0.5
        self.assertAlmostEqual(j["step0", "changed"], 1.0)
        self.assertAlmostEqual(
            j["dim2", "difference"], j["dim2", "changed"] - j["dim2", "identical"]
        )

    def test_agreement_intervals_resample_grants(self):
        # all pairs from one grant: every replicate is that grant, so no spread
        one = self.pairs[self.pairs.core == "A"]
        t = br.pair_agreement_table(one, n_boot=50)
        r = t[(t.dim == "dim1") & (t.kind == "changed")].iloc[0]
        self.assertEqual((r.jaccard_lo, r.jaccard_hi), (r.jaccard, r.jaccard))

    def test_paired_counts_keep_the_direction(self):
        order = ["diagnostic", "monitoring"]
        t = br.paired_counts(self.pairs, "dim1", True, order)
        t = t.set_index(["earlier", "later"])["n"]
        self.assertEqual(t["diagnostic", "monitoring"], 1)  # A 2010 -> 2011
        self.assertEqual(t["monitoring", "diagnostic"], 0)
        self.assertEqual(int(t.sum()), 1)  # B's pair is not screened in twice
        ch = br.paired_counts(self.pairs, "dim1", False, order)
        ch = ch.set_index(["earlier", "later"])["n"]
        self.assertEqual(ch["monitoring", "diagnostic"], 1)  # A 2011 -> 2012
        self.assertEqual(ch["diagnostic", "diagnostic"], 1)  # A 2010 -> 2012
        s0 = br.paired_counts(self.pairs, "step0", True, br.STEP0_ORDER)
        s0 = s0.set_index(["earlier", "later"])["n"]
        self.assertEqual(s0[br.BIOMARKER, "not_applicable"], 1)  # B: all pairs
        self.assertEqual(int(s0.sum()), 2)
        with self.assertRaises(ValueError):
            br.paired_counts(self.pairs, "dim1", True, ["diagnostic"])

    def test_paired_counts_collapse_to_families(self):
        groups = {"diagnostic": "use", "monitoring": "use"}
        t = br.paired_counts(self.pairs, "dim1", False, ["use"], groups)
        self.assertEqual(int(t.set_index(["earlier", "later"])["n"]["use", "use"]), 2)

    def test_paired_table_draws_counts_totals_and_diagonal(self):
        order = br.STEP0_ORDER
        t = br.paired_counts(self.pairs, "step0", True, order)
        spec = br.paired_table(t, order, "t", "s", RAMP).to_dict()
        self.assertEqual(len(spec["layer"]), 4)
        self.assertEqual(spec["layer"][0]["encoding"]["fill"]["field"], "n")
        totals = list(spec["datasets"].values())
        self.assertTrue(
            any(
                r.get("r") == "Total" and r.get("c") == "Total" and r["n"] == 2
                for d in totals
                for r in d
            )
        )

    def test_abstract_key_ignores_whitespace_only(self):
        k = br.abstract_key(pd.Series(["a  b\n c", "a b c", "a b d", None]))
        self.assertEqual(k[0], k[1])
        self.assertNotEqual(k[0], k[2])
        self.assertEqual(k[3], "")


CATS = {"Clinical": "#D55E00", "Research": "#0072B2"}
FULL = {"NCI": "NCI (Cancer)", "NIBIB": "NIBIB (Biomedical Imaging)"}


def _walk(node):
    """Every dict in a nested spec."""
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


class _SmallDenominators(unittest.TestCase):
    """The toy sample is tiny: lower the small-group threshold for these tests."""

    min_denom = 1

    def setUp(self):
        self._orig = br.MIN_DENOM
        br.MIN_DENOM = self.min_denom
        self.order = br.rubric_order()
        g = br.add_families(_toy(), self.order)
        self.g, self.past = g, g[g.past_step0]
        self.tables = br.unit_tables(_toy(), _toy_pool(), self.order)

    def tearDown(self):
        br.MIN_DENOM = self._orig


class TestShares(_SmallDenominators):
    min_denom = 3
    codes = ["diagnostic", "monitoring", "surrogate_endpoint"]

    def test_pooled_shares_are_weighted_and_complete(self):
        t = br.share_table(self.past, "dim1_primary", self.codes)
        self.assertEqual(list(t["group"].unique()), [br.POOLED])
        t = t.set_index("dim1_primary")
        self.assertAlmostEqual(t.loc["diagnostic", "share"], 5.5 / 7.0)
        self.assertAlmostEqual(t.loc["monitoring", "share"], 1.5 / 7.0)
        self.assertEqual(t.loc["surrogate_endpoint", "share"], 0.0)
        self.assertEqual(t.loc["diagnostic", "n"], 2)
        self.assertEqual(t.loc["diagnostic", "usd"], 4.0 * 100 + 1.5 * 50)
        self.assertEqual(t.loc["diagnostic", "n_denom"], 3)

    def test_groups_with_pooled_first_and_small_groups_hidden(self):
        t = br.share_table(
            self.past,
            "dim1_primary",
            self.codes,
            by="institute",
            by_order=["NCI", "NIBIB"],
            pooled=True,
        )
        self.assertEqual(list(t.institute.unique()), [br.POOLED, "NCI", "NIBIB"])
        self.assertEqual(len(t), 3 * 3)
        small = t[t.institute != br.POOLED]
        self.assertTrue(small["small"].all())  # 1 and 2 graded grants: fewer than 3
        self.assertTrue(small["share"].isna().all())
        self.assertAlmostEqual(br.share_of(t, "dim1_primary", "diagnostic"), 5.5 / 7.0)

    def test_kept_groups_are_shown_but_flagged(self):
        t = br.share_table(
            self.past,
            "dim1_primary",
            self.codes,
            by="institute",
            by_order=["NCI", "NIBIB"],
            keep=("NIBIB",),
        ).set_index(["institute", "dim1_primary"])
        self.assertTrue(t.loc[("NCI", "diagnostic"), "small"])
        self.assertFalse(t.loc[("NIBIB", "diagnostic"), "small"])
        self.assertTrue(t.loc[("NIBIB", "diagnostic"), "few"])
        self.assertAlmostEqual(t.loc[("NIBIB", "diagnostic"), "share"], 0.5)

    def test_dollar_table_hides_amounts_resting_on_few_award_years(self):
        t = br.dollar_table(self.past, "dim1_primary", self.codes)
        t = t.set_index("dim1_primary")
        self.assertEqual(t.loc["diagnostic", "usd"], 4.0 * 100 + 1.5 * 50)
        self.assertEqual(t.loc["diagnostic", "n"], 2)  # fewer than 3
        self.assertTrue(pd.isna(t.loc["diagnostic", "usd_shown"]))
        kept = br.dollar_table(
            self.past, "dim1_primary", self.codes, keep=("diagnostic",)
        ).set_index("dim1_primary")
        self.assertEqual(kept.loc["diagnostic", "usd_shown"], 475.0)
        self.assertTrue(kept.loc["diagnostic", "few"])
        self.assertTrue(pd.isna(kept.loc["monitoring", "usd_shown"]))

    def test_surrogate_summary(self):
        s = br.surrogate_summary(self.tables)
        self.assertEqual(s["grants_n"], 0)
        self.assertEqual(s["grants_of"], 2)
        self.assertEqual(s["units_of"], 2)
        self.assertEqual(s["usd"], 0.0)
        self.assertEqual(s["usd_of"], 4.0 * 100 + 1.5 * 50 + 1.5 * 50)


class TestLabels(unittest.TestCase):
    def test_every_code_and_family_has_a_label(self):
        order = br.rubric_order()
        table = br.label_table(order)
        codes = {c for d in order.values() for c in d} | {br.BIOMARKER}
        self.assertLessEqual(codes, set(table["Rubric code"]))
        for code, text in zip(table["Rubric code"], table["Label in the figures"]):
            self.assertIn(code, br.LABELS)
            self.assertNotIn("_", text)
        self.assertEqual(br.label("prognostic_risk"), "Prognostic: risk")

    def test_quasi_is_labelled_quasi_experimental(self):
        # Manjari, 2026-12-16: display observational_quasi as "Quasi-experimental".
        self.assertEqual(br.label("observational_quasi"), "Quasi-experimental")

    def test_family_labels_state_the_number_of_codes(self):
        order = br.rubric_order()
        for codes in (br.dim1_use_codes(order), order[2]):
            fam = br.code_families(codes)
            for f in {f for f in fam.values() if f.endswith("*")}:
                n = sum(1 for c in codes if fam[c] == f)
                self.assertIn(f"({n} codes)", br.label(f))

    def test_number_formats(self):
        self.assertEqual(br.pct(0.564), "56%")
        self.assertEqual(br.pct(0.004), "<1%")
        self.assertEqual(br.pct(0), "–")
        self.assertEqual(br.usd(16.24e9), "$16.2B")
        self.assertEqual(br.usd(171e6), "$171M")


class TestFigures(_SmallDenominators):
    def setUp(self):
        super().setUp()
        self.figs = br.build_figures(
            self.tables, self.order, list(COLORS), FULL, CATS, "#0072B2", RAMP
        )
        self.specs = {f["id"]: f["chart"].to_dict() for f in self.figs}

    def test_every_question_has_a_figure_with_headline_and_notes(self):
        self.assertEqual(len(self.figs), 19)
        for f in self.figs:
            title = self.specs[f["id"]]["title"]
            self.assertTrue(title["text"] and title["subtitle"], f["id"])
            self.assertTrue(f["notes"], f["id"])

    def test_nothing_is_hidden_behind_a_control(self):
        for fid, spec in self.specs.items():
            for node in _walk(spec):
                self.assertNotIn("bind", node, fid)
                self.assertNotIn("facet", node, fid)

    def test_small_multiples_share_axes(self):
        for fid in ("step0_over_time", "dim1_over_time", "dim3_over_time"):
            domains = set()
            for node in _walk(self.specs[fid]):
                y = node.get("encoding", {}).get("y", {})
                if y.get("field") == "share":
                    domains.add(tuple(y["scale"]["domain"]))
            self.assertEqual(len(domains), 1, fid)

    def test_no_raw_codes_on_axes_or_legends(self):
        codes = {c for d in self.order.values() for c in d if "_" in c}
        for fid, spec in self.specs.items():
            for node in _walk(spec):
                for key in ("sort", "domain"):
                    v = node.get(key)
                    if isinstance(v, list):
                        self.assertFalse(
                            codes & {x for x in v if isinstance(x, str)}, fid
                        )

    def test_every_figure_states_its_unit(self):
        units = {"dim1_dollars": "award-year", "step0_over_time": "every period"}
        self.assertNotIn("grade of one", " ".join(f["notes"] for f in self.figs))
        for f in self.figs:
            text = " ".join(self.specs[f["id"]]["title"]["subtitle"]) + f["notes"]
            self.assertIn("Unit: ", text, f["id"])
            if f["id"] in units:
                self.assertIn(units[f["id"]], text, f["id"])

    def test_ramp_is_the_one_in_charts_py(self):
        self.assertEqual(gr.load_screening().charts.SEQUENTIAL_BLUE, RAMP)

    def test_trend_labels_can_skip_the_first_period(self):
        periods = ["FY2004-06", "FY2007-09", "FY2010-12"]
        t = pd.DataFrame(
            {
                "code": "diagnostic",
                "period": periods,
                "share": [0.5, 0.3, 0.2],
                "n": 9,
                "n_denom": 30,
            }
        )
        c = br.line_multiples(
            t, "code", ["diagnostic"], periods, "t", "s", "#0072B2", label_from=1
        )
        ticks = {
            tuple(n["values"])
            for n in _walk(c.to_dict())
            if isinstance(n.get("values"), list) and "labelExpr" in n
        }
        self.assertEqual(ticks, {(1, 2)})

    def test_only_colors_from_palette(self):
        import re

        allowed = {
            *COLORS.values(),
            *CATS.values(),
            *RAMP,
            br.INK,
            br.INK_SOFT,
            br.GRID,
            br.SURFACE,
            br.REFERENCE,
            "#BDBDBD",
            *br.EVIDENCE_COLORS.values(),
            *br.DESIGN_COLORS.values(),
        }
        for fid, spec in self.specs.items():
            spec = {k: v for k, v in spec.items() if k != "datasets"}
            found = set(re.findall(r"#[0-9A-Fa-f]{6}", str(spec)))
            self.assertLessEqual(
                {c.upper() for c in found}, {c.upper() for c in allowed}, fid
            )

    def test_category_colors_are_okabe_ito_from_charts_py(self):
        charts = gr.load_screening().charts
        palette = {c.upper() for c in charts.INSTITUTE_COLORS.values()}
        for colors in (br.EVIDENCE_COLORS, br.DESIGN_COLORS, br.AGREEMENT_COLORS):
            self.assertLessEqual({c.upper() for c in colors.values()}, palette)

    def test_evidence_bars_stack_weak_to_strong(self):
        spec = self.specs["dim3_by_institute"]
        domains = [
            n["domain"]
            for n in _walk(spec)
            if isinstance(n.get("domain"), list) and "range" in n
        ]
        self.assertIn([br.label(c) for c in br.EVIDENCE_COLORS], domains)

    def test_agreement_dots_draw_estimates_and_intervals(self):
        agree = pd.DataFrame(
            [
                {
                    "dim": d,
                    "kind": k,
                    "pairs": 10,
                    "grants": 5,
                    "jaccard": 0.8,
                    "jaccard_lo": 0.7,
                    "jaccard_hi": 0.9,
                    "mcc": 0.6,
                    "mcc_lo": 0.5,
                    "mcc_hi": 0.7,
                }
                for d in br.PAIR_DIMS
                for k in ("identical", "changed", "difference")
            ]
        )
        spec = br.agreement_dots(agree, "t", "s").to_dict()
        marks = [
            n["mark"]["type"] if isinstance(n["mark"], dict) else n["mark"]
            for n in _walk(spec)
            if "mark" in n
        ]
        self.assertEqual(sorted(marks), ["point", "point", "rule", "rule"])

    def test_chart_html_is_self_contained(self):
        html = br.chart_html(self.figs[0]["chart"], "fig1")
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

    def test_subproject_independence(self):
        subs = pd.DataFrame(
            {
                "app_id": ["1", "2", "3"],
                "core": ["P", "P", "Q"],
                "fy": 2020,
                "activity": "P01",
                "abstract_key": ["a", "b", ""],
                "pi": ["DOE, JANE", "Roe, Rick (contact); Poe, Al", "X, Y"],
                "org": ["Univ A", "UNIV  B", "Univ C"],
            }
        )
        parents = pd.DataFrame(
            {
                "core": ["P", "P"],
                "fy": 2020,
                "abstract_key": ["a", ""],
                "pi": ["Doe, Jane (contact)", "Doe, Jane"],
                "org": ["UNIV A", "Univ A"],
            }
        )
        t = br.subproject_independence(subs, parents).set_index("app_id")
        self.assertEqual(t.loc["1", "diff_abstract"], False)
        self.assertEqual(t.loc["1", "diff_pi"], False)
        self.assertEqual(t.loc["1", "diff_org"], False)
        self.assertTrue(t.loc["2", "diff_abstract"] and t.loc["2", "diff_pi"])
        self.assertEqual(t.loc["2", "diff_org"], True)
        self.assertFalse(t.loc["3", "parent_found"])
        self.assertIsNone(t.loc["3", "diff_pi"])
        self.assertEqual(br.pi_names("Roe, R (contact); Poe, A"), {"ROE, R", "POE, A"})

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
