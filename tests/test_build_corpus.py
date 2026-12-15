"""Tests for scripts.build_corpus and scripts.subproject_links (no network,
no data/, no ~/Downloads)."""

import unittest

import pandas as pd

from inspect_task import record_to_sample
from scripts import build_corpus as bc
from scripts.compare_abstract_sources import bulk_unusable_reason
from scripts.subproject_links import (
    DIFFERS,
    NOT_COMPARABLE,
    SAME,
    pool_records,
    subproject_relations,
)

TITLE = "Serum markers of early liver injury"
TEXT = "This project measures serum ALT and CRP in 300 adults over five years."
API = "Abstract from the API: we measure serum ALT in a cohort of 300 adults."


def work(text, title=TITLE, app="101"):
    return {"APPLICATION_ID": app, "FY": 2010, "PROJECT_TITLE": title,
            "ADMINISTERING_IC": "DK", "ABSTRACT_TEXT": text}  # fmt: skip


# The four unusable reasons, plus a usable text.
CASES = {
    "missing": "",
    "empty": "[unreadable] [unreadable]",
    "placeholder": "No abstract provided.",
    "title_only": TITLE + ".",
    "": TEXT,
}


class TestUsabilityRule(unittest.TestCase):
    def test_four_reasons_match_record_to_sample(self):
        for reason, text in CASES.items():
            with self.subTest(reason=reason or "usable"):
                w = work(text)
                md = record_to_sample(w).metadata
                self.assertEqual(md.get("abstract_unusable", ""), reason)
                self.assertEqual(bulk_unusable_reason(w), reason)
                self.assertEqual(bc.usability("101", TITLE, text), (not reason, reason))
                f = bc.abstract_fields(w, None)  # no API record
                self.assertEqual(f["ABSTRACT_UNUSABLE_REASON"], reason)
                self.assertEqual(f["ABSTRACT_USABLE"], str(not reason))


class TestPrecedence(unittest.TestCase):
    def test_usable_bulk_is_kept_even_when_api_has_text(self):
        f = bc.abstract_fields(work(TEXT), API)
        self.assertEqual(f["ABSTRACT_SOURCE"], "exporter_bulk")
        self.assertEqual(f["ABSTRACT_TEXT"], TEXT)
        self.assertEqual(f["API_STATE"], "")

    def test_usable_bulk_needs_no_api_lookup(self):
        f = bc.abstract_fields(work(TEXT))
        self.assertEqual(f["ABSTRACT_SOURCE"], "exporter_bulk")

    def test_unusable_bulk_without_lookup_raises(self):
        with self.assertRaises(KeyError):
            bc.abstract_fields(work(""))

    def test_api_used_only_when_bulk_unusable(self):
        for reason in ("missing", "empty", "placeholder", "title_only"):
            with self.subTest(reason=reason):
                f = bc.abstract_fields(work(CASES[reason]), API + "\x00")
                self.assertEqual(f["ABSTRACT_SOURCE"], "reporter_api")
                self.assertEqual(f["ABSTRACT_TEXT"], API)  # NUL removed
                self.assertEqual(f["BULK_UNUSABLE_REASON"], reason)
                self.assertEqual(f["ABSTRACT_USABLE"], "True")
                self.assertEqual(f["ABSTRACT_HASH"], bc.abstract_hash(API))

    def test_neither_usable_keeps_bulk_text(self):
        f = bc.abstract_fields(work("No abstract provided."), "No abstract available")
        self.assertEqual(f["ABSTRACT_SOURCE"], "none")
        self.assertEqual(f["ABSTRACT_TEXT"], "No abstract provided.")
        self.assertEqual(f["API_STATE"], "text")
        self.assertEqual(f["API_UNUSABLE_REASON"], "placeholder")
        self.assertEqual((f["ABSTRACT_USABLE"], f["ABSTRACT_HASH"]), ("False", ""))

    def test_api_states(self):
        self.assertEqual(
            bc.abstract_fields(work(""), None)["API_STATE"], "not_returned"
        )
        f = bc.abstract_fields(work(""), "  ")
        self.assertEqual(
            (f["API_STATE"], f["API_UNUSABLE_REASON"]), ("empty_record", "missing")
        )


class TestHash(unittest.TestCase):
    def test_hash_ignores_whitespace_and_unreadable(self):
        a = bc.abstract_hash("Serum ALT\n\n in  adults.")
        self.assertEqual(a, bc.abstract_hash("Serum ALT [unreadable] in adults."))
        self.assertNotEqual(a, bc.abstract_hash("Serum AST in adults."))


def corpus_row(app, fy, ic, unit, source, h=""):
    return {"APPLICATION_ID": app, "FY": str(fy), "ADMINISTERING_IC": ic,
            "SCREEN_UNIT_ID": unit, "ABSTRACT_SOURCE": source,
            "ABSTRACT_USABLE": str(source != "none"), "ABSTRACT_HASH": h,
            "ACTIVITY": "R01", "PROJECT_TITLE": "t", "BULK_UNUSABLE_REASON": "",
            "ABSTRACT_TEXT": "x"}  # fmt: skip


ROWS = [
    corpus_row("1", 2010, "CA", "R01CA1", "exporter_bulk", "h1"),
    corpus_row("2", 2011, "CA", "R01CA1", "exporter_bulk", "h1"),  # repeat
    corpus_row("3", 2011, "CA", "R01CA1", "reporter_api", "h2"),
    corpus_row("4", 2010, "ES", "P01ES1 / 7001", "exporter_bulk", "h1"),
    corpus_row("5", 2010, "ES", "P01ES1", "none"),
]


class TestTables(unittest.TestCase):
    def test_reconciliation_adds_up(self):
        t = bc.reconciliation(ROWS)
        self.assertEqual(int(t["records"].sum()), 5)
        self.assertEqual(t[["usable_bulk", "recovered_api", "still_unusable"]].sum().tolist(), [3, 1, 1])  # fmt: skip
        self.assertTrue(bc.reconciliation_ok(t, 5)[0])
        self.assertFalse(bc.reconciliation_ok(t, 6)[0])
        t.loc[0, "records"] += 1
        self.assertFalse(bc.reconciliation_ok(t, 5)[0])

    def test_distinct_pairs(self):
        # (R01CA1,h1), (R01CA1,h2), (P01ES1 / 7001,h1); the unusable row is not a call
        self.assertEqual(bc.distinct_pairs(ROWS), 3)

    def test_completeness(self):
        self.assertTrue(bc.completeness(["1", "2"], ["2", "1"])[0])
        self.assertFalse(bc.completeness(["1", "1"], ["1", "2"])[0])
        self.assertFalse(bc.completeness(["1", "2", "3"], ["1", "2"])[0])

    def test_spot_check_only_api_rows_and_seeded(self):
        rows = [
            corpus_row(str(i), 2010, "CA", "u", "reporter_api", "h") for i in range(80)
        ]
        rows += [corpus_row("999", 2010, "CA", "u", "exporter_bulk", "h")]
        a, b = bc.spot_check(rows), bc.spot_check(list(reversed(rows)))
        self.assertEqual(len(a), 50)
        self.assertEqual(a, b)
        self.assertNotIn("999", {r["APPLICATION_ID"] for r in a})


class TestPrecedenceCheck(unittest.TestCase):
    def test_detects_replaced_bulk(self):
        w = [work(TEXT, app="1"), work("", app="2")]
        cache = {"2": API}
        good = [
            {"ABSTRACT_SOURCE": "exporter_bulk", "ABSTRACT_TEXT": TEXT},
            {"ABSTRACT_SOURCE": "reporter_api", "ABSTRACT_TEXT": API},
        ]
        self.assertTrue(bc.check_precedence(good, w, cache)[0])
        bad = [{"ABSTRACT_SOURCE": "reporter_api", "ABSTRACT_TEXT": API}, good[1]]
        self.assertFalse(bc.check_precedence(bad, w, cache)[0])


class TestSubprojectUnits(unittest.TestCase):
    def test_relations_and_units(self):
        links = pd.DataFrame(
            {
                "app_id": ["10", "11", "12", "13", "14"],
                "core": ["P01A"] * 5,
                "fy": [2010] * 5,
                "subproject_id": ["", "7001", "7002", "7003", ""],
                "abstract_key": ["k0", "k0", "k1", "", "k9"],
            }
        )
        rel = subproject_relations(links)
        self.assertEqual(rel["relation"].tolist(), [SAME, DIFFERS, NOT_COMPARABLE])
        unified = pd.DataFrame(
            {
                "APPLICATION_ID": ["10", "11", "12", "13"],
                "FY": ["2010"] * 4,
                "CORE_PROJECT_NUM": ["P01A"] * 4,
                "ADMINISTERING_IC": ["CA"] * 4,
                "ACTIVITY": ["P01"] * 4,
                "NIH_SPENDING_CATS": [""] * 4,
                "TOTAL_COST": ["100", "", "", ""],
                "TOTAL_COST_SUB_PROJECT": ["", "10", "20", "30"],
            }
        )
        p = pool_records(unified, ["CA"], rel)
        self.assertEqual(
            p["unit_id"].tolist(), ["P01A", "P01A", "P01A / 7002", "P01A / 7003"]
        )


if __name__ == "__main__":
    unittest.main()
