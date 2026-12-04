"""Tests for the opt-in structured-output schema (Issue #49).

The schema is built from a small fixture rubric, not data/RUBRIC.md, so these
tests do not change when rubric codes change. Outputs are validated against the
schema as each Inspect provider actually transforms it before sending, using
Inspect's own functions.
"""

import copy
import json
import tempfile
import unittest
from pathlib import Path

import jsonschema
from inspect_ai.model import GenerateConfig
from inspect_ai.util._json import (
    JSON_SCHEMA_EXTENDED_FIELDS,
    json_schema_dump,
    set_additional_properties_false,
)

from inspect_task import (
    NULL_DIM23_CODES,
    VALID_DIM1,
    VALID_DIM2,
    VALID_DIM3,
    _parse_classification,
    biomarker_grading,
    build_codes_schema,
    build_response_schema,
)

FIXTURE_RUBRIC = """\
# Fixture rubric

## Dimension 1: Use

**`alpha_use`** — Assign when alpha.
**`beta_use`** — Assign when beta.
**`not_applicable`** — Assign when not applicable.

## Dimension 2: Design

**`design_one`** — Assign when one.
**`design_two`** — Assign when two.

## Dimension 3: Evidence

**`evidence_low`** — Assign when low.
**`evidence_high`** — Assign when high.

## Decision Hierarchy

**`not_a_code`** — Outside any dimension section; must not appear in enums.
"""

FIXTURE_CSV = (
    "APPLICATION_ID,PROJECT_TITLE,ABSTRACT_TEXT,HAS_ABSTRACT\n"
    "1,Title,Some abstract text,True\n"
)

GRADED = {
    "biomarker_use": {"primary": "alpha_use", "secondary": "beta_use"},
    "research_design": {"primary": "design_one", "secondary": None},
    "evidence_strength": {"code": "evidence_high"},
}
STEP0 = {
    "biomarker_use": {"primary": "not_applicable", "secondary": None},
    "research_design": {"primary": None, "secondary": None},
    "evidence_strength": {"code": None},
}


def _mutate(base: dict, path: tuple, value) -> dict:
    out = copy.deepcopy(base)
    node = out
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return out


def _without(base: dict, path: tuple) -> dict:
    out = copy.deepcopy(base)
    node = out
    for key in path[:-1]:
        node = node[key]
    del node[path[-1]]
    return out


INVALID = {
    "misspelled dim2 code": _mutate(
        GRADED, ("research_design", "primary"), "design-one"
    ),
    "dim3 code from dim2 enum": _mutate(
        GRADED, ("evidence_strength", "code"), "design_two"
    ),
    "dim1 primary null": _mutate(GRADED, ("biomarker_use", "primary"), None),
    "code from non-dimension section": _mutate(
        GRADED, ("biomarker_use", "primary"), "not_a_code"
    ),
    "extra top-level field": {**GRADED, "reasoning": "because"},
    "extra nested field": _mutate(GRADED, ("biomarker_use", "confidence"), "high"),
    "missing dimension": _without(GRADED, ("evidence_strength",)),
    "missing nullable field": _without(GRADED, ("research_design", "secondary")),
}


def _anthropic_payload(response_schema) -> dict:
    """Mirror inspect_ai/model/_providers/anthropic.py structured-output path."""
    schema = response_schema.json_schema.model_copy(deep=True)
    set_additional_properties_false(schema)
    return json_schema_dump(schema, exclude=JSON_SCHEMA_EXTENDED_FIELDS)


def _passthrough_payload(response_schema) -> dict:
    """Mirror the Google and OpenAI Responses providers (json_schema_dump only)."""
    return json_schema_dump(response_schema.json_schema)


class _FixtureRubric(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.rubric_path = str(Path(cls._tmp.name) / "RUBRIC.md")
        Path(cls.rubric_path).write_text(FIXTURE_RUBRIC, encoding="utf-8")
        cls.csv_path = str(Path(cls._tmp.name) / "grants.csv")
        Path(cls.csv_path).write_text(FIXTURE_CSV, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()


class TestCodesSchema(_FixtureRubric):
    def test_schema_is_valid_draft_2020_12(self):
        jsonschema.Draft202012Validator.check_schema(
            build_codes_schema(self.rubric_path)
        )

    def test_enums_come_from_the_given_rubric(self):
        props = build_codes_schema(self.rubric_path)["properties"]
        dim1 = set(props["biomarker_use"]["properties"]["primary"]["enum"])
        self.assertEqual(dim1, {"alpha_use", "beta_use", "not_applicable"})
        dim3_branches = props["evidence_strength"]["properties"]["code"]["anyOf"]
        dim3 = {c for b in dim3_branches for c in b.get("enum", [])}
        self.assertEqual(dim3, {"evidence_low", "evidence_high"})

    def test_rubric_missing_a_dimension_raises(self):
        path = Path(self._tmp.name) / "partial.md"
        path.write_text(FIXTURE_RUBRIC.split("## Dimension 3")[0], encoding="utf-8")
        with self.assertRaises(ValueError):
            build_codes_schema(path)

    def test_inspect_jsonschema_round_trip_is_lossless(self):
        """Inspect's JSONSchema model drops unsupported keywords silently; ours must survive."""
        rs = build_response_schema("codes", self.rubric_path)
        self.assertEqual(_passthrough_payload(rs), build_codes_schema(self.rubric_path))


class TestProviderPayloads(_FixtureRubric):
    """Validate outputs against the schema each provider actually sends."""

    def _payloads(self):
        rs = build_response_schema("codes", self.rubric_path)
        return {
            "anthropic": _anthropic_payload(rs),
            "google/openai": _passthrough_payload(rs),
        }

    def test_valid_outputs_accepted(self):
        for provider, payload in self._payloads().items():
            validator = jsonschema.Draft202012Validator(payload)
            for name, output in (("graded", GRADED), ("step0", STEP0)):
                with self.subTest(provider=provider, output=name):
                    errors = list(validator.iter_errors(output))
                    self.assertEqual(errors, [], [e.message for e in errors])

    def test_invalid_outputs_rejected(self):
        for provider, payload in self._payloads().items():
            validator = jsonschema.Draft202012Validator(payload)
            for name, output in INVALID.items():
                with self.subTest(provider=provider, output=name):
                    self.assertFalse(validator.is_valid(output))

    def test_step0_coupling_is_left_to_the_scorer(self):
        """The flat schema does not encode Step 0; a non-null Dim2 on an exit code passes it."""
        output = _mutate(STEP0, ("research_design", "primary"), "design_one")
        for provider, payload in self._payloads().items():
            with self.subTest(provider=provider):
                self.assertTrue(
                    jsonschema.Draft202012Validator(payload).is_valid(output)
                )


class TestScorerAcceptsCodesOnlyOutput(unittest.TestCase):
    """A codes-only response (no confidence/key_phrases/reasoning) still scores as valid."""

    def test_graded_codes_only(self):
        output = {
            "biomarker_use": {
                "primary": min(VALID_DIM1 - NULL_DIM23_CODES),
                "secondary": None,
            },
            "research_design": {"primary": min(VALID_DIM2), "secondary": None},
            "evidence_strength": {"code": min(VALID_DIM3)},
        }
        parsed = _parse_classification(json.dumps(output))
        self.assertIsNotNone(parsed)
        self.assertTrue(parsed["valid"], parsed["invalid_codes"])

    def test_step0_codes_only(self):
        for code in sorted(NULL_DIM23_CODES & VALID_DIM1):
            with self.subTest(code=code):
                output = _mutate(STEP0, ("biomarker_use", "primary"), code)
                parsed = _parse_classification(json.dumps(output))
                self.assertTrue(parsed["valid"], parsed["invalid_codes"])


class TestTaskStructuredParam(_FixtureRubric):
    def test_default_config_unchanged(self):
        """structured='none' (and omitting it) yields exactly the pre-#49 GenerateConfig()."""
        for kwargs in ({}, {"structured": "none"}):
            with self.subTest(**kwargs):
                t = biomarker_grading(dataset_path=self.csv_path, **kwargs)
                self.assertEqual(t.config, GenerateConfig())
                self.assertEqual(
                    t.config.model_dump(exclude_none=True),
                    GenerateConfig().model_dump(exclude_none=True),
                )
                self.assertIsNone(t.config.response_schema)

    def test_codes_sets_response_schema_from_rubric_path(self):
        t = biomarker_grading(
            dataset_path=self.csv_path, rubric_path=self.rubric_path, structured="codes"
        )
        rs = t.config.response_schema
        self.assertIsNotNone(rs)
        self.assertEqual(
            json_schema_dump(rs.json_schema), build_codes_schema(self.rubric_path)
        )
        # Nothing else in the config changes.
        self.assertEqual(
            t.config.model_copy(update={"response_schema": None}), GenerateConfig()
        )

    def test_unknown_mode_raises(self):
        with self.assertRaises(ValueError):
            biomarker_grading(dataset_path=self.csv_path, structured="full")


if __name__ == "__main__":
    unittest.main()
