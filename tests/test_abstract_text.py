"""Tests for scripts.abstract_text and scripts.reporter_api (no network, no data/)."""

import unittest
from unittest import mock

from scripts import reporter_api
from scripts.abstract_text import Abstract, biomarker_like, compare


def bulk(text, appl_id="1", fy="2008"):
    return Abstract.from_bulk_row(
        {"APPLICATION_ID": appl_id, "FY": fy, "ABSTRACT_TEXT": text}
    )


def api(text, appl_id="1"):
    return Abstract.from_api(appl_id, text, 2008)


class TestAbstract(unittest.TestCase):
    def test_bulk_row_fields(self):
        a = bulk("  Aims. ", appl_id=" 7470733 ")
        self.assertEqual((a.appl_id, a.fiscal_year, a.text), ("7470733", 2008, "Aims."))
        self.assertEqual(a.source, "exporter_bulk")

    def test_normalize_line_endings_nul_and_paragraphs(self):
        a = api("Aim 1.\r\n\r\nAim 2.\rDone\x00\x00")
        self.assertEqual(a.text, "Aim 1.\n\nAim 2.\nDone")
        self.assertEqual(a.nul_chars, 2)

    def test_unknown_source_rejected(self):
        with self.assertRaises(ValueError):
            Abstract("1", 2008, "x", "somewhere")


class TestQuality(unittest.TestCase):
    def test_counts(self):
        q = bulk(
            "[unreadable] The G?q and ?-catenin path; IFN?, eIF2? kinase. "
            "Why so fat? Ask (CRP)? Stra�e with ¿a."
        ).quality()
        self.assertEqual(q.unreadable_tokens, 1)
        self.assertEqual(q.substituted_qmarks, 4)  # G?q, ?-, IFN?, eIF2?
        self.assertEqual(q.replacement_chars, 1)
        self.assertEqual(q.inverted_qmarks, 1)
        self.assertFalse(q.empty or q.placeholder)
        self.assertTrue(q.has_losses)

    def test_clean_text_has_no_losses(self):
        self.assertFalse(api("Does Gαq bind β-catenin?").quality().has_losses)

    def test_empty_nul_and_placeholder(self):
        q = api("\x00" * 5).quality()
        self.assertTrue(q.empty)
        self.assertEqual(q.nul_chars, 5)
        self.assertTrue(bulk("[unreadable] [unreadable]").quality().empty)
        self.assertTrue(bulk("No abstract available.").quality().placeholder)


class TestCompare(unittest.TestCase):
    def test_same_text(self):
        self.assertEqual(compare(bulk("A b."), api("A b.\r\n")).category, "same_text")

    def test_whitespace_only(self):
        c = compare(bulk("Aim 1.  Aim 2."), api("Aim 1.\r\nAim 2."))
        self.assertEqual(c.category, "whitespace_only")

    def test_tokens_removed(self):
        c = compare(bulk("Aim 1.[unreadable]Aim 2."), api("Aim 1.\rAim 2."))
        self.assertEqual(c.category, "tokens_removed")
        self.assertEqual(c.restored, [])

    def test_tokens_removed_with_symbols(self):
        c = compare(bulk("Aim 1.[unreadable]TNF-? up."), api("Aim 1.\rTNF-α up."))
        self.assertEqual(c.category, "tokens_removed")
        self.assertEqual(c.restored_chars, "α")

    def test_symbols_restored(self):
        c = compare(
            bulk("A? and IL-1? at ? 2 ?fold?"),
            api("Aβ and IL-1β at ≥ 2 “fold”"),
        )
        self.assertEqual(c.category, "symbols_restored")
        self.assertEqual(c.restored_chars, "β≥“”")
        self.assertEqual(biomarker_like(c.restored), ["Aβ", "IL-1β", "≥ 2"])

    def test_bulk_replacement_char_restored(self):
        c = compare(bulk("Stra�e"), api("Straße"))
        self.assertEqual(c.category, "symbols_restored")

    def test_other_difference(self):
        c = compare(bulk('Aim 1. Study "x".'), api("Aim 1. Study 'x'."))
        self.assertEqual(c.category, "other_difference")
        self.assertIn('"x"', c.example_bulk)
        self.assertIn("'x'", c.example_api)

    def test_biomarker_like_skips_prose_symbols(self):
        self.assertEqual(biomarker_like([("–", "2005–2008"), ("β", "β")]), [])


class TestFetchAbstracts(unittest.TestCase):
    def test_batches_halve_on_failure(self):
        calls = []

        def fake_post(ids):
            calls.append(list(ids))
            if len(ids) > 2:
                raise ConnectionError("IncompleteRead")
            return {
                "results": [{"appl_id": int(i), "abstract_text": f"t{i}"} for i in ids]
            }

        with (
            mock.patch.object(reporter_api, "_post", side_effect=fake_post),
            mock.patch.object(reporter_api.time, "sleep"),
        ):
            out = reporter_api.fetch_abstracts(
                ["1", "2", "3", "4", "5", "1"], batch_size=4
            )
        self.assertEqual(out, {str(i): f"t{i}" for i in range(1, 6)})
        self.assertEqual(calls, [["1", "2", "3", "4"], ["1", "2"], ["3", "4"], ["5"]])

    def test_single_id_retries_then_raises(self):
        with (
            mock.patch.object(reporter_api, "_post", side_effect=OSError("down")) as p,
            mock.patch.object(reporter_api.time, "sleep"),
        ):
            with self.assertRaises(OSError):
                reporter_api.fetch_abstracts(["9"])
        self.assertEqual(p.call_count, reporter_api.MAX_SINGLE_RETRIES)


if __name__ == "__main__":
    unittest.main()
