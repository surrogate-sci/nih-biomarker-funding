import unittest

import pandas as pd

from scripts.build_surrogacy_test_queues import (
    flag_units,
    group_b_units,
    screen_records,
)


def corpus():
    return pd.DataFrame(
        {
            "APPLICATION_ID": ["1", "2", "3", "4", "5"],
            "SCREEN_UNIT_ID": ["U1", "U1", "U2", "U3", "U4"],
            "FY": ["2010", "2011", "2012", "2013", "2014"],
            "ADMINISTERING_IC": ["CA"] * 5,
            "PROJECT_TITLE": [
                "a surrogate endpoint",
                "x",
                "endophenotypes",
                "intermediate",
                "plain",
            ],
            "ABSTRACT_TEXT": ["abs", "abs", "abs", "abs", "abs"],
            "MATCHED_TERMS": ["", "", "", "intermediate endpoint", ""],
            "SCREEN_ABSTRACT": ["False", "True", "True", "True", "True"],
        }
    )


class FlagUnitsTest(unittest.TestCase):
    def test_census_and_group_a_are_disjoint(self):
        census, group_a = flag_units(corpus())
        self.assertEqual(census, {"U1"})
        self.assertEqual(group_a, {"U2", "U3"})

    def test_screen_record_chosen_per_unit(self):
        q = screen_records(corpus(), {"U1"}, "surrogate_census")
        self.assertEqual(list(q["APPLICATION_ID"]), ["2"])
        self.assertEqual(q["SCREEN_SOURCE"].iloc[0], "surrogate_census")


class GroupBTest(unittest.TestCase):
    def test_cooccurring_use_and_exclusion(self):
        g = pd.DataFrame(
            {
                "unit_id": ["U1", "U4", "U5", "U6"],
                "status": ["valid", "valid", "valid", "screen_only"],
                "dim1_primary": [
                    "diagnostic",
                    "safety",
                    "disease_non_biomarker",
                    "diagnostic",
                ],
                "dim1_secondary": ["", "monitoring", "", ""],
            }
        )
        self.assertEqual(group_b_units(g, exclude={"U1"}), {"U4"})


if __name__ == "__main__":
    unittest.main()


class RemainingUnitsTest(unittest.TestCase):
    def test_remaining_excludes_other_queues(self):
        from scripts.build_surrogacy_test_queues import remaining_units

        g = pd.DataFrame(
            {
                "unit_id": ["U1", "U2", "U5", "U6", "U7"],
                "status": ["valid", "valid", "valid", "valid", "screen_only"],
            }
        )
        self.assertEqual(remaining_units(g, {"U1", "U2"}), {"U5", "U6"})
