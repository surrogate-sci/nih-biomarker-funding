"""Tests for keyword matching logic."""

import unittest


class TestContainsBiomarkerTerms(unittest.TestCase):
    def test_simple_match(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertTrue(
            contains_biomarker_terms("This is a biomarker study", ["biomarker"])
        )

    def test_no_match(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertFalse(
            contains_biomarker_terms("This is a cancer study", ["biomarker"])
        )

    def test_and_condition_match(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertTrue(
            contains_biomarker_terms("clinical omics study", ["clinical+omics"])
        )

    def test_and_condition_partial(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertFalse(contains_biomarker_terms("clinical study", ["clinical+omics"]))

    def test_case_insensitive(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertTrue(contains_biomarker_terms("BIOMARKER study", ["biomarker"]))

    def test_empty_text(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertFalse(contains_biomarker_terms("", ["biomarker"]))

    def test_none_text(self):
        from scripts.keyword_terms import contains_biomarker_terms

        self.assertFalse(contains_biomarker_terms(None, ["biomarker"]))

    def test_core_terms_defined(self):
        from scripts.keyword_terms import CORE_BIOMARKER_TERMS

        self.assertEqual(len(CORE_BIOMARKER_TERMS), 13)
        self.assertIn("biomarker", CORE_BIOMARKER_TERMS)

    def test_expanded_terms_defined(self):
        from scripts.keyword_terms import EXPANDED_BIOMARKER_TERMS

        self.assertEqual(len(EXPANDED_BIOMARKER_TERMS), 36)
        self.assertIn("endophenotype", EXPANDED_BIOMARKER_TERMS)


class TestPrimaryTerm(unittest.TestCase):
    def test_specific_wins_over_generic(self):
        from scripts.keyword_terms import primary_term

        self.assertEqual(
            primary_term(["biomarker", "surrogate endpoint"]), "surrogate endpoint"
        )

    def test_imaging_marker_over_biomarker(self):
        from scripts.keyword_terms import primary_term

        self.assertEqual(
            primary_term(["biomarker", "imaging marker"]), "imaging marker"
        )

    def test_clinical_omics_over_biomarker(self):
        from scripts.keyword_terms import primary_term

        self.assertEqual(
            primary_term(["biomarker", "clinical+omics"]), "clinical+omics"
        )

    def test_single_term(self):
        from scripts.keyword_terms import primary_term

        self.assertEqual(primary_term(["biomarker"]), "biomarker")

    def test_empty_list(self):
        from scripts.keyword_terms import primary_term

        self.assertEqual(primary_term([]), "")

    def test_biomarker_is_lowest_priority(self):
        from scripts.keyword_terms import TERM_PRIORITY

        # biomarker should be last in priority
        self.assertEqual(TERM_PRIORITY[-1], "biomarker")

    def test_all_expanded_terms_in_priority(self):
        from scripts.keyword_terms import TERM_PRIORITY, EXPANDED_BIOMARKER_TERMS

        for term in EXPANDED_BIOMARKER_TERMS:
            self.assertIn(term, TERM_PRIORITY, f"{term} missing from TERM_PRIORITY")


# Table of (text, expected groups) for the versioned surrogate/proxy search.
W2 = "alpha beta"  # two intervening words (allowed for 0-2 rules)
W3 = "alpha beta gamma"  # three (rejected by 0-2 rules, allowed by 0-3)
W4 = "alpha beta gamma delta"  # four (rejected by 0-3 rules)
W8 = " ".join(["w"] * 8)
W9 = " ".join(["w"] * 9)

SURROGATE_CASES = [
    # Tier 1
    ("a surrogate marker of disease", {"1_surrogate"}),
    ("surrogacy of the response", {"1_surrogate"}),
    ("a surogate measure", {"1_surrogate"}),
    ("used as a proxy", {"1_proxy"}),
    ("several proxies", {"1_proxy"}),
    ("proxying, in lieu of biopsy, substitute for survival", set()),
    # Tier 2
    ("intermediate endpoint", {"2_intermediate"}),
    ("intermediate end point", {"2_intermediate"}),
    ("intermediate outcomes", {"2_intermediate"}),
    ("intermediate markers", {"2_intermediate"}),
    ("intermediate biomarker", {"2_intermediate"}),
    (f"intermediate {W2} outcome", {"2_intermediate"}),
    (f"intermediate {W3} outcome", set()),
    ("proximal outcome", {"2_proximal"}),
    (f"proximal {W2} endpoints", {"2_proximal"}),
    (f"proximal {W3} endpoints", set()),
    ("proximal marker", set()),
    ("early endpoint", {"2_early"}),
    (f"early {W2} end points", {"2_early"}),
    (f"early {W3} end points", set()),
    ("early outcome", set()),
    # Tier 4 regulatory
    ("reasonably likely to predict clinical benefit", {"4_regulatory"}),
    (f"reasonably likely to predict {W3} clinical benefit", {"4_regulatory"}),
    (f"reasonably likely to predict {W4} clinical benefit", set()),
    ("accelerated approval", {"4_regulatory"}),
    ("biomarker qualification", {"4_regulatory"}),
    ("qualification of biomarkers", {"4_regulatory"}),
    (f"qualification of {W3} biomarkers", {"4_regulatory"}),
    (f"qualification of {W4} biomarkers", set()),
    ("intermediate clinical endpoint", {"2_intermediate", "4_regulatory"}),
    ("validated surrogate", {"1_surrogate", "4_regulatory"}),
    ("candidate surrogates", {"1_surrogate", "4_regulatory"}),
    # Tier 4 methods
    ("Prentice criteria", {"4_methods"}),
    ("Prentice's criteria", {"4_methods"}),
    ("proportion of treatment effect explained", {"4_methods"}),
    ("proportion of the treatment effect explained", {"4_methods"}),
    ("trial-level association", {"4_methods"}),
    ("trial level correlations", {"4_methods"}),
    ("trial-level validation", {"4_methods"}),
    ("principal surrogacy", {"1_surrogate", "4_methods"}),
    ("causal effect predictiveness", {"4_methods"}),
    ("surrogate threshold effect", {"1_surrogate", "4_methods"}),
    # Tier 4 combined methods terms
    ("individual-level association and trial-level R2", {"4_methods"}),
    ("individual-level association only", set()),
    ("meta-analytic validation of the endpoint", {"4_methods"}),
    ("meta-analytic validation of biomarkers", {"4_methods"}),
    ("meta-analytic validation only", set()),
    ("treatment effects on the marker predict treatment effects", {"4_methods"}),
    (f"treatment effect on {W8} predicting the treatment effect", {"4_methods"}),
    (f"treatment effect on {W9} predicting the treatment effect", set()),
    ("treatment effect on predicts treatment effect", set()),
]


class TestSurrogateMatches(unittest.TestCase):
    def test_table(self):
        from scripts.keyword_terms import surrogate_matches

        for text, groups in SURROGATE_CASES:
            with self.subTest(text=text):
                self.assertEqual(set(surrogate_matches(text)), groups)

    def test_plan_assertions(self):
        from scripts.keyword_terms import surrogate_matches

        self.assertEqual(
            set(surrogate_matches("candidate surrogate")),
            {"1_surrogate", "4_regulatory"},
        )
        self.assertEqual(
            set(surrogate_matches("Intermediate clinical end-\npoints")),
            {"2_intermediate", "4_regulatory"},
        )
        self.assertEqual(
            surrogate_matches("proxying, in lieu of biopsy, substitute for survival"),
            {},
        )
        self.assertEqual(surrogate_matches("intermediate;outcome", indexed=True), {})
        self.assertEqual(
            surrogate_matches("meta-analytic validation;biomarkers", indexed=True), {}
        )
        self.assertEqual(surrogate_matches("early outcome"), {})

    def test_phrases_sorted_distinct_normalized(self):
        from scripts.keyword_terms import surrogate_matches

        got = surrogate_matches("Surrogates, a SURROGATE, and a surrogate.")
        self.assertEqual(got, {"1_surrogate": ["surrogate", "surrogates"]})

    def test_combined_records_both_components(self):
        from scripts.keyword_terms import surrogate_matches

        got = surrogate_matches("Meta-analytic validation of candidate biomarkers")
        self.assertEqual(got["4_methods"], ["meta analytic validation + biomarkers"])
        got = surrogate_matches("individual-level associations; trial-level R2")
        self.assertEqual(
            got["4_methods"], ["individual level associations + trial level"]
        )

    def test_indexed_entries_searched_independently(self):
        from scripts.keyword_terms import surrogate_matches

        self.assertEqual(
            surrogate_matches("cancer; intermediate outcome; mice", indexed=True),
            {"2_intermediate": ["intermediate outcome"]},
        )
        self.assertEqual(
            surrogate_matches("individual level association;trial level", indexed=True),
            {},
        )
        # Without indexed=True the semicolon is ordinary punctuation.
        self.assertEqual(
            set(surrogate_matches("intermediate;outcome")), {"2_intermediate"}
        )

    def test_whole_words_only(self):
        from scripts.keyword_terms import surrogate_matches

        self.assertEqual(surrogate_matches("approximately"), {})
        self.assertEqual(surrogate_matches("nonintermediate outcome"), {})
        self.assertEqual(surrogate_matches("proxyless"), {})

    def test_empty_and_none(self):
        from scripts.keyword_terms import surrogate_matches

        self.assertEqual(surrogate_matches(""), {})
        self.assertEqual(surrogate_matches(None), {})

    def test_rule_level_ids(self):
        from scripts.keyword_terms import SURROGATE_RULES, surrogate_rule_matches

        ids = [r.rule_id for r in SURROGATE_RULES]
        self.assertEqual(len(ids), len(set(ids)))
        groups = {r.group for r in SURROGATE_RULES}
        self.assertEqual(
            groups,
            {"1_surrogate", "1_proxy", "2_intermediate", "2_proximal", "2_early",
             "4_regulatory", "4_methods"},
        )  # fmt: skip
        got = surrogate_rule_matches("Prentice's criteria and accelerated approval")
        self.assertEqual(
            got,
            {
                "4_methods.prentice_criteria": ["prentice s criteria"],
                "4_regulatory.accelerated_approval": ["accelerated approval"],
            },
        )

    def test_version_constant(self):
        from scripts.keyword_terms import SURROGATE_SEARCH_VERSION

        self.assertEqual(SURROGATE_SEARCH_VERSION, "124-v1")

    def test_legacy_sets_unchanged(self):
        from scripts.keyword_terms import (
            CORE_BIOMARKER_TERMS,
            EXPANDED_BIOMARKER_TERMS,
            find_matching_terms,
        )

        self.assertNotIn("proxy", EXPANDED_BIOMARKER_TERMS)
        self.assertEqual(len(CORE_BIOMARKER_TERMS), 13)
        # Legacy substring behavior: "surrogate endpoints" still hits.
        self.assertEqual(
            find_matching_terms("surrogate endpoints", CORE_BIOMARKER_TERMS),
            ["surrogate endpoint"],
        )


if __name__ == "__main__":
    unittest.main()
