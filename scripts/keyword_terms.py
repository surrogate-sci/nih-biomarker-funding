"""
Biomarker keyword term sets, matching logic, and facility screening.

Extracted from filter_biomarker_projects.py so other scripts can import
keyword definitions without pulling in `requests` or other heavy dependencies.
"""

import re
from typing import List, NamedTuple


# Biomarker-related search terms (case-insensitive)
# Use '+' for AND conditions (e.g., "clinical+omics" requires both words present)

# Core biomarker terms - definite biomarker use cases
# These terms unambiguously indicate biomarker research
CORE_BIOMARKER_TERMS = [
    # Explicit biomarker/marker language
    "biomarker",
    "clinical marker",
    "surrogate endpoint",
    "imaging marker",
    # Moved from expanded — definite biomarker concepts
    "endophenotype",
    "intermediate outcome",
    "intermediate endpoint",
    "digital endpoint",
    # Biomarker decision-making (from keyword distribution analysis, issue #27)
    "risk stratification",
    "patient selection",
    "companion diagnostic",
    "predicting response",
    "response to therapy",
]

# Expanded biomarker terms - broader coverage, will include false positives
# These capture putative biomarker decision-making grants but are less specific.
# Grants matched only by expanded terms need downstream screening (e.g., LLM grading).
EXPANDED_BIOMARKER_TERMS = [
    # All core terms
    *CORE_BIOMARKER_TERMS,
    # Broader omics/phenotype terms (from original expanded set)
    "digital biomarker",
    "genetic marker",
    "clinical+omics",  # Requires both "clinical" AND "omics"
    "clinical+imaging",  # Requires both "clinical" AND "imaging"
    # Diagnostics and prediction
    "diagnostic accuracy",
    "diagnostic sensitivity",
    "diagnostic specificity",
    "clinical diagnostics",
    "personalized diagnostics",
    "clinical predictors",
    "prognostic value",
    "prognostic assays",
    "clinically actionable",
    # Stratification and heterogeneity
    "patient stratification",
    "disease heterogeneity",
    "disease stratification",
    "clinical subtypes",
    # Precision medicine and signatures
    "theranostics",
    "precision oncology",
    "predictive signature",
    "genomic signature",
    "proteomic signature",
    "biosignature",
]


# Priority order: most specific biomarker concept → most generic
# Used to assign each grant a single PRIMARY_TERM for non-overlapping counts
TERM_PRIORITY = [
    "surrogate endpoint",
    "intermediate outcome",
    "intermediate endpoint",
    "digital endpoint",
    "companion diagnostic",
    "risk stratification",
    "patient selection",
    "predicting response",
    "response to therapy",
    "digital biomarker",
    "imaging marker",
    "clinical marker",
    "endophenotype",
    "genetic marker",
    "diagnostic accuracy",
    "diagnostic sensitivity",
    "diagnostic specificity",
    "clinical diagnostics",
    "personalized diagnostics",
    "clinical predictors",
    "prognostic value",
    "prognostic assays",
    "clinically actionable",
    "patient stratification",
    "disease heterogeneity",
    "disease stratification",
    "clinical subtypes",
    "theranostics",
    "precision oncology",
    "predictive signature",
    "genomic signature",
    "proteomic signature",
    "biosignature",
    "clinical+omics",
    "clinical+imaging",
    "biomarker",
]


# Facility grant screening - exclude infrastructure/admin sub-projects
# These are center components (cores, shared resources) not independent research.
# Note: center grants themselves (P30, P50) ARE often biomarker work.
FACILITY_TITLE_PATTERNS = [
    r"\bAdministrative Core\b",
    r"\bBiostatistics Core\b",
    r"\bBioinformatics Core\b",
    r"\bData Core\b",
    r"\bShared Resource\b",
    r"\bShared Facility\b",
    r"\bInformatics Core\b",
    r"\bStatistics Core\b",
    r"\bBiorepository Core\b",
    r"\bTissue Procurement\b",
    r"\bCore [A-Z]:",  # e.g., "Core C: Biostatistics and Bioinformatics Core"
]


def primary_term(matched_terms: List[str]) -> str:
    """Assign a single primary term from a list of matched terms.

    Uses TERM_PRIORITY ordering: most specific biomarker concept wins.
    Returns empty string if matched_terms is empty.

    Args:
        matched_terms: List of terms that matched (from find_matching_terms or MATCHED_TERMS column)

    Returns:
        The highest-priority term, or "" if no terms provided.
    """
    if not matched_terms:
        return ""
    for term in TERM_PRIORITY:
        if term in matched_terms:
            return term
    # Fallback: return first term if somehow not in priority list
    return matched_terms[0]


def find_matching_terms(text: str, terms: List[str]) -> List[str]:
    """
    Return which biomarker terms match in text (case-insensitive).

    Args:
        text: Text to search
        terms: List of search terms (single terms or AND conditions with '+')

    Returns:
        List of matched terms (empty if none match)
    """
    if not text:
        return []

    text_lower = text.lower()
    matched = []

    for term in terms:
        if "+" in term:
            parts = [part.strip().lower() for part in term.split("+")]
            if all(part in text_lower for part in parts):
                matched.append(term)
        else:
            if term.lower() in text_lower:
                matched.append(term)

    return matched


def contains_biomarker_terms(text: str, terms: List[str]) -> bool:
    """
    Check if text contains any of the biomarker terms (case-insensitive).

    Supports AND conditions using '+' separator (e.g., "clinical+omics" requires both words).

    Args:
        text: Text to search
        terms: List of search terms (single terms or AND conditions with '+')

    Returns:
        True if any term (or AND condition) is found, False otherwise
    """
    if not text:
        return False

    text_lower = text.lower()

    for term in terms:
        if "+" in term:
            # AND condition: all parts must be present
            parts = [part.strip().lower() for part in term.split("+")]
            if all(part in text_lower for part in parts):
                return True
        else:
            # Single term: just check if present
            if term.lower() in text_lower:
                return True

    return False


def is_facility_grant(title: str) -> bool:
    """
    Check if a grant title indicates an infrastructure/facility sub-project.

    These are center components (admin cores, shared resources, data cores)
    rather than independent research. Center grants themselves are NOT excluded.

    Args:
        title: PROJECT_TITLE text

    Returns:
        True if the title matches a facility pattern
    """
    if not title:
        return False
    for pattern in FACILITY_TITLE_PATTERNS:
        if re.search(pattern, title, re.IGNORECASE):
            return True
    return False


# ---------------------------------------------------------------------------
# Versioned surrogate and proxy search (Tiers 1, 2 and 4)
# ---------------------------------------------------------------------------
# Plan: docs/superpowers/plans/2027-01-01-surrogate-keyword-retrieval.md,
# "Search specification, version 1". A hit nominates an award for screening;
# it says nothing about intended use. Kept apart from CORE/EXPANDED terms,
# whose matcher treats every character literally.

SURROGATE_SEARCH_VERSION = "124-v1"

_W = "[a-z0-9]+"  # one word of normalized text


def _gap(lo: int, hi: int) -> str:
    """lo..hi intervening words, each preceded by one space."""
    return f"(?: {_W}){{{lo},{hi}}}"


_ENDPOINT = "end ?points?"


class SurrogateRule(NamedTuple):
    rule_id: str  # "<group>.<name>", stable across runs of this version
    group: str
    pattern: str  # regex over normalized text
    partner: str = ""  # combined rules: must also match in the same field/entry


SURROGATE_RULES = (
    # Tier 1
    SurrogateRule("1_surrogate.surrog", "1_surrogate", "surrog[a-z0-9]*|surogat[a-z0-9]*"),
    SurrogateRule("1_proxy.proxy", "1_proxy", "proxy|proxies"),
    # Tier 2
    SurrogateRule("2_intermediate.intermediate", "2_intermediate",
                  f"intermediate{_gap(0, 2)} (?:{_ENDPOINT}|outcomes?|(?:bio)?markers?)"),
    SurrogateRule("2_proximal.proximal", "2_proximal",
                  f"proximal{_gap(0, 2)} (?:{_ENDPOINT}|outcomes?)"),
    SurrogateRule("2_early.early_endpoint", "2_early", f"early{_gap(0, 2)} {_ENDPOINT}"),
    # Tier 4, regulatory
    SurrogateRule("4_regulatory.reasonably_likely", "4_regulatory",
                  f"reasonably likely to predict{_gap(0, 3)} clinical benefit"),
    SurrogateRule("4_regulatory.accelerated_approval", "4_regulatory", "accelerated approval"),
    SurrogateRule("4_regulatory.biomarker_qualification", "4_regulatory", "biomarker qualification"),
    SurrogateRule("4_regulatory.qualification_of_biomarkers", "4_regulatory",
                  f"qualification of{_gap(0, 3)} biomarkers?"),
    SurrogateRule("4_regulatory.intermediate_clinical_endpoint", "4_regulatory",
                  f"intermediate clinical {_ENDPOINT}"),
    SurrogateRule("4_regulatory.validated_surrogate", "4_regulatory", "validated surrogates?"),
    SurrogateRule("4_regulatory.candidate_surrogate", "4_regulatory", "candidate surrogates?"),
    # Tier 4, methods
    SurrogateRule("4_methods.prentice_criteria", "4_methods", "prentice(?: s)? criteria"),
    SurrogateRule("4_methods.proportion_explained", "4_methods",
                  "proportion of (?:the )?treatment effect explained"),
    SurrogateRule("4_methods.trial_level", "4_methods",
                  "trial level (?:associations?|correlations?|validation)"),
    SurrogateRule("4_methods.principal_surrogacy", "4_methods", "principal surrogacy"),
    SurrogateRule("4_methods.causal_effect_predictiveness", "4_methods",
                  "causal effect predictiveness"),
    SurrogateRule("4_methods.surrogate_threshold_effect", "4_methods",
                  "surrogate threshold effects?"),
    # Tier 4, combined methods terms
    SurrogateRule("4_methods.treatment_effect_prediction", "4_methods",
                  f"treatment effects? on{_gap(1, 8)} predict(?:s|ing)? (?:the )?treatment effects?"),
    SurrogateRule("4_methods.individual_and_trial_level", "4_methods",
                  "individual level associations?", partner="trial level"),
    SurrogateRule("4_methods.meta_analytic_validation", "4_methods",
                  "meta analytic validation", partner=f"{_ENDPOINT}|biomarkers?"),
)  # fmt: skip


def _word_regex(pattern: str) -> "re.Pattern":
    return re.compile(rf"\b(?:{pattern})\b")


_COMPILED = tuple(
    (r, _word_regex(r.pattern), _word_regex(r.partner) if r.partner else None)
    for r in SURROGATE_RULES
)
# One pass that every hit must pass: the alternation of the rules' own (first)
# patterns. Built from SURROGATE_RULES, so it cannot diverge from them.
_ANY = _word_regex("|".join(f"(?:{r.pattern})" for r in SURROGATE_RULES))
_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize_for_search(text: str | None) -> str:
    """Lowercase; every run of characters other than a-z and 0-9 becomes one space."""
    return _NON_WORD.sub(" ", (text or "").lower()).strip()


def _rule_matches_normalized(t: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    if not t or not _ANY.search(t):
        return out
    for rule, rx, partner in _COMPILED:
        found = {m.group(0) for m in rx.finditer(t)}
        if not found:
            continue
        if partner is not None:
            other = {m.group(0) for m in partner.finditer(t)}
            if not other:
                continue
            found = {f"{' / '.join(sorted(found))} + {' / '.join(sorted(other))}"}
        out.setdefault(rule.rule_id, set()).update(found)
    return out


def surrogate_rule_matches(
    text: str | None, *, indexed: bool = False
) -> dict[str, list[str]]:
    """Rule ID -> sorted distinct normalized phrases.

    indexed=True: text is a PROJECT_TERMS value; each ";"-separated entry is
    searched on its own, so no phrase (or combined pair) spans two entries.
    """
    if not text:
        return {}
    pieces = text.split(";") if indexed else [text]
    merged: dict[str, set[str]] = {}
    for piece in pieces:
        for rid, found in _rule_matches_normalized(normalize_for_search(piece)).items():
            merged.setdefault(rid, set()).update(found)
    return {rid: sorted(v) for rid, v in sorted(merged.items())}


def surrogate_matches(
    text: str | None, *, indexed: bool = False
) -> dict[str, list[str]]:
    """Group ID (1_surrogate, 1_proxy, 2_intermediate, 2_proximal, 2_early,
    4_regulatory, 4_methods) -> sorted distinct normalized phrases."""
    by_group: dict[str, set[str]] = {}
    for rid, found in surrogate_rule_matches(text, indexed=indexed).items():
        by_group.setdefault(rid.split(".", 1)[0], set()).update(found)
    return {g: sorted(v) for g, v in sorted(by_group.items())}
