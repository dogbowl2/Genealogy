"""GEDCOM 5.5.1 and 7.0 parser, genealogy date engine, validator, lineage tracer, search, and tree diff.

Pure Python standard library implementation. Living-person redaction defaults to ON
(``redact_living=True``) on summaries, validations, traces, searches, and diffs.
"""

from __future__ import annotations

import calendar
import datetime
import hashlib
import heapq
import math
import re
import unicodedata
from bisect import insort
from collections import Counter, defaultdict, deque
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from .land_records import _legal_land_description
from .privacy import (
    _cited_sources,
    _effective_reference_year,
    _extract_latest_year,
    _FamilyLinks,
    _fold_text,
    _is_restricted,
    _redacted_view,
    _shown_part,
    is_likely_living,
    redact_tree,
)

MAX_DATE_LEN = 200
MAX_GEDCOM_BYTES = 50 * 1024 * 1024  # 50 MiB default safety cap
MAX_TRACE_GENERATIONS = 20
MAX_TRACE_NODES = 4096
MAX_PARSE_WARNINGS = 100  # listed; every unreadable line is still counted
MAX_MATCH_CANDIDATES = 500  # people one person is compared with when two trees are compared

_GREGORIAN_MONTHS: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "SEPT": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
_HEBREW_MONTHS: dict[str, int] = {
    "TSH": 1,
    "CSH": 2,
    "KSL": 3,
    "TVT": 4,
    "SHV": 5,
    "ADR": 6,
    "ADS": 7,
    "NSN": 8,
    "IYR": 9,
    "SVN": 10,
    "TMZ": 11,
    "AAV": 12,
    "ELL": 13,
}
_FRENCH_R_MONTHS: dict[str, int] = {
    "VEND": 1,
    "BRUM": 2,
    "FRIM": 3,
    "NIVO": 4,
    "PLUV": 5,
    "VENT": 6,
    "GERM": 7,
    "FLOR": 8,
    "PRAI": 9,
    "MESS": 10,
    "THER": 11,
    "FRUC": 12,
    "COMP": 13,
}
_CALENDARS_551 = {"GREGORIAN": "gregorian", "JULIAN": "julian", "HEBREW": "hebrew", "FRENCH": "french_republican"}
_NEGATIVE_MARKERS = frozenset({"N", "NO", "FALSE"})
# Kind of family, then rank within the kind. A family whose kind the file does not state counts as a birth family.
_PEDI_RANK = {"birth": (0, 0), "": (0, 1), "sealing": (1, 0), "adopted": (2, 0), "foster": (3, 0)}
_VITAL_TAGS = frozenset({"BIRT", "CHR", "BAPM", "DEAT", "BURI", "CREM"})
_OTHER_EVENT_TAGS = frozenset({"PROP", "RESI", "OCCU", "CENS", "IMMI", "EMIG", "NATU", "PROB", "WILL", "EVEN", "NO"})
# Tags for other names of a person: 5.5.1, 7.0, PAF, Ancestral Quest and Brother's Keeper. A single word is a surname
# in the first set (married, birth, adopted, farm, soldier, census name) and a given name in the second.
_SURNAME_VARIANT_TAGS = frozenset({"_MARNM", "_MARN", "_BIRN", "_ADPN", "_FARN", "_SLDN", "_CENN"})
_GIVEN_VARIANT_TAGS = frozenset({"NICK", "ALIA", "_AKA", "_AKAN", "_SHON", "_OTHN", "_HEBN", "_RELN", "_INDN", "_GERN"})
_FULL_VARIANT_TAGS = frozenset({"TRAN", "FONE", "ROMN"})
_WRITTEN_AS_NAME_RE = re.compile(r"[^/:\\\d]*/[^/:\\\d]+/[^/:\\\d]*")  # "Casey /Rivera/" under a tag of some other program
_POINTER_RE = re.compile(r"@[^@]+@")
# The shape of an identifier this library will put in front of a reader. It is deliberately not a
# conformance test. 7.0 does write a pointer as @A-Z0-9_@ (1.3.2 "Xref"), but 5.5.1's pointer_char set
# is almost everything: its non_at admits the space and "#" characters (ch. 1 "non_at", "pointer",
# "xref_ID"), so @14 Nonesuch Lane@ is a conformant 5.5.1 pointer and free text in a pointer slot
# cannot be told from a real identifier. Two things follow, and neither judges the file: the parser
# files a record whose identifier is outside this shape under a neutral name instead, and an audit
# withholds such a value rather than repeating it. Both exist because free text on the record of a
# living person is about a living person.
_NAMEABLE_XREF_RE = re.compile(r"@[A-Za-z0-9_][^@\s]{0,38}@")
# Whether the file's own version permits an identifier, which decides only whether a rename is also
# reported. 5.5.1: a leading alphanumeric, then any of non_at -- everything but a control character,
# "@", "_" and DEL -- to "a maximum of 22 characters, including the enclosing at signs". 7.0 1.3.2:
# "Xref = atsign 1*tagchar atsign", "tagchar = ucletter / DIGIT / underscore".
_XREF_551_RE = re.compile(r"@[A-Za-z0-9][^\x00-\x1f\x7f@_]{0,19}@")
_XREF_70_RE = re.compile(r"@[A-Z0-9_]+@")
_LINK_TAGS = frozenset({"FAMC", "FAMS", "HUSB", "WIFE", "CHIL"})
# The tags whose value this parser always reads as a pointer, so one that leads nowhere is renamed
# even where the file declares no such record. Under every other tag -- NOTE, SNOTE, OBJE, REPO, ALIA,
# ASSO -- a value is read as text, and is renamed only where it is exactly an identifier the same file
# declares, because then it names that record and text is what it is not.
_POINTER_VALUE_TAGS = _LINK_TAGS | {"SOUR"}
_NAME_FACT_RE = re.compile(r"\b(?:names?|aka|alias|known as)\b", re.IGNORECASE)  # EVEN with the TYPE "Name change"
# Non-standard flags some programs write (FTW "LVG", Generations "LVNG", "__LIVING", "__PRIVATE").
_LIVING_FLAG_TAGS = frozenset({"_LIVING", "__LIVING", "LVG", "LVNG"})
_PRIVATE_FLAG_TAGS = frozenset({"_PRIVATE", "__PRIVATE"})
_PRIVATE_MARK_RE = re.compile("RESN|_PRIVATE", re.IGNORECASE)

_CALENDAR_551_RE = re.compile(r"^@#([^@]*)@\s*")
_CALENDAR_ESCAPE_551 = r"@#D(?:JULIAN|FRENCH R|HEBREW|GREGORIAN|ROMAN|UNKNOWN)@"
_ESCAPED_AT_551_RE = re.compile(_CALENDAR_ESCAPE_551 + r"|@@", re.I)
_CALENDAR_70_RE = re.compile(r"^(GREGORIAN|JULIAN|FRENCH_R|HEBREW)\s+", re.IGNORECASE)
# Only CR and LF end a line. str.splitlines() also breaks at U+2028, U+0085, VT and FF, which are plain text.
_LINE_BREAK_RE = re.compile(r"\r\n|\n\r|\r|\n")
_LINE_START = r"[\s\ufeff\u200b-\u200f\u2060]*"
_GEDCOM_LINE_RE = re.compile(
    _LINE_START + r"(?P<level>[0-9]{1,2})\s+(?:(?P<xref>@[^@]+@)\s*)?(?P<tag>[A-Za-z0-9_]+)(?:\s(?P<value>.*))?$"
)
# A line that has a level, or looks like the start of a record, but cannot be read.
_BROKEN_LINE_RE = re.compile(_LINE_START + r"(?:(?P<level>[0-9]{1,2})(?![0-9])|.{0,3}@[^@]+@\s*[A-Za-z_]+\s*$)")
_DUAL_YEAR_RE = re.compile(r"^(\d{4})/(\d{1,4})$")
_SINGLE_DATE_RE = re.compile(
    r"^(?:(?P<day>\d{1,2})\s+)?(?:(?P<month>[A-Za-z]{3,4})\s+)?(?P<year>\d{4}/\d{1,4}|\d{1,4})(?:\s*(?P<bc>B\.?C\.?E?\.?))?$",
    re.IGNORECASE,
)


@dataclass
class _Node:
    level: int
    tag: str
    value: str = ""
    xref: str = ""
    escaped_at: bool = False
    line: int = 0
    children: list[_Node] = field(default_factory=list)


@dataclass
class GedcomTree:
    """In-memory representation of a parsed GEDCOM 5.5.1 or 7.0 dataset."""

    version: str = "unknown"
    individuals: dict[str, dict[str, Any]] = field(default_factory=dict)
    families: dict[str, dict[str, Any]] = field(default_factory=dict)
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    media: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    warning_count: int = 0
    renamed_xrefs: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    # The writer needs the ordered records, including fields omitted from the public view.
    # All three point into the same tree. None belongs in reports, repr or equality.
    raw_nodes: list[_Node] = field(default_factory=list, repr=False, compare=False)
    raw_by_xref: dict[str, _Node] = field(default_factory=dict, repr=False, compare=False)
    raw_header: _Node | None = field(default=None, repr=False, compare=False)

    def warn(self, message: str) -> None:
        """Record that a part of the file could not be read.

        ``warning_count`` counts every one; ``warnings`` lists the first ``MAX_PARSE_WARNINGS`` of them.
        A damaged or hostile file can carry a warning on every line, and a reply holding a million lines
        of complaint is of no use to anybody. The count is kept whole, and separately, because it is the
        count and not the list that tells a reader how much of their file was lost -- so read
        ``warning_count``, never ``len(warnings)``, for that.
        """
        self.warning_count += 1
        if len(self.warnings) < MAX_PARSE_WARNINGS:
            self.warnings.append(message)

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable dictionary per docs/INTERFACE-CONTRACT.md."""
        return {
            "version": self.version,
            "individuals": self.individuals,
            "families": self.families,
            "sources": self.sources,
            "warnings": list(self.warnings),
            "warning_count": self.warning_count,
        }


def _days_in_month(year: int, month: int, cal: str) -> int:
    if cal == "hebrew":
        return 30
    if cal == "french_republican":
        return 6 if month == 13 else 30
    if cal == "julian":
        if month == 2:
            return 29 if year % 4 == 0 else 28
        return 31 if month in (1, 3, 5, 7, 8, 10, 12) else 30
    if 1 <= year <= 9999:
        return calendar.monthrange(year, month)[1]
    if month == 2:
        return 29 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 28
    return 31 if month in (1, 3, 5, 7, 8, 10, 12) else 30


def _hebrew_new_year(year: int) -> int:
    """Day number (``date.toordinal``) of 1 Tishri, from the fixed arithmetic Hebrew calendar."""

    def elapsed(y: int) -> int:
        months = (235 * y - 234) // 19
        days = 29 * months + (12084 + 13753 * months) // 25920
        return days + 1 if 3 * (days + 1) % 7 < 3 else days

    before, this, after = elapsed(year - 1), elapsed(year), elapsed(year + 1)
    return this - 1373427 + (2 if after - this == 356 else 1 if this - before == 382 else 0)


def _first_day(year: int, month: int, cal: str) -> int:
    """Day number of the first day of a Hebrew or French Republican month (month 14 = the next year)."""
    if month > 13:
        year, month = year + 1, 1
    if cal == "french_republican":
        return datetime.date(1792, 9, 22).toordinal() + 365 * (year - 1) + year // 4 + 30 * (month - 1)
    start = _hebrew_new_year(year)
    length = _hebrew_new_year(year + 1) - start
    leap = length > 360
    months = (
        30,
        30 if length % 10 == 5 else 29,
        29 if length % 10 == 3 else 30,
        29,
        30,
        30 if leap else 29,
        29 if leap else 0,
        30,
        29,
        30,
        29,
        30,
    )
    return start + sum(months[: month - 1])


def _gregorian_year(year: int, month: int | None, day: int | None, cal: str | None, *, upper: bool) -> int:
    """Gregorian year of a date; ``upper`` picks the last instead of the first day of an incomplete one."""
    if cal not in ("hebrew", "french_republican"):
        return year
    if month is None:
        ordinal = _first_day(year, 14, cal) - 1 if upper else _first_day(year, 1, cal)
    elif day is None:
        ordinal = _first_day(year, month + 1, cal) - 1 if upper else _first_day(year, month, cal)
    else:
        ordinal = _first_day(year, month, cal) + day - 1
    return datetime.date.fromordinal(min(max(ordinal, 1), datetime.date.max.toordinal())).year


def _parse_single_date_part(  # noqa: C901 - Validate dates in their original calendar.
    part: str,
) -> tuple[int | None, int | None, str, str | None, int | None, int | None]:
    """Parse a single date fragment into (start_year, end_year, precision, calendar_hint, month_num, day_num)."""
    cleaned = part.strip()
    if not cleaned or len(cleaned) > MAX_DATE_LEN:
        return None, None, "unknown", None, None, None

    cal_hint: str | None = None
    cal_m = _CALENDAR_551_RE.match(cleaned)
    if cal_m:
        cal_raw = cal_m.group(1).upper()
        cal_hint = next((cal for name, cal in _CALENDARS_551.items() if name in cal_raw), "unknown")
        if cal_hint == "unknown":  # never read another calendar as Gregorian: 1410 AH is 1989/90
            return None, None, "unknown", cal_hint, None, None
        cleaned = cleaned[cal_m.end() :].strip()
    else:
        cal7_m = _CALENDAR_70_RE.match(cleaned)
        if cal7_m:
            tok = cal7_m.group(1).upper()
            cal_hint = "french_republican" if tok == "FRENCH_R" else tok.lower()
            cleaned = cleaned[cal7_m.end() :].strip()

    m = _SINGLE_DATE_RE.match(cleaned)
    if not m:
        return None, None, "unknown", cal_hint, None, None

    day_str = m.group("day")
    month_str = m.group("month")
    year_str = m.group("year")
    is_bc = bool(m.group("bc"))

    cal_eff = cal_hint or "gregorian"
    month_table = (
        _HEBREW_MONTHS if cal_eff == "hebrew" else _FRENCH_R_MONTHS if cal_eff == "french_republican" else _GREGORIAN_MONTHS
    )
    month_num: int | None = None
    if month_str is not None:
        month_num = month_table.get(month_str.upper())
        if month_num is None:
            return None, None, "unknown", cal_hint, None, None

    dual_m = _DUAL_YEAR_RE.match(year_str)
    if dual_m:
        y1 = int(dual_m.group(1))
        suffix = dual_m.group(2)
        if len(suffix) == 4:
            y2 = int(suffix)
        else:
            prefix = dual_m.group(1)[: 4 - len(suffix)]
            y2 = int(prefix + suffix)
            if y2 < y1:
                y2 += 10 ** len(suffix)
        if y2 != y1 + 1:
            return None, None, "unknown", cal_hint, None, None
        start_y, end_y = y1, y2
        cal_hint = cal_hint or "julian_gregorian_dual"
    else:
        if not is_bc and len(year_str) < 3 and cal_eff != "french_republican":
            return None, None, "unknown", cal_hint, None, None
        y1 = int(year_str)
        if y1 == 0 or (is_bc and cal_eff in ("hebrew", "french_republican")):
            return None, None, "unknown", cal_hint, None, None
        if is_bc:
            y1 = -y1
        start_y, end_y = y1, y1

    day_num: int | None = None
    if day_str is not None:
        day_num = int(day_str)
        if month_num is None or day_num < 1 or day_num > _days_in_month(abs(start_y), month_num, cal_eff):
            return None, None, "unknown", cal_hint, None, None

    if day_num is not None and month_num is not None:
        precision = "day"
    elif month_num is not None:
        precision = "month"
    else:
        precision = "year"

    return start_y, end_y, precision, cal_hint, month_num, day_num


def _cmp_tuple(y: int, m: int | None, d: int | None, upper: bool = False) -> tuple[int, int, int]:
    return (y, m if m is not None else (13 if upper else 1), d if d is not None else (31 if upper else 1))


def parse_genealogy_date(raw: str) -> dict[str, Any]:
    """Parse a GEDCOM genealogy date string into normalized structured metadata (O(N), zero ReDoS).

    ``start_year``/``end_year`` keep the year as written. ``gregorian_start_year`` and
    ``gregorian_end_year`` hold the same span in the Gregorian calendar, so that Hebrew and French
    Republican dates can be compared with all others.
    """
    text = (raw or "").strip()
    base: dict[str, Any] = {
        "raw": text,
        "qualifier": "exact",
        "start_year": None,
        "end_year": None,
        "precision": "unknown",
        "calendar": "gregorian",
        "valid": False,
        "gregorian_start_year": None,
        "gregorian_end_year": None,
    }
    if not text or len(text) > MAX_DATE_LEN:
        return base

    # Normalize whitespace first so range parsing is O(N) with zero regex backtracking.
    work = re.sub(r"\s+", " ", text).strip()
    if work.upper().startswith("INT "):
        base["qualifier"] = "interpreted"
        work = work[4:].strip()
        if "(" in work:
            work = work.split("(", 1)[0].strip()

    upper = work.upper()

    # Both closed ranges use the same endpoint and precision rules.
    for prefix, separator, qualifier in (("BET ", " AND ", "between"), ("FROM ", " TO ", "from_to")):
        if not upper.startswith(prefix):
            continue
        idx = upper.find(separator, len(prefix))
        if idx < 0:
            continue
        p1_str = work[len(prefix) : idx].strip()
        p2_str = work[idx + len(separator) :].strip()
        s1, _e1, _p1, c1, m1, d1 = _parse_single_date_part(p1_str)
        _s2, e2, _p2, c2, m2, d2 = _parse_single_date_part(p2_str)
        if s1 is not None and e2 is not None:
            g1 = _gregorian_year(s1, m1, d1, c1, upper=False)
            g2 = _gregorian_year(e2, m2, d2, c2, upper=True)
            same_months = c1 == c2 or not {c1, c2} & {"hebrew", "french_republican"}
            if _cmp_tuple(s1, m1, d1) <= _cmp_tuple(e2, m2, d2, upper=True) if same_months else g1 <= g2:
                base.update(
                    qualifier=qualifier,
                    start_year=s1,
                    end_year=e2,
                    precision="range",
                    calendar=c1 or c2 or "gregorian",
                    valid=True,
                    gregorian_start_year=g1,
                    gregorian_end_year=g2,
                )
        return base

    for prefix, qual in (
        ("ABT ", "about"),
        ("ABOUT ", "about"),
        ("CA ", "about"),
        ("CIRCA ", "about"),
        ("BEF ", "before"),
        ("AFT ", "after"),
        ("EST ", "estimated"),
        ("CAL ", "calculated"),
        ("FROM ", "from"),
        ("TO ", "to"),
    ):
        if upper.startswith(prefix):
            base["qualifier"] = qual
            work = work[len(prefix) :].strip()
            break

    s_yr, e_yr, prec, cal, month, day = _parse_single_date_part(work)
    if s_yr is not None and e_yr is not None:
        base.update(
            start_year=s_yr,
            end_year=e_yr,
            precision=prec,
            calendar=cal or "gregorian",
            valid=True,
            gregorian_start_year=_gregorian_year(s_yr, month, day, cal, upper=False),
            gregorian_end_year=_gregorian_year(e_yr, month, day, cal, upper=True),
        )
    elif cal == "unknown":
        base["calendar"] = cal
    return base


def soundex(word: str) -> str:
    """Compute American Soundex code for a surname or given name."""
    cleaned = re.sub(r"[^A-Z]", "", _fold_text(word).upper())
    if not cleaned:
        return ""
    mapping = {
        "B": "1",
        "F": "1",
        "P": "1",
        "V": "1",
        "C": "2",
        "G": "2",
        "J": "2",
        "K": "2",
        "Q": "2",
        "S": "2",
        "X": "2",
        "Z": "2",
        "D": "3",
        "T": "3",
        "L": "4",
        "M": "5",
        "N": "5",
        "R": "6",
    }
    first = cleaned[0]
    digits: list[str] = []
    prev = mapping.get(first, "")
    for ch in cleaned[1:]:
        if ch in ("H", "W"):
            continue
        code = mapping.get(ch, "")
        if code and code != prev:
            digits.append(code)
        prev = code
    return (first + "".join(digits) + "000")[:4]


def _extract_text_with_cont(node: _Node) -> str:
    """Reassemble GEDCOM CONT (newline) and CONC (direct concat, preserving trailing spaces)."""
    parts = [node.value]
    for child in node.children:
        if child.tag == "CONT":
            parts.append("\n" + child.value)
        elif child.tag == "CONC":
            parts.append(child.value)
    return "".join(parts).strip()


def _parse_name(raw_name: str, name_node: _Node) -> tuple[str, str, str]:
    """Parse GEDCOM NAME into (display_name, given_name, surname)."""
    givn = ""
    surn = ""
    for child in name_node.children:
        if child.tag == "GIVN":
            givn = _extract_text_with_cont(child) or givn
        elif child.tag == "SURN":
            surn = _extract_text_with_cont(child) or surn

    slash_m = re.search(r"/([^/]*)/", raw_name)
    if slash_m:
        if not surn:
            surn = slash_m.group(1).strip()
        if not givn:  # "/Nagy/ Istvan" puts the surname first
            givn = raw_name[: slash_m.start()].strip() or raw_name[slash_m.end() :].strip()
        display = re.sub(r"\s+", " ", raw_name.replace("/", " ")).strip()
    else:
        display = re.sub(r"\s+", " ", raw_name).strip()
        if not givn and not surn and display:
            tokens = display.split(" ")
            if len(tokens) == 1:
                givn = tokens[0]
            else:
                givn = " ".join(tokens[:-1])
                surn = tokens[-1]
    return display or f"{givn} {surn}".strip(), givn, surn


def _is_other_name(node: _Node, text: str) -> bool:
    if node.tag in ("EVEN", "FACT"):
        return any(sub.tag == "TYPE" and _NAME_FACT_RE.search(sub.value) for sub in node.children)
    known = node.tag in _SURNAME_VARIANT_TAGS | _GIVEN_VARIANT_TAGS | _FULL_VARIANT_TAGS
    return known and not _POINTER_RE.match(text) or node.tag.startswith("_") and bool(_WRITTEN_AS_NAME_RE.fullmatch(text))


def _name_variants(node: _Node, givn: str, surn: str) -> list[str]:
    """Nicknames, married and other names and transliterations filed below ``node`` (a NAME or a person), as full names."""
    variants: list[str] = []
    for child in node.children:
        text = _extract_text_with_cont(child)
        if not _is_other_name(child, text):
            continue
        name = _parse_name(text, child)[0]
        surname_only = child.tag in _SURNAME_VARIANT_TAGS
        rest = "" if "/" in text or child.tag in _FULL_VARIANT_TAGS else givn if surname_only else surn
        if name and rest and _fold_text(rest.split()[0]) not in _fold_text(name).split():
            if " " in name and not surname_only:
                variants.append(name)  # "Bess Doe" may be a full name, "Big Al" lacks the surname
            name = f"{rest} {name}" if surname_only else f"{name} {rest}"
        if name:
            variants.append(name)
    return variants


def _append_source(sources: list[str], node: _Node) -> None:
    ptr = _extract_text_with_cont(node)
    if ptr and ptr != "@VOID@" and not node.escaped_at:
        sources.append(ptr)


def _is_link(node: _Node) -> bool:
    """True for a line that points to another person or family, such as ``1 CHIL @I3@`` or ``1 ASSO @I2@``."""
    points = _POINTER_RE.match(node.value.strip()) and node.tag not in ("SOUR", "NOTE", "SNOTE", "OBJE")
    return node.tag in _LINK_TAGS or bool(points)


def _cited_in(lines: list[_Node]) -> list[str]:
    """Every source that ``lines`` cite, at any depth: names, notes and even citations can carry citations of their own.

    A citation below a link is about the other person too, who may have to be withheld, so it is left out.
    """
    sources: list[str] = []
    pending = lines[::-1]
    while pending:
        node = pending.pop()
        if node.tag == "SOUR":
            _append_source(sources, node)
        if not _is_link(node):
            pending += node.children[::-1]
    return sources


def _record_sources(record: _Node, event_tags: Collection[str], unused_events: list[dict[str, Any]]) -> list[str]:
    """Sources cited by the record itself, and new ones cited by its names, notes and facts or by events it does not keep."""
    sources: list[str] = []
    known: set[str] = set()
    for child in record.children:
        if child.tag not in event_tags:
            found = _cited_in([child])
            sources += found if child.tag == "SOUR" else [source for source in found if source not in known]
            known.update(found)
    unused = [source for event in unused_events if not _is_restricted(event) for source in event["sources"]]
    return sources + [source for source in dict.fromkeys(unused) if source not in known]


def _parse_event(node: _Node) -> dict[str, Any]:
    """Parse a GEDCOM event subtree (BIRT, DEAT, MARR, etc.)."""
    date_raw = ""
    place = ""
    notes: list[str] = []
    for child in node.children:
        if child.tag == "DATE":  # two DATE lines contradict each other: keep both, unparsed, rather than drop one
            date_raw = "; ".join(d for d in (date_raw, _extract_text_with_cont(child)) if d)
        elif child.tag == "PLAC":
            place = place or _extract_text_with_cont(child)
        elif child.tag in ("NOTE", "SNOTE"):
            notes.append(_extract_text_with_cont(child))
    parsed_date = parse_genealogy_date(date_raw) if date_raw else None
    year = parsed_date["gregorian_start_year"] if parsed_date else None
    val_clean = _extract_text_with_cont(node)
    val_upper = val_clean.upper()
    # A source or note alone does not say that the event happened (5.5.1 EVENT_DETAIL, 7.0 section 3.3.1).
    substantiated = node.tag != "NO" and (val_upper == "Y" or bool(date_raw) or bool(place))
    event = {
        "tag": node.tag,
        "value": val_clean,
        "date": date_raw,
        "date_parsed": parsed_date,
        "year": year,
        "place": place,
        "sources": _cited_in(node.children),
        "notes": notes,
        "restriction": _restriction(node),
        "occurred": substantiated and val_upper not in _NEGATIVE_MARKERS,
    }
    if node.tag in ("PROP", "RESI"):
        description = _legal_land_description(val_clean, notes)
        if description:
            event["legal_land_description"] = description
    return event


def _keep_preferred(record: dict[str, Any], key: str, event: dict[str, Any]) -> None:
    """GEDCOM lists the preferred event of a kind first; an empty stub gives way to a later one."""
    current = record[key]
    if current is None or not (current["date"] or current["place"]) and (event["date"] or event["place"]):
        record[key] = event


def _first_year(events: list[dict[str, Any]], *tags: str) -> int | None:
    return next(
        (ev["year"] for tag in tags for ev in events if ev["tag"] == tag and ev["occurred"] and ev["year"] is not None), None
    )


def _pointers(node: _Node, tag: str) -> list[str]:
    """Distinct pointers of all ``tag`` lines directly under ``node``, in file order."""
    values = (child.value.strip() for child in node.children if child.tag == tag and not child.escaped_at)
    return list(dict.fromkeys(v for v in values if _POINTER_RE.fullmatch(v) and v != "@VOID@"))


def _restriction(node: _Node) -> str:
    """The RESN value(s) of a record or event, lowercase; vendor "private" flags count as ``privacy``."""
    found = [child.value.strip().lower() for child in node.children if child.tag == "RESN"]
    if any(c.tag in _PRIVATE_FLAG_TAGS and c.value.strip().upper() not in _NEGATIVE_MARKERS for c in node.children):
        found.append("privacy")
    return ", ".join(value for value in found if value)


def _public_part(node: _Node) -> _Node:
    """A copy of ``node`` without the lines that the file marks private.

    GEDCOM has ``RESN`` for records and events, webtrees for every line. A private birth or death stays: its
    ``restriction`` hides the details, but that the person has died remains known.
    """
    kept = (
        child for child in node.children if child.tag in _VITAL_TAGS or not _is_restricted({"restriction": _restriction(child)})
    )
    return replace(node, children=list(map(_public_part, kept))) if node.children else node


# ANSEL (ANSI Z39.47) as the Library of Congress maps it, plus the sharp s that GEDCOM 5.5.1 puts at CF.
# https://www.loc.gov/marc/specifications/codetables/ExtendedLatin.html
_ANSEL_LETTERS = dict(
    zip(
        "\xa1\xa2\xa3\xa4\xa5\xa6\xa7\xa8\xa9\xaa\xab\xac\xad\xae"
        "\xb0\xb1\xb2\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xbc\xbd\xc0\xc1\xc2\xc3\xc4\xc5\xc6\xc7\xc8\xcf"
        "\xbe\xbf\xcd\xce",  # boxes and the "midline" e and o, added by the LDS church
        "\u0141\u00d8\u0110\u00de\u00c6\u0152\u02b9\u00b7\u266d\u00ae\u00b1\u01a0\u01af\u02bc"
        "\u02bb\u0142\u00f8\u0111\u00fe\u00e6\u0153\u02ba\u0131\u00a3\u00f0\u01a1\u01b0\u00b0\u2113\u2117\u00a9\u266f\u00bf\u00a1\u00df\u20ac\u00df"
        "\u25a1\u25a0eo",
        strict=True,
    )
)
_ANSEL_ACCENTS = dict(
    zip(
        "\xe0\xe1\xe2\xe3\xe4\xe5\xe6\xe7\xe8\xe9\xea\xeb\xed\xee\xef\xf0\xf1\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9\xfa\xfe",
        "\u0309\u0300\u0301\u0302\u0303\u0304\u0306\u0307\u0308\u030c\u030a\u0361\u0315\u030b\u0310"
        "\u0327\u0328\u0323\u0324\u0325\u0333\u0332\u0326\u031c\u032e\u0360\u0313",
        strict=True,
    )
) | {"\xec": "", "\xfb": ""}  # second halves of the two marks that span two letters
_ANSEL_TABLE = str.maketrans(_ANSEL_LETTERS | _ANSEL_ACCENTS)
_ACCENT_CLASS, _LETTER_CLASS = "".join(_ANSEL_ACCENTS), "A-Za-z" + "".join(_ANSEL_LETTERS)
_ANSEL_ACCENTED_RE = re.compile(f"([{_ACCENT_CLASS}]+)([^{_ACCENT_CLASS}\r\n])")
# A byte ANSEL does not define, an accent with no letter after it, more accents than a letter can carry, or a
# "midline" letter inside a word (Windows-1252 has the capitals of MART\u00cdNEZ there): the file is something else.
_NOT_ANSEL_RE = re.compile(
    f"[^\x00-\x7f{_LETTER_CLASS}{_ACCENT_CLASS}]|[{_ACCENT_CLASS}](?![{_LETTER_CLASS}{_ACCENT_CLASS}\r\n]|$)|[{_ACCENT_CLASS}]{{9}}"
    "|[\xcd\xce](?=[A-Za-z])|(?<=[A-Za-z])[\xcd\xce]"
)

_CHAR_HEADER_RE = re.compile(rb"[\r\n][ \t]*1[ \t]+CHAR[ \t]+([^\r\n]+)")
_CODE_PAGES = {
    **dict.fromkeys(("ANSI", "ASCII", "WINDOWS", "IBM WINDOWS", "LATIN1", "LATIN-1", "ISO8859-1", "ISO-8859-1"), "cp1252"),
    **dict.fromkeys(("IBMPC", "IBM-PC", "IBM DOS", "MSDOS", "MS-DOS"), "cp437"),
    "MACINTOSH": "mac_roman",
}


def decode_gedcom(data: bytes) -> str:
    """Decode the bytes of a GEDCOM file.

    GEDCOM 7.0 is always UTF-8; 5.5.1 also allows ANSEL and UTF-16 ("UNICODE"), and programs write Windows, DOS
    and Macintosh code pages ("ANSI" is read as Windows-1252). UTF-8 is tried before the ``CHAR`` line is
    believed, because it is often mislabelled. Raises ``ValueError`` when the bytes do not fit the label:
    a wrong guess would silently change names.
    """
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if data[:2] in (b"\x30\x00", b"\x00\x30"):  # "0" as two bytes, without a byte order mark
        return data.decode("utf-16-le" if data[1] == 0 else "utf-16-be")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        header = _CHAR_HEADER_RE.search(data[:65536])
        label = header.group(1).decode("latin-1").strip().upper() if header else ""
        windows = re.fullmatch(r"(?:CP|WINDOWS)[ -]?(125[0-8])", label)
        code_page = f"cp{windows.group(1)}" if windows else _CODE_PAGES.get(label)
        try:
            if code_page:
                return data.decode(code_page)
            text = data.decode("latin-1")
            if label == "ANSEL" and not _NOT_ANSEL_RE.search(text):
                # ANSEL writes an accent before its letter, Unicode after it.
                return unicodedata.normalize("NFC", _ANSEL_ACCENTED_RE.sub(r"\2\1", text).translate(_ANSEL_TABLE))
        except UnicodeDecodeError:
            pass
        raise ValueError(
            f"Cannot decode the GEDCOM file: byte {exc.start} is not UTF-8, and the file does not fit its header (CHAR {label[:20]!r}). "
            "Save it as UTF-8 and try again."
        ) from exc


def _shown_xref(xref: str) -> str:
    """An identifier as a message may repeat it, or a stand-in where repeating it would say too much.

    A caller may send anything in an identifier slot, and an error text travels: into a reply, a log
    on the far side, a bug report. So the same shape rule that governs an audit message governs this,
    and an ordinary name is still named, because withholding is for free text and not for diagnostics.
    """
    return xref if isinstance(xref, str) and _NAMEABLE_XREF_RE.fullmatch(xref) else "(withheld)"


def _is_conformant_xref(value: str, version: str) -> bool:
    """Whether ``value`` is an identifier the file's own version permits."""
    return bool((_XREF_70_RE if version.startswith("7") else _XREF_551_RE).fullmatch(value))


def _xref_key(value: str) -> str:
    """A lookup key for an identifier a file used, which does not itself keep that identifier.

    A caller may hand back the name a record had before :func:`parse_gedcom` renamed it, so the tree
    carries a table to answer with. The table is keyed by digest rather than by the name, because the
    name may be free text about a living person: there is then nothing to leak into a dump of the
    tree, a log line or a traceback, whatever a later reader of this code forgets.
    """
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def resolve_xref(tree: GedcomTree, xref: str) -> str:
    """The name ``tree`` files a record under, given a name a caller holds.

    A name the file uses now is returned unchanged. A name :func:`parse_gedcom` replaced resolves to
    its replacement, so a caller reading an identifier out of the file itself still finds the record.
    Anything else is returned as it came, for the caller's own "no such record" to answer.
    """
    if not isinstance(xref, str):
        return xref
    if xref in tree.individuals or xref in tree.families or xref in tree.sources or xref in tree.notes or xref in tree.media:
        return xref
    return tree.renamed_xrefs.get(_xref_key(xref), xref)


def _rename_odd_identifiers(root_nodes: list[_Node], version: str) -> tuple[list[str], dict[str, str]]:
    """File every identifier that is not shaped like an xref under a neutral name, pointers with it.

    Whatever stands in an identifier slot becomes the key of that record in every output, the redacted
    view included -- and that view is written for a reader who must not learn about a living person --
    so free text written there would be read straight back out. One table for the whole file, so a
    pointer and the record it names are renamed together, no join is lost and nobody is dropped.

    This is not a judgement on the file. An identifier is a label local to one transmission: 5.5.1 says
    it "is not retained in the receiving system", and that "no meaning is attributed by the receiver to
    any part of the xref_ID, other than its unique association with the associated record" (ch. 1,
    "xref_ID"). So a conformant identifier is renamed as quietly as a malformed one, and only one that
    the file's own version forbids is also reported, by line number and never by repeating it.

    What is renamed: every declaration; every value under a tag this parser always reads as a pointer,
    even one leading nowhere; and, under any other tag, a value that is exactly an identifier this file
    declares, since such a value names that record however the tag is read. Declarations are collected
    first for that last test. A value matching no declared identifier is the text it looks like and is
    left alone, and so is a value carrying ``CONT`` or ``CONC`` lines, because a pointer has none and
    a note that merely begins with an identifier is prose. ``@VOID@`` is shaped like an xref and so is
    never renamed at all.

    Two limits, both worth knowing before a file is read this way. Such a file no longer compares by
    identifier against another export of the same tree, so a caller holding an identifier from an
    earlier read should pass it through :func:`resolve_xref`. And an identifier with no space in it
    that spells out a name, ``@JohnSmith1990@``, is shaped like an xref and stays exactly as it is; so
    does any name this parser would file under a tag it reads as text.
    """
    nodes: list[_Node] = []
    pending = list(root_nodes)
    while pending:  # one walk of every node, as the "@@" pass above does
        node = pending.pop()
        nodes.append(node)
        pending.extend(node.children)

    taken: set[str] = set()
    declared: set[str] = set()
    for node in nodes:  # every name the file already uses, so a new one can never land on one of them
        if node.xref:
            taken.add(node.xref)
            if not _NAMEABLE_XREF_RE.fullmatch(node.xref):
                declared.add(node.xref)  # before any renaming, so a value can still be matched to it
        if _POINTER_RE.fullmatch(value := node.value.strip()):
            taken.add(value)

    renamed: dict[str, str] = {}
    first_line: dict[str, int] = {}
    counter = 0

    def neutral(old: str, line: int) -> str:
        nonlocal counter
        if old not in renamed:
            new = ""
            while not new or new in taken:
                counter += 1
                new = f"@X{counter}@"
            taken.add(new)
            renamed[old] = new
            first_line[old] = line
        first_line[old] = min(first_line[old], line)
        return renamed[old]

    for node in nodes:
        if node.xref and not _NAMEABLE_XREF_RE.fullmatch(node.xref):
            node.xref = neutral(node.xref, node.line)
        if node.escaped_at:  # a literal "@..." remains text even if it spells a declared identifier
            continue
        value = node.value.strip()
        # Two cheap tests first, so that the common line -- a tag read as text, holding prose -- costs
        # a set lookup and no regex. A member of "declared" is already known not to be nameable, so the
        # last test only has to rule out @VOID@ and an ordinary pointer under a pointer-valued tag.
        reads_as_pointer = node.tag in _POINTER_VALUE_TAGS and bool(_POINTER_RE.fullmatch(value))
        # A pointer carries no continuation, so a value that has one is prose opening with an
        # identifier, and rewriting its first line would damage the text.
        names_a_record = value in declared and not any(sub.tag in ("CONT", "CONC") for sub in node.children)
        if (reads_as_pointer or names_a_record) and not _NAMEABLE_XREF_RE.fullmatch(value):
            node.value = neutral(value, node.line)

    order = sorted(first_line.items(), key=lambda item: (item[1], renamed[item[0]]))
    warnings = [
        f"Line {line}: identifier is not valid in GEDCOM {version}, filed as {renamed[old]}"
        for old, line in order
        if not _is_conformant_xref(old, version)
    ]
    return warnings, {_xref_key(old): new for old, new in renamed.items()}


def _parse_nodes(text: str, max_bytes: int) -> tuple[GedcomTree, list[_Node]]:  # noqa: C901 - Keep level recovery and private records in sync.
    """Read ordered nodes with their original identifiers, before preparing a public tree."""
    if not isinstance(text, str):
        raise TypeError("GEDCOM input must be a string")
    if len(text.encode("utf-8")) > max_bytes:
        raise ValueError(f"GEDCOM input exceeds maximum size of {max_bytes} bytes")

    tree = GedcomTree()
    root_nodes: list[_Node] = []
    stack: list[_Node] = []

    for line_no, line in enumerate(_LINE_BREAK_RE.split(text), start=1):
        if not line.strip("\ufeff \t"):
            continue
        # Trailing spaces stay: CONC needs them.
        m = _GEDCOM_LINE_RE.match(line)
        if m:
            value = m.group("value") or ""
            escaped_at = value.startswith("@@")
            node = _Node(int(m.group("level")), m.group("tag").upper(), value, m.group("xref") or "", escaped_at, line_no)
        else:
            tree.warn(f"Line {line_no}: could not parse GEDCOM line")
            broken = _BROKEN_LINE_RE.match(line)
            if not broken:
                continue
            # Keep it as a nameless node, so that the lines below it are dropped with it. Skipping only
            # this line would file a new person's data under the person above.
            node = _Node(int(broken.group("level") or 0), "", line=line_no)
        level = node.level
        if level == 0:
            root_nodes.append(node)
            stack = [node]
        else:
            if stack and level > stack[-1].level + 1:
                tree.warn(f"Line {line_no}: level jump from {stack[-1].level} to {level}")
            while stack and stack[-1].level >= level:
                stack.pop()
            if not stack:
                tree.warn(f"Line {line_no}: orphaned level {level} line")
                root_nodes.append(node)
                stack = [node]
            else:
                stack[-1].children.append(node)
                stack.append(node)

    if root_nodes and root_nodes[-1].tag != "TRLR":
        tree.warn("No TRLR record at the end: the file may be cut off")

    for node in root_nodes:
        if node.tag == "HEAD":
            for child in node.children:
                if child.tag == "GEDC":
                    for sub in child.children:
                        if sub.tag == "VERS" and sub.value.strip():
                            tree.version = sub.value.strip()

    if "@@" in text:  # Decode just once. 5.5.1 doubles every "@", 7.0 only a leading one.
        version7 = tree.version.startswith("7")
        pending = list(root_nodes)
        while pending:
            node = pending.pop()
            if version7:
                if node.escaped_at:
                    node.value = node.value[1:]
            elif "@@" in node.value:
                # Two adjacent calendar escapes share a boundary spelled "@@".
                # Read each complete escape before interpreting literal at-signs.
                if "@#" in node.value:
                    node.value = _ESCAPED_AT_551_RE.sub(lambda m: "@" if m[0] == "@@" else m[0], node.value)
                else:
                    node.value = node.value.replace("@@", "@")
            pending.extend(node.children)

    return tree, root_nodes


def parse_gedcom(text: str, *, max_bytes: int = MAX_GEDCOM_BYTES) -> GedcomTree:
    """Parse GEDCOM 5.5.1 or 7.0 text into a structured :class:`GedcomTree`."""
    tree, root_nodes = _parse_nodes(text, max_bytes)
    # Before any record is read, so that every reader of these nodes -- this one and the public
    # re-read below -- files each record under the same name.
    warnings, tree.renamed_xrefs = _rename_odd_identifiers(root_nodes, tree.version)
    for warning in warnings:
        tree.warn(warning)

    _read_records(tree, root_nodes)
    # _read_records also assigns identifiers to anonymous records.
    tree.raw_nodes = root_nodes
    tree.raw_by_xref = {node.xref: node for node in root_nodes if node.xref}
    tree.raw_header = next((node for node in root_nodes if node.tag == "HEAD"), None)
    if _PRIVATE_MARK_RE.search(text):
        public = GedcomTree(version=tree.version)
        _read_records(public, list(map(_public_part, root_nodes)))
        for records, public_records in (
            (tree.individuals, public.individuals),
            (tree.families, public.families),
            (tree.sources, public.sources),
        ):
            for xref, record in public_records.items():
                if record != records[xref]:
                    records[xref]["public"] = record
    return tree


def _read_records(  # noqa: C901 - The tag dispatch is shared by the full and public views.
    tree: GedcomTree,
    root_nodes: list[_Node],
) -> None:
    """Add every person, family, source, note and media record to ``tree``."""
    for node in root_nodes:
        if node.tag in ("INDI", "FAM", "SOUR") and not node.xref:  # 7.0 allows it when nothing points to the record
            node.xref = f"@LINE{node.line}@"
            if not tree.version.startswith("7"):
                tree.warn(f"Line {node.line}: {node.tag} record without an xref, kept as {node.xref}")
        for child in node.children if node.tag in ("INDI", "FAM") else ():
            if child.tag in _LINK_TAGS and child.value.strip() and not _POINTER_RE.fullmatch(child.value.strip()):
                tree.warn(f"Line {child.line}: {child.tag} line without a pointer, its text is left out")
        if node.tag == "INDI":
            if node.xref in tree.individuals:
                tree.warn(f"Duplicate INDI xref {node.xref}; keeping latest")
            person: dict[str, Any] = {
                "xref": node.xref,
                "name": "",
                "given_name": "",
                "surname": "",
                "alt_names": [],
                "sex": "",
                "birth": None,
                "birth_year": None,
                "christening": None,
                "death": None,
                "death_year": None,
                "burial": None,
                "cremation": None,
                "famc": _pointers(node, "FAMC"),
                "famc_pedi": {},
                "fams": _pointers(node, "FAMS"),
                "sources": [],
                "notes": [],
                "media": [],
                "external_ids": [],
                "events": [],
                "restriction": _restriction(node),
            }
            names: list[str] = []
            unused_events: list[dict[str, Any]] = []
            for child in node.children:
                if child.tag == "NAME":
                    disp, givn, surn = _parse_name(_extract_text_with_cont(child), child)
                    if not person["name"]:
                        person["name"] = disp
                        person["given_name"] = givn
                        person["surname"] = surn
                    names += [disp, *_name_variants(child, givn, surn)]
                elif child.tag == "SEX":
                    person["sex"] = child.value.strip().upper()
                elif child.tag == "BIRT":
                    ev = _parse_event(child)
                    _keep_preferred(person, "birth", ev)
                    person["events"].append(ev)
                elif child.tag in ("CHR", "BAPM"):
                    ev = _parse_event(child)
                    _keep_preferred(person, "christening", ev)
                    person["events"].append(ev)
                elif child.tag in ("DEAT", "BURI", "CREM"):
                    ev = _parse_event(child)
                    if ev["value"].upper() not in _NEGATIVE_MARKERS:
                        _keep_preferred(person, {"DEAT": "death", "BURI": "burial", "CREM": "cremation"}[child.tag], ev)
                        person["events"].append(ev)
                    elif child.tag == "DEAT":  # the file says that the person has not died
                        person["events"].append(ev)
                    else:
                        unused_events.append(ev)
                elif child.tag in _LIVING_FLAG_TAGS:
                    if child.value.strip().upper() not in _NEGATIVE_MARKERS:
                        person["events"].append({**_parse_event(child), "tag": "DEAT", "value": "N", "occurred": False})
                elif child.tag == "FAMC":
                    details = {sub.tag: sub.value.strip().lower() for sub in reversed(child.children)}
                    pedi = "disproven" if details.get("STAT") == "disproven" else details.get("PEDI", "")
                    if pedi and _POINTER_RE.fullmatch(child.value.strip()):
                        person["famc_pedi"].setdefault(child.value.strip(), pedi)
                elif child.tag in ("NOTE", "SNOTE"):
                    person["notes"].append(_extract_text_with_cont(child))
                elif child.tag == "OBJE":
                    files = [child] if child.value.strip() else [sub for sub in child.children if sub.tag == "FILE"]
                    person["media"] += [ref for ref in map(_extract_text_with_cont, files) if ref and ref != "@VOID@"]
                elif child.tag in ("EXID", "_EXID"):
                    person["external_ids"].append(_extract_text_with_cont(child))
                elif child.tag in _OTHER_EVENT_TAGS:
                    person["events"].append(_parse_event(child))
            names += _name_variants(node, person["given_name"], person["surname"])
            person["alt_names"] = [name for name in dict.fromkeys(names) if name and name != person["name"]]
            person["sources"] = _record_sources(node, _VITAL_TAGS | _OTHER_EVENT_TAGS, unused_events)
            person["birth_year"] = _first_year(person["events"], "BIRT", "CHR", "BAPM")
            person["death_year"] = _first_year(person["events"], "DEAT")
            tree.individuals[node.xref] = person

        elif node.tag == "FAM":
            if node.xref in tree.families:
                tree.warn(f"Duplicate FAM xref {node.xref}; keeping latest")
            husbands, wives = _pointers(node, "HUSB"), _pointers(node, "WIFE")
            if len(husbands) > 1 or len(wives) > 1:
                tree.warn(f"Line {node.line}: FAM {node.xref} has more than one HUSB or WIFE line")
            fam: dict[str, Any] = {
                "xref": node.xref,
                # A second HUSB (or WIFE) line fills the empty partner slot.
                "husband": next(iter(husbands[:1] or wives[1:]), None),
                "wife": next(iter(wives[:1] or husbands[1:]), None),
                "children": _pointers(node, "CHIL"),
                "marriage": None,
                "divorce": None,
                "sources": [],
                "notes": [],
                "restriction": _restriction(node),
            }
            fam_events: list[dict[str, Any]] = []
            for child in node.children:
                if child.tag in ("MARR", "DIV"):
                    ev = _parse_event(child)
                    fam_events.append(ev)
                    if ev["value"].upper() not in _NEGATIVE_MARKERS:
                        _keep_preferred(fam, "marriage" if child.tag == "MARR" else "divorce", ev)
                elif child.tag == "RESI":
                    fam.setdefault("events", []).append(_parse_event(child))
                elif child.tag in ("NOTE", "SNOTE"):
                    fam["notes"].append(_extract_text_with_cont(child))
            unused_events = [ev for ev in fam_events if ev is not fam["marriage"] and ev is not fam["divorce"]]
            fam["sources"] = _record_sources(node, ("MARR", "DIV", "RESI"), unused_events)
            tree.families[node.xref] = fam

        elif node.tag == "SOUR":
            sour: dict[str, Any] = {
                "xref": node.xref,
                "title": "",
                "author": "",
                "publication": "",
                "repository": "",
                "notes": [],
                "restriction": _restriction(node),
            }
            for child in node.children:
                if child.tag == "TITL":
                    sour["title"] = _extract_text_with_cont(child)
                elif child.tag == "AUTH":
                    sour["author"] = _extract_text_with_cont(child)
                elif child.tag == "PUBL":
                    sour["publication"] = _extract_text_with_cont(child)
                elif child.tag == "REPO":
                    sour["repository"] = _extract_text_with_cont(child)
                elif child.tag in ("NOTE", "SNOTE"):
                    sour["notes"].append(_extract_text_with_cont(child))
            tree.sources[node.xref] = sour

        elif node.tag in ("NOTE", "SNOTE") and node.xref:
            tree.notes[node.xref] = _extract_text_with_cont(node)

        elif node.tag == "OBJE" and node.xref:
            obje: dict[str, Any] = {"xref": node.xref, "file": "", "title": ""}
            for child in node.children:
                if child.tag == "FILE":
                    obje["file"] = _extract_text_with_cont(child)
                    for sub in child.children:
                        if sub.tag == "TITL":
                            obje["title"] = _extract_text_with_cont(sub)
                elif child.tag == "TITL":
                    obje["title"] = _extract_text_with_cont(child)
            tree.media[node.xref] = obje


def _build_parent_map(
    individuals: dict[str, dict[str, Any]],
    families: dict[str, dict[str, Any]],
) -> dict[str, tuple[str | None, str | None]]:
    """Map child XREF -> (father_xref, mother_xref), from FAMC and CHIL links.

    Birth families come first and disproven links do not count. Father and mother never come from
    different kinds of family (an adoptive father beside a birth mother).
    """
    links: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
    disproven: set[tuple[str, str]] = set()
    for xref, person in individuals.items():
        pedi_map = person.get("famc_pedi") or {}
        for fam_xref in person.get("famc") or []:
            pedi = str(pedi_map.get(fam_xref, "")).strip().lower()
            if pedi == "disproven":
                disproven.add((xref, fam_xref))
            else:
                links[xref][fam_xref] = _PEDI_RANK.get(pedi, (1, 0))
    for fam_xref, fam in families.items():
        for child_xref in fam.get("children") or []:
            if child_xref in individuals and (child_xref, fam_xref) not in disproven:
                links[child_xref].setdefault(fam_xref, _PEDI_RANK[""])

    parents: dict[str, tuple[str | None, str | None]] = {}
    for xref, fams in links.items():
        father: str | None = None
        mother: str | None = None
        kind: int | None = None
        for fam_xref, rank in sorted(fams.items(), key=lambda item: item[1]):
            fam = families.get(fam_xref) or {}
            husband, wife = (p if p in individuals else None for p in (fam.get("husband"), fam.get("wife")))
            if (husband or wife) and kind in (None, rank[0]):
                kind = rank[0]
                father, mother = father or husband, mother or wife
        parents[xref] = (father, mother)
    return parents


def _build_family_indexes(tree: GedcomTree) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Map every child to all its parents and every parent to all children, in file order.

    Children linked only by their own FAMC line count; links the file calls disproven do not.
    """
    members = {fxref: dict.fromkeys(fam.get("children") or []) for fxref, fam in tree.families.items()}
    for xref, person in tree.individuals.items():
        for fxref in person.get("famc") or []:
            if fxref not in members:
                continue
            if (person.get("famc_pedi") or {}).get(fxref) == "disproven":
                members[fxref].pop(xref, None)
            else:
                members[fxref][xref] = None
    parents: dict[str, dict[str, None]] = defaultdict(dict)  # the inner dicts serve as ordered sets
    children: dict[str, dict[str, None]] = defaultdict(dict)
    for fxref, fam in tree.families.items():
        for child in members[fxref]:
            for parent in (fam.get("husband"), fam.get("wife")):
                if parent:
                    parents[child][parent] = None
                    children[parent][child] = None
    return {x: list(found) for x, found in parents.items()}, {x: list(found) for x, found in children.items()}


def _year_bounds(record: dict[str, Any], key: str) -> tuple[float, float]:
    """Earliest and latest year of an event; infinite where the date leaves it open (``BEF``, ``AFT``)."""
    event = record.get(key) or {}
    if key == "birth" and not (event.get("date_parsed") or {}).get("valid"):
        event = record.get("christening") or event
    parsed = event.get("date_parsed") or {}
    low = high = record.get(f"{key}_year")
    if parsed.get("valid"):
        low, high = parsed["gregorian_start_year"], parsed["gregorian_end_year"]
    if low is None or high is None:
        return -math.inf, math.inf
    # A baptism may come long after the birth, a christening is that of a child (5.5.1).
    open_start = parsed.get("qualifier") in ("before", "to") or event.get("tag") == "BAPM"
    return -math.inf if open_start else low, math.inf if parsed.get("qualifier") in ("after", "from") else high


# Texts whose earliest year is the first one written: "1850-05-04", "1850-1880", "c. 1850", "May 4, 1850".
_PLAIN_DATE_RE = re.compile(
    r"(?:[\W\d_]|\b(?:C|CA|CIRCA|ABOUT|AROUND|(?:JAN|FEB|MAR|APR|MAY|JUNE?|JULY?|AUG|SEPT?|OCT|NOV|DEC)[A-Z]*)\b)*",
    re.IGNORECASE,
)


def _year_range(value: Any) -> tuple[float, float] | None:
    """Earliest and latest year of a date outside GEDCOM (JSON, Markdown); None when it cannot be read."""
    text = str(value)
    parsed = parse_genealogy_date(text)
    if parsed["valid"]:
        return _year_bounds({"date": {"date_parsed": parsed}}, "date")
    latest, _ = _extract_latest_year(value)
    if latest is None:
        return None
    years = re.findall(r"(?<!\d)\d{4}(?!\d)", text)
    return int(years[0]) if years and _PLAIN_DATE_RE.fullmatch(text) else -math.inf, latest


def _land_events(records: dict[str, dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for xref, record in records.items():
        for event in record.get("events") or []:
            if isinstance(event, dict) and event.get("tag") in ("PROP", "RESI") and event.get("legal_land_description"):
                yield {
                    "xref": xref,
                    "tag": event["tag"],
                    "legal_land_description": dict(event["legal_land_description"]),
                    "source_count": len(event.get("sources") or []),
                }


def validate_gedcom(  # noqa: C901 - Run relationship and date checks against the same privacy view.
    tree: GedcomTree,
    *,
    redact_living: bool = True,
    reference_year: int | None = None,
    max_lifespan: int = 110,
) -> dict[str, Any]:
    """Audit a :class:`GedcomTree` for broken links, cycles, impossible timelines, duplicates, and sourcing gaps.

    A timeline error means that no reading of the dates is possible: ``BEF 1880`` and ``1875`` do
    not contradict each other. When ``redact_living`` is on (default), no year is named that
    belongs to a living person, to a marriage of one, or to a record marked private, and such
    people are not reported as duplicates.
    """
    redact_living = redact_living is not False
    ref_year = _effective_reference_year(reference_year)
    original = tree
    hidden: set[str] = set()
    undated: set[str] = set()  # people whose years must not be named
    private_families: set[str] = set()
    links = _FamilyLinks(tree.individuals, tree.families)
    if redact_living:
        hidden = {
            x
            for x, p in tree.individuals.items()
            if is_likely_living(p, reference_year=ref_year, max_lifespan=max_lifespan, seen_alive=links.seen_alive.get(x))
        }
        people, families = (
            {x: _shown_part(record) for x, record in records.items()} for records in (tree.individuals, tree.families)
        )
        tree = replace(tree, individuals=people, families=families)
        undated = hidden | {
            x
            for x, p in tree.individuals.items()
            if any(_is_restricted(p.get(key) or {}) for key in ("birth", "christening", "death"))
        }
        private_families = {
            x
            for x, fam in tree.families.items()
            if links.spouses[x] & hidden or _is_restricted(fam) or _is_restricted(fam.get("marriage") or {})
        }
    issues: list[dict[str, Any]] = []

    def add(severity: str, code: str, xref: str, message: str) -> None:
        issues.append({"severity": severity, "code": code, "xref": xref, "message": message})

    def add_timeline_error(code: str, xref: str, private: bool, without_years: str, with_years: str) -> None:
        add("error", code, xref, f"{without_years} (dates redacted)" if private else with_years)

    def add_broken_pointer(code: str, xref: str, private: bool, tag: str, what: str, value: str) -> None:
        """Report a pointer that leads nowhere, naming the value only where naming it tells nothing private.

        A ``SOUR`` line and every link line may hold free text where a pointer belongs, and such text is
        about the person whose record it sits in, so the message repeats the value only when it is shaped
        like an xref and the record is not one this audit withholds. Withholding is all this says: 5.5.1
        lets a pointer hold a space, so an unrepeatable value is not thereby a malformed one.
        """
        if private:
            add("error", code, xref, f"{tag} points to a missing {what} (xref redacted)")
        elif not _NAMEABLE_XREF_RE.fullmatch(value):
            add("error", code, xref, f"{tag} points to a missing {what} (xref withheld)")
        else:
            add("error", code, xref, f"{tag} points to missing {what} {value}")

    def add_broken_sources(xref: str, record: dict[str, Any], private: bool) -> None:
        for sxref in sorted(_cited_sources([record])):
            if sxref.startswith("@") and sxref.endswith("@") and sxref not in tree.sources:
                add_broken_pointer("broken_source_xref", xref, private, "SOUR", "source", sxref)

    # 0. What the parser could not read. Without this a damaged file would pass as clean.
    if not tree.individuals and not tree.families:
        add("error", "no_records", "", "No individual or family record found; this may not be a GEDCOM file")
    for warning in tree.warnings:
        add("warning", "parse_warning", "", warning)
    if tree.warning_count > len(tree.warnings):  # the list is capped and the count is not
        add(
            "warning",
            "parse_warning",
            "",
            f"{tree.warning_count} parts of the file could not be read; the first {len(tree.warnings)} are listed above",
        )

    # 1. Broken XREFs & vital sanity on individuals
    birth = {x: _year_bounds(p, "birth") for x, p in tree.individuals.items()}
    death = {x: _year_bounds(p, "death") for x, p in tree.individuals.items()}
    for xref, person in tree.individuals.items():
        for fxref in person.get("famc", []):
            if fxref not in tree.families:
                add_broken_pointer("broken_famc_xref", xref, xref in undated, "FAMC", "family", fxref)
        for fxref in person.get("fams", []):
            if fxref not in tree.families:
                add_broken_pointer("broken_fams_xref", xref, xref in undated, "FAMS", "family", fxref)
        add_broken_sources(xref, person, xref in undated)

        (b_low, b_high), (d_low, d_high) = birth[xref], death[xref]
        if b_low > d_high:
            details = f"Birth year ({b_low}) is after death year ({d_high})"
            add_timeline_error("birth_after_death", xref, xref in undated, "Birth is after death", details)
        elif d_low - b_high > 120:
            details = f"Lifespan ({d_low - b_high} years, {b_high}-{d_low}) exceeds 120 years"
            add_timeline_error("implausible_lifespan", xref, xref in undated, "Lifespan exceeds 120 years", details)

        if person.get("birth_year") is None and person.get("death_year") is None and xref not in hidden:
            add("warning", "missing_vital_dates", xref, "Individual has neither birth nor death year")

        if not _cited_sources([person]):
            add("warning", "unsourced_individual", xref, "Individual has no attached source citations")

    # 2. Broken XREFs & impossible timelines on families
    for fxref, fam in tree.families.items():
        spouses = (("husband", fam.get("husband")), ("wife", fam.get("wife")))
        listed = fam.get("children", [])
        for role, pxref in spouses:
            if pxref and pxref not in tree.individuals:
                add_broken_pointer("broken_spouse_xref", fxref, fxref in private_families, role, "individual", pxref)
        for cxref in listed:
            if cxref not in tree.individuals:
                add_broken_pointer("broken_child_xref", fxref, fxref in private_families, "CHIL", "individual", cxref)
        add_broken_sources(fxref, fam, fxref in private_families)

        m_low, m_high = _year_bounds(fam, "marriage")
        for role, pxref in spouses:
            if pxref not in tree.individuals:
                continue
            private = fxref in private_families or pxref in undated
            if death[pxref][1] < m_low:
                details = f"{role} {pxref} died ({death[pxref][1]}) before marriage ({m_low})"
                add_timeline_error("death_before_marriage", fxref, private, f"{role} {pxref} died before marriage", details)
            age = m_high - birth[pxref][0]
            if age < 12:
                details = f"{role} {pxref} age at marriage ({age}) is under 12"
                add_timeline_error(
                    "implausible_marriage_age", fxref, private, f"{role} {pxref} age at marriage is under 12", details
                )

        for cxref in (*listed, *sorted(links.children[fxref].difference(listed))):
            if cxref not in tree.individuals:
                continue
            pedi = (tree.individuals[cxref].get("famc_pedi") or {}).get(fxref, "birth")
            if pedi != "birth":  # ages say nothing about adoptive, foster and disproven parents
                continue
            c_low, c_high = birth[cxref]
            for role, pxref, oldest, grace in (("Father", fam.get("husband"), 90, 1), ("Mother", fam.get("wife"), 70, 0)):
                if pxref not in tree.individuals:
                    continue
                private = cxref in undated or pxref in undated
                if c_high - birth[pxref][0] < 12:
                    details = f"{role} {pxref} was {c_high - birth[pxref][0]} at child birth ({c_high})"
                    add_timeline_error(
                        "parent_too_young", cxref, private, f"{role} {pxref} was under 12 at child birth", details
                    )
                elif c_low - birth[pxref][1] > oldest:
                    details = f"{role} {pxref} was {c_low - birth[pxref][1]} at child birth ({c_low})"
                    add_timeline_error(
                        "parent_too_old", cxref, private, f"{role} {pxref} was over {oldest} at child birth", details
                    )
                if c_low > death[pxref][1] + grace:
                    after = f"more than 1 year after father {pxref}" if grace else f"after mother {pxref}"
                    details = f"Child born ({c_low}) {after} death ({death[pxref][1]})"
                    add_timeline_error(
                        f"child_born_after_{role.lower()}_death", cxref, private, f"Child born {after} death", details
                    )

    # 3. Iterative 3-color ancestry cycle detection across ALL FAMC families (zero RecursionError)
    parents_of, _ = _build_family_indexes(tree)
    color: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    reported_cycles: set[str] = set()
    step_of: dict[str, int] = {}  # where a person stands in path_nodes

    def known_parents(xref: str) -> list[str]:
        return [p for p in parents_of.get(xref, ()) if p in tree.individuals]

    for start_xref in tree.individuals:
        if color.get(start_xref, 0) != 0:
            continue
        color[start_xref] = 1
        # Stack items: (node, parent_index, parents_list)
        dfs_stack: list[tuple[str, int, list[str]]] = [(start_xref, 0, known_parents(start_xref))]
        path_nodes: list[str] = [start_xref]
        step_of[start_xref] = 0

        while dfs_stack:
            curr, idx, parents = dfs_stack[-1]
            if idx < len(parents):
                dfs_stack[-1] = (curr, idx + 1, parents)
                nxt = parents[idx]
                st = color.get(nxt, 0)
                if st == 1:
                    if nxt not in reported_cycles:
                        reported_cycles.add(nxt)
                        first = step_of[nxt]
                        left_out = len(path_nodes) - first - 40
                        if left_out > 0:
                            path = [*path_nodes[first : first + 20], f"({left_out} more)", *path_nodes[-20:]]
                        else:
                            path = path_nodes[first:]
                        cycle_str = " -> ".join([*path, nxt])
                        add(
                            "error",
                            "ancestry_cycle",
                            nxt,
                            f"Circular parent/child ancestry cycle detected involving {cycle_str}",
                        )
                elif st == 0:
                    color[nxt] = 1
                    step_of[nxt] = len(path_nodes)
                    path_nodes.append(nxt)
                    dfs_stack.append((nxt, 0, known_parents(nxt)))
            else:
                color[curr] = 2
                dfs_stack.pop()
                path_nodes.pop()

    # 4. Potential duplicates: same surname, similar given name, birth years at most 2 apart.
    # One issue for each group: 1,000 namesakes make 499,500 pairs.
    buckets: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for xref, person in tree.individuals.items():
        surname = _fold_text(person.get("surname", ""))
        given = _fold_text(person.get("given_name", "")).split(" ")[0]
        if xref not in undated and surname and given and person.get("birth_year") is not None:
            buckets[surname, soundex(given) or given].append((person["birth_year"], xref))

    for group in buckets.values():
        group.sort()
        start = 0
        for end in range(1, len(group) + 1):
            if end < len(group) and group[end][0] - group[end - 1][0] <= 2:
                continue
            if end - start > 1:
                (year, xref), *others = group[start:end]
                years, xrefs = (", ".join(str(member[i]) for member in others) for i in (0, 1))
                message = f"Possible duplicate of {xrefs} (similar name and birth years {year} vs {years})"
                add("warning", "duplicate_candidate", xref, message)
            start = end

    errors = sum(1 for item in issues if item["severity"] == "error")
    warnings = sum(1 for item in issues if item["severity"] == "warning")
    report = {
        "ok": errors == 0,
        "summary": {
            "individuals": len(tree.individuals),
            "families": len(tree.families),
            "sources": len(tree.sources),
            "errors": errors,
            "warnings": warnings,
        },
        "issues": issues,
    }
    # Unlike issue messages, land descriptions contain free text. Use the same
    # cross-person scrub as parse, only when there are descriptions to report.
    if any(_land_events(tree.individuals)) or any(_land_events(tree.families)):
        view = redact_tree(original, ref_year, max_lifespan) if redact_living else tree.to_dict()
        events = [*_land_events(view["individuals"]), *_land_events(view["families"])]
        if events:
            report["land_events"] = events
    return report


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "xref": view.get("xref", ""),
        "name": view.get("name", ""),
        "sex": view.get("sex", ""),
        "birth_year": view.get("birth_year"),
        "death_year": view.get("death_year"),
        "redacted": bool(view.get("redacted", False)),
    }


def trace_lineage(  # noqa: C901 - Both traversal directions share cycle and truncation flags.
    tree: GedcomTree,
    xref: str,
    direction: str = "ancestors",
    max_generations: int = 8,
    redact_living: bool = True,
    reference_year: int | None = None,
    *,
    max_nodes: int = MAX_TRACE_NODES,
) -> dict[str, Any]:
    """Trace ancestors (with Ahnentafel numbers & brick walls), descendants, or both (cycle-safe, bounded)."""
    xref = resolve_xref(tree, xref)  # a caller may hold the name the file had, which may be free text
    if xref not in tree.individuals:
        return {"ok": False, "error": f"Unknown individual xref: {_shown_xref(xref)}"}
    if direction not in ("ancestors", "descendants", "both"):
        # The caller's own word is left out for the same reason an unusable xref is: naming the three
        # that are accepted says everything the reply has to say, and an error text travels.
        return {"ok": False, "error": "Invalid direction (expected 'ancestors', 'descendants', or 'both')"}
    if (
        isinstance(max_generations, bool)
        or not isinstance(max_generations, int)
        or max_generations < 1
        or max_generations > MAX_TRACE_GENERATIONS
    ):
        raise ValueError(f"max_generations must be between 1 and {MAX_TRACE_GENERATIONS}")

    redact_living = redact_living is not False
    ref_year = _effective_reference_year(reference_year)
    seen_alive = _FamilyLinks(tree.individuals, tree.families).seen_alive

    def summarize(x: str) -> dict[str, Any]:
        person = tree.individuals[x]
        return _summary(_redacted_view(person, ref_year, seen_alive.get(x)) if redact_living else person)

    root_summary = summarize(xref)
    parent_map = _build_parent_map(tree.individuals, tree.families)
    _, children_of = _build_family_indexes(tree)

    ancestors: list[dict[str, Any]] = []
    brick_walls: list[dict[str, Any]] = []
    generation_counts: dict[str, int] = {}
    cycle_detected = False
    truncated = False

    if direction in ("ancestors", "both"):
        queue: deque[tuple[str, int, int, frozenset[str]]] = deque([(xref, 1, 0, frozenset({xref}))])
        visited_ahn: set[tuple[str, int]] = set()
        while queue:
            if len(ancestors) >= max_nodes:
                truncated = True
                break
            curr_xref, ahn, gen, path_set = queue.popleft()
            if (curr_xref, ahn) in visited_ahn or curr_xref not in tree.individuals:
                continue
            visited_ahn.add((curr_xref, ahn))
            summary = summarize(curr_xref)
            father, mother = parent_map.get(curr_xref, (None, None))
            entry = {
                **summary,
                "ahnentafel": ahn,
                "generation": gen,
                "father_xref": father,
                "mother_xref": mother,
            }
            ancestors.append(entry)
            generation_counts[str(gen)] = generation_counts.get(str(gen), 0) + 1

            missing: list[str] = []
            if father is None:
                missing.append("father")
            if mother is None:
                missing.append("mother")
            if missing and gen < max_generations:
                brick_walls.append(
                    {
                        "xref": curr_xref,
                        "name": summary["name"],
                        "ahnentafel": ahn,
                        "generation": gen,
                        "missing_parents": missing,
                    }
                )
            if gen < max_generations:
                for p_xref, next_ahn in ((father, ahn * 2), (mother, ahn * 2 + 1)):
                    if not p_xref:
                        continue
                    if p_xref in path_set:
                        cycle_detected = True
                        continue
                    queue.append((p_xref, next_ahn, gen + 1, path_set | {p_xref}))

    descendants: list[dict[str, Any]] = []
    if direction in ("descendants", "both"):
        d_queue: deque[tuple[str, int, str | None]] = deque([(xref, 0, None)])
        d_visited: set[str] = set()
        while d_queue:
            if len(descendants) >= max_nodes:
                truncated = True
                break
            curr_xref, gen, parent_xref = d_queue.popleft()
            if curr_xref in d_visited or curr_xref not in tree.individuals:
                continue
            d_visited.add(curr_xref)
            summary = summarize(curr_xref)
            children = [c for c in children_of.get(curr_xref, []) if c in tree.individuals]
            descendants.append(
                {
                    **summary,
                    "generation": gen,
                    "parent_xref": parent_xref,
                    "children_xrefs": children,
                }
            )
            if direction == "descendants":
                generation_counts[str(gen)] = generation_counts.get(str(gen), 0) + 1
            if gen < max_generations:
                for c_xref in children:
                    if c_xref not in d_visited:
                        d_queue.append((c_xref, gen + 1, curr_xref))

        # Take away people without remaining parents one after another. Whoever is left is part of a cycle.
        remaining = {entry["xref"]: [c for c in entry["children_xrefs"] if c in d_visited] for entry in descendants}
        parents_left = Counter(c for children in remaining.values() for c in children)
        free = [x for x in remaining if not parents_left[x]]
        while free:
            for c_xref in remaining.pop(free.pop()):
                parents_left[c_xref] -= 1
                if not parents_left[c_xref]:
                    free.append(c_xref)
        cycle_detected = cycle_detected or bool(remaining)

    return {
        "ok": True,
        "root": root_summary,
        "direction": direction,
        "max_generations": max_generations,
        "redact_living": redact_living,
        "cycle_detected": cycle_detected,
        "truncated": truncated,
        "ancestors": ancestors,
        "descendants": descendants,
        "brick_walls": brick_walls,
        "generation_summary": generation_counts,
    }


def search_people(  # noqa: C901 - Score and explain each match in the same pass.
    tree: GedcomTree,
    query: str,
    limit: int = 25,
    redact_living: bool = True,
    reference_year: int | None = None,
) -> dict[str, Any]:
    """Search individuals by name (including alt_names), Soundex, place, or year range."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be >= 1")
    redact_living = redact_living is not False
    raw_q = (query or "").strip()
    if not raw_q:
        return {"query": raw_q, "redact_living": redact_living, "total_matches": 0, "matches": []}

    year_range: tuple[int, int] | None = None
    yr_range_m = re.search(r"\b(\d{4})\s*-\s*(\d{4})\b", raw_q)
    text_part = raw_q
    if yr_range_m:
        y1, y2 = int(yr_range_m.group(1)), int(yr_range_m.group(2))
        year_range = (min(y1, y2), max(y1, y2))
        text_part = (raw_q[: yr_range_m.start()] + " " + raw_q[yr_range_m.end() :]).strip()
    else:
        single_yr_m = re.search(r"\b(1\d{3}|20\d{2})\b", raw_q)
        if single_yr_m:
            y = int(single_yr_m.group(1))
            year_range = (y - 2, y + 2)
            text_part = (raw_q[: single_yr_m.start()] + " " + raw_q[single_yr_m.end() :]).strip()

    tokens = [t for t in _fold_text(text_part).split(" ") if t]
    token_sdx = {soundex(t) for t in tokens if len(t) >= 2} - {""}

    scored: list[tuple[int, dict[str, Any]]] = []
    skipped_living = 0
    # Search the redacted tree: otherwise a query could test for a living name in a dead person's places.
    people = redact_tree(tree, reference_year=reference_year)["individuals"] if redact_living else tree.individuals
    for person in people.values():
        if person.get("redacted"):
            skipped_living += 1
            continue

        score = 0
        matched_reasons: list[str] = []
        alt_blob = " ".join(_fold_text(n) for n in person.get("alt_names", []))
        name_fold = (_fold_text(person.get("name", "")) + (" " + alt_blob if alt_blob else "")).strip()
        surn_fold = _fold_text(person.get("surname", ""))
        givn_fold = _fold_text(person.get("given_name", ""))
        places = [_fold_text(ev.get("place", "")) for ev in person.get("events", []) if ev.get("place")]
        place_blob = " ".join(places)

        if tokens:
            name_words = [w for w in name_fold.split(" ") if w]
            name_sdx = {soundex(w) for w in name_words} - {""}
            token_hits = 0
            for tok in tokens:
                if tok in (surn_fold, givn_fold):
                    score += 40
                    token_hits += 1
                    matched_reasons.append(f"exact_name:{tok}")
                elif tok in name_fold:
                    score += 25
                    token_hits += 1
                    matched_reasons.append(f"name_substring:{tok}")
                elif tok in place_blob:
                    score += 20
                    token_hits += 1
                    matched_reasons.append(f"place:{tok}")
                elif soundex(tok) and soundex(tok) in name_sdx:
                    score += 15
                    token_hits += 1
                    matched_reasons.append(f"soundex:{tok}")
            if token_hits == 0 and not (token_sdx & name_sdx):
                continue

        if year_range is not None:
            years = [
                y
                for y in (person.get("birth_year"), person.get("death_year"))
                if isinstance(y, int) and not isinstance(y, bool)
            ]
            if any(year_range[0] <= y <= year_range[1] for y in years):
                score += 25
                matched_reasons.append(f"year_range:{year_range[0]}-{year_range[1]}")
            else:
                continue

        if score > 0:
            summary = _summary(person)
            summary["birth_place"] = (person.get("birth") or {}).get("place", "")
            summary["death_place"] = (person.get("death") or {}).get("place", "")
            summary["score"] = score
            summary["matched_on"] = sorted(set(matched_reasons))
            scored.append((score, summary))

    scored.sort(key=lambda item: (-item[0], item[1]["xref"]))
    matches = [item[1] for item in scored[:limit]]
    return {
        "query": raw_q,
        "redact_living": redact_living,
        "skipped_living_count": skipped_living,
        "total_matches": len(scored),
        "matches": matches,
    }


@dataclass
class _Candidate:
    """A person as :func:`diff_trees` compares them: the redacted view and the folded names."""

    view: dict[str, Any]
    surname: str
    given: str
    codes: tuple[str, str]
    parent_surnames: frozenset[str]
    birth_year: int | None
    death_year: int | None


def _diff_candidates(tree: GedcomTree, redact_living: bool, reference_year: int) -> dict[str, _Candidate]:
    views = tree.individuals
    if redact_living:
        seen_alive = _FamilyLinks(tree.individuals, tree.families).seen_alive
        views = {x: _redacted_view(p, reference_year, seen_alive.get(x)) for x, p in views.items()}
    parent_map = _build_parent_map(tree.individuals, tree.families)
    candidates: dict[str, _Candidate] = {}
    for xref, view in views.items():
        surname, given = _fold_text(view.get("surname", "")), _fold_text(view.get("given_name", ""))
        first = given.split(" ")[0]
        codes = soundex(surname) or surname, soundex(first) or first  # Soundex knows Latin letters only
        parent_surnames = frozenset(_fold_text(views[p].get("surname", "")) for p in parent_map.get(xref, ()) if p) - {""}
        candidates[xref] = _Candidate(
            view, surname, given, codes, parent_surnames, view.get("birth_year"), view.get("death_year")
        )
    return candidates


_Group = deque[tuple[int, str]]  # people who look the same to _match_score: (place in the file, xref)


def _unmatched(pool: list[tuple[int, _Group]]) -> Iterator[_Group]:
    """Yield the groups by the place of their first person, who is the next to be matched."""
    i = 0
    while i < len(pool):
        place, group = pool[i]
        if group and group[0][0] == place:
            yield group
            i += 1
        else:  # this person was matched meanwhile
            del pool[i]
            if group:
                insort(pool, (group[0][0], group))


def _match_score(a: _Candidate, b: _Candidate) -> int:
    """Similarity of two people, or -1 when the names rule a match out."""
    if a.codes[0] != b.codes[0] or not a.codes[1] or a.codes[1] != b.codes[1]:
        return -1
    score = (40 if a.surname == b.surname else 20) if a.surname else 0
    score += 35 if a.given == b.given else 20
    if a.birth_year is not None and b.birth_year is not None:
        gap = abs(a.birth_year - b.birth_year)
        score += 30 if gap == 0 else 20 if gap <= 2 else 5 if gap <= 5 else -30
    if a.death_year is not None and b.death_year is not None and abs(a.death_year - b.death_year) <= 2:
        score += 15
    return score + 15 if a.parent_surnames & b.parent_surnames else score


def diff_trees(  # noqa: C901 - Matching passes share an index and consume candidates in score order.
    tree_a: GedcomTree,
    tree_b: GedcomTree,
    redact_living: bool = True,
    reference_year: int | None = None,
    *,
    max_candidates: int = MAX_MATCH_CANDIDATES,
) -> dict[str, Any]:
    """Compare two GEDCOM trees (indexed by surname Soundex, privacy-safe).

    Names are indexed by sound, so a tree in which very many people sound alike puts very many of them
    in one index entry, and each person of the other tree was compared with all of them: the work then
    follows the square of the tree. ``max_candidates`` bounds how many one person is compared with, and
    ``truncated`` in the answer says whether that happened -- it matters, because a comparison that was
    cut may call somebody unique to one tree who is in fact in both.
    """
    if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or max_candidates < 1:
        raise ValueError("max_candidates must be a positive integer")
    redact_living = redact_living is not False
    ref_year = _effective_reference_year(reference_year)
    people_a = _diff_candidates(tree_a, redact_living, ref_year)
    people_b = _diff_candidates(tree_b, redact_living, ref_year)

    # Namesakes without dates share one group, so that nobody is compared with all of them.
    alike: dict[tuple[Any, ...], _Group] = {}
    same_name: dict[tuple[str, str, int | None], list[tuple[int, _Group]]] = defaultdict(list)  # and birth year
    similar_name: dict[tuple[str, str], list[tuple[int, _Group]]] = defaultdict(list)
    for place, (xb, b) in enumerate(people_b.items()):
        if b.view.get("redacted") or not b.codes[1]:
            continue
        look = (b.surname, b.given, b.birth_year, b.death_year, b.parent_surnames)
        if look not in alike:
            alike[look] = deque()
            same_name[b.surname, b.given, b.birth_year].append((place, alike[look]))
            similar_name[b.codes].append((place, alike[look]))
        alike[look].append((place, xb))

    matches: dict[str, tuple[str, int]] = {}
    truncated = False
    # The surest matches come first, so that a namesake who stands earlier in the file cannot take them.
    # With birth years more than 2 apart nobody reaches 120 points, with more than 5 nobody reaches 105.
    for minimum, years_apart in ((120, 2), (105, 5), (60, None)):
        for xa, a in people_a.items():
            highest = (
                (40 if a.surname else 0)
                + 35
                + (30 if a.birth_year is not None else 0)
                + (15 if a.death_year is not None else 0)
                + (15 if a.parent_surnames else 0)
            )
            if xa in matches or a.view.get("redacted") or not a.codes[1] or highest < minimum:
                continue
            if years_apart is None or a.birth_year is None:
                pools = [similar_name.get(a.codes, [])]
            else:
                years = (*range(a.birth_year - years_apart, a.birth_year + years_apart + 1), None)
                pools = [same_name[key] for year in years if (key := (a.surname, a.given, year)) in same_name]
            best_score, best, best_is_namesake = 0, None, False
            for examined, group in enumerate(heapq.merge(*map(_unmatched, pools), key=lambda group: group[0][0])):
                if examined >= max_candidates:
                    truncated = True
                    break
                b = people_b[group[0][1]]
                score = _match_score(a, b)
                if score < best_score:
                    continue
                is_namesake = (a.surname, a.given) == (b.surname, b.given)
                if score > best_score or is_namesake > best_is_namesake:
                    best_score, best, best_is_namesake = score, group, is_namesake
                    if score >= highest:
                        break
            if best is not None and best_score >= minimum:
                matches[xa] = (best.popleft()[1], best_score)

    matched_pairs: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for xa, a in people_a.items():
        if xa not in matches:
            continue
        xb, score = matches[xa]
        b = people_b[xb]
        pair_conflicts: list[dict[str, Any]] = []
        for field_name in ("birth_year", "death_year", "sex"):
            va, vb = a.view.get(field_name), b.view.get(field_name)
            if va is not None and vb is not None and va != "" and vb != "" and va != vb:
                pair_conflicts.append(
                    {
                        "xref_a": xa,
                        "xref_b": xb,
                        "name": a.view.get("name", ""),
                        "field": field_name,
                        "value_a": va,
                        "value_b": vb,
                    }
                )
        conflicts.extend(pair_conflicts)
        matched_pairs.append(
            {
                "xref_a": xa,
                "xref_b": xb,
                "confidence_score": score,
                "person_a": _summary(a.view),
                "person_b": _summary(b.view),
                "conflicts": pair_conflicts,
            }
        )

    unique_to_a = [_summary(a.view) for xa, a in people_a.items() if xa not in matches]
    matched_b = {xb for xb, _score in matches.values()}
    unique_to_b = [_summary(b.view) for xb, b in people_b.items() if xb not in matched_b]

    return {
        "redact_living": redact_living,
        # A comparison that was cut may call somebody unique to one tree who is in fact in both, so
        # this says so rather than letting the counts speak as if everybody had been compared.
        "truncated": truncated,
        "summary": {
            "matched_count": len(matched_pairs),
            "unique_to_a_count": len(unique_to_a),
            "unique_to_b_count": len(unique_to_b),
            "conflict_count": len(conflicts),
            "redacted_a_count": sum(bool(a.view.get("redacted")) for a in people_a.values()),
            "redacted_b_count": sum(bool(b.view.get("redacted")) for b in people_b.values()),
        },
        "matched": matched_pairs,
        "unique_to_a": unique_to_a,
        "unique_to_b": unique_to_b,
        "conflicts": conflicts,
    }
