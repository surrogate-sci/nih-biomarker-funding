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


if __name__ == "__main__":
    unittest.main()
