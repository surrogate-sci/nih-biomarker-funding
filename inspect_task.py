"""
Inspect AI task for NIH biomarker grant classification.

Wraps the existing grading pipeline (scripts/grader_prompt.py, scripts/utils.py)
in Inspect's Task/Solver/Scorer framework for batch evaluation with caching,
multi-model comparison, and structured logging.

Usage:
    inspect eval inspect_task.py --model openrouter/google/gemini-2.5-flash-lite --limit 25
    inspect eval inspect_task.py --model google/gemini-2.5-flash-lite --max-connections 20
    inspect eval-set inspect_task.py --model openai/gpt-4.1-mini,google/gemini-2.5-flash-lite
"""

import json
import re
from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample, csv_dataset
from inspect_ai.model import ChatMessageSystem, GenerateConfig, ResponseSchema
from inspect_ai.scorer import (
    Score,
    Target,
    mean,
    scorer,
    stderr,
)
from inspect_ai.solver import TaskState, generate, solver
from inspect_ai.util import JSONSchema

from scripts.grader_prompt import USER_PROMPT_TEMPLATE, build_system_prompt, load_rubric
from scripts.utils import parse_llm_json

# ---------------------------------------------------------------------------
# Parse valid classification codes from RUBRIC.md
# ---------------------------------------------------------------------------

_CODE_RE = re.compile(r"^\*\*`([a-z_]+)`\*\*\s+—")
"""Matches lines like: **`susceptibility_risk`** — Assign when..."""

_DIM_HEADER_RE = re.compile(r"^## Dimension (\d+):")
"""Matches section headers like: ## Dimension 1: Intended Biomarker Use"""


def parse_rubric_codes(rubric_path: Path | None = None) -> dict[int, set[str]]:
    """Parse valid classification codes from RUBRIC.md.

    Returns a dict mapping dimension number (1, 2, 3) to the set of valid
    codes defined under that dimension's ``## Dimension N:`` header.
    """
    path = rubric_path or Path("data/RUBRIC.md")
    text = path.read_text(encoding="utf-8")

    codes: dict[int, set[str]] = {}
    current_dim: int | None = None

    for line in text.splitlines():
        dim_match = _DIM_HEADER_RE.match(line)
        if dim_match:
            current_dim = int(dim_match.group(1))
            codes.setdefault(current_dim, set())
            continue

        # Any non-dimension ## header (Decision Hierarchy, Mapping, etc.)
        # ends the current dimension's code section.
        if line.startswith("## ") and not _DIM_HEADER_RE.match(line):
            current_dim = None
            continue

        if current_dim is not None:
            code_match = _CODE_RE.match(line)
            if code_match:
                codes[current_dim].add(code_match.group(1))

    return codes


_RUBRIC_CODES = parse_rubric_codes()

VALID_DIM1: set[str] = _RUBRIC_CODES.get(1, set())
VALID_DIM2: set[str] = _RUBRIC_CODES.get(2, set())
VALID_DIM3: set[str] = _RUBRIC_CODES.get(3, set())

# ---------------------------------------------------------------------------
# Input template (must match USER_PROMPT_TEMPLATE in grader_prompt.py)
# ---------------------------------------------------------------------------

_INPUT_TEMPLATE = USER_PROMPT_TEMPLATE


# ---------------------------------------------------------------------------
# Task 2: Dataset loader
# ---------------------------------------------------------------------------


def record_to_sample(record: dict) -> Sample:
    """Convert a CSV row to an Inspect Sample.

    Handles two CSV formats:
    - Oncology sample: FY, APPLICATION_ID, ADMINISTERING_IC, IC_NAME, ACTIVITY,
      TOTAL_COST, EXPLICIT_BIOMARKER, PROJECT_TITLE, ABSTRACT_TEXT, HAS_ABSTRACT
    - Calibration: YEAR, APPLICATION_ID, ADMINISTERING_IC, ACTIVITY, TOTAL_COST,
      PROJECT_TITLE, ABSTRACT, MATCHED_TERMS
    """
    title = record.get("PROJECT_TITLE", "")
    # Support both column names for abstract text
    abstract = record.get("ABSTRACT_TEXT") or record.get("ABSTRACT") or ""

    input_text = _INPUT_TEMPLATE.format(title=title, abstract=abstract)

    # Fiscal year: oncology uses FY, calibration uses YEAR
    fy = record.get("FY") or record.get("YEAR") or ""

    metadata: dict = {}
    if fy:
        metadata["fy"] = str(fy)
    if record.get("ADMINISTERING_IC"):
        metadata["ic"] = record["ADMINISTERING_IC"]
    if record.get("IC_NAME"):
        metadata["ic_name"] = record["IC_NAME"]
    if record.get("ACTIVITY"):
        metadata["activity"] = record["ACTIVITY"]
    if record.get("TOTAL_COST"):
        metadata["total_cost"] = record["TOTAL_COST"]
    metadata["explicit_biomarker"] = record.get("EXPLICIT_BIOMARKER", "") == "True"
    if record.get("MATCHED_TERMS"):
        metadata["matched_terms"] = record["MATCHED_TERMS"]
    if "HAS_ABSTRACT" in record:
        metadata["has_abstract"] = record["HAS_ABSTRACT"] == "True"
    else:
        metadata["has_abstract"] = bool(abstract.strip())

    # Gold labels: if the CSV has GOLD_DIM1/DIM2/DIM3 columns, pack them into
    # Sample.target so reference-based scorers can compare against expert labels.
    gold = {}
    for col, key in [
        ("GOLD_DIM1", "dim1"),
        ("GOLD_DIM2", "dim2"),
        ("GOLD_DIM3", "dim3"),
    ]:
        if record.get(col):
            gold[key] = record[col]
    target = json.dumps(gold) if gold else ""

    return Sample(
        input=input_text,
        id=record.get("APPLICATION_ID", ""),
        target=target,
        metadata=metadata if metadata else None,
    )


# ---------------------------------------------------------------------------
# Task 3: Solver
# ---------------------------------------------------------------------------


@solver
def rubric_solver(rubric_path: str | None = None):
    """Inject the RUBRIC.md system prompt into the conversation.

    Loads the rubric via ``scripts.grader_prompt.load_rubric()`` and builds
    the full system prompt via ``build_system_prompt()``. The system prompt
    is inserted as the first message. Does NOT call generate().
    """
    path = Path(rubric_path) if rubric_path else None
    rubric_text = load_rubric(path)
    system_prompt = build_system_prompt(rubric_text)

    async def solve(state: TaskState, generate_fn) -> TaskState:
        state.messages.insert(0, ChatMessageSystem(content=system_prompt))
        return state

    return solve


# ---------------------------------------------------------------------------
# Task 4: Scorer
# ---------------------------------------------------------------------------


# Dim1 codes for which RUBRIC.md says Dimension 2 and Dimension 3 are null.
NULL_DIM23_CODES: set[str] = {"not_applicable", "disease_non_biomarker"}


def _as_dict(value) -> dict:
    """Return value if it is a dict, else {} (models occasionally emit a bare string)."""
    return value if isinstance(value, dict) else {}


def _null_str(value):
    """Normalize the string "null"/"none"/"" to None (models sometimes quote null)."""
    if isinstance(value, str) and value.strip().lower() in {"null", "none", ""}:
        return None
    return value


# Spelling variants models produce for rubric codes -> canonical code.
# Only variants of an existing code that Claude 5.5 runs actually emitted belong here;
# anything else stays invalid. Sonnet 5.5 stumbles on the triple-s "crosssectional"
# and sometimes appends "_placeholder" (Nov 2026 runs). Constrained output (Issue #49)
# should make these unnecessary for future runs.
CODE_ALIASES: dict[str, str] = {
    "observational_cross-sectional": "observational_crosssectional",
    "observational_cross_sectional": "observational_crosssectional",
    "observational_cross_sectional_placeholder": "observational_crosssectional",
    "observational_cross-sectional_placeholder": "observational_crosssectional",
    "observational_cross_sectional_placeholder_removed": "observational_crosssectional",
}


def _apply_code_aliases(parsed: dict) -> list[str]:
    """Rewrite aliased codes in place; return a list of "raw->canonical" applied."""
    applied: list[str] = []
    for dim, fields in (
        ("biomarker_use", ("primary", "secondary")),
        ("research_design", ("primary", "secondary")),
        ("evidence_strength", ("code",)),
    ):
        block = parsed.get(dim)
        if not isinstance(block, dict):
            continue
        for field in fields:
            raw = block.get(field)
            if isinstance(raw, str) and raw in CODE_ALIASES:
                block[field] = CODE_ALIASES[raw]
                applied.append(f"{raw}->{CODE_ALIASES[raw]}")
    return applied


def _validate_codes(parsed: dict) -> list[str]:
    """Check dimension codes in the parsed classification against enum sets.

    Returns a list of invalid dimension names (e.g., ``["dim1", "dim3"]``).
    An empty list means all codes are valid.
    """
    invalid: list[str] = []

    dim1 = _as_dict(parsed.get("biomarker_use"))
    dim2 = _as_dict(parsed.get("research_design"))
    dim3 = _as_dict(parsed.get("evidence_strength"))
    dim1_primary = _null_str(dim1.get("primary")) or ""
    dim1_secondary = _null_str(dim1.get("secondary"))
    dim2_primary = _null_str(dim2.get("primary")) or ""
    dim2_secondary = _null_str(dim2.get("secondary"))
    dim3_code = _null_str(dim3.get("code")) or ""

    if dim1_primary not in VALID_DIM1:
        invalid.append("dim1")
    if dim1_secondary and dim1_secondary not in VALID_DIM1 and "dim1" not in invalid:
        invalid.append("dim1")
    # Step 0 exit codes: Dim2 and Dim3 are expected to be null — skip validation
    if dim1_primary not in NULL_DIM23_CODES:
        if dim2_primary not in VALID_DIM2:
            invalid.append("dim2")
        if (
            dim2_secondary
            and dim2_secondary not in VALID_DIM2
            and "dim2" not in invalid
        ):
            invalid.append("dim2")
        if dim3_code not in VALID_DIM3:
            invalid.append("dim3")

    return invalid


def _parse_classification(raw: str) -> dict | None:
    """Parse LLM classification JSON, then validate dimension codes.

    Returns a dict with the following keys on success:
    - All original parsed keys (biomarker_use, research_design, etc.)
    - ``valid``: bool indicating whether all codes are in the enum sets
    - ``invalid_codes``: list of dimension names with invalid codes

    Returns None if the JSON is malformed or cannot be extracted.
    """
    try:
        parsed = parse_llm_json(raw)
    except Exception:
        return None

    if parsed is None or not isinstance(parsed, dict):
        return None

    parsed["code_aliases_applied"] = _apply_code_aliases(parsed)
    invalid_codes = _validate_codes(parsed)
    parsed["valid"] = len(invalid_codes) == 0
    parsed["invalid_codes"] = invalid_codes
    return parsed


@scorer(metrics={"valid_json": [mean(), stderr()], "valid_codes": [mean(), stderr()]})
def rubric_scorer():
    """Score LLM classifications against the rubric code enums.

    Produces a multi-valued Score with:
    - value: dict with ``valid_json`` (1.0/0.0) and ``valid_codes`` (1.0/0.0)
    - metadata: dim1, dim2, dim3 codes, confidences, key_phrases, reasoning,
      and ``invalid_codes`` listing which dimensions had bad codes
    """

    async def score(state: TaskState, target: Target) -> Score:
        if not state.output or not state.output.completion:
            return Score(
                value={"valid_json": 0.0, "valid_codes": 0.0},
                explanation="No model output",
            )

        raw = state.output.completion
        parsed = _parse_classification(raw)

        if parsed is None:
            return Score(
                value={"valid_json": 0.0, "valid_codes": 0.0},
                explanation="Failed to parse JSON from response",
            )

        codes_valid = parsed["valid"]
        invalid_codes = parsed["invalid_codes"]

        # Extract classification details for metadata
        dim1 = _as_dict(parsed.get("biomarker_use"))
        dim2 = _as_dict(parsed.get("research_design"))
        dim3 = _as_dict(parsed.get("evidence_strength"))

        score_metadata = {
            "invalid_codes": invalid_codes,
            "code_aliases_applied": parsed.get("code_aliases_applied", []),
            "dim1_primary": _null_str(dim1.get("primary")),
            "dim1_secondary": _null_str(dim1.get("secondary")),
            "dim1_confidence": dim1.get("confidence"),
            "dim2_primary": _null_str(dim2.get("primary")),
            "dim2_secondary": _null_str(dim2.get("secondary")),
            "dim2_confidence": _null_str(dim2.get("confidence")),
            "dim3_code": _null_str(dim3.get("code")),
            "dim3_confidence": _null_str(dim3.get("confidence")),
            "key_phrases": parsed.get("key_phrases"),
            "reasoning": parsed.get("reasoning"),
        }

        return Score(
            value={"valid_json": 1.0, "valid_codes": 1.0 if codes_valid else 0.0},
            explanation=(
                "Valid classification"
                if codes_valid
                else f"Invalid codes in: {', '.join(invalid_codes)}"
            ),
            metadata=score_metadata,
        )

    return score


# ---------------------------------------------------------------------------
# Structured output (Issue #49): opt-in response_schema
# ---------------------------------------------------------------------------

STRUCTURED_MODES: tuple[str, ...] = ("none", "codes")
"""Values accepted by ``biomarker_grading(structured=...)``.

- ``none``: no response_schema (free-text JSON, parsed by the tolerant scorer).
- ``codes``: flat schema with only the three dimensions' code fields.
  Which other output fields (confidence, key_phrases, reasoning) belong in the
  schema is a pending PI decision, so no variant includes them yet.
"""

_DEFAULT_RUBRIC_PATH = Path(__file__).resolve().parent / "data" / "RUBRIC.md"


def _enum_field(codes: set[str], nullable: bool) -> dict:
    """String enum over ``codes`` (sorted for a deterministic schema), optionally nullable."""
    field = {"type": "string", "enum": sorted(codes)}
    if nullable:
        # anyOf with a null branch rather than a type list: the form documented
        # for OpenAI strict mode, Anthropic structured outputs and Gemini.
        return {"anyOf": [field, {"type": "null"}]}
    return field


def _object(properties: dict) -> dict:
    """Closed object: every property required, no extra keys."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def build_codes_schema(rubric_path: str | Path | None = None) -> dict:
    """Flat JSON Schema for the ``codes`` structured-output mode.

    Enums are parsed from the rubric at call time via ``parse_rubric_codes``.
    Nullability follows the current output-format prompt: Dim1 primary is
    required; Dim1 secondary, Dim2 primary/secondary and Dim3 code may be null.
    The Step 0 coupling (exit codes imply null Dim2/Dim3) is NOT encoded here;
    the scorer enforces it, as before.
    """
    codes = parse_rubric_codes(
        Path(rubric_path) if rubric_path else _DEFAULT_RUBRIC_PATH
    )
    dim1, dim2, dim3 = codes.get(1, set()), codes.get(2, set()), codes.get(3, set())
    if not (dim1 and dim2 and dim3):
        raise ValueError("Rubric must define codes for Dimensions 1, 2 and 3")
    return _object(
        {
            "biomarker_use": _object(
                {
                    "primary": _enum_field(dim1, nullable=False),
                    "secondary": _enum_field(dim1, nullable=True),
                }
            ),
            "research_design": _object(
                {
                    "primary": _enum_field(dim2, nullable=True),
                    "secondary": _enum_field(dim2, nullable=True),
                }
            ),
            "evidence_strength": _object({"code": _enum_field(dim3, nullable=True)}),
        }
    )


def build_response_schema(
    structured: str, rubric_path: str | None = None
) -> ResponseSchema | None:
    """Return the ResponseSchema for a structured mode, or None for ``none``."""
    if structured not in STRUCTURED_MODES:
        raise ValueError(
            f"structured must be one of {STRUCTURED_MODES}, got {structured!r}"
        )
    if structured == "none":
        return None
    return ResponseSchema(
        name="nih_biomarker_grade_codes",
        json_schema=JSONSchema.model_validate(build_codes_schema(rubric_path)),
        # strict only affects OpenAI/Mistral; the schema already satisfies
        # strict-mode rules (all properties required, closed objects).
        strict=True,
    )


# ---------------------------------------------------------------------------
# Task 5: Task definition
# ---------------------------------------------------------------------------


@task
def biomarker_grading(
    dataset_path: str = "data/pilot_sample_12IC_tiered_seed42.csv",
    rubric_path: str | None = None,
    structured: str = "none",
) -> Task:
    """Inspect AI task for NIH biomarker grant classification.

    Composes:
    1. csv_dataset with record_to_sample for input mapping
    2. rubric_solver to inject the system prompt
    3. generate() for the LLM call
    4. rubric_scorer to validate the JSON output

    Parameters
    ----------
    dataset_path : str
        Path to the CSV file with grant data.
    rubric_path : str or None
        Path to RUBRIC.md. None uses the default location.
    structured : str
        ``"none"`` (default) sends no response_schema. ``"codes"`` constrains
        output to the rubric's code enums (see ``build_codes_schema``). Any
        non-default value is a new run condition for the manifest.
    """
    response_schema = build_response_schema(structured, rubric_path)
    config = (
        GenerateConfig(response_schema=response_schema)
        if response_schema is not None
        else GenerateConfig()
    )
    return Task(
        # Grants with no abstract cannot be classified from text (no quotable phrases).
        dataset=csv_dataset(
            csv_file=dataset_path,
            sample_fields=record_to_sample,
        ).filter(lambda s: bool((s.metadata or {}).get("has_abstract"))),
        solver=[rubric_solver(rubric_path=rubric_path), generate()],
        scorer=rubric_scorer(),
        config=config,
    )
