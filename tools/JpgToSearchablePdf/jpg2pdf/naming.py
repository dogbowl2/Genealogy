"""File-name ordering for numbered sequences."""
import re

_DIGITS = re.compile(r"(\d+)")


def natural_key(name: str):
    """Sort key that orders names the way a person reads a numbered sequence.

    Runs of digits compare by numeric value, so "page2" sorts before "page10"; everything else
    compares case-insensitively. The name itself is the last element, so names that differ only
    in leading zeros or letter case still get one fixed order.
    """
    parts = []
    for index, part in enumerate(_DIGITS.split(name)):
        if index % 2:
            parts.append((0, int(part), ""))  # digits sort before letters at the same position
        elif part:
            parts.append((1, 0, part.upper()))
    return parts, name
