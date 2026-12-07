import unittest

from scripts.subsample_csv import allocate, filter_rows, subsample


def _rows():
    rows = []
    for i in range(100):
        rows.append(
            {
                "APPLICATION_ID": str(i),
                "ADMINISTERING_IC": ["CA", "HL", "AG"][i % 3] if i < 90 else "NS",
                "FY": str(2015 + i % 10),
                "HAS_ABSTRACT": "False" if i % 17 == 0 else "True",
            }
        )
    return rows


class TestFilter(unittest.TestCase):
    def test_exclude_fy_abstract(self):
        kept = filter_rows(
            _rows(), exclude_ic={"CA"}, fy_min=2020, fy_max=2024, require_abstract=True
        )
        self.assertTrue(kept)
        for r in kept:
            self.assertNotEqual(r["ADMINISTERING_IC"], "CA")
            self.assertTrue(2020 <= int(r["FY"]) <= 2024)
            self.assertEqual(r["HAS_ABSTRACT"], "True")


class TestAllocate(unittest.TestCase):
    def test_sums_to_n_and_is_proportional(self):
        alloc = allocate({"a": 60, "b": 30, "c": 10}, 10)
        self.assertEqual(alloc, {"a": 6, "b": 3, "c": 1})
        self.assertEqual(sum(allocate({"a": 7, "b": 7, "c": 7}, 10).values()), 10)

    def test_n_larger_than_total_takes_all(self):
        self.assertEqual(allocate({"a": 2, "b": 3}, 10), {"a": 2, "b": 3})


class TestSubsample(unittest.TestCase):
    def test_deterministic_and_sized(self):
        rows = _rows()
        a = subsample(rows, 20, seed=1, strata="ADMINISTERING_IC")
        b = subsample(rows, 20, seed=1, strata="ADMINISTERING_IC")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 20)
        self.assertEqual(len({r["APPLICATION_ID"] for r in a}), 20)

    def test_keeps_input_order(self):
        ids = [int(r["APPLICATION_ID"]) for r in subsample(_rows(), 15, seed=3)]
        self.assertEqual(ids, sorted(ids))


if __name__ == "__main__":
    unittest.main()
