"""Annual surrogate/proxy retrieval over raw ExPORTER files (Tasks 2b and 3).

Fixtures are tiny project CSVs and abstract zips written to a temp dir; the
RePORTER API is replaced by a fake `post`.
"""

import csv
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.filter_biomarker_projects import (
    NIH_ADMINISTERING_CODES,
    load_surrogate_year,
    write_surrogate_year,
)

PROJECT_COLS = [
    "APPLICATION_ID", "ACTIVITY", "ADMINISTERING_IC", "APPLICATION_TYPE",
    "CORE_PROJECT_NUM", "FUNDING_ICs", "FUNDING_MECHANISM", "FY", "IC_NAME",
    "NIH_SPENDING_CATS", "ORG_CITY", "ORG_COUNTRY", "ORG_NAME", "ORG_STATE",
    "PHR", "PI_NAMEs", "PROJECT_START", "PROJECT_END", "PROJECT_TERMS",
    "PROJECT_TITLE", "STUDY_SECTION", "STUDY_SECTION_NAME", "SUBPROJECT_ID",
    "DIRECT_COST_AMT", "INDIRECT_COST_AMT", "TOTAL_COST", "TOTAL_COST_SUB_PROJECT",
]  # fmt: skip

IC_NAMES = {
    "CA": "NATIONAL CANCER INSTITUTE",
    "NR": "NATIONAL INSTITUTE OF NURSING RESEARCH",
    "CX": "VETERANS AFFAIRS",
}


def proj(app, fy, ic="CA", title="", phr="", terms="", core=None, sub="",
         activity="R01", cats="Clinical Research"):  # fmt: skip
    r = dict.fromkeys(PROJECT_COLS, "")
    r.update(
        APPLICATION_ID=str(app), FY=str(fy), ADMINISTERING_IC=ic,
        IC_NAME=IC_NAMES.get(ic, "X"), PROJECT_TITLE=title, PHR=phr,
        PROJECT_TERMS=terms, CORE_PROJECT_NUM=core if core is not None else f"R01{ic}{app}",
        SUBPROJECT_ID=sub, ACTIVITY=activity, NIH_SPENDING_CATS=cats,
        TOTAL_COST="1000",
    )  # fmt: skip
    return r


GENERIC = "We will enroll 200 adults and measure outcomes over five years."

# FY2010: one record per scenario.
FY2010 = [
    # Existing biomarker title with its own hit; a methods term only in the abstract.
    (
        proj(
            1, 2010, title="Surrogate biomarker panel for colon cancer", core="P01CA1"
        ),
        "We evaluate the marker against the Prentice criteria in two trials.",
    ),
    # Relevance statement only.
    (
        proj(
            2,
            2010,
            title="Air pollution and asthma",
            phr="Traffic density is a proxy for exposure.",
        ),
        GENERIC,
    ),
    # Index entry only.
    (
        proj(3, 2010, title="Colon polyps", terms="Mice;intermediate endpoint;Rats"),
        GENERIC,
    ),
    # A distinct subproject of core P01CA1.
    (
        proj(
            4,
            2010,
            title="Project 2: Tissue studies",
            core="P01CA1",
            sub="7002",
            activity="P01",
        ),
        "Intermediate outcomes of polyp regression are measured.",
    ),
    # NIH code outside the original 13 institutes.
    (proj(5, 2010, ic="NR", title="Sleep as a proxy of recovery"), GENERIC),
    # Department of Veterans Affairs: not NIH.
    (proj(6, 2010, ic="CX", title="Surrogate markers in veterans"), GENERIC),
    # No hit.
    (proj(7, 2010, title="Colon cancer screening uptake"), GENERIC),
    # Facility title with an abstract-only hit; P30 without a clinical category.
    (
        proj(8, 2010, title="Administrative Core", activity="P30", cats="Cancer"),
        "The core supports proxy reporting of symptoms.",
    ),
    # Cross-entry index text must not become a phrase.
    (proj(9, 2010, title="Diet", terms="intermediate;outcome"), GENERIC),
]

# FY2011: spending categories blank on every record.
FY2011 = [
    # Application 1's core in another year, no hit this time.
    (
        proj(
            11,
            2011,
            title="Serum biomarker panel for colon cancer",
            core="P01CA1",
            cats="",
        ),
        GENERIC,
    ),
    # P30 with a hit in a year without spending categories.
    (
        proj(
            12,
            2011,
            title="Cancer center support: accelerated approval",
            activity="P30",
            cats="",
        ),
        GENERIC,
    ),
    # Missing from the abstract zip; API text carries the only hit.
    (proj(13, 2011, title="Kidney outcomes in older adults", cats=""), None),
]


def write_year(root: Path, fy: int, records, with_zip=True):
    with (root / f"RePORTER_PRJ_C_FY{fy}.csv").open(
        "w", newline="", encoding="utf-8"
    ) as f:
        w = csv.DictWriter(f, fieldnames=PROJECT_COLS, quoting=csv.QUOTE_ALL)
        w.writeheader()
        for p, _ in records:
            w.writerow(p)
    if not with_zip:
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["APPLICATION_ID", "ABSTRACT_TEXT"])
    for p, text in records:
        if text is not None:
            w.writerow([p["APPLICATION_ID"], text])
    w.writerow(["99999", "An abstract without a project row."])
    with zipfile.ZipFile(root / f"RePORTER_PRJABS_C_FY{fy}.zip", "w") as z:
        z.writestr(f"RePORTER_PRJABS_C_FY{fy}.csv", buf.getvalue())


def read_out(path: Path) -> dict[str, dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return {r["APPLICATION_ID"]: r for r in csv.DictReader(f)}


class AnnualTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.out = self.root / "hits"
        write_year(self.raw, 2010, FY2010)
        write_year(self.raw, 2011, FY2011)

    def tearDown(self):
        self._tmp.cleanup()

    def run_year(self, fy, api_texts=None):
        return write_surrogate_year(
            self.raw / f"RePORTER_PRJ_C_FY{fy}.csv", self.raw, fy, self.out,
            api_texts or {},
        )  # fmt: skip


class TestAnnualHits(AnnualTestCase):
    def test_codes_are_versioned(self):
        self.assertIn("OD", NIH_ADMINISTERING_CODES)
        self.assertEqual(len(NIH_ADMINISTERING_CODES), 41)

    def test_fields_searched_independently_and_kept(self):
        stats = self.run_year(2010)
        rows = read_out(self.out / "surrogate_FY2010.csv")
        self.assertEqual(sorted(rows, key=int), ["1", "2", "3", "4", "5", "8"])
        ev = json.loads(rows["1"]["SURROGATE_EVIDENCE"])
        self.assertEqual(set(ev), {"title", "abstract"})
        self.assertEqual(
            ev["abstract"], {"4_methods.prentice_criteria": ["prentice criteria"]}
        )
        self.assertEqual(rows["1"]["SURROGATE_TIERS"], "1|4")
        self.assertEqual(rows["1"]["SURROGATE_FIELDS"], "title|abstract")
        self.assertEqual(rows["2"]["SURROGATE_FIELDS"], "phr")
        self.assertEqual(rows["3"]["SURROGATE_FIELDS"], "terms")
        self.assertEqual(json.loads(rows["3"]["SURROGATE_EVIDENCE"])["terms"],
                         {"2_intermediate.intermediate": ["intermediate endpoint"]})  # fmt: skip
        self.assertEqual(stats["nih_records"], 8)
        self.assertEqual(stats["non_nih_excluded"], 1)
        self.assertEqual(stats["matched_records"], 6)
        self.assertEqual(stats["abstracts_without_project"], 1)

    def test_subproject_and_core_retained(self):
        self.run_year(2010)
        rows = read_out(self.out / "surrogate_FY2010.csv")
        self.assertEqual(rows["4"]["SUBPROJECT_ID"], "7002")
        self.assertEqual(rows["4"]["CORE_ID"], "P01CA1")
        self.assertEqual(rows["1"]["CORE_ID"], "P01CA1")
        self.assertEqual(rows["5"]["ADMINISTERING_IC"], "NR")
        self.assertEqual(rows["5"]["IN_ORIGINAL_13IC"], "False")
        self.assertEqual(rows["1"]["IN_ORIGINAL_13IC"], "True")

    def test_va_stays_outside(self):
        self.run_year(2010)
        self.assertNotIn("6", read_out(self.out / "surrogate_FY2010.csv"))
        codes = (self.out / "ic_codes_FY2010.csv").read_text()
        self.assertIn("CX", codes)

    def test_exact_triggering_years_survive(self):
        self.run_year(2010)
        self.run_year(2011, {"13": "We test eGFR slope as a proxy endpoint."})
        y10 = read_out(self.out / "surrogate_FY2010.csv")
        y11 = read_out(self.out / "surrogate_FY2011.csv")
        self.assertIn("1", y10)
        self.assertNotIn("11", y11)  # same core, no hit in FY2011
        self.assertEqual(y10["1"]["FY"], "2010")

    def test_audit_columns_recorded_not_applied(self):
        self.run_year(2010)
        self.run_year(2011, {"13": None})
        y10 = read_out(self.out / "surrogate_FY2010.csv")
        y11 = read_out(self.out / "surrogate_FY2011.csv")
        # Facility title checked on an abstract-only match, and kept.
        self.assertEqual(y10["8"]["FACILITY_TITLE"], "True")
        self.assertEqual(y10["8"]["SURROGATE_FIELDS"], "abstract")
        self.assertEqual(y10["1"]["FACILITY_TITLE"], "False")
        self.assertEqual(y10["8"]["P30_ELIGIBILITY"], "not_clinical")
        self.assertEqual(y10["1"]["P30_ELIGIBILITY"], "")
        self.assertEqual(y11["12"]["P30_ELIGIBILITY"], "spending_category_unavailable")

    def test_api_text_hit_and_coverage(self):
        stats = self.run_year(2011, {"13": "We test eGFR slope as a proxy endpoint."})
        y11 = read_out(self.out / "surrogate_FY2011.csv")
        self.assertEqual(y11["13"]["ABSTRACT_SOURCE"], "reporter_api")
        self.assertEqual(y11["13"]["HIT_WITHOUT_API"], "False")
        self.assertEqual(y11["12"]["HIT_WITHOUT_API"], "True")
        self.assertEqual(stats["api_only_matches"], 1)
        self.assertEqual(stats["usable_api"], 1)
        self.assertEqual(stats["pending"], 0)
        self.assertEqual(stats["complete"], 1)

    def test_pending_abstract_marks_year_partial(self):
        stats = self.run_year(2011, {})
        self.assertEqual(stats["pending"], 1)
        self.assertEqual(stats["complete"], 0)

    def test_missing_zip_reported_incomplete(self):
        write_year(
            self.raw, 2012, [(proj(21, 2012, title="proxy"), GENERIC)], with_zip=False
        )
        stats = self.run_year(2012)
        self.assertEqual(stats["complete"], 0)
        self.assertEqual(stats["abstract_zip_missing"], 1)
        self.assertFalse((self.out / "surrogate_FY2012.csv").exists())

    def test_load_attaches_bulk_text(self):
        loaded = load_surrogate_year(
            self.raw / "RePORTER_PRJ_C_FY2011.csv", self.raw, 2011
        )
        by_id = {r["APPLICATION_ID"]: r for r in loaded.rows}
        self.assertEqual(by_id["13"]["ABSTRACT_TEXT"], "")
        self.assertEqual(by_id["11"]["ABSTRACT_TEXT"], GENERIC)
        self.assertFalse(loaded.spending_cats_available)


class TestDriver(AnnualTestCase):
    def test_surrogate_pass_recovers_then_writes_manifest(self):
        from scripts.process_all_years import run_surrogate_pass

        calls = []

        def post(ids, offset, limit):
            calls.append(list(ids))
            return {
                "meta": {"total": 1},
                "results": [{"appl_id": 13, "abstract_text": "a proxy endpoint study"}],
            }

        manifest = run_surrogate_pass(
            years=[2010, 2011], raw_dir=self.raw, output_dir=self.out,
            cache_dir=self.root / "recovery", mode="fetch", seeds=[],
            post=post, sleep=lambda s: None,
        )  # fmt: skip
        self.assertEqual(calls, [[13]])
        self.assertTrue(manifest["complete"])
        self.assertEqual(sorted(manifest["years"]), ["2010", "2011"])
        self.assertTrue((self.out / "run_manifest.json").exists())
        cov = list(csv.DictReader((self.out / "coverage_by_fy.csv").open()))
        self.assertEqual([r["fy"] for r in cov], ["2010", "2011"])
        # Rerun in cache-only mode: nothing fetched, same result.
        manifest2 = run_surrogate_pass(
            years=[2011], raw_dir=self.raw, output_dir=self.root / "hits2",
            cache_dir=self.root / "recovery", mode="cache-only", seeds=[],
            post=post, sleep=lambda s: None,
        )  # fmt: skip
        self.assertEqual(len(calls), 1)
        self.assertTrue(manifest2["complete"])

    def test_cache_only_with_unseen_ids_is_partial(self):
        from scripts.process_all_years import run_surrogate_pass

        manifest = run_surrogate_pass(
            years=[2011], raw_dir=self.raw, output_dir=self.out,
            cache_dir=self.root / "recovery", mode="cache-only", seeds=[],
        )  # fmt: skip
        self.assertFalse(manifest["complete"])
        self.assertEqual(manifest["years"]["2011"]["pending"], 1)


# ---------------------------------------------------------------------------
# Task 3: augmented union
# ---------------------------------------------------------------------------

BASE_COLS = [
    "APPLICATION_ID", "FY", "CORE_PROJECT_NUM", "PROJECT_TITLE", "TOTAL_COST",
    "ADMINISTERING_IC", "EXPLICIT_BIOMARKER", "MATCHED_CORE_TERMS",
    "MATCHED_EXPANDED_TERMS", "MATCHED_TERMS", "PRIMARY_TERM", "MATCH_SOURCE",
]  # fmt: skip


def hit(app, fy, core, tiers_ev, sub="", title="t"):
    from scripts.filter_biomarker_projects import SURROGATE_COLUMNS

    r = dict.fromkeys(SURROGATE_COLUMNS, "")
    groups = sorted({rid.split(".")[0] for h in tiers_ev.values() for rid in h})
    r.update(
        APPLICATION_ID=str(app), FY=str(fy), CORE_PROJECT_NUM=core, CORE_ID=core,
        SUBPROJECT_ID=sub, PROJECT_TITLE=title, TOTAL_COST="5", ADMINISTERING_IC="CA",
        SURROGATE_TIERS="|".join(sorted({g[0] for g in groups})),
        SURROGATE_GROUPS="|".join(groups), SURROGATE_FIELDS="|".join(tiers_ev),
        SURROGATE_EVIDENCE=json.dumps(tiers_ev), HIT_WITHOUT_API="True",
        SURROGATE_SEARCH_VERSION="124-v1", ABSTRACT_SOURCE="exporter_bulk",
        ABSTRACT_USABLE="True", IN_ORIGINAL_13IC="True",
    )  # fmt: skip
    return r


class UnionTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.hits = self.root / "hits"
        self.hits.mkdir()
        self.base = self.root / "base.csv"
        self.write_base(
            [
                # Baseline record that the new search also hits, in two tiers.
                {"APPLICATION_ID": "1", "FY": "2010", "CORE_PROJECT_NUM": "P01CA1",
                 "PROJECT_TITLE": "Surrogate panel", "TOTAL_COST": "0010",
                 "ADMINISTERING_IC": "CA", "EXPLICIT_BIOMARKER": "TRUE",
                 "MATCHED_CORE_TERMS": "biomarker", "MATCHED_TERMS": "biomarker",
                 "PRIMARY_TERM": "biomarker", "MATCH_SOURCE": "keywords_only"},
                # Baseline record without a surrogate hit.
                {"APPLICATION_ID": "7", "FY": "2009", "CORE_PROJECT_NUM": "",
                 "PROJECT_TITLE": "Other", "TOTAL_COST": "", "ADMINISTERING_IC": "DK",
                 "MATCH_SOURCE": "abstract_only"},
            ]
        )  # fmt: skip
        self.years = {
            2010: [
                hit(1, 2010, "P01CA1", {"title": {"1_surrogate.surrog": ["surrogate"]},
                                        "abstract": {"2_intermediate.intermediate": ["intermediate outcome"]}}),
                # New application under the existing core.
                hit(4, 2010, "P01CA1", {"abstract": {"1_proxy.proxy": ["proxy"]}}, sub="7002"),
            ],
            2011: [
                # New core.
                hit(12, 2011, "R01CA12", {"terms": {"4_methods.prentice_criteria": ["prentice criteria"]}}),
            ],
        }  # fmt: skip

    def tearDown(self):
        self._tmp.cleanup()

    def write_base(self, rows):
        with self.base.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=BASE_COLS, restval="")
            w.writeheader()
            w.writerows(rows)

    def write_hits(self, omit=()):
        from scripts.filter_biomarker_projects import SURROGATE_COLUMNS
        from scripts.process_all_years import _file_info

        years = {}
        for fy, rows in self.years.items():
            path = self.hits / f"surrogate_FY{fy}.csv"
            with path.open("w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=SURROGATE_COLUMNS)
                w.writeheader()
                w.writerows(rows)
            years[str(fy)] = {"fy": fy, "complete": 1, "output": _file_info(path)}
        for fy in omit:
            (self.hits / f"surrogate_FY{fy}.csv").unlink()
        manifest = {
            "complete": True,
            "requested_years": sorted(self.years),
            "years": years,
            "surrogate_search_version": "124-v1",
        }
        (self.hits / "run_manifest.json").write_text(json.dumps(manifest))

    def augment(self, out=None):
        from scripts.create_unified_dataset import augment_union

        return augment_union(self.base, self.hits, out or self.root / "out" / "aug.csv")


class TestAugmentedUnion(UnionTestCase):
    def test_union_rows_cores_and_unchanged_baseline(self):
        self.write_hits()
        summary = self.augment()
        out = self.root / "out"
        with (out / "aug.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        keys = [(r["APPLICATION_ID"], r["FY"]) for r in rows]
        self.assertEqual(
            keys, [("1", "2010"), ("7", "2009"), ("4", "2010"), ("12", "2011")]
        )
        b1, b7, n4, n12 = rows
        with self.base.open(newline="") as f:
            base = list(csv.DictReader(f))
        for k in BASE_COLS:
            self.assertEqual(b1[k], base[0][k])
            self.assertEqual(b7[k], base[1][k])
        self.assertEqual(b1["TOTAL_COST"], "0010")  # values are not re-parsed
        self.assertEqual(b1["IN_LEGACY_UNION"], "True")
        self.assertEqual(b1["SURROGATE_TIERS"], "1|2")
        self.assertEqual(
            set(json.loads(b1["SURROGATE_EVIDENCE"])), {"title", "abstract"}
        )
        self.assertEqual(b7["SURROGATE_TIERS"], "")
        self.assertEqual(n4["IN_LEGACY_UNION"], "False")
        self.assertEqual(n4["MATCH_SOURCE"], "")
        self.assertEqual(n4["EXPLICIT_BIOMARKER"], "")
        self.assertEqual(n4["CORE_PROJECT_NUM"], "P01CA1")
        self.assertEqual(n12["SURROGATE_SEARCH_VERSION"], "124-v1")

        with (out / "aug_hits.csv").open(newline="") as f:
            hits = list(csv.DictReader(f))
        self.assertEqual(len(hits), 3)
        self.assertEqual({h["SUBPROJECT_ID"] for h in hits}, {"", "7002"})
        with (out / "aug_cores.csv").open(newline="") as f:
            cores = {r["CORE_ID"]: r for r in csv.DictReader(f)}
        self.assertEqual(set(cores), {"P01CA1", "R01CA12"})
        self.assertEqual(cores["P01CA1"]["CORE_TIERS"], "1|2")
        self.assertEqual(cores["P01CA1"]["TRIGGERING_RECORDS"], "1:2010;4:2010")
        self.assertEqual(cores["P01CA1"]["IN_LEGACY_UNION_CORE"], "True")
        self.assertEqual(cores["P01CA1"]["NEW_AWARD_RECORDS"], "1")
        self.assertEqual(cores["R01CA12"]["IN_LEGACY_UNION_CORE"], "False")
        self.assertEqual(summary["union_records"], 4)
        self.assertEqual(summary["new_award_records"], 2)
        self.assertEqual(summary["new_cores"], 1)
        self.assertEqual(summary["matched_cores"], 2)
        manifest = json.loads((out / "aug_manifest.json").read_text())
        self.assertEqual(len(manifest["baseline"]["sha256"]), 64)
        self.assertEqual(sorted(manifest["annual_files"]), ["2010", "2011"])

    def test_bulk_only_tiers_exclude_api_abstract_evidence(self):
        h = hit(20, 2011, "R01CA20", {"title": {"1_proxy.proxy": ["proxy"]},
                                      "abstract": {"4_methods.prentice_criteria": ["prentice criteria"]}})  # fmt: skip
        h["ABSTRACT_SOURCE"] = "reporter_api"
        self.years[2011].append(h)
        self.write_hits()
        summary = self.augment()
        self.assertEqual(summary["cores_by_tier"]["4"], 2)
        self.assertEqual(summary["bulk_only"]["cores_by_tier"]["4"], 1)
        self.assertEqual(summary["bulk_only"]["cores_by_tier"]["1"], 2)

    def test_conflicting_duplicate_keys_fail(self):
        self.years[2010].append(
            hit(4, 2010, "P01CA1", {"title": {"1_proxy.proxy": ["proxies"]}})
        )
        self.write_hits()
        with self.assertRaises(ValueError):
            self.augment()

    def test_conflicting_baseline_duplicates_fail(self):
        with self.base.open("a", newline="") as f:
            f.write("1,2010,P01CA1,Changed title,,CA,,,,,,\n")
        self.write_hits()
        with self.assertRaises(ValueError):
            self.augment()

    def test_omitted_year_detected(self):
        self.write_hits(omit=[2011])
        with self.assertRaises(FileNotFoundError):
            self.augment()

    def test_changed_annual_file_detected(self):
        self.write_hits()
        with (self.hits / "surrogate_FY2011.csv").open("a") as f:
            f.write("\n")
        with self.assertRaises(ValueError):
            self.augment()

    def test_incomplete_run_refused(self):
        self.write_hits()
        m = json.loads((self.hits / "run_manifest.json").read_text())
        m["complete"] = False
        (self.hits / "run_manifest.json").write_text(json.dumps(m))
        with self.assertRaises(ValueError):
            self.augment()

    def test_write_to_baseline_refused(self):
        self.write_hits()
        before = self.base.read_bytes()
        with self.assertRaises(ValueError):
            self.augment(out=self.base)
        self.assertEqual(self.base.read_bytes(), before)

    def test_cli_requires_all_three_flags(self):
        from scripts.create_unified_dataset import main

        with self.assertRaises(SystemExit):
            main(
                ["--augment-from", str(self.base), "--output", str(self.root / "x.csv")]
            )

    def test_default_mode_unchanged(self):
        from scripts.create_unified_dataset import main

        kw = self.root / "filtered" / "keywords"
        kw.mkdir(parents=True)
        (kw / "biomarker_FY2010.csv").write_text(
            "APPLICATION_ID,FY,PROJECT_TITLE,MATCHED_TERMS\n5,2010,Biomarker study,biomarker\n"
        )
        out = self.root / "legacy_union.csv"
        main(["--filtered-dir", str(self.root / "filtered"), "--output", str(out)])
        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["MATCH_SOURCE"], "keywords_only")
        self.assertNotIn("IN_LEGACY_UNION", rows[0])


class TestPilotReconciliation(unittest.TestCase):
    def test_compare_classifies_differences(self):
        from scripts.compare_surrogate_pilot import compare

        rows = {
            ("1", 2010): {"ABSTRACT_USABLE": "True", "ABSTRACT_SOURCE": "exporter_bulk",
                          "BULK_UNUSABLE_REASON": ""},
            ("2", 2010): {"ABSTRACT_USABLE": "True", "ABSTRACT_SOURCE": "reporter_api",
                          "BULK_UNUSABLE_REASON": "missing"},
        }  # fmt: skip
        mine = {
            ("1", 2010): {"title": {"1_surrogate"}},
            ("2", 2010): {"abstract": {"1_proxy"}},
        }
        pilot = {
            ("1", 2010): {"title": {"1_surrogate"}},
            ("3", 2011): {"title": {"1_proxy"}},
        }
        diffs = compare("with_api", mine, pilot, rows, {}, {})
        got = {(d["application_id"], d["kind"], d["cause"]) for d in diffs}
        self.assertEqual(
            got,
            {
                ("2", "only_this_run", "api_text"),
                ("3", "only_pilot", "metadata_only_in_pilot"),
            },
        )


if __name__ == "__main__":
    unittest.main()
