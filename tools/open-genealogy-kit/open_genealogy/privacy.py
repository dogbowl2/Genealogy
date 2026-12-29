"""Living-person privacy heuristics and fail-closed redaction helpers.

Fail-closed by design. A person is shown only when the file gives evidence that they are no
longer alive:

- a death, burial or cremation the file asserts (a ``Y`` value, a date or a place), or
- a latest possible birth/christening year at least ``max_lifespan`` years before ``reference_year``.

Neither counts when the file contradicts it: born 1995 but died 1901, died 2001 but a residence in
2020, born 1896 but a child in 2020. Such a year is a typing error or belongs to a namesake.

Whatever cannot be read counts as no evidence: a ``DEAT`` that carries only a source or a note,
``DEAT``/``DATE AFT 2015`` ("still alive in 2015"), unknown calendars, placeholder years such as
``0000``, and date texts with unknown words. Records the file itself marks private (``RESN``)
are withheld too.
"""

from __future__ import annotations

import datetime
import html
import re
import unicodedata
import urllib.parse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from copy import deepcopy
from functools import cache
from itertools import combinations, product
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .gedcom import GedcomTree

_DEATH_EVENT_KEYS = ("death", "burial", "cremation", "DEAT", "BURI", "CREM")
_DEATH_TAGS = frozenset({"DEAT", "BURI", "CREM"})
_BIRTH_EVENT_KEYS = ("birth", "christening", "baptism", "BIRT", "CHR", "BAPM")
_BIRTH_TAGS = frozenset({"BIRT", "CHR", "BAPM"})
# Only the living do these. A will may be proved, or a monument unveiled, long after the death.
_LIFE_TAGS = frozenset({"RESI", "OCCU", "CENS", "IMMI", "EMIG", "NATU"})
_NEGATIVE_VALUES = frozenset({"N", "NO", "FALSE"})
_WITHHELD_RESTRICTIONS = ("confidential", "privacy", "private")  # GEDCOM has no "private", but its meaning is plain
# When the file says outright that somebody has not died, age alone no longer outweighs it.
_STATED_LIVING_LIFESPAN = 125

# Letters that Unicode does not decompose into a base letter plus an accent, and apostrophes that count as letters:
# "O\u02bcDell", "Ka\u02bbahumanu".
_LETTER_FOLD = str.maketrans(
    dict(zip("łøðđɖɗħŧŋıɨɓƙƴɔɛʋʉƶ", "loddddhtniibkyoevuz", strict=True))
    | {"þ": "th", "æ": "ae", "œ": "oe"}
    | dict.fromkeys("\u02b9\u02ba\u02bb\u02bc\u02bd\u02be\u02bf\u02c0\u02c8\u0242\u0294\u0640\ua78c", "")
)


def _word_set(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _fold_text(text: str) -> str:
    """Lowercase, strip diacritics and invisible characters, and collapse whitespace for fuzzy matching."""
    text = text or ""
    if not text.isascii():
        # The accents that stand alone go first: Python would sort them, in quadratic time for a long run.
        nfkd = unicodedata.normalize("NFKD", "".join(ch for ch in text if not unicodedata.combining(ch)))
        plain = "".join(ch for ch in nfkd if not unicodedata.combining(ch) and unicodedata.category(ch) != "Cf")
        text = plain.casefold().translate(_LETTER_FOLD)
    return " ".join(text.split()).lower()


# --- reading dates conservatively -------------------------------------------------------------

_YEAR_RE = re.compile(r"(?<!\d)(\d{3,4})(S\b)?(?!\d)")
_DAY_MONTH_YEAR_RE = re.compile(r"\b\d{1,2}(?:ST|ND|RD|TH)?\W+[^\W\d_]+\W+(?=\d{4}\b)")
_OPEN_ENDED_RE = re.compile(
    r"\b(?:AFT|AFTER|FROM|SINCE|POST|LATER|ONWARDS?|PRESENT|NOW|TODAY|CURRENT|LIVING|ALIVE|NOT)\b"
    r"|\b(?:AND|OR|TO|UNTIL|TILL)\W*$|[>+\u2265]|[-\u2013\u2014]\s*$"
)
# Words that may stand beside a year without moving its upper bound. Any other word might mean
# "after" in some language or name another era, so it makes the date unreadable.
_BOUNDED_DATE_WORDS = _word_set(
    "S A AD CE BC BCE ANNO INT ABT ABOUT APPROX APPROXIMATELY AROUND NEAR C CA CCA CIR CIRCA CIRKA SAY EST ESTIMATED "
    "CAL CALC CALCULATED PROBABLY PROB POSSIBLY PERHAPS MAYBE LIKELY BEF BEFORE BY PRIOR PRE BET BETWEEN BTW AND OR TO "
    "UNTIL TILL EARLY MID MIDDLE LATE BEGINNING END SPRING SUMMER AUTUMN FALL WINTER QUARTER QTR OF THE IN ON AT YEAR "
    "OS NS ST ND RD TH CENSUS UM VOR VERS ENV ENVIRON AVANT ENTRE ET VOOR TUSSEN EN FORE HACIA ANTES PRIMA "
    "JAN FEB MAR APR MAY JUN JUL AUG SEP SEPT OCT NOV DEC JANUARY FEBRUARY MARCH APRIL JUNE JULY AUGUST SEPTEMBER "
    "OCTOBER NOVEMBER DECEMBER"
)
_SAYS_NOT_DEAD_RE = re.compile(
    r"\b(?:LIVING|ALIVE|LIVES|LEBT|LEBEND|VIVANTE?|VIVO|VIVA|VIVE|LEVEND|LEEFT|LEVER|ZYJE|NOT\s+(?:DEAD|DECEASED|DIED|YET))\b"
)
_NO_INFORMATION_RE = re.compile(r"[\W0_]*|N|NO|NONE|NIL|NULL|FALSE|N/?A")


def _is_real_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _effective_reference_year(reference_year: int | None) -> int:
    """The year "now" is measured from. A year in the future would unmask people alive today."""
    today = datetime.date.today().year
    return min(reference_year, today) if isinstance(reference_year, int) and _is_real_int(reference_year) else today


def _latest_reading(year: int) -> int | None:
    """Latest year a written year can stand for, or None for a placeholder such as 0 or 1."""
    if 0 <= year < 100:
        return None
    return year * 10 + 9 if 100 <= year <= 202 else year  # "199" may be a cut-off "199x"


def _latest_year_in_text(text: str) -> tuple[int | None, bool]:
    from .gedcom import MAX_DATE_LEN, parse_genealogy_date  # gedcom imports this module

    parsed = parse_genealogy_date(text)
    if parsed["valid"]:
        return _extract_latest_year(parsed)
    upper = _fold_text(text).upper()
    if len(upper) > MAX_DATE_LEN or "@#" in upper or re.search(r"(?:^|\s)_\w", upper):  # another calendar
        return None, False
    body = re.sub(r"\([^()]*\)", " ", upper)
    if not re.search(r"\d{3}", body):
        body = upper
    if re.match(r"\W*(?:INT\W+)?(?:BET|BETWEEN|FROM)\b", body):
        closing = re.search(r"\b(?:AND|TO|UNTIL|TILL)\b(.*)", body)
        if closing is None or not _YEAR_RE.search(closing.group(1)):
            return None, True
        body = re.sub(r"\bFROM\b", " ", body)
    if _OPEN_ENDED_RE.search(body):
        return None, True
    if any(word not in _BOUNDED_DATE_WORDS for word in re.findall(r"[^\W\d_]+", _DAY_MONTH_YEAR_RE.sub(" ", body))):
        return None, False
    years: list[int] = []
    for digits, plural in _YEAR_RE.findall(body):
        year = _latest_reading(int(digits))
        if year is None:
            return None, False
        years.append(year + (0 if not plural else 99 if year % 100 == 0 else 9))
    # An unreadable date with a medieval year is more likely another calendar (1410 AH) than Gregorian.
    return (max(years), False) if years and max(years) >= 1500 else (None, False)


def _extract_latest_year(value: Any) -> tuple[int | None, bool]:
    """Return (latest_possible_year, open_ended_upper_bound) as a Gregorian year.

    If ``open_ended_upper_bound`` is True (e.g., ``AFT 1910`` or ``FROM 1910``),
    the person could have been born recently and MUST fail closed as living.
    """
    if _is_real_int(value):
        return _latest_reading(value), False
    if isinstance(value, str):
        return _latest_year_in_text(value)
    if isinstance(value, dict):
        if str(value.get("qualifier", "")).strip().lower() in ("after", "from"):
            return None, True
        if isinstance(value.get("date_parsed"), dict):
            return _extract_latest_year(value["date_parsed"])
        for key in ("gregorian_end_year", "end_year", "year", "start_year"):
            if _is_real_int(value.get(key)):
                return _latest_reading(value[key]), False
        raw = value.get("date") or value.get("raw")
        return _latest_year_in_text(raw) if isinstance(raw, str) else (None, False)
    return None, False


def _earliest_year(event: Any) -> int | None:
    """Earliest year in which a dated event can have happened; None when the date leaves that open."""
    from .gedcom import parse_genealogy_date  # gedcom imports this module

    if not isinstance(event, dict):
        return None
    parsed = event.get("date_parsed")
    if not isinstance(parsed, dict):  # no date, or a record that our parser did not make
        if not event.get("date"):
            return event["year"] if _is_real_int(event.get("year")) else None
        parsed = parse_genealogy_date(str(event["date"]))
    if not parsed.get("valid") or parsed.get("qualifier") in ("before", "to"):
        return None
    return parsed.get("gregorian_start_year")


# --- is the person alive? ---------------------------------------------------------------------


def _death_evidence(event: Any) -> tuple[bool, int | None]:
    """Return (asserts_death, year) for one DEAT/BURI/CREM value: the latest possible year of the death,
    or, when no death is asserted, a year in which the person was still alive.

    GEDCOM asserts an event only through a ``Y`` value, a DATE or a PLAC. A source or note alone
    leaves it open (5.5.1 EVENT_DETAIL, 7.0 section 3.3.1), and 7.0 section 3.3.1 records that
    ``AFT x`` is widely used to mean "had not happened by x".
    """
    if event is True:
        return True, None
    if isinstance(event, str):
        event = {"value": "Y"} if event.strip().upper() == "Y" else {"date": event}
    if not isinstance(event, dict):
        return False, None
    value = _fold_text(str(event.get("value") or "")).upper()
    if value in _NEGATIVE_VALUES or _SAYS_NOT_DEAD_RE.search(value):
        return False, None
    place = _fold_text(str(event.get("place") or "")).upper()
    stated = value == "Y" or event.get("present") is True
    stated = stated or bool(place and not _NO_INFORMATION_RE.fullmatch(place) and not _SAYS_NOT_DEAD_RE.fullmatch(place))

    today = datetime.date.today().year
    parsed = event.get("date_parsed")
    date = str(event.get("date") or (parsed.get("raw") if isinstance(parsed, dict) else "") or "")
    if not date:
        year = event.get("year") if _is_real_int(event.get("year")) else None
        return stated or (year is not None and year <= today), year
    text = _fold_text(date).upper()
    if _NO_INFORMATION_RE.fullmatch(text) or _SAYS_NOT_DEAD_RE.search(text):
        return stated, None
    latest, open_ended = _extract_latest_year(date)
    if open_ended and not stated:
        years = [int(digits) for digits, _ in _YEAR_RE.findall(text)]
        return False, max(years) if years and "@#" not in text else None
    # A death "recorded" in the future is a typing error, not evidence.
    return stated or latest is None or latest <= today, latest


def _death_status(person: dict[str, Any]) -> tuple[bool, int | None, bool, int | None]:
    """Return (deceased, latest_death_year, stated_living, year_known_alive) from every death-type record."""
    if person.get("is_deceased") is True or person.get("deceased") is True:
        return True, None, False, None
    died: list[int | None] = []
    if (
        not person.get("death")
        and _is_real_int(person.get("death_year"))
        and person["death_year"] <= datetime.date.today().year
    ):
        died.append(person["death_year"])
    raw_events = person.get("events")
    events = [ev for ev in raw_events if isinstance(ev, dict)] if isinstance(raw_events, list) else []
    death_events = [person.get(key) for key in _DEATH_EVENT_KEYS]
    death_events += [ev for ev in events if str(ev.get("tag", "")).upper() in _DEATH_TAGS]
    known_alive: list[int] = []
    for event in death_events:
        asserted, year = _death_evidence(event)
        if asserted:
            died.append(year)
        elif year is not None:
            known_alive.append(year)
    stated_living = False
    for ev in events:
        tag, value = str(ev.get("tag", "")).upper(), str(ev.get("value", "")).strip().upper()
        if tag == "DEAT" and value in _NEGATIVE_VALUES:
            stated_living = True
        elif tag == "NO" and value == "DEAT":  # GEDCOM 7.0: "no death", optionally "as of" a date
            as_of, _ = _extract_latest_year(ev.get("date_parsed") or ev.get("date") or None)
            if as_of is None:
                stated_living = True
            else:
                known_alive.append(as_of)
    latest_death = max((year for year in died if year is not None), default=None) if None not in died else None
    return bool(died), latest_death, stated_living, max(known_alive, default=None)


def _latest_birth_year(person: dict[str, Any]) -> int | None:
    """Return conservative latest possible birth/christening/baptism year, or None if open-ended."""
    sources: list[Any] = [person.get(key) for key in (*_BIRTH_EVENT_KEYS, "birth_year")]
    events = person.get("events")
    if isinstance(events, list):
        sources += [
            ev.get("date_parsed") or ev.get("date")
            for ev in events
            if isinstance(ev, dict) and str(ev.get("tag", "")).upper() in _BIRTH_TAGS
        ]
    candidates: list[int] = []
    for source in sources:
        year, open_ended = _extract_latest_year(source)
        if open_ended:
            return None
        if year is not None:
            candidates.append(year)
    return max(candidates) if candidates else None


def _is_restricted(record: dict[str, Any]) -> bool:
    """True when the file marks the record private or confidential (``RESN``)."""
    restriction = str(record.get("restriction") or "").lower()
    return any(word in restriction for word in _WITHHELD_RESTRICTIONS)


def _shown_part(record: dict[str, Any]) -> dict[str, Any]:
    """The record without the lines that the file marks private: the parser keeps such a copy when there are any."""
    return record.get("public") or record


def _is_living_by_evidence(
    person: dict[str, Any], reference_year: int | None, max_lifespan: int, seen_alive: int | None
) -> bool:
    deceased, died, stated_living, known_alive = _death_status(person)
    ref_year = _effective_reference_year(reference_year)
    raw_events = person.get("events")
    events = [ev for ev in raw_events if isinstance(ev, dict)] if isinstance(raw_events, list) else []

    def latest_of(tags: frozenset[str], *years: Any) -> int:
        """The latest of ``years`` and of the years in which events with these tags happened at the earliest."""
        years += tuple(_earliest_year(ev) for ev in events if str(ev.get("tag", "")).upper() in tags)
        return max((year for year in years if _is_real_int(year)), default=0)

    births = [person[key] for key in _BIRTH_EVENT_KEYS if person.get(key)]
    born = latest_of(_BIRTH_TAGS, *(map(_earliest_year, births) if births else [person.get("birth_year")]))
    last_sign = latest_of(_LIFE_TAGS, known_alive, seen_alive)
    # Dead, unless the person was born or seen alive after that death, and so recently that it matters.
    if deceased and (died is None or max(born, last_sign) <= max(died + 1, ref_year - max_lifespan)):
        return False
    birth_year = _latest_birth_year(person)
    if birth_year is None and known_alive is not None and born <= known_alive:
        birth_year = known_alive  # alive in year x means born in or before x
    elif birth_year is not None and last_sign > birth_year + max_lifespan:
        birth_year = last_sign  # nobody gets that old: the birth year is wrong
    lifespan = max(max_lifespan, _STATED_LIVING_LIFESPAN) if stated_living else max_lifespan
    return birth_year is None or birth_year > ref_year - lifespan


def is_likely_living(
    person: dict[str, Any],
    reference_year: int | None = None,
    max_lifespan: int = 110,
    *,
    seen_alive: int | None = None,
) -> bool:
    """Return True if ``person`` should be treated as potentially living (fail-closed).

    Returns ``False`` only when the record is not marked private (``RESN``) and either:
    - a death, burial, or cremation is asserted, OR
    - the conservative latest possible birth/christening/baptism year is
      ``<= reference_year - max_lifespan``,
    and the file does not contradict it with a later sign of life.

    ``seen_alive`` is the latest year in which records of other people (a marriage, the birth of a child)
    show the person alive. A ``reference_year`` in the future counts as the current year.
    """
    if not isinstance(person, dict):
        return True
    if isinstance(max_lifespan, bool) or not isinstance(max_lifespan, int) or max_lifespan < 0:
        raise ValueError("max_lifespan must be a non-negative integer")
    return _is_restricted(person) or _is_living_by_evidence(person, reference_year, max_lifespan, seen_alive)


# --- redacting one record ---------------------------------------------------------------------


def _withhold_event(event: dict[str, Any]) -> None:
    """Empty an event in place but keep its tag and whether it happened."""
    event.pop("legal_land_description", None)
    event.update({"value": "", "date": "", "date_parsed": None, "year": None, "place": "", "sources": [], "notes": []})


def redact_person(
    person: dict[str, Any],
    reference_year: int | None = None,
    max_lifespan: int = 110,
    *,
    seen_alive: int | None = None,
) -> dict[str, Any]:
    """Return a copy of ``person`` with identifying PII stripped if likely living (see :func:`is_likely_living`).

    Preserves ``xref``, ``sex``, and structural family links (``famc``, ``fams``)
    with full schema key parity while replacing name with ``"Living"`` and
    removing dates, places, notes, external IDs, and media links. A deceased person whose
    record is marked private gets the name ``"Private"``. Free text of a person who is shown is
    only scrubbed by :func:`redact_tree`, which knows everybody else in the tree.
    """
    if not is_likely_living(person, reference_year=reference_year, max_lifespan=max_lifespan, seen_alive=seen_alive):
        copied = deepcopy(_shown_part(person))
        copied["name"] = copied.get("name") or ("Private" if person.get("name") else "")
        for key, event in copied.items():
            if isinstance(event, dict) and _is_restricted(event):
                _withhold_event(event)
                if f"{key}_year" in copied:
                    copied[f"{key}_year"] = None
        for event in copied.get("events") or []:
            if isinstance(event, dict) and _is_restricted(event):
                _withhold_event(event)
        copied["redacted"] = False
        return copied

    sex = str(person.get("sex") or "").strip().upper()
    return {
        "xref": person.get("xref", ""),
        "name": "Living" if _is_living_by_evidence(person, reference_year, max_lifespan, seen_alive) else "Private",
        "given_name": "",
        "surname": "",
        "alt_names": [],
        "sex": sex if sex in ("M", "F", "X", "U") else "",
        "birth": None,
        "birth_year": None,
        "christening": None,
        "death": None,
        "death_year": None,
        "burial": None,
        "cremation": None,
        "famc": list(person.get("famc", [])),
        "famc_pedi": {},
        "fams": list(person.get("fams", [])),
        "sources": [],
        "notes": [],
        "media": [],
        "external_ids": [],
        "events": [],
        "restriction": "",
        "redacted": True,
    }


def _redacted_view(person: dict[str, Any], reference_year: int, seen_alive: int | None) -> dict[str, Any]:
    """:func:`redact_person` for reading only: a record of which nothing is withheld is returned itself, not copied."""
    events = [*person.values(), *(person.get("events") or [])]
    private = "public" in person or any(isinstance(event, dict) and _is_restricted(event) for event in events)
    if private or is_likely_living(person, reference_year, seen_alive=seen_alive):
        return redact_person(person, reference_year, seen_alive=seen_alive)
    return person


# --- living names in free text ----------------------------------------------------------------

_PLACEHOLDER = "[Living]"
_POINTER_RE = re.compile(r"@[^@]+@")
_EMAIL_ADDRESS_RE = re.compile(r"(?<![\w.%+-])[\w.%+-]{1,256}@(?:[\w-]{1,63}\.)+[^\W\d_]{2,63}")
# Everything that is not white space, a digit or punctuation belongs to a word. That keeps combining
# marks and zero-width joiners inside it, which "\w" would not.
_NOT_IN_WORD = (
    r"\s\d!-/:-@\[-`{-~\u00a1-\u00a9\u00ab\u00ac\u00ae-\u00b4\u00b6-\u00b9\u00bb-\u00bf\u00d7\u00f7\u05be\u05f3\u05f4\u060c\u061b"
    r"\u061f\u0964\u0965\u2010-\u2027\u2030-\u205e\u3000-\u3020\u30fb\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
)
_MARKUP = r"<[^<>]{0,200}>|&(?:nbsp|amp|lt|gt|quot|apos|#39|#160);"
_MARKUP_RE = re.compile(_MARKUP)
_LOST_LETTER = r"(?<=[^\W\d_])\?(?=[^\W\d_])"  # "M?ller", written by a program that does not know the letter
_TOKEN_RE = re.compile(_MARKUP + r"|((?:[^" + _NOT_IN_WORD + r"]|(?!" + _MARKUP + r")&#?\w{1,10};|" + _LOST_LETTER + ")+)")
# Scripts that run words together: Thai to Khmer, kana, Han, Hangul (also decomposed).
_UNSPACED_RE = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U0003ffff]"
)
_NAME_GAP_RE = re.compile(r"[\s\d.,;:=?!~&\"'\u00ab\u00bb\u00b7\u2010-\u201f\u30fb()\[\]{}/\\|_*+-]*")
_WIDE_GAP_RE = re.compile(r"[,;:=?!&\d]")  # what stands behind it may belong to somebody else
_SURNAME_FIRST_GAP_RE = re.compile(r"[\s.,:;=&+\"'/|_\u2010-\u201f-]+")
_INDEX_INITIAL_RE = re.compile(r"\.|\s*(?:$|[\d,;()|/\t\n-])")  # "Doe C., Tulsa", "DOE C  5 Elm Street"
_SENTENCE_BREAK_RE = re.compile(r"(?<=\w{4}[.!?])\s+(?=[\"'\u201c(]?[^\W\da-z_])")
# Where a new statement may begin: "Sold 1901. C. Rivera of Tulsa", also after "it.", ";", a line break or a tag.
_STATEMENT_BREAK_RE = re.compile(r"(?:(?<=\w\w[.!?])|(?<=[;\n]))(?=(?:" + _MARKUP + r"|[^\w<&;\n]){0,40}[^\W\da-z_])")
# What hides a name from a search, but not from a reader: "Casey%20Rivera" (GEDCOM 7 demands it in file names), UTF-8
# read as Windows-1252, a word cut at the end of a line or by a tag, letter-spacing.
_ESCAPED_BYTES_RE = re.compile(r"(?:%[0-9A-Fa-f]{2})+")
_LATE = r"[\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122]"
_MISREAD_UTF8_RE = re.compile(rf"[\u00c2-\u00df]{_LATE}|[\u00e0-\u00ef]{_LATE}{{2}}|[\u00f0-\u00f4]{_LATE}{{3}}")
_CUT_WORD_RE = re.compile(r"(?<=[^\W\d_])(?:[-\u2010]\s+|<[^<>]{0,200}>)(?=[^\W\d_])")
_SPACED_LETTERS_RE = re.compile(r"(?<![^\W_])[^\W\d_](?:[ \u00a0][^\W\d_]){2,}(?![^\W_])")
_PARAGRAPH_BREAK_RE = re.compile(r"\n[ \t]*\n\s*|\n(?=[ \t]*[-*\u2022])")
# An old date that surely belongs to the name beside it: "C. Rivera (1850-1901)", "C. Rivera, born 4 May 1850",
# "In 1888 C. Rivera", "The 1880 census lists C. Rivera". Elsewhere it may belong to a house, a photo or another person,
# and before a capital it may be a house number: "1850 Elm Street".
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DAY = r"\d\d?(?:st|nd|rd|th)?"
_OLD_DATE = rf"(?:(?:{_DAY}\s)?{_MONTH}\.?\s(?:{_DAY},?\s)?)?1[5-9]\d\d\b(?!\s(?-i:[^\W\da-z_]))"
_LIFE_DATE = (
    r"(?:born|died|married|buried|bapti[sz]ed|christened|b|d|m|bur|bp|bapt)\b\.?\s?"
    rf"(?:(?:in|on|about|abt|around|circa|ca|c|before|bef|after|aft)\b\.?\s?)?{_OLD_DATE}"
)
_DATE_AFTER_NAME_RE = re.compile(
    rf"\s{{0,3}}\((?:{_OLD_DATE}\s?[-\u2013]\s?{_OLD_DATE}\)|{_LIFE_DATE})"
    rf"|(?P<unless_after_preposition>,?\s{{1,3}}(?:was\s)?{_LIFE_DATE}|\s{{1,3}}(?:in|about|before|until)\s{_OLD_DATE})",
    re.IGNORECASE,
)
_DATE_BEFORE_NAME_RE = re.compile(
    rf"\W*(?:(?:in|on|by|about|before|after|until)\s{_OLD_DATE},?"
    r"|(?:the\s)?1[5-9]\d\d\s(?:[\w.]+\s)?census\s(?:lists|shows|names|records))\s{1,3}",
    re.IGNORECASE,
)
_PREPOSITION_RE = re.compile(r"\b(?:of|by|from|with|to|for|at|near|via|per)\W*$", re.IGNORECASE)
# Obituaries list the living, most of them without a record of their own: "survived by her daughter Casey of Tulsa".
_KIN = r"(?:wife|husband|widow|widower|spouse|sons?|daughters?|child|children|parents?|brothers?|sisters?|siblings?|relatives?|family)"
_SURVIVORS_RE = re.compile(
    r"\b(?:(?P<names_before>survives?\s(?:him|her|them))|survived\sby|survivors?\s?(?::|(?:included?|are|were)\b)"
    rf"|surviving\s(?:{_KIN}\s)?(?:are|is|were|included?|him|her|them)\b"
    rf"|leaves\s(?:behind|to\s(?:mourn|cherish))\b|(?:leaves|left\sbehind)\s(?:[\w,]+\s){{1,3}}{_KIN}\b|mourned\sby"
    r"|hinterl(?:\u00e4|ae|a)(?:ss|\u00df)t\b|hinterlie(?:ss|\u00df)|hinterbliebene|in\s(?:\w+\s)?trauer\b|trauernde|(?:es|wir)\strauern"
    r"|laisse\sdans\sle\sdeuil|ont\sla\sdouleur|le\ssobreviven|sobrevivid[oa]s?\spor)",
    re.IGNORECASE,
)
# Words about today, and numbers: a year of our time, a telephone number, a postcode.
_TODAY_RE = re.compile(
    r"\b(?:lives?|(?<!was )(?<!were )living|resides?|now|today|currently|still|phone|telephone|tel|address|e-?mail|contact|https?"
    r"|lebt|wohnt|woont|habite|vit|vive)\b"
    r"|\d{3,}",
    re.IGNORECASE,
)
_NAME_TITLES = _word_set("mr mrs ms miss dr prof rev sir jr sr ii iii iv phd md esq")
_NOT_A_NAME = _word_set("living private unknown unnamed unk nn infant baby child son daughter stillborn confidential")
_NAME_LINKS = _word_set(
    "van von der den de del della di da dos das du la le les zu zum zur und and et en og och y e of the nee geb born"
)
# Labels in forms, tables and search links: "First name: C.  Last name: Rivera", "q.surname=", "(b. 1995)".
_NAME_LABELS = _word_set(
    "q b name names first last given family middle maiden married full fn ln gn sn fname lname firstname firstnames lastname lastnames "
    "givenname givennames familyname middlename surname surnames forename forenames vorname vornamen nachname nachnamen familienname "
    "geburtsname zuname rufname prenom prenoms nom nombre nombres apellido apellidos nome cognome voornaam achternaam fornamn "
    "efternamn imie nazwisko"
)
# Words that open a sentence before a surname ("The Smith family") are not short forms of a given name.
_NOT_A_GIVEN_NAME = _NAME_TITLES | _NAME_LINKS | _word_set("for from her his our that their this with")
_MONTH_NAMES = frozenset({"jan", "april", "may", "june", "august", "mai", "juni"})
# English names and short forms that differ within the first three letters, or that relatives use alone.
# "Will" and "Drew" are missing on purpose: "Will proved 1890", "Drew a pension". A NICK line covers other names.
_SHORT_FORM_LIST = """
    albert al bert | alexander alex sandy | alfred al fred | andrew andy | ann nan nancy | anne nan nancy | anthony tony | august gus
    | barbara barb | benjamin ben | catherine cathy kate kathy katie kay kitty | charles charlie chuck | christina chris tina
    | christine chris tina | christopher chris | cynthia cindy | daniel dan danny | david dave | deborah deb debbie | donald don
    | dorothy dolly dot dottie | edward ed eddie ned ted | eleanor nell nellie | elizabeth bess beth betsy betty libby liz lizzie
    | eugene gene | frances fran | francis frank | frederick fred | gerald gerry jerry | gregory greg | harold hal harry | helen nell nellie
    | henry hank harry | jacob jake | james jim jimmy | jeffrey jeff | jennifer jen jenny | john jack johnny | joseph joe joey | josephine jo josie
    | katherine cathy kate kathy katie kay kitty | kathleen kate kathy katie kay | kenneth ken kenny | lawrence larry | leonard len lenny
    | margaret maggie meg peg peggy | mary molly polly | matthew matt | michael mickey mike | nicholas nick | pamela pam | patricia pat patty tricia trish
    | patrick pat | peter pete | philip phil | raymond ray | rebecca becky | richard dick rich rick ricky | robert bert bob bobby rob robbie
    | ronald ron ronnie | samuel sam | sarah sadie sally | stephen steve | steven steve | susan sue susie suzy | theodore ted teddy | theresa terry tess
    | thomas tom tommy | timothy tim | victoria vicky | virginia ginny | william bill billy
"""
# "His son William" is not the William whose record this is.
_KIN_WORDS = _word_set(
    "son sons daughter daughters child children wife husband widow widower brother brothers sister sisters twin cousin nephew niece "
    "grandson grandsons granddaughter granddaughters grandchild grandchildren stepson stepdaughter sohn tochter ehefrau ehemann "
    "bruder schwester enkel enkelin neffe nichte fils fille frere soeur epouse epoux hijo hija hermano hermana esposa esposo "
    "figlio figlia moglie marito zoon dochter broer zus datter dotter bror syster syn corka zona maz brat siostra"
)
_FREE_TEXT_KEYS = _word_set(  # "sex" too: a file can hold any text there
    "notes sources media external_ids value date raw place title author publication repository sex"
)


def _name_key(word: str) -> str:
    """``word`` folded, with German and Nordic spellings made equal: "M\u00fcller" and "Mueller" are both "muller"."""
    word = _fold_text(html.unescape(word))
    return re.sub(r"([aou])e", r"\1", word) if len(word) > 3 else word  # but "Joe" is not "Jo"


def _mended(match: re.Match[str]) -> str:
    """The letter that UTF-8 read as Windows-1252 stands for: "\u00c3\u00bc" is "\u00fc"."""
    try:
        return b"".join(bytes([ord(ch)]) if ord(ch) < 256 else ch.encode("cp1252") for ch in match.group()).decode()
    except UnicodeError:
        return match.group()


def _unescaped(match: re.Match[str]) -> str:
    raw = urllib.parse.unquote_to_bytes(match.group())
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _plain_reading(text: str) -> str:
    """``text`` without what hides a name from a search but not from a reader."""
    for _layer in range(3):  # a link inside a link is escaped twice
        text = _ESCAPED_BYTES_RE.sub(_unescaped, text)
    text = _CUT_WORD_RE.sub("", _MISREAD_UTF8_RE.sub(_mended, text))
    text = _SPACED_LETTERS_RE.sub(lambda m: "".join(m.group().split()), text)
    return re.sub(_LOST_LETTER, " ? ", text)  # "index.php?Casey+Rivera"


def _words(text: str) -> list[str]:
    """Keys (:func:`_name_key`) of the words of ``text``; digits and punctuation separate them."""
    return [_name_key(m.group(1)) for m in _TOKEN_RE.finditer(_MISREAD_UTF8_RE.sub(_mended, text)) if m.group(1)]


_MANY_WORDS = 100  # what is longer is no name: 5.5.1 allows a NAME of 120 characters


def _name_words(text: str) -> list[str]:
    """Folded words of a personal name without titles, initials, particles and placeholders."""
    skip = _NAME_TITLES | _NOT_A_NAME | _NAME_LINKS
    return [w for w in _words(text) if w not in skip and (len(w) > 1 or w >= "\u2e80")][:_MANY_WORDS]


def _name_parts(name: str) -> tuple[list[str], set[str]]:
    """The given names and the surnames of a full name; a name of one word counts as a surname.

    A surname of several words is also given as one: "Casey O'Brien" may be written "Casey OBrien".
    """
    words, every = _name_words(name), _words(name)
    if len(words) < 2:
        return [], set(words)
    start = next((i for i in range(1, len(every)) if every[i] in _NAME_LINKS or len(every[i]) == 1), len(every) - 1)
    return words[:-1], {words[-1], "".join(every[start:])}


def _read_short_forms() -> dict[str, set[str]]:
    """Map every name to its short forms and every short form to its names."""
    forms: dict[str, set[str]] = defaultdict(set)
    for entry in _SHORT_FORM_LIST.split("|"):
        name, *short_forms = _words(entry)
        for short in short_forms:
            forms[name].add(short)
            forms[short].add(name)
    return forms


_SHORT_FORMS = _read_short_forms()


def _given_forms(given: str) -> set[str]:
    return {given, *_SHORT_FORMS.get(given, ())}


def _rough_surname(surname: str) -> str:
    return re.sub(r"(.)\1", r"\1", surname.rstrip("s") or surname).replace("y", "i")[:5]


def _rough_pair(given: str, surname: str) -> tuple[str, str]:
    """Key shared by short, inflected and misspelled forms: Kate/Katherine Doe, Anny Kowalskiej/Anna
    Kowalska, Eva Smyth/Eva Smith, Eva Milar/Eva Millar."""
    return given[:3], _rough_surname(surname)


_MANY_PAIRS = 40  # hardly anybody has more combinations of a given name and a surname
# The most positions one text may be examined at before it is hidden unread. Far above any real
# note; it is here so that one enormous text cannot stop a redaction pass from finishing at all.
_UNSPACED_SCAN_BUDGET = 1_000_000


class _NamePairs:
    """A set of (given name, surname) pairs that never needs more memory than the names themselves.

    Where one record gives more than ``_MANY_PAIRS``, any of these given names counts with any of these surnames.
    """

    def __init__(self) -> None:
        self._pairs: set[tuple[str, str]] = set()
        self._given: set[str] = set()
        self._surnames: set[str] = set()

    def add(self, given_names: Collection[str], surnames: Collection[str]) -> None:
        if len(given_names) * len(surnames) <= _MANY_PAIRS:
            self._pairs.update(product(given_names, surnames))
        else:
            self._given.update(given_names)
            self._surnames.update(surnames)

    def __contains__(self, pair: tuple[str, str]) -> bool:
        return pair in self._pairs or (pair[0] in self._given and pair[1] in self._surnames)


def _has_old_date_beside(before: str, after: str) -> bool:
    """True when the texts on both sides of a name give it a date older than any living person."""
    match = _DATE_AFTER_NAME_RE.match(after)
    if match:  # "the farm of C. Rivera in 1888" may be the farm of somebody alive
        return match["unless_after_preposition"] is None or not _PREPOSITION_RE.search(before)
    return _DATE_BEFORE_NAME_RE.fullmatch(before) is not None and after[:1] not in ("'", "\u2019")


class _LivingNameScrubber:
    """Withholds the parts of a free text that name a living person.

    From the sentence that holds the name to the end of its paragraph everything goes, because
    birth dates, addresses and further relatives usually follow ("Alice Doe, b. 1990. Lives in
    Tulsa."). Finds "given ... surname" with middle names, initials or a maiden name in between,
    "surname, given", names wrapped over lines, run together ("AliceDoe.jpg"), in links and forms
    ("Alice%20Doe", "Surname: Doe") or written with other diacritics, and short, inflected or misspelled
    forms. Where a dead person bears the same
    name, a text stays when it is clearly about the dead (:meth:`_is_about_the_dead`).
    E-mail addresses always go: whoever has one was alive not long ago.
    """

    def __init__(
        self,
        living: Iterable[tuple[Collection[str], Collection[str]]],
        shown: Iterable[tuple[str, str]] = (),
        cutoff_year: int | None = None,
    ) -> None:
        """``living`` lists the given names and the surnames of each person; without given names a surname counts alone."""
        self._names, self._rough, self._forms = _NamePairs(), _NamePairs(), _NamePairs()  # _names: also with initials
        self._given_names: set[str] = set()
        self._single_names: set[str] = set()
        self._run_together: set[str] = set()
        self._unspaced: set[str] = set()
        self._unspaced_given_lengths: set[int] = set()
        self._shown = set(shown)
        self._shown_forms = {(form, surname) for given, surname in self._shown for form in {given[:1], *_given_forms(given)}}
        self._cutoff_year = cutoff_year
        self._folded: dict[str, str] = {}
        self._rough_givens: set[str] = set()
        for given_names, surnames in living:
            with_initials = {*given_names, *(given[0] for given in given_names)}
            forms = {form for given in given_names for form in _given_forms(given)}
            rough_surnames = set(map(_rough_surname, surnames))
            self._names.add(with_initials, surnames)
            self._forms.add(forms, rough_surnames)
            self._rough.add({form[:3] for form in forms}, rough_surnames)
            self._given_names |= with_initials
            self._rough_givens |= {form[:3] for form in forms}
            self._unspaced_given_lengths |= {len(given) for given in given_names if _UNSPACED_RE.search(given)}
            if len(given_names) * len(surnames) > _MANY_PAIRS:
                continue
            for given, surname in product(given_names or ("",), surnames):
                for joined in {given + surname, surname + given}:
                    if _UNSPACED_RE.search(joined) and len(joined) > 1:
                        self._unspaced.add(joined)
                    (self._run_together if given else self._single_names).add(joined)
        # By first character, so that a position is only examined for the lengths of names that could
        # begin there. The same answer as trying every length at every position, at a fraction of it.
        lengths_by_first: dict[str, set[int]] = {}
        for name in self._unspaced:
            lengths_by_first.setdefault(name[0], set()).add(len(name))
        self._unspaced_by_first = {first: tuple(sorted(lengths)) for first, lengths in lengths_by_first.items()}
        # Shorter ones occur inside ordinary words: "jo" + "lie" in "Joliet".
        # By first character again, for the same reason and with the same exactness: a name can
        # only start where its own first character is.
        inside_by_first: dict[str, set[int]] = {}
        for name in self._run_together:
            if len(name) >= 8:
                inside_by_first.setdefault(name[0], set()).add(len(name))
        self._lengths_inside_by_first = {first: tuple(sorted(lengths)) for first, lengths in inside_by_first.items()}

    def _is_living_name(self, given: str, surname: str, loose: bool) -> bool:
        """``loose`` also accepts initials and, unless a dead person bears the name, short and inflected forms."""
        if (given, surname) in self._names:
            return loose or len(given) > 1
        return (
            loose
            and len(given) > 1
            and given not in _NOT_A_GIVEN_NAME
            and (given, surname) not in self._shown
            and _rough_pair(given, surname) in self._rough
        )

    def _is_shared_name(self, given: str, surname: str) -> bool:
        """True for the name of a dead person that a living one may go by too: "Robert Rivera" when Bob Rivera lives."""
        return (
            (given, surname) in self._shown
            and (given, _rough_surname(surname)) in self._forms
            and (given, surname) not in self._names
        )

    def _is_run_together(self, word: str) -> bool:
        """True for a given name and a surname in one word, also inside a longer one ("CaseyRiveraWedding")."""
        if word in self._run_together:
            return True
        return any(
            word[start : start + length] in self._run_together
            for start, first in enumerate(word)
            for length in self._lengths_inside_by_first.get(first, ())
            if length < len(word) and start + length <= len(word)  # shorter than the word and wholly inside it, as before
        )

    def _is_camel_case_name(self, raw: str) -> bool:
        """The same where capitals show the parts, so that short forms and initials count too: "BobRivera", "CLeRoux"."""
        if raw[1:].islower() or raw.isupper():
            return False
        cuts = [0, *(i for i in range(1, len(raw)) if raw[i].isupper()), len(raw)]
        if not 3 <= len(cuts) <= 8:
            return False
        parts = {(a, b): _name_key(raw[cuts[a] : cuts[b]]) for a, b in combinations(range(len(cuts)), 2)}
        return any(
            self._is_living_name(parts[i, i + 1], surname, True)
            for i in range(len(cuts) - 1)
            for (a, b), surname in parts.items()
            if b <= i or a > i
        )

    def _holds_unspaced_name(self, packed: str, relatives: _LivingRelatives | None) -> bool:
        """Whether ``packed`` holds a living person's name written without spaces between its words.

        Chinese, Japanese, Korean, Thai, Khmer, Lao and Burmese are written without spaces, so there are
        no word boundaries to look between and a name has to be sought at every position. Only the
        lengths of names that could begin at that position are tried: a name matches at a position only
        if it begins with the character there, so this reaches the same answer as trying every length
        everywhere, and the cost of one text follows its length instead of its length multiplied by the
        number of different name lengths the tree happens to hold.

        A text that exhausts ``_UNSPACED_SCAN_BUDGET`` is reported as holding a name. What this returns
        decides whether the text is hidden, so a scan that stops early has to answer "hide": one that
        gave up and answered "nothing here" would publish the part it never read.
        """
        budget = _UNSPACED_SCAN_BUDGET
        for start, first in enumerate(packed):
            for length in self._unspaced_by_first.get(first, ()):
                budget -= 1
                if budget < 0:
                    return True
                if packed[start : start + length] in self._unspaced:
                    return True
        if relatives:  # a text may name a living relative by given name alone
            for start in range(len(packed)):
                for length in self._unspaced_given_lengths:
                    budget -= 1
                    if budget < 0:
                        return True
                    if relatives.are_meant(packed[start : start + length]):
                        return True
        return False

    def _hits(  # noqa: C901 - Match both name orders against one token stream.
        self,
        text: str,
        relatives: _LivingRelatives | None,
    ) -> list[tuple[int, int, tuple[str, str] | None]]:
        """Return (start, end, (given, surname)) of every living name in ``text``."""
        tokens: list[tuple[int, int, str, bool]] = []
        no_capitals = text.islower()
        for m in _TOKEN_RE.finditer(text):
            raw = m.group(1)
            if raw:
                word = self._folded.get(raw)
                if word is None:
                    word = self._folded[raw] = _name_key(raw)
                tokens.append((m.start(), m.end(), word, no_capitals or not raw[0].islower()))

        if (
            self._unspaced
            and _UNSPACED_RE.search(text)
            and self._holds_unspaced_name("".join(token[2] for token in tokens), relatives)
        ):
            return [(0, len(text), None)]

        def gap(i: int) -> str:
            """Text between word i and the one before it, without markup."""
            return _MARKUP_RE.sub(" ", text[tokens[i - 1][1] : tokens[i][0]])

        hits: list[tuple[int, int, tuple[str, str] | None]] = []
        for i, (start, end, word, capital) in enumerate(tokens):
            loose = capital  # an initial needs capitals: not "a modern house"
            compound = ""  # "Casey Mc Donald" is Casey McDonald
            for j in (
                range(i + 1, min(i + 6, len(tokens))) if word in self._given_names or word[:3] in self._rough_givens else ()
            ):
                _, j_end, other, j_capital = tokens[j]
                between = gap(j)
                if not _NAME_GAP_RE.fullmatch(between):
                    break
                loose = loose and not _WIDE_GAP_RE.search(between)
                compound = "" if other in _NAME_LABELS else compound + other
                named = loose and j_capital
                if (
                    self._is_living_name(word, other, named)
                    or self._is_living_name(word, compound, False)
                    or named
                    and self._is_shared_name(word, other)
                ):
                    hits.append((start, j_end, (word, other)))
                    break
                if not j_capital and other not in _NAME_LINKS and other not in _NAME_LABELS:
                    break
            for j in range(
                i + 1, min(i + 6, len(tokens))
            ):  # "Doe, Alice", "Doe, Miss Alice", "Surname: Doe, first name: Alice"
                next_start, next_end, given, next_capital = tokens[j]
                if not _SURNAME_FIRST_GAP_RE.fullmatch(gap(j)):
                    break
                between = text[end:next_start]
                is_index = len(given) == 1 and not between.strip(" \t") and _INDEX_INITIAL_RE.match(text, next_end)  # "Doe A."
                loose = capital and next_capital and ("," in between or bool(is_index))
                is_compound = (
                    len(given) > 1
                    and given in self._given_names
                    and any(
                        (given, "".join(token[2] for token in tokens[max(0, i - n) : i + 1])) in self._names for n in (1, 2, 3)
                    )
                )
                if is_compound or self._is_living_name(given, word, loose) or loose and self._is_shared_name(given, word):
                    hits.append((start, next_end, (given, word)))
                    break
                if given not in _NAME_LABELS and given not in _NAME_TITLES:
                    break
            previous = tokens[i - 1][2] if i else ""
            if self._is_run_together(word) or self._is_camel_case_name(text[start:end]):
                hits.append((start, end, None))
            elif capital and (
                word in self._single_names
                or relatives
                and (relatives.are_meant(word, previous) or word.endswith("s") and relatives.are_meant(word[:-1], previous))
            ):
                in_date = word in _MONTH_NAMES and (
                    re.search(r"\d[ .,]*$", text[max(0, start - 4) : start]) or re.match(r"[ .,]*\d", text[end : end + 4])
                )
                if not in_date:
                    hits.append((start, end, None))
        return sorted(hits, key=lambda hit: hit[:2])

    def _is_about_the_dead(self, text: str, start: int, end: int, hits: list[tuple[int, int, tuple[str, str] | None]]) -> bool:
        """True when every name in the sentence is one that a dead person bears, with an old date beside it.

        A date elsewhere in the sentence is no evidence: "C. Rivera has the farm built in 1888",
        "C. Rivera (1850-1901), grandfather of C. Rivera of Tulsa".
        """
        statements = [start, *(m.start() for m in _STATEMENT_BREAK_RE.finditer(text, start, end))]
        for h_start, h_end, pair in hits:
            if pair is None or pair not in self._shown_forms:
                return False
            before = _MARKUP_RE.sub(" ", text[max(statements[bisect_right(statements, h_start) - 1], h_start - 80) : h_start])
            if not self._is_shared_name(*pair) and not _has_old_date_beside(
                before, _MARKUP_RE.sub(" ", text[h_end : h_end + 80])
            ):
                return False
        return True

    def scrub(self, text: str, relatives: _LivingRelatives | None = None) -> str:
        """Return ``text`` without the parts that name a living person."""

        def without_names(part: str) -> str:
            part = self._without_names(part, relatives)
            return _EMAIL_ADDRESS_RE.sub(_PLACEHOLDER, part) if "@" in part else part

        kept = without_names(text)
        plain = _plain_reading(kept)
        if plain != kept and (cleaned := without_names(plain)) != plain:
            return cleaned
        return kept

    def _without_names(self, text: str, relatives: _LivingRelatives | None) -> str:
        hits = self._hits(text, relatives)
        if not hits:
            return text
        paragraphs = [m.span() for m in _PARAGRAPH_BREAK_RE.finditer(text)]
        ends = [*(p_start for p_start, _ in paragraphs), len(text)]
        cutoff = self._cutoff_year if self._cutoff_year is not None else -1
        recent = [
            m.start()
            for m in _TODAY_RE.finditer(text)
            if not m.group().isdecimal() or len(m.group()) > 4 or int(m.group()) > cutoff
        ]
        starts = sorted({0, *(end for _, end in paragraphs), *(m.end() for m in _SENTENCE_BREAK_RE.finditer(text))})
        by_sentence: dict[int, list[tuple[int, int, tuple[str, str] | None]]] = defaultdict(list)
        for hit in hits:
            for idx in range(bisect_right(starts, hit[0]) - 1, bisect_left(starts, hit[1])):
                by_sentence[idx].append(hit)

        out: list[str] = []
        done = 0  # text before this offset is written or withheld
        for idx, own in sorted(by_sentence.items()):
            start, end = starts[idx], starts[idx + 1] if idx + 1 < len(starts) else len(text)
            if start < done:
                continue
            paragraph_end = ends[bisect_left(ends, start)]
            nothing_recent = bisect_left(recent, start) == bisect_left(recent, paragraph_end)
            if nothing_recent and self._is_about_the_dead(text, start, end, own):
                for h_start, h_end, pair in own:  # hide a living person's exact name, keep what is said about the dead
                    if h_start >= done and pair is not None and not self._is_shared_name(*pair):
                        out += [text[done:h_start], _PLACEHOLDER]
                        done = h_end
                continue
            out += [text[done:start], _PLACEHOLDER]
            done = paragraph_end
        return "".join(out) + text[done:]


def _without_survivors(text: str) -> str:
    """Cut ``text`` off where an obituary begins to list the living."""
    found = _SURVIVORS_RE.search(text)
    if found is None:
        return text
    breaks = _PARAGRAPH_BREAK_RE if found["names_before"] else _STATEMENT_BREAK_RE
    start = max((m.end() for m in breaks.finditer(text, 0, found.start() + 1)), default=0)
    return f"{text[:start].rstrip()} {_PLACEHOLDER}".lstrip()


def _scrub_record(record: dict[str, Any], scrub: Callable[[str], str]) -> int:
    """Scrub every free-text field of ``record`` in place; return the number of changed strings.

    Of a ``RESN`` line only the words that GEDCOM allows there remain: other text may say what is private.
    """
    changed = 0

    def clean(text: Any, *, allow_pointer: bool = True) -> Any:
        nonlocal changed
        if not isinstance(text, str) or not text or (allow_pointer and _POINTER_RE.fullmatch(text)):
            return text
        result = scrub(text)
        changed += result != text
        return result

    stack: list[dict[str, Any]] = [record]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        parsed = node.get("date_parsed")
        plain_date = node.get("valid") is True or (isinstance(parsed, dict) and parsed.get("valid") is True)
        for key, val in node.items():
            if key == "restriction":
                node[key] = ", ".join(word for word in (*_WITHHELD_RESTRICTIONS, "locked") if word in str(val).lower())
            elif key == "famc_pedi" and isinstance(val, dict):
                node[key] = {fxref: clean(pedi) for fxref, pedi in val.items()}
            elif key == "legal_land_description" and isinstance(val, dict):
                # Withholding the sentence must also withhold the parcel coordinates read from it.
                raw = clean(val.get("raw"), allow_pointer=False)
                if raw != val.get("raw"):
                    node[key] = {"system": val.get("system"), "raw": raw}
            elif isinstance(val, dict):
                stack.append(val)
            elif isinstance(val, list):
                if key in _FREE_TEXT_KEYS:
                    node[key] = [clean(item) for item in val]
                stack.extend(item for item in val if isinstance(item, dict))
            elif key in _FREE_TEXT_KEYS and not (plain_date and key in ("date", "raw") and "(" not in val):
                # A PROP or RESI value is text even when it begins and ends with an at sign.
                node[key] = clean(val, allow_pointer=key != "value" or node.get("tag") not in ("PROP", "RESI"))
    return changed


def scrub_living_names_in_notes(
    individuals: dict[str, dict[str, Any]],
    living_names: list[str],
) -> int:
    """Withhold what names a living person from the free text of the given records.

    Covers notes, event values, places, inline sources and media references. Preserves nameless
    graph bridges while preventing cross-person leakage. Returns the number of strings changed.
    """
    scrubber = _LivingNameScrubber(_name_parts(str(name)) for name in living_names)
    return sum(_scrub_record(person, scrubber.scrub) for person in individuals.values())


# --- redacting a whole tree -------------------------------------------------------------------


class _FamilyLinks:
    """Who belongs to which family, read from both sides (HUSB/WIFE/CHIL and FAMS/FAMC)."""

    def __init__(self, individuals: dict[str, Any], families: dict[str, Any]) -> None:
        self.spouses: dict[str, set[str]] = defaultdict(set)
        self.children: dict[str, set[str]] = defaultdict(set)
        self.families_of: dict[str, set[str]] = defaultdict(set)
        for fxref, fam in families.items():
            self.spouses[fxref] |= {fam.get("husband"), fam.get("wife")} - {None, ""}
            self.children[fxref] |= set(fam.get("children") or []) - {None, ""}
        for xref, person in individuals.items():
            for fxref in person.get("fams") or []:
                self.spouses[fxref].add(xref)
            for fxref in person.get("famc") or []:
                self.children[fxref].add(xref)
        for members in (self.spouses, self.children):
            for fxref, xrefs in members.items():
                for xref in xrefs:
                    self.families_of[xref].add(fxref)
        # Latest year in which a marriage, a divorce, a family residence or the birth of a child shows somebody alive.
        self.seen_alive: dict[str, int] = {}
        for fxref, spouses in self.spouses.items():
            fam = families.get(fxref) or {}
            births = [(individuals.get(xref) or {}).get("birth") for xref in self.children.get(fxref, ())]
            resis = [
                ev
                for ev in (fam.get("events") or ())
                if isinstance(ev, dict)
                and str(ev.get("tag") or "").upper() == "RESI"
                and str(ev.get("value") or "").strip().upper() not in _NEGATIVE_VALUES
            ]
            married = max(
                (year for year in map(_earliest_year, (fam.get("marriage"), fam.get("divorce"), *resis)) if year is not None),
                default=0,
            )
            born = max((year for year in map(_earliest_year, births) if year is not None), default=0)
            for xref in spouses if married or born else ():
                # A child born after a recorded death is more likely a step-child or a wrong link than a sign of life.
                year = married if born and _death_status(individuals.get(xref) or {})[0] else max(married, born)
                self.seen_alive[xref] = max(year, self.seen_alive.get(xref, 0))

    def share_a_member(self, fxref: str, others: set[str]) -> bool:
        """True when somebody of the family ``fxref`` belongs to one of the families ``others`` too."""
        members = self.spouses.get(fxref, set()), self.children.get(fxref, set())
        if sum(map(len, members)) > len(others):  # look at the smaller side, however crowded a damaged family is
            return any(
                not own.isdisjoint(who.get(other, ()))
                for own in members
                for other in others
                for who in (self.spouses, self.children)
            )
        return any(not others.isdisjoint(self.families_of[xref]) for own in members for xref in own)


class _LivingRelatives:
    """The living relatives of the people a record is about: its texts often name them by given name alone."""

    def __init__(self, is_near: Callable[[str], bool], own_names: Callable[[], Collection[str]]) -> None:
        self._is_near = cache(is_near)
        self._own_names = cache(own_names)

    def are_meant(self, word: str, previous: str = "") -> bool:
        """True when ``word`` is the given name of a relative within two family steps (parents, siblings, grandchildren, ...).

        Where the subject bears the name too, it means the relative only behind a word such as "son".
        """
        return self._is_near(word) and (previous in _KIN_WORDS or word not in self._own_names())


_MANY_SURNAMES = 20  # of all partners in one family
_MANY_PARTNERS = 20  # in one family
_MANY_FAMILIES = 20  # that one person belongs to


def _build_scrubber(
    individuals: dict[str, dict[str, Any]],
    links: _FamilyLinks,
    hidden: set[str],
    cutoff_year: int,
    *,
    withheld_names: Iterable[str] = (),
) -> _LivingNameScrubber:
    """Collect every name the hidden people go by, including the surnames of their spouses and parents."""
    given = {xref: set(_name_words(str(p.get("given_name") or ""))) for xref, p in individuals.items()}
    surnames: dict[str, set[str]] = {}
    for xref, person in individuals.items():
        surname = str(person.get("surname") or "")
        surnames[xref] = {*_name_words(surname), "".join(_words(surname))} - {""}  # "Le Roux" is also written "LeRoux"
    shown: set[tuple[str, str]] = set()
    shown_words: set[str] = set()
    living: list[tuple[Collection[str], Collection[str]]] = []
    for xref, person in individuals.items():
        name = str(person.get("name") or "")
        others = surnames[xref] | (set(_name_words(name)) - given[xref])
        own = [(given[xref], others) if given[xref] and others else _name_parts(name)]
        own += [_name_parts(str(alt)) for alt in person.get("alt_names") or []]
        if xref in hidden:
            living += own
            continue
        for given_names, others in own:
            shown_words.update(given_names, others)
            if len(given_names) * len(others) <= _MANY_PAIRS:
                shown.update(product(given_names or ("",), others))
    # Earlier names of edited records and private aliases can still appear in a public note.
    living.extend(_name_parts(name) for name in withheld_names)
    # A living person recorded only as "John" must not blank every John in the tree.
    living = [(given_names, others if given_names else set(others) - shown_words) for given_names, others in living]
    for fxref, spouses in links.spouses.items():
        members = [given[xref] for xref in hidden & (spouses | links.children.get(fxref, set())) if given.get(xref)]
        family_names = set().union(*(surnames.get(xref, ()) for xref in spouses))
        if len(family_names) <= _MANY_SURNAMES:
            living += [(given_names, family_names) for given_names in members]
        elif members:
            living.append((set().union(*members), family_names))
    return _LivingNameScrubber(living, shown, cutoff_year)


class _TreeScrubber:
    """Shared per-record and tree-wide text scrubber for ``redact_tree`` and ``gedcom_writer``."""

    def __init__(
        self,
        individuals: dict[str, dict[str, Any]],
        links: _FamilyLinks,
        hidden: set[str],
        ref_year: int,
        max_lifespan: int,
        *,
        withheld_names: Iterable[str] = (),
    ) -> None:
        self.individuals = individuals
        self.links = links
        self.hidden = hidden
        self.ref_year = ref_year
        self.max_lifespan = max_lifespan
        self.scrubber = _build_scrubber(individuals, links, hidden, ref_year - max_lifespan, withheld_names=withheld_names)
        self.given_names = cache(self._given_names)
        self.near_family = cache(self._near_family)
        self.near_person = cache(self._near_person)

        self.families_with: dict[str, set[str]] = defaultdict(set)
        self.all_hidden_givens: set[str] = set()
        for xref in hidden:
            forms = self.given_names(xref)
            self.all_hidden_givens.update(forms)
            for word in forms:
                self.families_with[word] |= links.families_of.get(xref, set())
        self.shown_givens: set[str] = set()
        shown_surnames: set[str] = set()
        for xref, person in individuals.items():
            if xref not in hidden:
                self.shown_givens.update(self.given_names(xref))
                shown_surnames.update(_name_words(str(person.get("surname") or "")))
                for alt in person.get("alt_names") or []:
                    shown_surnames.update(_name_parts(str(alt))[1])
        self.withheld_givens: set[str] = set()
        for name in withheld_names:
            given_part = _name_parts(str(name))[0] or [w for w in _name_words(str(name)) if w not in shown_surnames]
            owners = withheld_names[name] if isinstance(withheld_names, dict) else ()
            for word in given_part:
                # A corrected surname does not withhold the given name that its owner still has.
                if not owners or any(word not in self.given_names(xref) for xref in owners):
                    self.withheld_givens.update(_given_forms(word))
        self.all_hidden_givens.update(self.withheld_givens)
        self.unique_withheld_givens: set[str] = self.withheld_givens - self.shown_givens - shown_surnames
        # Shared SOUR/NOTE/OBJE/REPO records have no single subject: match every hidden
        # person's given-name forms (including nicknames); if a dead person shares that
        # given name, still match after a kin word (e.g. "His daughter Alice", "His son Bill").
        self.shared_relatives = _LivingRelatives(self.all_hidden_givens.__contains__, lambda: self.shown_givens)
        # For TITL/AUTH/PUBL/ABBR/PLAC and REPO.NAME: a lone given name counts only after a
        # kin word or when it is a unique withheld_name (confidential alias / renamed / deleted).
        self.labeled_relatives = _LivingRelatives(
            self.all_hidden_givens.__contains__,
            lambda: self.all_hidden_givens - self.unique_withheld_givens,
        )

    def may_have_living_survivors(self, xref: str) -> bool:
        person = self.individuals.get(xref) or {}
        died, born = _death_status(person)[1], _latest_birth_year(person)
        latest = died if died is not None else None if born is None else born + self.max_lifespan
        return latest is None or latest > self.ref_year - self.max_lifespan

    def _given_names(self, xref: str) -> frozenset[str]:
        person = self.individuals.get(xref) or {}
        found = _name_words(str(person.get("given_name") or ""))
        for name in person.get("alt_names") or []:
            found += _name_parts(str(name))[0]
        return frozenset(form for given in list(dict.fromkeys(found))[:_MANY_WORDS] for form in _given_forms(given))

    def _near_family(self, word: str, fxref: str) -> bool:
        return self.links.share_a_member(fxref, self.families_with[word])

    def _near_any_of(self, word: str, families: set[str]) -> bool:
        theirs = self.families_with[word]
        if len(theirs) < len(families) > _MANY_FAMILIES:
            return any(self.links.share_a_member(fxref, families) for fxref in theirs)
        return any(self.near_family(word, fxref) for fxref in families)

    def _near_person(self, word: str, xref: str) -> bool:
        return self._near_any_of(word, self.links.families_of.get(xref, set()))

    def scrub_for(self, xrefs: Iterable[str]) -> Callable[[str], str]:
        """Scrub function for a record of these people, whose living relatives also go by given name alone."""
        subjects = set(xrefs)
        crowd = len(subjects) > _MANY_PARTNERS
        families = set().union(*(self.links.families_of.get(xref, ()) for xref in subjects)) if crowd else set()

        def is_near_family(word: str) -> bool:
            if word not in self.families_with:
                return False
            return self._near_any_of(word, families) if crowd else any(self.near_person(word, xref) for xref in subjects)

        def is_near(word: str) -> bool:
            return word in self.withheld_givens or is_near_family(word)

        shared_withheld = self.withheld_givens - self.unique_withheld_givens
        relatives = _LivingRelatives(
            is_near,
            lambda: (
                {word for xref in subjects - self.hidden for word in self.given_names(xref)}
                | {word for word in shared_withheld if not is_near_family(word)}
            ),
        )
        survivors_may_live = cache(lambda: any(map(self.may_have_living_survivors, subjects)))

        def scrub(text: str) -> str:
            kept = self.scrubber.scrub(text, relatives)
            shorter = _without_survivors(kept)
            return shorter if shorter != kept and survivors_may_live() else kept

        return scrub

    def scrub_shared(self, text: str) -> str:
        """Scrub a shared supporting record (SOUR/NOTE/OBJE/REPO) without a single subject person."""
        return _without_survivors(self.scrubber.scrub(text, self.shared_relatives))

    def scrub_labeled(self, text: str) -> str:
        """Scrub TITL/AUTH/PUBL/ABBR/PLAC and REPO.NAME without wiping place-named archives or titles."""
        return _without_survivors(self.scrubber.scrub(text, self.labeled_relatives))


def redact_tree(
    tree: GedcomTree,
    reference_year: int | None = None,
    max_lifespan: int = 110,
) -> dict[str, Any]:
    """Return a JSON-serializable dict of ``tree`` with all likely-living people redacted.

    Living people stay as nameless nodes. Text that names them is withheld from every free-text
    field in the tree, and so are marriages of living spouses, records and lines marked private, and source
    records that no visible person or family cites. Texts end where they list the survivors of a
    death that is not more than ``max_lifespan`` years ago. Other living people who are named in a note
    but have no record of their own cannot be recognised; review free text before sharing.
    """
    data = deepcopy(tree) if isinstance(tree, Mapping) else tree.to_dict()
    individuals: dict[str, dict[str, Any]] = data.get("individuals", {})
    families: dict[str, dict[str, Any]] = data.get("families", {})
    ref_year = _effective_reference_year(reference_year)
    links = _FamilyLinks(individuals, families)
    out_people = {
        xref: redact_person(person, reference_year=ref_year, max_lifespan=max_lifespan, seen_alive=links.seen_alive.get(xref))
        for xref, person in individuals.items()
    }
    hidden = {xref for xref, person in out_people.items() if person["redacted"]}
    tree_scrubber = _TreeScrubber(individuals, links, hidden, ref_year, max_lifespan)
    scrubber = tree_scrubber.scrubber
    scrub_for = tree_scrubber.scrub_for

    notes_scrubbed = sum(_scrub_record(person, scrub_for([xref])) for xref, person in out_people.items() if xref not in hidden)

    def withhold_texts(record: dict[str, Any]) -> None:
        """Remove notes and sources that are a text: they tell of the children too. Pointers to source records stay."""
        record["notes"] = []
        record["sources"] = [source for source in record.get("sources") or [] if source in data.get("sources", {})]

    out_families: dict[str, Any] = {}
    for fxref, fam in families.items():
        fam_copy = deepcopy(_shown_part(fam))
        spouses, children = links.spouses[fxref], links.children[fxref]
        withheld = bool(spouses & hidden) or _is_restricted(fam_copy)
        if withheld:
            fam_copy.update({"marriage": None, "divorce": None, "sources": [], "notes": []})
        elif children & hidden:
            withhold_texts(fam_copy)
        if "events" in fam_copy and (withheld or children & hidden):
            fam_copy["events"] = []  # a family residence can also locate a living child
        for event in (fam_copy.get("marriage"), fam_copy.get("divorce"), *(fam_copy.get("events") or [])):
            if isinstance(event, dict):
                if _is_restricted(event):
                    _withhold_event(event)
                elif children & hidden:
                    withhold_texts(event)
        fam_copy["redacted"] = withheld
        notes_scrubbed += _scrub_record(fam_copy, scrub_for(spouses))
        out_families[fxref] = fam_copy

    # A source that only withheld people cite describes them (a birth certificate, an interview). So may one that
    # nobody seems to cite: its citation can stand in a shared note, a media record or a damaged line.
    cited = _cited_sources([*out_people.values(), *out_families.values()])
    out_sources: dict[str, Any] = {}
    for sxref, source in data.get("sources", {}).items():
        copied = deepcopy(_shown_part(source))
        copied["redacted"] = sxref not in cited or _is_restricted(source)
        if copied["redacted"]:
            copied.update({"title": "", "author": "", "publication": "", "repository": "", "notes": []})
        notes_scrubbed += _scrub_record(copied, lambda text: _without_survivors(scrubber.scrub(text)))
        out_sources[sxref] = copied

    return {
        "version": scrubber.scrub(str(data.get("version", "unknown"))),
        "individuals": out_people,
        "families": out_families,
        "sources": out_sources,
        "warnings": list(data.get("warnings", [])),
        "privacy": {
            "redacted_count": len(hidden),
            "total_individuals": len(out_people),
            "reference_year": ref_year,
            "max_lifespan": max_lifespan,
            "notes_scrubbed": notes_scrubbed,
            "nameless_graph_bridges_preserved": True,
        },
    }


def _cited_sources(records: Iterable[dict[str, Any]]) -> set[str]:
    """Every source cited by the records themselves or by their events."""
    cited: set[str] = set()
    for record in records:
        nodes = [record, *(v for v in record.values() if isinstance(v, dict))]
        nodes += [ev for ev in record.get("events") or [] if isinstance(ev, dict)]
        for node in nodes:
            cited.update(s for s in node.get("sources") or [] if isinstance(s, str))
    return cited
