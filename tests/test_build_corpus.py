"""Corpus tests using local fixtures and the tracked #58 recovery checks."""

import hashlib
import tempfile
import unittest
import zipfile
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from inspect_task import record_to_sample
from scripts import build_corpus as bc
from scripts.compare_abstract_sources import bulk_unusable_reason
from scripts.subproject_links import (
    DIFFERS,
    NOT_COMPARABLE,
    SAME,
    abstract_key,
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
        # (R01CA1,h1), (R01CA1,h2), (P01ES1 / 7001,h1); the unusable row has no pair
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


class TestRecoveryChecks(unittest.TestCase):
    def test_reference_is_available_without_local_recovery_files(self):
        for name, total, recovered in [
            ("pilot", 236, 171),
            ("nci", 56, 44),
            ("niehs", 132, 84),
        ]:
            checks = bc.recovery_checks(name)
            self.assertEqual(len(checks), total)
            self.assertEqual(sum(bool(h) for h in checks.values()), recovered)

    def test_recovery_match_requires_exact_text_and_source(self):
        expected = hashlib.sha256(API.encode()).hexdigest()
        row = {"ABSTRACT_TEXT": API, "ABSTRACT_SOURCE": "reporter_api"}
        self.assertTrue(bc.matches_recovery(row, expected))
        row["ABSTRACT_TEXT"] += " "
        self.assertFalse(bc.matches_recovery(row, expected))
        row.update(ABSTRACT_TEXT=API, ABSTRACT_SOURCE="exporter_bulk")
        self.assertFalse(bc.matches_recovery(row, expected))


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


PARENT_TEXT = "The center coordinates biomarker discovery across five cancer sites."


def regression_scope():
    """Shaped like U2CCA271894 FY2023: parent 10696069 has bulk text; parent
    11097584 and sub-projects 11097588/11097589 are blank in bulk and recovered
    from the API with the parent's text (different whitespace)."""
    ids = ["10696069", "11097584", "10696075", "11097588", "11097589"]
    scope = [
        {"APPLICATION_ID": a, "FY": "2023", "CORE_PROJECT_NUM": "U2CCA271894",
         "ADMINISTERING_IC": "CA", "ACTIVITY": "U2C", "NIH_SPENDING_CATS": "",
         "TOTAL_COST": tc, "TOTAL_COST_SUB_PROJECT": sc}
        for a, tc, sc in zip(ids, ["100", "50", "", "", ""], ["", "", "10", "10", "10"])
    ]  # fmt: skip
    links = pd.DataFrame(
        {
            "app_id": ids,
            "core": ["U2CCA271894"] * 5,
            "fy": [2023] * 5,
            "subproject_id": ["", "", "7813", "7813", "7814"],
            "abstract_key": abstract_key(
                pd.Series([PARENT_TEXT, "", PARENT_TEXT, "", ""])
            ),
        }
    )
    recovered = {a: "  " + PARENT_TEXT.replace(" ", "\n ") for a in ids[1:2] + ids[3:]}
    return scope, links, recovered


class TestUnitsAfterRecovery(unittest.TestCase):
    def test_fresh_recovery_through_screen_selection(self):
        scope, links, recovered = regression_scope()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / bc.UNIFIED).parent.mkdir()
            pd.DataFrame(scope).to_csv(root / bc.UNIFIED, index=False)
            projects = pd.DataFrame(scope)[["APPLICATION_ID", "CORE_PROJECT_NUM"]]
            projects["SUBPROJECT_ID"] = links["subproject_id"]
            projects["AWARD_NOTICE_DATE"] = ["", "2023-09-15", "", "2023-05-01", ""]
            projects.to_csv(root / "RePORTER_PRJ_C_FY2023.csv", index=False)
            with zipfile.ZipFile(root / "RePORTER_PRJABS_C_FY2023.zip", "w") as z:
                z.writestr(
                    "abs.csv",
                    f"APPLICATION_ID,ABSTRACT_TEXT\n10696069,{PARENT_TEXT}\n"
                    f"10696075,{PARENT_TEXT}\n",
                )

            def fetch(ids, batch_size):
                self.assertCountEqual(ids, recovered)
                yield recovered

            loader = partial(bc.load_api_texts, fetch=fetch)
            with patch.object(bc, "load_api_texts", loader):
                bc.cmd_recover(root, root, batch_size=500)
            _, _, _, cache, corpus, _ = bc.build_rows(root, root)
            self.assertEqual(cache, recovered)
            self.assertEqual({r["SCREEN_UNIT_ID"] for r in corpus}, {"U2CCA271894"})
            selected = [r for r in corpus if r["SCREEN_ABSTRACT"] == "True"]
            self.assertEqual([r["APPLICATION_ID"] for r in selected], ["11097584"])
            self.assertEqual(selected[0]["ABSTRACT_SOURCE"], "reporter_api")

    def test_guard_detects_whitespace_equivalent_parent_after_recovery(self):
        scope, links, recovered = regression_scope()
        for override, ok, n_bad in [(None, False, 2), (recovered, True, 0)]:
            units, _ = bc.unit_fields(scope, links, override)
            rows = [
                {
                    **r,
                    **u,
                    **bc.abstract_fields(
                        work(recovered.get(r["APPLICATION_ID"], PARENT_TEXT))
                    ),
                }
                for r, u in zip(scope, units)
            ]
            result, detail, residue = bc.check_own_units(rows)
            self.assertEqual(result, ok)
            self.assertTrue(detail.startswith(f"{n_bad} "))
            self.assertEqual(residue, 0)

    def test_recovered_subprojects_fold_into_parent(self):
        scope, links, recovered = regression_scope()
        before, _ = bc.unit_fields(scope, links)
        self.assertEqual(
            [u["SCREEN_UNIT_ID"] for u in before][3:],
            ["U2CCA271894 / 7813", "U2CCA271894 / 7814"],
        )
        after, _ = bc.unit_fields(scope, links, recovered)
        self.assertEqual({u["SCREEN_UNIT_ID"] for u in after}, {"U2CCA271894"})
        self.assertEqual([u["SUBPROJECT_RELATION"] for u in after][2:], [SAME] * 3)
        self.assertEqual([u["OWN_UNIT"] for u in after], ["False"] * 5)

    def test_recovered_text_can_differ_from_parent(self):
        scope, links, recovered = regression_scope()
        recovered["11097589"] = "A separate project on imaging response in sarcoma."
        after, _ = bc.unit_fields(scope, links, recovered)
        self.assertEqual(after[4]["SCREEN_UNIT_ID"], "U2CCA271894 / 7814")
        self.assertEqual(after[4]["SUBPROJECT_RELATION"], DIFFERS)

    def test_override_leaves_links_input_unchanged(self):
        _, links, recovered = regression_scope()
        keys = links["abstract_key"].tolist()
        out = bc.apply_recovered(links, recovered)
        self.assertEqual(links["abstract_key"].tolist(), keys)
        self.assertEqual(
            out.set_index("app_id").loc["11097588", "abstract_key"],
            abstract_key(pd.Series([PARENT_TEXT])).iloc[0],
        )
        # records not recovered keep their bulk key
        self.assertEqual(out["abstract_key"].iloc[0], keys[0])

    def test_recovered_texts_are_reporter_api_rows_only(self):
        rows = [
            {"APPLICATION_ID": "1", "ABSTRACT_SOURCE": "exporter_bulk", "ABSTRACT_TEXT": "a"},
            {"APPLICATION_ID": "2", "ABSTRACT_SOURCE": "reporter_api", "ABSTRACT_TEXT": "b"},
            {"APPLICATION_ID": "3", "ABSTRACT_SOURCE": "none", "ABSTRACT_TEXT": "c"},
        ]  # fmt: skip
        self.assertEqual(bc.recovered_texts(rows), {"2": "b"})


class TestAwardDate(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(bc.award_date("2004-08-18T00:00:00"), "2004-08-18")
        self.assertEqual(bc.award_date(" 2023-08-08 "), "2023-08-08")
        self.assertEqual(bc.award_date(""), "")
        self.assertEqual(bc.award_date(None), "")
        with self.assertRaises(ValueError):
            bc.award_date("08/18/2004")


def srow(app, fy, unit, usable=True, date="", h=None):
    return {"APPLICATION_ID": app, "FY": str(fy), "SCREEN_UNIT_ID": unit,
            "ABSTRACT_USABLE": str(usable), "AWARD_NOTICE_DATE": date,
            "ABSTRACT_HASH": (h or "h" + app) if usable else ""}  # fmt: skip


class TestScreenRecord(unittest.TestCase):
    def check(self, rows, expected):
        self.assertEqual(bc.screen_records(rows), expected)
        self.assertEqual(bc.screen_records(list(reversed(rows))), expected)

    def test_latest_usable_fiscal_year(self):
        rows = [srow("1", 2010, "U"), srow("2", 2012, "U"), srow("3", 2011, "U")]
        self.check(rows, {"U": "2"})

    def test_later_year_with_only_unusable_records_is_skipped(self):
        rows = [srow("1", 2010, "U"), srow("9", 2013, "U", usable=False)]
        self.check(rows, {"U": "1"})

    def test_unit_without_usable_abstract_has_no_screen_record(self):
        self.check([srow("1", 2010, "U", usable=False)], {})

    def test_latest_award_notice_date_wins(self):
        rows = [
            srow("200", 2012, "U", date="2012-03-01"),
            srow("100", 2012, "U", date="2012-09-15"),
        ]
        self.check(rows, {"U": "100"})

    def test_blank_date_ranks_below_any_date(self):
        rows = [srow("900", 2012, "U"), srow("100", 2012, "U", date="2012-01-02")]
        self.check(rows, {"U": "100"})

    def test_date_tie_then_highest_application_id_as_integer(self):
        rows = [
            srow("99", 2012, "U", date="2012-05-05"),
            srow("100", 2012, "U", date="2012-05-05"),
        ]
        self.check(rows, {"U": "100"})
        self.check([srow("99", 2012, "V"), srow("100", 2012, "V")], {"V": "100"})

    def test_tie_break_kinds(self):
        rows = [
            srow("1", 2012, "A", date="2012-01-01"), srow("2", 2012, "A", date="2012-02-01"),
            srow("3", 2012, "B", date="2012-01-01"), srow("4", 2012, "B", date="2012-01-01"),
            srow("5", 2012, "C"), srow("6", 2012, "C"),
            srow("7", 2012, "D", h="x"), srow("8", 2012, "D", h="x"),  # one distinct abstract
        ]  # fmt: skip
        chosen = bc.screen_records(rows)
        self.assertEqual(
            bc.tie_break_kinds(rows, chosen),
            {"A": "award notice date", "B": "application ID after a date tie",
             "C": "application ID (no award notice date)"},
        )  # fmt: skip


class TestLastFY(unittest.TestCase):
    NAMES = ("YEARS", "UNIFIED", "CORPUS", "OUT_DIR", "RECOVERY_STEM")

    def setUp(self):
        self.saved = {n: getattr(bc, n) for n in self.NAMES}

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(bc, n, v)

    def test_default_2024_keeps_original_paths(self):
        bc.set_last_fy(2024)
        self.assertEqual({n: getattr(bc, n) for n in self.NAMES}, self.saved)
        self.assertEqual(bc.YEARS, range(2004, 2025))
        self.assertEqual(bc.UNIFIED, "data/nih_biomarker_unified_2004-2024.csv")
        self.assertEqual(bc.CORPUS, "data/nih_biomarker_corpus_2004-2024.csv")
        self.assertEqual(bc.OUT_DIR, "data/derived/full-corpus")
        self.assertEqual(bc.RECOVERY_STEM, "corpus_13IC")

    def test_2025_paths_do_not_touch_2024_outputs(self):
        bc.set_last_fy(2025)
        self.assertEqual(bc.YEARS, range(2004, 2026))
        self.assertEqual(bc.UNIFIED, "data/nih_biomarker_unified_2004-2025.csv")
        self.assertEqual(bc.CORPUS, "data/nih_biomarker_corpus_2004-2025.csv")
        self.assertEqual(bc.OUT_DIR, "data/derived/full-corpus-2025")
        self.assertEqual(bc.RECOVERY_STEM, "corpus_13IC_2025")

    def test_switching_back_to_2024_restores_paths(self):
        bc.set_last_fy(2025)
        bc.set_last_fy(2024)
        self.assertEqual({n: getattr(bc, n) for n in self.NAMES}, self.saved)

    def test_main_default_is_2024(self):
        with patch.object(bc, "cmd_inventory") as inv:
            bc.main(["inventory", "--root", "/nonexistent"])
        inv.assert_called_once()
        self.assertEqual(bc.UNIFIED, "data/nih_biomarker_unified_2004-2024.csv")
        self.assertEqual(bc.OUT_DIR, "data/derived/full-corpus")


if __name__ == "__main__":
    unittest.main()
