"""Markers that this repository's transcripts use, and the kit's unsure-word marks.

This repository's handwriting skill writes:
  - a form feed (U+000C) between pages of a combined transcript
  - `[?]` directly after a word for an uncertain reading (`Tarrant[?]`)
  - `[blank]` alone for a page with no writing
  - `===RIGHT PAGE===` between the two sides of an open book

The evidence tools also accept the kit's marks, and two marks a person may add
when correcting a transcript: `[illegible]`, `[illegible: ...]`,
`[struck through: ...]`, `[?Kampen]` and `[Miller|Muller]`.
"""
from __future__ import annotations

import re

FORM_FEED = "\f"
RIGHT_PAGE = "===RIGHT PAGE==="
BLANK = "[blank]"
UNCERTAIN_AFTER = "[?]"

# Kit marks: [?Kampen], [Miller|Muller], [illegible], [illegible: stain]
KIT_UNSURE = re.compile(
    r"\[(?:\?[^\]\r\n]+|[^\]\r\n]+\|[^\]\r\n]+|illegible(?::[^\]\r\n]+)?)\]",
    re.IGNORECASE,
)
STRUCK = re.compile(r"\[struck through:\s*([^\]]*)\]", re.IGNORECASE)
# This repository: a word followed at once by [?]
AFTER_MARK = re.compile(r"(\S+)\[\?\]")
ILLEGIBLE_ONLY = re.compile(r"\[illegible(?::[^\]\r\n]+)?\]", re.IGNORECASE)


def pages(text: str) -> list[str]:
    """The pages of a transcript. A form feed starts a new page."""
    return text.split(FORM_FEED)


def prepare(text: str) -> str:
    """The transcript as the quote check reads it: form feeds become line breaks."""
    return text.replace(FORM_FEED, "\n")


def unsure_spans(flat: str) -> list[tuple[int, int]]:
    """Character spans in flattened text that nobody has settled."""
    spans = [m.span() for m in KIT_UNSURE.finditer(flat)]
    spans += [m.span() for m in STRUCK.finditer(flat)]
    spans += [m.span() for m in AFTER_MARK.finditer(flat)]
    return spans


def quote_is_unsure(quote: str) -> bool:
    """True when the quote itself still holds an unsettled mark."""
    return bool(
        KIT_UNSURE.search(quote)
        or STRUCK.search(quote)
        or AFTER_MARK.search(quote)
        or UNCERTAIN_AFTER in quote
        or ILLEGIBLE_ONLY.search(quote)
    )


def strip_marks(text: str) -> str:
    """The words without uncertainty marks, for a comparison that must not treat a mark as a letter."""
    text = AFTER_MARK.sub(r"\1", text)
    text = STRUCK.sub(r"\1", text)
    text = KIT_UNSURE.sub(" ", text)
    return text.replace(UNCERTAIN_AFTER, " ").replace(RIGHT_PAGE, " ")


def field_is_unsure(value: str) -> bool:
    """True when a same-person field still holds an unsettled reading."""
    return quote_is_unsure(value) or value.strip().lower() == BLANK
