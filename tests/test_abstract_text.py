"""Tests for scripts.abstract_text, scripts.reporter_api and
scripts.compare_abstract_sources (no network, no data/)."""

import csv
import io
import json
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path

from scripts import compare_abstract_sources as cas
from scripts import reporter_api
from scripts.abstract_text import Abstract, normalize, token_similarity, truncation

TEXT = "This project measures serum CRP in 300 adults over five years."


def http_error(code, headers=None):
    return urllib.error.HTTPError(
        reporter_api.API_URL, code, "err", headers or {}, None
    )


class FakeAPI:
    """Stand-in for reporter_api._post: texts by ID, optional scripted errors."""

    def __init__(self, texts, errors=None, page=None):
        self.texts = texts
        self.errors = list(errors or [])
        self.page = page  # records per response, to force pagination
        self.calls = []

    def __call__(self, ids, offset, limit):
        self.calls.append((list(ids), offset, limit))
        if self.errors:
            err = self.errors.pop(0)
            if err is not None:
                raise err
        recs = [
            {"appl_id": i, "abstract_text": self.texts[str(i)]}
            for i in ids
            if str(i) in self.texts
        ]
        size = min(limit, self.page or limit)
        return {"meta": {"total": len(recs)}, "results": recs[offset : offset + size]}


def no_sleep(_):
    pass


def fetch(ids, api, **kw):
    kw.setdefault("pause_s", 0)
    return reporter_api.fetch_abstracts(ids, post=api, sleep=no_sleep, **kw)


class TestNormalizeAndAbstract(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(
            normalize("Aim 1.\r\n\r\n[unreadable] Aim  2.\x00 "), "Aim 1. Aim 2."
        )
        self.assertEqual(normalize(None), "")

    def test_ids_and_fy_with_trailing_dot_zero(self):
        a = Abstract.from_bulk_row(
            {"APPLICATION_ID": " 7470733.0 ", "FY": "2008.0", "ABSTRACT_TEXT": "x"}
        )
        self.assertEqual((a.appl_id, a.fiscal_year), ("7470733", 2008))
        self.assertEqual(reporter_api.normalize_int(2008.0), 2008)

    def test_bad_id_rejected(self):
        with self.assertRaises(ValueError):
            reporter_api.normalize_int("74707x")
        with self.assertRaises(ValueError):
            Abstract("1", 2008, "x", "somewhere")


class TestWholeTextMeasures(unittest.TestCase):
    def test_similarity_whole_text_not_first_difference(self):
        a = "one two three four five six seven eight nine ten"
        self.assertEqual(token_similarity(a, a), 1.0)
        one_change = a.replace("two", "2")
        three_changes = one_change.replace("five", "5").replace("nine", "9")
        # every difference counts, not only the first
        self.assertAlmostEqual(token_similarity(a, one_change), 0.9)
        self.assertAlmostEqual(token_similarity(a, three_changes), 0.7)
        self.assertEqual(token_similarity(a, "x y z"), 0.0)

    def test_similarity_long_text_not_distorted_by_autojunk(self):
        # >200 tokens with a frequent token; autojunk would discard "the"
        a = " ".join(["the word"] * 300)
        self.assertEqual(token_similarity(a, a + " end"), 2 * 600 / 1201)

    def test_truncation(self):
        self.assertEqual(truncation(TEXT[:30], TEXT), "bulk_prefix_of_api")
        self.assertEqual(truncation(TEXT, TEXT[:30]), "api_prefix_of_bulk")
        self.assertEqual(truncation(TEXT, TEXT), "")
        self.assertEqual(truncation("", TEXT), "")  # empty is not truncation
        self.assertEqual(truncation("Other start", TEXT), "")


class TestReporterApi(unittest.TestCase):
    def test_batch_size_capped_at_500(self):
        with self.assertRaises(ValueError):
            fetch(["1"], FakeAPI({}), batch_size=501)

    def test_batches_and_limit(self):
        ids = [str(i) for i in range(1, 1201)]
        api = FakeAPI({i: f"t{i}" for i in ids})
        out = fetch(ids, api, batch_size=500)
        self.assertEqual(len(out), 1200)
        self.assertEqual([len(c[0]) for c in api.calls], [500, 500, 200])
        self.assertTrue(all(c[2] == 500 for c in api.calls))

    def test_paginates_until_total(self):
        ids = [str(i) for i in range(1, 8)]
        api = FakeAPI({i: f"t{i}" for i in ids}, page=3)
        out = fetch(ids, api, batch_size=7)
        self.assertEqual(out, {i: f"t{i}" for i in ids})
        self.assertEqual([c[1] for c in api.calls], [0, 3, 6])

    def test_not_returned_vs_empty_record(self):
        out = fetch(["1", "2.0"], FakeAPI({"2": ""}))
        self.assertEqual(out, {"1": None, "2": ""})

    def test_4xx_not_retried(self):
        api = FakeAPI({"1": "a", "2": "b"}, errors=[http_error(400)])
        with self.assertRaises(reporter_api.NonRetryableError):
            fetch(["1", "2"], api)
        self.assertEqual(len(api.calls), 1)  # no split, no retry

    def test_bad_id_raises_before_any_request(self):
        api = FakeAPI({})
        with self.assertRaises(ValueError):
            fetch(["1", "abc"], api)
        self.assertEqual(api.calls, [])

    def test_429_backs_off_with_retry_after(self):
        slept = []
        api = FakeAPI({"1": "a"}, errors=[http_error(429, {"Retry-After": "7"})])
        out = reporter_api.fetch_abstracts(
            ["1"], post=api, sleep=slept.append, pause_s=0
        )
        self.assertEqual(out, {"1": "a"})
        self.assertIn(7.0, slept)
        self.assertEqual(len(api.calls), 2)

    def test_5xx_splits_batch(self):
        api = FakeAPI({"1": "a", "2": "b"}, errors=[http_error(503)])
        self.assertEqual(fetch(["1", "2"], api), {"1": "a", "2": "b"})
        self.assertEqual([c[0] for c in api.calls], [[1, 2], [1], [2]])


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


class TestCompareScript(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_sample_covers_all_years_and_is_seeded(self):
        rows = [
            {"APPLICATION_ID": str(fy * 100 + i), "FY": fy}
            for fy in (2004, 2005, 2006)
            for i in range(10)
        ]
        s = cas.sample_rows(rows, 7, seed=1)
        self.assertEqual(
            [r["FY"] for r in s].count(2004), 3
        )  # remainder to earliest year
        self.assertEqual({r["FY"] for r in s}, {2004, 2005, 2006})
        self.assertEqual(s, cas.sample_rows(list(reversed(rows)), 7, seed=1))

    def test_grants_empty_in_bulk_are_kept_and_classified(self):
        frame = self.tmp / "frame.csv"
        write_csv(
            frame,
            [
                {"APPLICATION_ID": "11.0", "FY": "2008.0", "PROJECT_TITLE": "T1"},
                {"APPLICATION_ID": "12", "FY": "2008", "PROJECT_TITLE": "T2"},
                {"APPLICATION_ID": "13", "FY": "2008", "PROJECT_TITLE": "T3"},
            ],
        )
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerows([["APPLICATION_ID", "ABSTRACT_TEXT"], ["11", TEXT]])
        with zipfile.ZipFile(self.tmp / "RePORTER_PRJABS_C_FY2008.zip", "w") as z:
            z.writestr("abs.csv", buf.getvalue())

        rows = cas.sample_rows(cas.read_rows(frame), 3, seed=0)
        cas.attach_bulk_text(rows, self.tmp)
        by_id = {r["APPLICATION_ID"]: r for r in rows}
        self.assertEqual(by_id["12"]["ABSTRACT_TEXT"], "")  # absent from zip

        api = {"11": TEXT + " More aims.", "12": TEXT, "13": None}
        out = {
            r["APPLICATION_ID"]: cas.compare_row(r, api[r["APPLICATION_ID"]])
            for r in rows
        }
        self.assertEqual(out["11"]["coverage"], "both_usable")
        self.assertEqual(out["11"]["truncation"], "bulk_prefix_of_api")
        self.assertEqual(out["11"]["delta_words"], 2)
        self.assertEqual(out["12"]["coverage"], "bulk_unusable_api_usable")
        self.assertEqual(out["12"]["bulk_unusable"], "empty")
        self.assertEqual(out["12"]["similarity"], "")
        self.assertEqual(out["13"]["coverage"], "api_not_returned")
        summary = cas.summarize("t", frame, 0, list(out.values()))
        self.assertIn("| 2008 | 3 | 1 | 0 | 1 | 0 | 1 |", summary)

    def test_missing_zip_stops(self):
        with self.assertRaises(SystemExit):
            cas.attach_bulk_text([{"APPLICATION_ID": "1", "FY": 2009}], self.tmp)

    def test_zip_without_abstracts_stops(self):
        with zipfile.ZipFile(self.tmp / "RePORTER_PRJABS_C_FY2009.zip", "w") as z:
            z.writestr("readme.txt", "no csv")
        with self.assertRaises(SystemExit):
            cas.attach_bulk_text([{"APPLICATION_ID": "1", "FY": 2009}], self.tmp)

    def test_n_smaller_than_years_rejected(self):
        rows = [
            {"APPLICATION_ID": "1", "FY": 2004},
            {"APPLICATION_ID": "2", "FY": 2005},
        ]
        with self.assertRaises(ValueError):
            cas.sample_rows(rows, 1, seed=0)

    def test_placeholder_in_bulk(self):
        row = {"APPLICATION_ID": "1", "FY": 2008, "PROJECT_TITLE": "T",
               "ABSTRACT_TEXT": "No abstract provided."}  # fmt: skip
        out = cas.compare_row(row, TEXT)
        self.assertEqual(out["bulk_unusable"], "placeholder")
        self.assertEqual(out["coverage"], "bulk_unusable_api_usable")

    def test_cache_written_after_each_batch(self):
        cache = self.tmp / "api.json"

        def failing_fetch(ids, batch_size):
            yield {"1": "a", "2": None}
            raise reporter_api.NonRetryableError("HTTP 400")

        with self.assertRaises(reporter_api.NonRetryableError):
            cas.load_api_texts(["1", "2", "3"], cache, 2, fetch=failing_fetch)
        self.assertEqual(json.loads(cache.read_text()), {"1": "a", "2": None})

        def rest(ids, batch_size):
            self.assertEqual(ids, ["3"])  # cached IDs not fetched again
            yield {"3": "c"}

        out = cas.load_api_texts(["1", "2", "3"], cache, 2, fetch=rest)
        self.assertEqual(out, {"1": "a", "2": None, "3": "c"})


if __name__ == "__main__":
    unittest.main()
