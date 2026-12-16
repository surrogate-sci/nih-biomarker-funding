"""Tests for scripts/build_screen_review.py with synthetic rows (no real grades or abstracts)."""

import json
import tempfile
import unittest
from pathlib import Path

from scripts import build_screen_review as bsr


def luna_row(ident, primary, valid=True, source="pilot20k_dec4_dnb"):
    row = {
        "application_id": ident,
        "fy": "2016",
        "ic": "CA",
        "source": source,
        "valid": valid,
    }
    if valid:
        row["grade"] = {
            "biomarker_use": {"primary": primary, "secondary": None},
            "research_design": {"primary": None, "secondary": None},
            "evidence_strength": {"code": None},
            "key_phrases": [f"phrase {ident}"],
            "reasoning": f"luna reason {ident}",
        }
    else:
        row["error"] = "ValueError: not sealed"
    return row


def queue_row(ident):
    return {
        "application_id": ident,
        "title": f"Title {ident}",
        "abstract": f"Abstract with phrase {ident} inside.",
    }


def astra_grade(primary=bsr.DNB):
    return {
        "biomarker_use": {"primary": primary, "secondary": None},
        "key_phrases": ["astra phrase"],
        "reasoning": "astra reason",
    }


def fixture_rows():
    results = [
        luna_row("1", "diagnostic"),
        luna_row("2", "not_applicable"),
        luna_row("3", "biomarker_undecided"),
        luna_row("4", None, valid=False),
        luna_row("5", "susceptibility_risk", source=bsr.NIEHS_SOURCE),
    ] + [luna_row(str(i), bsr.DNB) for i in range(10, 30)]
    queue = [queue_row(r["application_id"]) for r in results]
    return results, queue


class TestJoinAndSplit(unittest.TestCase):
    def test_join_adds_title_and_abstract(self):
        results, queue = fixture_rows()
        rows = bsr.join_luna(results, queue)
        self.assertEqual(rows[0]["title"], "Title 1")
        self.assertIn("phrase 1", rows[0]["abstract"])

    def test_join_rejects_missing_queue_row_and_duplicates(self):
        results, queue = fixture_rows()
        with self.assertRaises(ValueError):
            bsr.join_luna(results, queue[1:])
        with self.assertRaises(ValueError):
            bsr.join_luna(results + [results[0]], queue)

    def test_moved_includes_not_applicable_excludes_invalid(self):
        rows = bsr.join_luna(*fixture_rows())
        moved, stayed, invalid = bsr.split_groups(rows, 5, seed=7)
        self.assertEqual(
            [r["application_id"] for r in moved], ["3", "1", "2", "5"]
        )  # sorted by Luna code: biomarker_undecided, diagnostic, not_applicable, susceptibility_risk
        self.assertEqual([r["application_id"] for r in invalid], ["4"])
        self.assertEqual(len(stayed), 5)
        self.assertTrue(all(bsr.luna_primary(r) == bsr.DNB for r in stayed))
        ids = {r["application_id"] for r in moved + stayed + invalid}
        self.assertEqual(len(ids), len(moved) + len(stayed) + len(invalid))

    def test_stayed_sample_independent_of_input_order(self):
        rows = bsr.join_luna(*fixture_rows())
        _, a, _ = bsr.split_groups(rows, 5, seed=20261216)
        _, b, _ = bsr.split_groups(list(reversed(rows)), 5, seed=20261216)
        self.assertEqual(
            [r["application_id"] for r in a], [r["application_id"] for r in b]
        )
        _, c, _ = bsr.split_groups(rows, 5, seed=1)
        self.assertNotEqual(
            [r["application_id"] for r in a], [r["application_id"] for r in c]
        )

    def test_too_many_stayed_requested(self):
        rows = bsr.join_luna(*fixture_rows())
        with self.assertRaises(ValueError):
            bsr.split_groups(rows, 999, seed=1)


class TestAstraJoin(unittest.TestCase):
    def test_score_metadata_converted(self):
        meta = {
            "dim1_primary": bsr.DNB,
            "dim1_secondary": None,
            "dim2_primary": None,
            "dim3_code": None,
            "key_phrases": ["k"],
            "reasoning": "r",
        }
        g = bsr.astra_from_score_metadata(meta)
        self.assertEqual(g["biomarker_use"]["primary"], bsr.DNB)
        self.assertEqual(g["key_phrases"], ["k"])
        self.assertEqual(g["reasoning"], "r")

    def test_niehs_uses_latest_valid_row(self):
        rows = [
            {"application_id": "5", "valid": True, "grade": astra_grade("safety")},
            {"application_id": "5", "valid": False, "grade": None},
            {"application_id": "5", "valid": True, "grade": astra_grade()},
        ]
        self.assertEqual(
            bsr.astra_from_niehs(rows)["5"]["biomarker_use"]["primary"], bsr.DNB
        )

    def test_attach_fails_on_missing_or_non_dnb(self):
        rows = bsr.join_luna(*fixture_rows())[:2]
        ok = bsr.attach_astra(rows, {"1": astra_grade(), "2": astra_grade()})
        self.assertEqual(ok[0]["astra_grade"]["reasoning"], "astra reason")
        with self.assertRaises(ValueError):
            bsr.attach_astra(rows, {"1": astra_grade()})
        with self.assertRaises(ValueError):
            bsr.attach_astra(rows, {"1": astra_grade(), "2": astra_grade("safety")})


class TestOutputs(unittest.TestCase):
    def records(self):
        rows = bsr.join_luna(*fixture_rows())
        moved, stayed, _ = bsr.split_groups(rows, 3, seed=1)
        astra = {r["application_id"]: astra_grade() for r in moved + stayed}
        return [
            bsr.review_record(r, bsr.GROUP_MOVED)
            for r in bsr.attach_astra(moved, astra)
        ] + [
            bsr.review_record(r, bsr.GROUP_STAYED)
            for r in bsr.attach_astra(stayed, astra)
        ]

    def test_eval_round_trip(self):
        from inspect_ai.log import read_eval_log, write_eval_log

        recs = self.records()
        log, run_id, _ = bsr.build_eval_log(recs, {"inputs": {"luna_results": "x"}})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / f"review_{run_id}.eval"
            write_eval_log(log, path)
            back = read_eval_log(path)
        self.assertEqual(len(back.samples), len(recs))
        by_id = {s.id: s for s in back.samples}  # Inspect sorts samples on read
        self.assertEqual(set(by_id), {r["application_id"] for r in recs})
        s = by_id["3"]
        self.assertTrue(s.input.startswith("Title: Title 3"))
        self.assertEqual(s.metadata["group"], bsr.GROUP_MOVED)
        self.assertEqual(s.metadata["astra_primary"], bsr.DNB)
        self.assertEqual(s.scores["luna_dim1"].value, "biomarker_undecided")
        self.assertEqual(
            json.loads(s.output.completion)["biomarker_use"]["primary"],
            "biomarker_undecided",
        )
        stayed = [r for r in recs if r["group"] == bsr.GROUP_STAYED]
        self.assertEqual(
            by_id[stayed[0]["application_id"]].metadata["group"], bsr.GROUP_STAYED
        )

    def test_html_embeds_data_safely(self):
        recs = self.records()
        recs[0]["abstract"] = "bad </script><b>x</b>"
        page = bsr.build_html(recs, ["diagnostic", bsr.DNB], "k")
        self.assertNotIn("</script><b>", page)
        self.assertIn('"luna_primary": "biomarker_undecided"', page)
        self.assertNotIn("__DATA__", page)


if __name__ == "__main__":
    unittest.main()
