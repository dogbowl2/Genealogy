"""Editorial markers that readers may put in a transcript.

[?] after a word marks an uncertain reading. [illegible] marks writing that is present but
cannot be read. [struck through: ...] marks text that is struck through but still readable.
[blank] alone marks a page with no writing.

Matching, scoring and searching keep the struck-through wording and ignore the other markers,
so a damaged or cancelled passage is not treated as extra manuscript words.
"""
import re

ILLEGIBLE = re.compile(r"\[illegible\]", re.IGNORECASE)
STRUCK = re.compile(r"\[struck through:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)


def without_unreadability(text):
    """Drop [illegible] and unwrap [struck through: ...]; keep [?] and the wording."""
    text = text.replace("===RIGHT PAGE===", " ")
    text = ILLEGIBLE.sub(" ", text)
    return STRUCK.sub(r" \1 ", text)


def for_matching(text):
    """Text with unreadability markers removed; struck-through wording kept."""
    return without_unreadability(text).replace("[?]", " ")
