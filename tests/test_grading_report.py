import json
import math
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import pandas as pd

from scripts import grading_report as gr


def _grades(run, rows):
    """rows: (sample_id, status, dim1, dim2, dim3[, ic])"""
    out = []
    for r in rows:
        sid, status, d1, d2, d3 = r[:5]
        out.append(
            {
                "run": run,
                "sample_id": sid,
                "status": status,
                "ic": r[5] if len(r) > 5 else "CA",
                "fy": "2020",
                "dim1_primary": d1,
                "dim1_secondary": "",
                "dim2_primary": d2,
                "dim2_secondary": "",
                "dim3_code": d3,
            }
        )
    return pd.DataFrame(out)


class TestPaths(unittest.TestCase):
    def test_env_overrides(self):
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.dict(os.environ, {"NIH_DATA_ROOT": d}),
        ):
            self.assertEqual(gr.data_root(), Path(d).resolve())

    def test_default_is_main_checkout(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NIH_DATA_ROOT", None)
            root = gr.data_root()
        self.assertTrue((root / ".git").exists())


class TestScreeningReuse(unittest.TestCase):
    def test_imports_her_modules_and_palette(self):
        sc = gr.load_screening()
        for m in (sc.utils, sc.charts, sc.analyze):
            self.assertEqual(
                Path(m.__file__).resolve().parent, gr.SCREENING_DIR.resolve()
            )
        pal = gr.palette(sc.charts)
        self.assertEqual(pal["core"], sc.charts.CORE_COLOR)
        self.assertEqual(pal["Clinical"], sc.charts.GRANT_CATEGORY_COLORS["Clinical"])
        used = {pal["core"], pal["expanded"], pal["Clinical"], pal["Research"]}
        models = set(pal["models"].values())
        self.assertEqual(len(models), 3)
        self.assertFalse(models & used)
        self.assertTrue(models <= set(sc.charts.INSTITUTE_COLORS.values()))

    def test_capture_renderer_collects_tables(self):
        calls = []

        def make(name):
            def f(df, r, **kw):
                calls.append(name)
                if name == "C3":
                    r.institute_over_time(df, df.iloc[:, 0], "x.png")
                elif name in ("C5", "C6"):
                    r.term_by_category(
                        df, ("core" if name == "C5" else "expanded") + "_terms.png"
                    )
                else:
                    getattr(
                        r,
                        {
                            "C1": "spending_over_time",
                            "C2": "institute_allocation",
                            "C4": "category_over_time",
                        }[name],
                    )(df, "x.png")

            return f

        analyze = NS(
            spending_over_time=make("C1"),
            institute_allocation=make("C2"),
            institute_over_time=make("C3"),
            category_over_time=make("C4"),
            core_terms_by_category=make("C5"),
            expanded_terms_by_category=make("C6"),
        )
        t = gr.funding_tables(pd.DataFrame({"a": [1]}), analyze)
        self.assertEqual(sorted(t), ["C1", "C2", "C3", "C4", "C5", "C6"])
        self.assertIsInstance(t["C3"], tuple)


class TestFunding(unittest.TestCase):
    def test_summary(self):
        df = pd.DataFrame(
            {
                "FY": [2004, 2005, 2005, 2006],
                "ADMINISTERING_IC": ["CA", "CA", "HL", "AG"],
                "TOTAL_COST": [1e9, 2e9, float("nan"), 1e9],
                "EXPLICIT_BIOMARKER": [True, False, True, False],
                "MATCH_SOURCE": [
                    "keywords_only",
                    "keywords_only",
                    "abstract_only",
                    "keywords_only",
                ],
            }
        )
        s = gr.funding_summary(df)
        self.assertEqual((s["n_grants"], s["n_ic"], s["missing_cost"]), (4, 3, 1))
        self.assertEqual((s["core_n"], s["core_usd"], s["total_usd"]), (2, 1e9, 4e9))
        self.assertEqual((s["keyword_n"], s["abstract_only_n"]), (3, 1))
        self.assertEqual(gr.billions(4e9), "$4.0B")

    def test_term_table(self):
        cross = pd.DataFrame(
            {
                "term": ["a", "a", "b"],
                "category": ["Clinical", "Research", "Research"],
                "total_funding": [3.0, 1.0, 5.0],
                "grant_count": [2, 1, 4],
            }
        )
        t = gr.term_table(cross)
        self.assertEqual(t.term.tolist(), ["b", "a"])
        a = t.set_index("term").loc["a"]
        self.assertEqual((a["Clinical grants"], a["Total funding"]), (2, 4.0))
        self.assertAlmostEqual(a["Clinical share of funding"], 0.75)
        self.assertEqual(t.set_index("term").loc["b", "Clinical funding"], 0)

    def test_spread_labels(self):
        ys = [1.0, 1.01, 5.0]
        out = gr.spread_labels(ys, 0.5)
        self.assertGreaterEqual(abs(out[1] - out[0]), 0.5 - 1e-9)
        self.assertEqual(out[2], 5.0)
        self.assertAlmostEqual(out[0] + out[1], 2.01)  # symmetric push
        self.assertLess(out[0], out[1])


class TestSamples(unittest.TestCase):
    def test_read_queue_jsonl(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "queue.jsonl"
            p.write_text(
                json.dumps(
                    {
                        "application_id": 5,
                        "fy": "2020",
                        "ic": "CA",
                        "title": "T",
                        "abstract": "A",
                    }
                )
                + "\n"
            )
            r = gr.read_sample(p)
        self.assertEqual(
            r,
            [
                {
                    "APPLICATION_ID": "5",
                    "FY": "2020",
                    "ADMINISTERING_IC": "CA",
                    "PROJECT_TITLE": "T",
                    "ABSTRACT_TEXT": "A",
                }
            ],
        )

    def test_abstract_status_uses_grader_rule(self):
        recs = [
            {
                "APPLICATION_ID": "1",
                "PROJECT_TITLE": "A study",
                "ABSTRACT_TEXT": "Real text here.",
                "HAS_ABSTRACT": "True",
            },
            {
                "APPLICATION_ID": "2",
                "PROJECT_TITLE": "A study",
                "ABSTRACT_TEXT": "No abstract provided.",
                "HAS_ABSTRACT": "True",
            },
            {
                "APPLICATION_ID": "3",
                "PROJECT_TITLE": "A study",
                "ABSTRACT_TEXT": "",
                "HAS_ABSTRACT": "False",
            },
            {
                "APPLICATION_ID": "4",
                "PROJECT_TITLE": "A study of X",
                "ABSTRACT_TEXT": "A study of X.",
                "HAS_ABSTRACT": "True",
            },
        ]
        st = gr.abstract_status(recs).set_index("APPLICATION_ID")["unusable"].to_dict()
        self.assertEqual(
            st, {"1": "", "2": "placeholder", "3": "missing", "4": "title_only"}
        )

    def test_overview_counts(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.csv"
            pd.DataFrame(
                {
                    "APPLICATION_ID": ["1", "2"],
                    "FY": ["2004", "2006"],
                    "ADMINISTERING_IC": ["CA", "CA"],
                    "PROJECT_TITLE": ["t", "t"],
                    "ABSTRACT_TEXT": ["text", ""],
                    "HAS_ABSTRACT": ["True", "False"],
                }
            ).to_csv(p, index=False)
            ov, st = gr.sample_overview(
                Path(d), {"s": {"name": "S", "path": "s.csv", "design": ""}}
            )
        row = ov.iloc[0]
        self.assertEqual(
            (row["grants"], row["usable abstract"], row["unusable: missing"]), (2, 1, 1)
        )
        self.assertEqual((row["institutes"], row["fiscal years"]), ("CA", "2004-2006"))


class TestRuns(unittest.TestCase):
    def test_manifest_flags_by_log_file(self):
        runs = {
            "a": {"logs": ["logs/x/one.eval"]},
            "b": {"logs": ["logs/y/two.eval", "logs/z/three.eval"]},
            "c": {"logs": ["logs/w/four.jsonl"]},
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "manifest.csv"
            pd.DataFrame(
                {
                    "log_path": [
                        "logs/other/one.eval",
                        "logs/z/three.eval",
                        "logs/w/four.jsonl",
                    ],
                    "reason": ["CONSOLIDATED, USE THIS", "USE THIS", "superseded"],
                }
            ).to_csv(p, index=False)
            self.assertEqual(
                gr.manifest_flags(p, runs), {"a": True, "b": True, "c": False}
            )

    def test_merge_retry_only_fills_non_valid(self):
        base = [
            {"sample_id": "1", "status": "valid", "x": "a"},
            {"sample_id": "2", "status": "refused", "x": ""},
        ]
        retry = [
            {"sample_id": "1", "status": "valid", "x": "b"},
            {"sample_id": "2", "status": "valid", "x": "c"},
            {"sample_id": "3", "status": "valid", "x": "d"},
        ]
        out = gr.merge_retry(base, retry)
        self.assertEqual([r["x"] for r in out], ["a", "c"])

    def test_combine_runs(self):
        g = pd.concat(
            [
                _grades("p", [("1", "valid", "diagnostic", "x", "y")]),
                _grades("q", [("2", "valid", "diagnostic", "x", "y")]),
            ]
        )
        c = gr.combine_runs(g, ["p", "q"], "pq")
        self.assertEqual(set(c.run), {"pq"})
        self.assertEqual(len(c), 2)
        with self.assertRaises(ValueError):
            gr.combine_runs(pd.concat([g, g]), ["p", "q"], "pq")

    def test_status_table(self):
        g = _grades("r", [("1", "valid", "a", "b", "c"), ("2", "refused", "", "", "")])
        runs = {"r": dict(model="M", transport="T", sample="s", date="d", logs=[])}
        t = gr.run_status_table(
            g, runs, flags={"r": True}, samples={"s": {"name": "S"}}
        )
        row = t.iloc[0]
        self.assertEqual(
            (row["graded"], row["valid"], row["refused"], row["run log: USE THIS"]),
            (2, 1, 1, "yes"),
        )


class TestDistributions(unittest.TestCase):
    def setUp(self):
        self.v = gr.add_gate(
            _grades(
                "r",
                [
                    (
                        "1",
                        "valid",
                        "diagnostic",
                        "observational_cohort",
                        "correlational",
                    ),
                    ("2", "valid", "diagnostic", "experimental_rct", "correlational"),
                    ("3", "valid", "not_applicable", "", ""),
                    ("4", "valid", "disease_non_biomarker", "", ""),
                ],
            )
        )

    def test_gate(self):
        self.assertEqual(
            self.v.gate.tolist(),
            [gr.BIOMARKER, gr.BIOMARKER, "not_applicable", "disease_non_biomarker"],
        )

    def test_code_distribution(self):
        t = gr.code_distribution(self.v, "dim3_code", past_gate_only=True)
        self.assertEqual(t.loc["correlational", "r"], "100.0% (2)")
        self.assertEqual(t.loc["n grants", "r"], "2")
        t = gr.code_distribution(self.v, "gate", counts=False)
        self.assertEqual(t.loc[gr.BIOMARKER, "r"], "50.0%")

    def test_share_past_gate(self):
        t = gr.share_past_gate(self.v, "run").iloc[0]
        self.assertEqual((t["valid grants"], t["past Step 0"]), (4, 2))
        self.assertAlmostEqual(t["share past Step 0"], 0.5)


class TestAgreement(unittest.TestCase):
    def setUp(self):
        a = [
            ("1", "valid", "diagnostic", "x", "c"),
            ("2", "valid", "diagnostic", "x", "c"),
            ("3", "valid", "not_applicable", "", ""),
            ("4", "refused", "", "", ""),
            ("5", "valid", "monitoring", "y", "d"),
        ]
        b = [
            ("1", "valid", "diagnostic", "x", "c"),
            ("2", "valid", "monitoring", "x", "d"),
            ("3", "valid", "not_applicable", "", ""),
            ("4", "valid", "diagnostic", "x", "c"),
            ("5", "valid", "monitoring", "y", "d"),
            ("6", "valid", "diagnostic", "x", "c"),
        ]
        self.g = pd.concat([_grades("A", a), _grades("B", b)])

    def test_pair_frame(self):
        m, both = gr.pair_frame(self.g, "A", "B", exclude={"5"})
        self.assertEqual(len(m), 5)
        self.assertEqual(sorted(both.sample_id), ["1", "2", "3"])
        self.assertEqual(
            both.set_index("sample_id").loc["3", "gate_a"], "not_applicable"
        )

    def test_kappa_row_suppression_and_value(self):
        r = gr.kappa_row("x", list("ab"), list("ab"), min_n=10)
        self.assertTrue(r["kappa"].startswith("suppressed"))
        a, b = list("aabbaabbaabb"), list("aabbaabbaaba")
        r = gr.kappa_row("x", a, b, n_boot=50, min_n=10)
        self.assertEqual(r["n"], 12)
        self.assertEqual(r["kappa"], f"{gr.cohen_kappa(a, b):.2f}")

    def test_joint_agreement_counts(self):
        _, both = gr.pair_frame(self.g, "A", "B")
        _, full = gr.joint_agreement(both, n_boot=10, min_n=1)
        # grant 1 matches on all, 3 matches on the exit code, 5 matches on all; 2 differs
        self.assertEqual(full, {"n": 4, "all_match": 3})

    def test_agreement_table_shape(self):
        _, both = gr.pair_frame(self.g, "A", "B")
        t = gr.agreement_table(both, n_boot=10, min_n=1)
        self.assertEqual(len(t), 4)
        self.assertEqual(t.n.tolist(), [4, 3, 3, 3])

    def test_crosstab_square(self):
        ct = gr.crosstab(list("aab"), list("abc"), "A", "B")
        self.assertEqual(list(ct.index), list(ct.columns))
        self.assertEqual(ct.loc["a", "a"], 1)

    def test_code_table_suppresses_small(self):
        t = gr.code_table(list("aab"), list("abb"), "A", "B", min_n=10)
        self.assertTrue((t.kappa == "suppressed").all())
        self.assertFalse(math.isnan(t["n A"].sum()))


if __name__ == "__main__":
    unittest.main()
