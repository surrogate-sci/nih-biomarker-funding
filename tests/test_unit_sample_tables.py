"""unit_sample_tables.unit_dollars: sub-project costs move to their own units."""

import pandas as pd

from scripts.unit_sample_tables import unit_dollars


def test_unit_dollars_moves_own_unit_subproject_cost_off_the_parent():
    c = pd.DataFrame(
        {
            "APPLICATION_ID": [1, 2, 3, 4],
            "TOTAL_COST": [100.0, None, None, None],
            "TOTAL_COST_SUB_PROJECT": [None, 30.0, 20.0, 5.0],
            "IS_SUBPROJECT": [False, True, True, True],
            "OWN_UNIT": [False, True, False, True],
            "PARENT_APPLICATION_IDS": ["", "1", "1", "9"],
            "SCREEN_UNIT_ID": ["P", "P / 1", "P", "Q / 1"],
        }
    )
    d = unit_dollars(c)
    assert d["P"] == 70.0  # parent 100 minus own-unit sub 30; non-own sub 20 is inside the parent
    assert d["P / 1"] == 30.0
    assert d["Q / 1"] == 5.0  # parent not in corpus: keeps its own cost
