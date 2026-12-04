"""One grant abstract, where its text came from, and how damaged that text is.

Two sources hold the same NIH abstracts:

- "exporter_bulk": the ExPORTER files RePORTER_PRJABS_C_FY{year}.zip. They write
  "[unreadable]" where the stored text has a control character (chiefly line
  breaks; FY2004-2011) and write every non-ASCII character as a literal "?"
  (all years). Our loader decodes them as UTF-8 with errors="replace", so a few
  latin-1 bytes appear as U+FFFD.
- "reporter_api": the RePORTER API, which returns the stored text with its line
  breaks and real Unicode. Some 2004-2008 records already have "¿" where NIH lost
  a Greek letter, and some are NUL bytes only.

`Abstract` holds normalized text (line endings as "\\n", NUL bytes dropped,
paragraph breaks kept); `quality()` counts the damage; `compare()` classifies
how a bulk text differs from the API text for the same grant.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

SOURCES = ("exporter_bulk", "reporter_api")
CATEGORIES = (
    "same_text",
    "whitespace_only",
    "tokens_removed",
    "symbols_restored",
    "other_difference",
)

UNREADABLE = re.compile(r"\[unreadable\]", re.IGNORECASE)
ASCII_SPACE = re.compile(r"[ \t\n\r\f\v]+")
PLACEHOLDER = re.compile(
    r"(no abstract( available| provided)?|abstract not (available|provided)|n/?a|none)\.?",
    re.IGNORECASE,
)
# A "?" that is probably a substituted symbol rather than a question mark:
#   (a) followed by a letter, digit, "-", "/" or another "?"  ("?-catenin", "G?q")
#   (b) ending an identifier-like token: one with a digit or two capitals
#       ("IFN?,", "eIF2? kinase"). A real question ending in such a token
#       ("...HIV?") is a false positive; the API comparison is the real check.


def _is_substituted(text: str, i: int) -> bool:
    """Heuristic for the "?" at text[i]; see the rule above."""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if nxt and (nxt.isascii() and (nxt.isalnum() or nxt in "-/?")):
        return True
    j = i
    while j > 0 and (
        text[j - 1].isascii() and (text[j - 1].isalnum() or text[j - 1] == "-")
    ):
        j -= 1
    token = text[j:i]
    return bool(token) and (
        any(c.isdigit() for c in token) or sum(c.isupper() for c in token) >= 2
    )


def normalize(text: str) -> str:
    """Line endings to "\\n", drop NUL bytes, trim; paragraph breaks are kept."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


@dataclass(frozen=True)
class Quality:
    unreadable_tokens: int
    substituted_qmarks: int  # heuristic, see _is_substituted()
    replacement_chars: int  # U+FFFD
    inverted_qmarks: int  # "¿", NIH's own marker for a lost character
    nul_chars: int  # dropped by normalize(); counted from the raw text
    empty: bool  # nothing left once tokens and whitespace are removed
    placeholder: bool  # e.g. "No abstract available"

    @property
    def has_losses(self) -> bool:
        """True if some original characters are missing from this text."""
        return bool(
            self.unreadable_tokens
            or self.substituted_qmarks
            or self.replacement_chars
            or self.inverted_qmarks
            or self.nul_chars
            or self.empty
            or self.placeholder
        )


@dataclass(frozen=True)
class Abstract:
    appl_id: str
    fiscal_year: int | None
    text: str  # normalized
    source: str  # one of SOURCES
    nul_chars: int = 0  # NUL bytes in the raw text before normalization

    def __post_init__(self):
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")

    @classmethod
    def _build(cls, appl_id, fiscal_year, raw: str, source: str) -> "Abstract":
        raw = raw or ""
        fy = int(fiscal_year) if str(fiscal_year or "").strip() else None
        return cls(str(appl_id).strip(), fy, normalize(raw), source, raw.count("\x00"))

    @classmethod
    def from_bulk_row(cls, row: dict) -> "Abstract":
        """From a dataset/ExPORTER CSV row (APPLICATION_ID, FY, ABSTRACT_TEXT)."""
        return cls._build(
            row["APPLICATION_ID"],
            row.get("FY"),
            row.get("ABSTRACT_TEXT"),
            "exporter_bulk",
        )

    @classmethod
    def from_api(cls, appl_id: str, text: str, fiscal_year=None) -> "Abstract":
        """From RePORTER API abstract text (reporter_api.fetch_abstracts)."""
        return cls._build(appl_id, fiscal_year, text, "reporter_api")

    def quality(self) -> Quality:
        t = self.text
        stripped = UNREADABLE.sub("", t).strip()
        return Quality(
            unreadable_tokens=len(UNREADABLE.findall(t)),
            substituted_qmarks=sum(
                1 for i, c in enumerate(t) if c == "?" and _is_substituted(t, i)
            ),
            replacement_chars=t.count("�"),
            inverted_qmarks=t.count("¿"),
            nul_chars=self.nul_chars,
            empty=not stripped,
            placeholder=bool(PLACEHOLDER.fullmatch(stripped)),
        )


@dataclass
class Comparison:
    category: str  # one of CATEGORIES
    restored: list[tuple[str, str]] = field(default_factory=list)  # (char, API token)
    example_bulk: str = ""  # context around the first difference
    example_api: str = ""

    @property
    def restored_chars(self) -> str:
        """Distinct restored characters, in order of first appearance."""
        return "".join(dict.fromkeys(c for c, _ in self.restored))


def _comparable(text: str) -> str:
    """Tokens and ASCII whitespace runs collapsed to one space.

    Non-ASCII spaces (e.g. U+00A0) are kept: the bulk file writes them as "?".
    """
    return ASCII_SPACE.sub(" ", UNREADABLE.sub(" ", text)).strip()


def _token_at(text: str, start: int, end: int) -> str:
    """The whitespace-delimited token spanning text[start:end]."""
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    while end < len(text) and not text[end].isspace():
        end += 1
    return text[start:end]


def _is_restoration(bulk_seg: str, api_seg: str) -> bool:
    """bulk "?"/U+FFFD written where the API has non-ASCII characters."""
    return (
        bool(bulk_seg)
        and set(bulk_seg) <= {"?", "�"}
        and any(not c.isascii() for c in api_seg)
        and all(not c.isascii() or c == " " for c in api_seg)
    )


def compare(bulk: Abstract, api: Abstract, context: int = 40) -> Comparison:
    """Classify how a bulk abstract differs from the API text of the same grant.

    - same_text: identical after normalize()
    - whitespace_only: identical once ASCII whitespace runs are collapsed
    - tokens_removed: bulk had "[unreadable]" tokens, and tokens plus whitespace
      (and any "?"-for-symbol substitutions) explain the whole difference
    - symbols_restored: no tokens; every difference is a bulk "?" (or U+FFFD)
      where the API has a non-ASCII character
    - other_difference: anything else
    """
    if bulk.text == api.text:
        return Comparison("same_text")
    if ASCII_SPACE.sub(" ", bulk.text) == ASCII_SPACE.sub(" ", api.text):
        return Comparison("whitespace_only")
    b, a = _comparable(bulk.text), _comparable(api.text)

    restored: list[tuple[str, str]] = []
    first_diff = None
    other = False
    for op, i1, i2, j1, j2 in SequenceMatcher(None, b, a, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if first_diff is None:
            first_diff = (i1, i2, j1, j2)
        if op == "replace" and _is_restoration(b[i1:i2], a[j1:j2]):
            token = _token_at(a, j1, j2)
            if all(not c.isascii() for c in token) and a[j2 : j2 + 1] == " ":
                token += " " + _token_at(a, j2 + 1, j2 + 1)  # "≥ 2": keep the number
            restored.extend((c, token) for c in a[j1:j2] if not c.isascii())
        else:
            other = True
            first_diff = (i1, i2, j1, j2)
            break

    if first_diff is None:  # only tokens and whitespace differ
        i = bulk.text.lower().find("[unreadable]")
        return Comparison(
            "tokens_removed",
            example_bulk=bulk.text[max(0, i - context) : i + 12 + context],
        )
    i1, i2, j1, j2 = first_diff
    ex_b = b[max(0, i1 - context) : i2 + context]
    ex_a = a[max(0, j1 - context) : j2 + context]
    if other:
        category = "other_difference"
    elif bulk.quality().unreadable_tokens:
        category = "tokens_removed"
    else:
        category = "symbols_restored"
    return Comparison(category, restored, ex_b, ex_a)


# Restored characters that sit inside a biomarker-like name or threshold.
# Transparent heuristic: a Greek letter in a token that also has an ASCII letter
# or digit (Aβ, TNF-α, IL-1β, β-catenin), or a comparison sign directly followed
# by a number (≥ 2, ≤0.05).
COMPARISON_SIGNS = "≥≤±"


def biomarker_like(restored: list[tuple[str, str]]) -> list[str]:
    """API tokens where a restored character looks part of a name or threshold."""
    hits = []
    for char, token in restored:
        greek = unicodedata.name(char, "").startswith("GREEK")
        if greek and any(c.isascii() and c.isalnum() for c in token):
            hits.append(token)
        elif char in COMPARISON_SIGNS and re.search(re.escape(char) + r"\s?\d", token):
            hits.append(token)
    return list(dict.fromkeys(hits))
