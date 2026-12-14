"""One grant abstract, the source its text came from, and whole-text measures.

Two sources hold NIH abstracts:

- "exporter_bulk": the ExPORTER files RePORTER_PRJABS_C_FY{year}.zip, which is
  what the grader sees (joined into sample CSVs as ABSTRACT_TEXT).
- "reporter_api": the RePORTER API (scripts/reporter_api.py).

`normalize()` is applied identically to both sources before any measure.
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from scripts.reporter_api import normalize_int

SOURCES = ("exporter_bulk", "reporter_api")

UNREADABLE = re.compile(r"\[unreadable\]", re.IGNORECASE)
ASCII_SPACE = re.compile(r"[ \t\n\r\f\v]+")


def normalize(text: str | None) -> str:
    """Drop NUL bytes, replace "[unreadable]" tokens with a space, and collapse
    runs of ASCII whitespace (including line breaks) to one space; trim.

    Nothing else is changed: no character of one source is mapped to another.
    """
    text = (text or "").replace("\x00", "")
    return ASCII_SPACE.sub(" ", UNREADABLE.sub(" ", text)).strip()


@dataclass(frozen=True)
class Abstract:
    appl_id: str
    fiscal_year: int | None
    raw: str  # text exactly as read from the source
    source: str  # one of SOURCES

    def __post_init__(self):
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")

    @property
    def text(self) -> str:
        return normalize(self.raw)

    @classmethod
    def _build(cls, appl_id, fiscal_year, raw, source) -> "Abstract":
        fy = None
        if str(fiscal_year if fiscal_year is not None else "").strip():
            fy = normalize_int(fiscal_year, "fiscal year")
        return cls(str(normalize_int(appl_id, "application ID")), fy, raw or "", source)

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
    def from_api(cls, appl_id, text: str | None, fiscal_year=None) -> "Abstract":
        """From RePORTER API abstract text (reporter_api.fetch_abstracts)."""
        return cls._build(appl_id, fiscal_year, text, "reporter_api")


def token_similarity(a: str, b: str) -> float:
    """Ratio 2*M/T from difflib.SequenceMatcher over whitespace-split word tokens.

    M is the number of tokens in matching blocks (in order), T the total number
    of tokens in both texts; 1.0 means identical token sequences, 0.0 no shared
    token. Word tokens rather than characters because character-level matching
    of multi-thousand-character texts without autojunk is slow, and autojunk
    (on by default for sequences over 200 items) discards frequent elements and
    distorts the ratio, so it is turned off here. A word that differs in one
    character counts as a whole unmatched word.
    """
    ta, tb = a.split(), b.split()
    if not ta and not tb:
        return 1.0
    return SequenceMatcher(None, ta, tb, autojunk=False).ratio()


def truncation(bulk: str, api: str) -> str:
    """Return "bulk_prefix_of_api", "api_prefix_of_bulk" or "" (normalized texts).

    Both texts must be non-empty and of unequal length; exact prefix only.
    """
    if not bulk or not api or len(bulk) == len(api):
        return ""
    if api.startswith(bulk):
        return "bulk_prefix_of_api"
    if bulk.startswith(api):
        return "api_prefix_of_bulk"
    return ""


def count_unreadable(raw: str | None) -> int:
    """Number of "[unreadable]" tokens in a raw (un-normalized) text."""
    return len(UNREADABLE.findall(raw or ""))


def diff_excerpts(
    bulk: str, api: str, max_regions: int = 3, context: int = 6, width: int = 160
) -> str:
    """Raw snippets around the first differing word regions of two texts.

    Each region is shown as "bulk: ... | api: ..." with `context` words on each
    side; regions are joined by " || ". No label is put on the difference.
    """
    tb, ta = bulk.split(), api.split()
    out = []
    for op, i1, i2, j1, j2 in SequenceMatcher(
        None, tb, ta, autojunk=False
    ).get_opcodes():
        if op == "equal":
            continue
        b = " ".join(tb[max(0, i1 - context) : i2 + context])[:width]
        a = " ".join(ta[max(0, j1 - context) : j2 + context])[:width]
        out.append(f"bulk: {b} | api: {a}")
        if len(out) == max_regions:
            break
    return " || ".join(out)
