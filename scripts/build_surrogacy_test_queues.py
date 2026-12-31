"""Build the grading queues for the surrogacy-codes experiments (Dec 2026).

Three queues, one row per screening unit (grant), in the format of the
earlier full-rubric queues (``data/full_rubric_queue_*.csv``):

* ``census``  -- every unit in the corpus that mentions a surrogate: NIH's
  keyword field (MATCHED_TERMS) has "surrogate endpoint", or the title or
  abstract matches SURROGATE_TEXT. Reproduces
  ``data/full_rubric_queue_surrogate_census_2004-2025.csv``.
* ``group_a`` -- units outside the census whose title/abstract matches
  GROUP_A_TEXT, or whose MATCHED_TERMS has "intermediate" or "endophenotyp".
  Tests the rubric on grants with surrogacy-adjacent language but no
  surrogate keyword.
* ``group_b`` -- units graded in the December full-rubric run (status
  ``valid`` in the December grade table), outside the census and group A,
  whose December primary or secondary Dimension 1 code is one of
  CO_OCCURRING_USES. Uses the record graded in December.

For census and group A the record is the unit's SCREEN_ABSTRACT record, the
same rule as the census queue. Writes ``<out_dir>/full_rubric_queue_<name>.csv``
and ``<out_dir>/surrogacy_test_queues_provenance.json``.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

SURROGATE_TEXT = r"surrogate (?:end ?points?|markers?|biomarkers?)"
GROUP_A_TEXT = (
    r"intermediate (?:end ?points?|biomarkers?|markers?|outcomes?)"
    r"|endophenotyp|proximal outcomes?|mechanistic outcomes?|early improvement"
)
GROUP_A_TERMS = r"intermediate|endophenotyp"
CO_OCCURRING_USES = {
    "efficacy_biomarker",
    "prognostic_risk",
    "pharmacodynamic",
    "monitoring",
    "susceptibility_risk",
    "diagnostic",
}
QUEUE_COLUMNS = [
    "ORDER",
    "APPLICATION_ID",
    "UNIT_ID",
    "FY",
    "ADMINISTERING_IC",
    "PROJECT_TITLE",
    "ABSTRACT_TEXT",
    "HAS_ABSTRACT",
    "SCREEN",
    "SCREEN_SOURCE",
]
CORPUS_COLUMNS = [
    "APPLICATION_ID",
    "SCREEN_UNIT_ID",
    "FY",
    "ADMINISTERING_IC",
    "PROJECT_TITLE",
    "ABSTRACT_TEXT",
    "MATCHED_TERMS",
    "SCREEN_ABSTRACT",
]


def flag_units(corpus: pd.DataFrame) -> tuple[set[str], set[str]]:
    """Return (census units, group A units); group A excludes the census."""
    text = (
        corpus["PROJECT_TITLE"].fillna("") + " " + corpus["ABSTRACT_TEXT"].fillna("")
    ).str.lower()
    terms = corpus["MATCHED_TERMS"].fillna("").str.lower()
    census = corpus["MATCHED_TERMS"].fillna("").str.contains(
        "surrogate endpoint"
    ) | text.str.contains(SURROGATE_TEXT)
    group_a = text.str.contains(GROUP_A_TEXT) | terms.str.contains(GROUP_A_TERMS)
    census_units = set(corpus.loc[census, "SCREEN_UNIT_ID"])
    return census_units, set(corpus.loc[group_a, "SCREEN_UNIT_ID"]) - census_units


def group_b_units(grades: pd.DataFrame, exclude: set[str]) -> set[str]:
    """Units graded in December, outside ``exclude``, with a co-occurring use."""
    g = grades[grades["status"] == "valid"]
    uses = g["dim1_primary"].isin(CO_OCCURRING_USES) | g["dim1_secondary"].isin(
        CO_OCCURRING_USES
    )
    return set(g.loc[uses, "unit_id"]) - exclude


def remaining_units(grades: pd.DataFrame, exclude: set[str]) -> set[str]:
    """Units fully graded in December (status valid) in none of the other queues.

    Units screened out at Step 0 (status screen_only) were never fully graded
    and are left out.
    """
    return set(grades.loc[grades["status"] == "valid", "unit_id"]) - exclude


def screen_records(corpus: pd.DataFrame, units: set[str], source: str) -> pd.DataFrame:
    """One row per unit: its SCREEN_ABSTRACT record, in queue format."""
    r = corpus[
        corpus["SCREEN_UNIT_ID"].isin(units)
        & (corpus["SCREEN_ABSTRACT"].astype(str) == "True")
    ]
    if r["SCREEN_UNIT_ID"].duplicated().any():
        raise ValueError(f"{source}: more than one SCREEN_ABSTRACT record for a unit")
    # Units with no SCREEN_ABSTRACT record (no usable abstract) are left out,
    # as in the census queue; main() records how many.
    return to_queue(r.rename(columns={"SCREEN_UNIT_ID": "UNIT_ID"}), source)


def to_queue(r: pd.DataFrame, source: str) -> pd.DataFrame:
    r = r.sort_values(["FY", "APPLICATION_ID"]).reset_index(drop=True).copy()
    r["ORDER"] = range(1, len(r) + 1)
    r["HAS_ABSTRACT"] = r["ABSTRACT_TEXT"].fillna("").str.strip().ne("")
    r["SCREEN"] = ""
    r["SCREEN_SOURCE"] = source
    return r[QUEUE_COLUMNS]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--corpus", type=Path, default=Path("data/nih_biomarker_corpus_2004-2025.csv")
    )
    p.add_argument(
        "--grades",
        type=Path,
        default=Path("logs/weave-pilot/2026-12-19/screen_to_grade.csv"),
        help="December grade table (unit_id, application_id, status, dim1_primary, dim1_secondary)",
    )
    p.add_argument(
        "--december-queues",
        type=Path,
        nargs="+",
        default=[
            Path("data/full_rubric_queue_20pct_screen_seed20261217.csv"),
            Path("data/full_rubric_queue_fy2025_20pct_seed20261218.csv"),
        ],
    )
    p.add_argument("--out-dir", type=Path, default=Path("data"))
    a = p.parse_args(argv)
    csv.field_size_limit(sys.maxsize)

    corpus = pd.read_csv(a.corpus, usecols=CORPUS_COLUMNS, dtype=str, low_memory=False)
    grades = pd.read_csv(a.grades, dtype=str).fillna("")
    census, group_a = flag_units(corpus)
    group_b = group_b_units(grades, census | group_a)

    dec = pd.concat(
        [pd.read_csv(q, dtype=str) for q in a.december_queues], ignore_index=True
    )

    def december_rows(units: set[str], name: str) -> pd.DataFrame:
        apps = set(grades.loc[grades["unit_id"].isin(units), "application_id"])
        rows = dec[dec["APPLICATION_ID"].isin(apps)].drop_duplicates("UNIT_ID")
        if set(rows["UNIT_ID"]) != units:
            raise ValueError(f"{name}: December queue rows do not cover every unit")
        return rows

    dec_b = december_rows(group_b, "group_b")
    rest = remaining_units(grades, census | group_a | group_b)
    dec_rest = december_rows(rest, "remaining")

    flagged = {
        "surrogate_census_2004-2025": len(census),
        "groupA_surrogacy_adjacent_2004-2025": len(group_a),
        "groupB_cooccurring_uses_dec2026": len(group_b),
        "remaining_dec2026": len(rest),
    }
    queues = {
        "surrogate_census_2004-2025": screen_records(
            corpus, census, "surrogate_census"
        ),
        "groupA_surrogacy_adjacent_2004-2025": screen_records(
            corpus, group_a, "group_a_surrogacy_adjacent"
        ),
        "groupB_cooccurring_uses_dec2026": to_queue(
            dec_b, "group_b_december_cooccurring_uses"
        ),
        "remaining_dec2026": to_queue(dec_rest, "december_remaining"),
    }
    a.out_dir.mkdir(parents=True, exist_ok=True)
    prov = {
        "inputs": {str(x): sha256(x) for x in [a.corpus, a.grades, *a.december_queues]},
        "rules": {
            "SURROGATE_TEXT": SURROGATE_TEXT,
            "GROUP_A_TEXT": GROUP_A_TEXT,
            "GROUP_A_TERMS": GROUP_A_TERMS,
            "CO_OCCURRING_USES": sorted(CO_OCCURRING_USES),
        },
        "queues": {},
    }
    for name, q in queues.items():
        out = a.out_dir / f"full_rubric_queue_{name}.csv"
        q.to_csv(out, index=False)
        prov["queues"][out.name] = {
            "rows": len(q),
            "units_flagged": flagged[name],
            "sha256": sha256(out),
        }
        print(f"{out}: {len(q)}")
    (a.out_dir / "surrogacy_test_queues_provenance.json").write_text(
        json.dumps(prov, indent=2) + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
