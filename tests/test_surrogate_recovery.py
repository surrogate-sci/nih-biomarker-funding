"""Offline tests for abstract recovery before surrogate retrieval (Task 2a).

Every HTTP call is replaced by a fake `post`; nothing here touches the network.
"""

import json
import tempfile
import unittest
from pathlib import Path

from scripts.keyword_terms import surrogate_matches
from scripts.recover_abstracts import (
    IncompleteApiPage,
    MalformedApiResponse,
    coverage_counts,
    load_search_cache,
    recover_for_search,
    search_abstract_fields,
    seed_search_cache,
)

TITLE = "Kidney function in older adults"
GOOD = "This project follows 400 older adults to measure decline in kidney function."


def row(app, text, fy=2012, title=TITLE):
    return {
        "APPLICATION_ID": str(app),
        "FY": fy,
        "PROJECT_TITLE": title,
        "ABSTRACT_TEXT": text,
    }


class FakeApi:
    """Records every request; answers from `records` ({appl_id: text})."""

    def __init__(self, records=None, fail_after=None, response=None):
        self.records = records or {}
        self.calls: list[list[int]] = []
        self.fail_after = fail_after
        self.response = response

    def __call__(self, appl_ids, offset, limit):
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            raise ConnectionResetError("simulated network failure")
        self.calls.append(list(appl_ids))
        if self.response is not None:
            return self.response(appl_ids, offset, limit)
        hits = [
            {"appl_id": a, "abstract_text": self.records[str(a)]}
            for a in appl_ids
            if str(a) in self.records
        ]
        page = hits[offset : offset + limit]
        return {"meta": {"total": len(hits)}, "results": page}

    @property
    def requested(self):
        return [a for call in self.calls for a in call]


def no_sleep(_):
    pass


class RecoveryTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.cache = self.tmp / "recovery"

    def tearDown(self):
        self._tmp.cleanup()

    def recover(self, rows, api, mode="fetch", **kw):
        return recover_for_search(
            rows, self.cache, mode, post=api, sleep=no_sleep, **kw
        )


class TestWhichRowsAreRecovered(RecoveryTestCase):
    def test_missing_abstract_gains_hit_from_api_text(self):
        r = row(101, "", title="Kidney function in older adults")
        self.assertEqual(surrogate_matches(r["PROJECT_TITLE"]), {})
        api = FakeApi({"101": "We validate eGFR slope as a proxy endpoint for ESKD."})
        texts = self.recover([r], api)
        self.assertEqual(api.requested, [101])
        fields = search_abstract_fields(r, texts)
        self.assertEqual(fields["ABSTRACT_SOURCE"], "reporter_api")
        self.assertEqual(fields["ABSTRACT_USABLE"], "True")
        self.assertIn("1_proxy", surrogate_matches(fields["SEARCH_ABSTRACT_TEXT"]))

    def test_usable_bulk_never_fetches(self):
        api = FakeApi({"102": "other text"})
        texts = self.recover([row(102, GOOD)], api)
        self.assertEqual(api.calls, [])
        self.assertEqual(texts, {})
        fields = search_abstract_fields(row(102, GOOD), texts)
        self.assertEqual(fields["ABSTRACT_SOURCE"], "exporter_bulk")
        self.assertEqual(fields["SEARCH_ABSTRACT_TEXT"], GOOD)

    def test_unusable_bulk_variants_fetch(self):
        rows = [
            row(201, "No abstract provided."),
            row(202, TITLE + "."),
            row(203, "[unreadable] [unreadable]"),
            row(204, ""),
        ]
        api = FakeApi()
        texts = self.recover(rows, api)
        self.assertEqual(sorted(api.requested), [201, 202, 203, 204])
        # No API record: every key is present with None.
        self.assertEqual(texts, {"201": None, "202": None, "203": None, "204": None})

    def test_short_genuine_text_is_usable(self):
        api = FakeApi()
        self.recover([row(205, "We study mice.")], api)
        self.assertEqual(api.calls, [])

    def test_cached_negative_is_never_requested_again(self):
        api = FakeApi({"302": ""})  # 301: no record; 302: record, no abstract
        rows = [row(301, ""), row(302, "")]
        first = self.recover(rows, api)
        self.assertEqual(first, {"301": None, "302": ""})
        api2 = FakeApi({"301": "late text", "302": "late text"})
        second = self.recover(rows, api2)
        self.assertEqual(api2.calls, [])
        self.assertEqual(second, first)


class TestKeysAndRestart(RecoveryTestCase):
    def test_id_in_two_years_one_query(self):
        rows = [row(11169374, "", fy=2024), row(11169374, "", fy=2025)]
        api = FakeApi({"11169374": GOOD})
        texts = self.recover(rows, api)
        self.assertEqual(api.requested, [11169374])
        for r in rows:
            f = search_abstract_fields(r, texts)
            self.assertEqual(f["ABSTRACT_SOURCE"], "reporter_api")

    def test_id_in_two_years_per_year_calls(self):
        api = FakeApi({"11169374": GOOD})
        self.recover([row(11169374, "", fy=2024)], api)
        texts = self.recover([row(11169374, "", fy=2025)], api)
        self.assertEqual(api.requested, [11169374])
        self.assertEqual(texts, {"11169374": GOOD})

    def test_restart_fetches_only_outstanding(self):
        rows = [row(a, "") for a in (401, 402, 403, 404)]
        api = FakeApi({"401": GOOD}, fail_after=1)
        with self.assertRaises(ConnectionResetError):
            self.recover(rows, api, batch_size=2)
        self.assertEqual(sorted(load_search_cache(self.cache)), ["401", "402"])
        api2 = FakeApi({"403": GOOD})
        texts = self.recover(rows, api2, batch_size=2)
        self.assertEqual(sorted(api2.requested), [403, 404])
        self.assertEqual(texts, {"401": GOOD, "402": None, "403": GOOD, "404": None})

    def test_cache_only_leaves_unseen_ids_pending(self):
        api = FakeApi({"501": GOOD})
        texts = self.recover([row(501, "")], api, mode="cache-only")
        self.assertEqual(api.calls, [])
        self.assertEqual(texts, {})
        f = search_abstract_fields(row(501, ""), texts)
        self.assertEqual(f["API_STATE"], "pending")
        self.assertEqual(f["ABSTRACT_SOURCE"], "none")
        self.assertEqual(f["SEARCH_ABSTRACT_TEXT"], "")

    def test_bad_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.recover([row(1, "")], FakeApi(), mode="online")


class TestBadResponsesAreNotNegatives(RecoveryTestCase):
    def test_malformed_response_raises_and_caches_nothing(self):
        api = FakeApi(response=lambda ids, o, n: {"error": "oops"})
        with self.assertRaises(MalformedApiResponse):
            self.recover([row(601, "")], api)
        self.assertEqual(load_search_cache(self.cache), {})

    def test_unrequested_id_in_response_raises(self):
        api = FakeApi(
            response=lambda ids, o, n: {
                "meta": {"total": 1},
                "results": [{"appl_id": 999, "abstract_text": "x"}],
            }
        )
        with self.assertRaises(MalformedApiResponse):
            self.recover([row(602, "")], api)
        self.assertEqual(load_search_cache(self.cache), {})

    def test_incomplete_page_raises(self):
        api = FakeApi(response=lambda ids, o, n: {"meta": {"total": 2}, "results": []})
        with self.assertRaises(IncompleteApiPage):
            self.recover([row(603, ""), row(604, "")], api)
        self.assertEqual(load_search_cache(self.cache), {})


class TestSeeding(RecoveryTestCase):
    def write(self, name, data):
        p = self.tmp / name
        p.write_text(json.dumps(data))
        return p

    def test_agreeing_sources_merge_and_are_left_unchanged(self):
        a = self.write("a.json", {"1": "x", "2": None})
        b = self.write("b.json", {"2": None, "3": ""})
        before = (a.read_bytes(), b.read_bytes())
        manifest = seed_search_cache(self.cache, [a, b, self.tmp / "absent.json"])
        self.assertEqual(load_search_cache(self.cache), {"1": "x", "2": None, "3": ""})
        self.assertEqual((a.read_bytes(), b.read_bytes()), before)
        self.assertEqual([s["keys"] for s in manifest["sources"]], [2, 2])
        self.assertTrue(all(len(s["sha256"]) == 64 for s in manifest["sources"]))
        self.assertEqual(manifest["missing_sources"], [str(self.tmp / "absent.json")])
        # Seeded keys are not requested.
        api = FakeApi()
        self.recover([row(1, ""), row(3, "")], api)
        self.assertEqual(api.calls, [])

    def test_disagreeing_sources_stop(self):
        a = self.write("a.json", {"1": "x"})
        b = self.write("b.json", {"1": "y"})
        with self.assertRaises(ValueError):
            seed_search_cache(self.cache, [a, b])

    def test_seed_is_frozen(self):
        a = self.write("a.json", {"1": "x"})
        seed_search_cache(self.cache, [a])
        a.write_text(json.dumps({"1": "x", "9": "new"}))
        seed_search_cache(self.cache, [a])  # second call keeps the first snapshot
        self.assertEqual(load_search_cache(self.cache), {"1": "x"})


class TestCoverage(unittest.TestCase):
    def test_counts(self):
        rows = [
            {"ABSTRACT_SOURCE": "exporter_bulk", "BULK_UNUSABLE_REASON": "", "API_STATE": "", "API_UNUSABLE_REASON": ""},
            {"ABSTRACT_SOURCE": "reporter_api", "BULK_UNUSABLE_REASON": "missing", "API_STATE": "text", "API_UNUSABLE_REASON": ""},
            {"ABSTRACT_SOURCE": "none", "BULK_UNUSABLE_REASON": "missing", "API_STATE": "empty_record", "API_UNUSABLE_REASON": "missing"},
            {"ABSTRACT_SOURCE": "none", "BULK_UNUSABLE_REASON": "placeholder", "API_STATE": "not_returned", "API_UNUSABLE_REASON": "not_returned"},
            {"ABSTRACT_SOURCE": "none", "BULK_UNUSABLE_REASON": "missing", "API_STATE": "text", "API_UNUSABLE_REASON": "placeholder"},
            {"ABSTRACT_SOURCE": "none", "BULK_UNUSABLE_REASON": "missing", "API_STATE": "pending", "API_UNUSABLE_REASON": ""},
        ]  # fmt: skip
        self.assertEqual(
            coverage_counts(rows),
            {
                "records": 6,
                "usable_bulk": 1,
                "bulk_unusable": 5,
                "attempted_recovery": 4,
                "usable_api": 1,
                "api_empty": 1,
                "api_not_returned": 1,
                "api_unusable_text": 1,
                "pending": 1,
                "no_usable_text": 4,
            },
        )


if __name__ == "__main__":
    unittest.main()
