"""Genealogy citation formatter in the style of Evidence Explained.

A reference note has up to three layers, separated by semicolons: the record; the place where it was
used; the source that a website names for its image or entry. The forms follow the sample models and
forum answers on evidenceexplained.com and leaflet GIL 17 of the U.S. National Archives. Nothing is
invented: a detail that is not given stands as a [placeholder] and is listed in ``missing_fields``.
Nothing is dropped in silence: a detail that the source type does not use is listed in ``unused_fields``.
Zero external dependencies.
"""

from __future__ import annotations

import re
from typing import Any

# Required fields and the placeholder that stands in the draft while one is missing.
_REQUIRED_FIELDS: dict[str, dict[str, str]] = {
    "census": {
        "year": "[Year]",
        "country": "[Country]",
        "state": "[State]",
        "county": "[County]",
        "household": "[Household]",
        "page_or_sheet": "[page/sheet]",
        "repository": "[Repository]",
    },
    "vital": {
        "record_type": "[Record Type]",
        "subject": "[Subject]",
        "date": "[Date]",
        "place": "[Place]",
        "repository": "[Repository]",
    },
    "probate": {
        "decedent": "[Decedent]",
        "court": "[Probate Court]",
        "county_state": "[County, State]",
        "date": "[Date]",
        "volume_or_packet": "[Vol./Packet]",
        "repository": "[Repository]",
    },
    "land": {
        "grantor_or_patentee": "[Party]",
        "record_type": "[Record Type]",
        "county_state": "[County, State]",
        "date": "[Date]",
        "book_page_or_patent_no": "[Book/Page]",
        "repository": "[Repository]",
    },
    "military": {
        "soldier": "[Soldier]",
        "conflict_or_unit": "[Conflict/Unit]",
        "record_type": "[Record Type]",
        "series": "[Series]",
        "repository": "[Repository]",
    },
    "dawes_roll": {
        "enrollee": "[Enrollee]",
        "nation": "[Nation]",
        "roll_category": "[Roll Category]",
        "roll_number": "[Roll No.]",
        "census_card": "[Census Card]",
        "repository": "[Repository]",
    },
    "newspaper": {
        "article_title": "[Article]",
        "newspaper": "[Newspaper]",
        "city_state": "[City, State]",
        "date": "[Date]",
        "page_column": "[p., col.]",
    },
    "cemetery": {"deceased": "[Deceased]", "cemetery": "[Cemetery]", "place": "[Place]"},
    "church": {
        "event_type": "[Event]",
        "subject": "[Subject]",
        "church_name": "[Church]",
        "place": "[Place]",
        "date": "[Date]",
        "repository": "[Repository]",
    },
    "online_database": {
        "database_title": "[Database]",
        "website": "[Website]",
        "url": "",
        "access_date": "",
        "entry_detail": "[Entry]",
    },
}
_ONLINE_FIELDS = {"website": "[Website]", "url": "", "access_date": ""}
_MARKER_READ = {"observed": "[read or photographed by, date]"}
_PATENT_LOCATOR = {"accession_number": "[Accession number]"}
SUPPORTED_SOURCE_TYPES: tuple[str, ...] = tuple(_REQUIRED_FIELDS)
UNFILLED_PLACEHOLDERS: frozenset[str] = frozenset(
    p for spec in (*_REQUIRED_FIELDS.values(), _ONLINE_FIELDS, _MARKER_READ, _PATENT_LOCATOR) for p in spec.values() if p
)

# Three different records carry a Dawes enrollee; the titles are those of the National Archives' film publications.
_DAWES_RECORDS = {
    "final roll": "Final Rolls of Citizens and Freedmen of the Five Civilized Tribes in Indian Territory",
    "enrollment card": "Enrollment Cards for the Five Civilized Tribes, 1898-1914",
    "application": "Applications for Enrollment of the Commission to the Five Civilized Tribes, 1898-1914",
}
_VITAL_EVENTS = {"birth", "death", "marriage", "divorce"}
_US_NAMES = {"u.s.", "us", "u.s.a.", "usa", "united states", "united states of america"}


def _val(fields: dict[str, Any], key: str) -> str:
    v = fields.get(key)
    return "" if v is None else str(v).strip()


def _commas(*parts: str) -> str:
    return ", ".join(p for p in parts if p).replace('",', ',"')


def _layers(*parts: str) -> str:
    return "; ".join(p for p in parts if p).rstrip(".") + "."


def _entries(*parts: str) -> str:
    """Source list entry: elements from the largest to the smallest, each closed by a period."""
    texts = [p if p.startswith("http") else p[:1].upper() + p[1:] for p in parts if p]
    return (". ".join(t.rstrip(".") for t in texts) + ".").replace('".', '."')


def _largest_first(place: str) -> list[str]:
    return [place] if place.startswith("[") else [p.strip() for p in reversed(place.split(","))]


def format_citation(source_type: str, fields: dict[str, Any]) -> dict[str, Any]:  # noqa: C901 - Templates share field tracking.
    """Format an Evidence Explained-style genealogy citation.

    Parameters
    ----------
    source_type:
        One of ``census``, ``vital``, ``probate``, ``land``, ``military``,
        ``dawes_roll``, ``newspaper``, ``cemetery``, ``church``, ``online_database``.
    fields:
        Dictionary of source metadata fields; ``docs/INTERFACE-CONTRACT.md`` lists them. Missing
        required fields are reported in ``missing_fields`` while a draft is still returned.
        ``website``, ``url`` and ``access_date`` add the layer of a digital image; for an index
        entry or abstract use ``online_database``.
    """
    stype = (source_type or "").strip().lower()
    if stype not in _REQUIRED_FIELDS:
        raise ValueError(f"Unsupported source_type {source_type!r}. Supported: {', '.join(SUPPORTED_SOURCE_TYPES)}")
    if not isinstance(fields, dict):
        raise TypeError("fields must be a dictionary")

    fields = dict(fields)
    given = [k for k in fields if _val(fields, k)]
    used: set[str] = set()
    if stype == "census" and not _val(fields, "repository"):  # ``provider`` is the older name of ``repository``
        fields["repository"] = _val(fields, "provider")
        used.add("provider")
    elif stype == "dawes_roll":
        held = (_val(fields, "nara_publication"), _val(fields, "repository"))
        fields["repository"] = "; ".join(h for h in held if h)
        used |= {"nara_publication", "record_type"}

    required = dict(_REQUIRED_FIELDS[stype])
    online = any(_val(fields, k) for k in (*_ONLINE_FIELDS, "memorial_id"))
    if online:
        required |= _ONLINE_FIELDS
    elif stype == "cemetery":
        required |= _MARKER_READ
    dawes_record = (_val(fields, "record_type") or "final roll").lower()
    if stype == "dawes_roll":
        if dawes_record not in _DAWES_RECORDS:
            # The value the caller sent is left out: listing what is supported says all this needs to.
            raise ValueError(f"Unsupported record_type. Supported: {', '.join(_DAWES_RECORDS)}")
        if dawes_record != "final roll":  # refused and doubtful applicants never got a roll number
            del required["roll_number"]

    def get(key: str) -> str:
        used.add(key)
        return _val(fields, key) or required.get(key, "")

    if stype == "census":
        census = f"{get('year')} {get('country')} census"
        schedule = get("schedule") or ("population schedule" if get("country").lower() in _US_NAMES else "")
        ed = get("enumeration_district")
        house = get("household") + ("" if get("household").lower().endswith("household") else " household")
        where = (get("page_or_sheet"), get("dwelling_family"), house)
        area = (get("county"), get("state"))
        note = _commas(census, *area, schedule, get("township"), f"enumeration district (ED) {ed}" if ed else "", *where)
        short = _commas(census, *area, get("township"), f"ED {ed}" if ed else "", *where)
        listed = [get("state"), get("county"), _commas(census, schedule)]

    elif stype == "vital":
        record, number = get("record_type"), get("certificate_number")
        kind = record
        if record.lower() in _VITAL_EVENTS:
            kind += " certificate" if number else " record"
        note = short = _commas(get("place"), f"{kind}{f' no. {number}' if number else ''} ({get('date')})", get("subject"))
        listed = [*_largest_first(get("place")), f"{record} records" if record.lower() in _VITAL_EVENTS else record]

    elif stype == "probate":
        short = _commas(get("county_state"), get("court"), get("volume_or_packet"), f"Estate of {get('decedent')}")
        note = _commas(short, get("date"))
        listed = [*_largest_first(get("county_state")), get("court"), "Probate records"]

    elif stype == "land":
        # Keep the patent stub's field names in missing_fields. A certificate number
        # locates an entry file within a land office and cannot stand in for the accession.
        def land_field(key: str, patent_key: str) -> str:
            if patent_key in fields and not _val(fields, key):
                placeholder = required.pop(key)
                required[patent_key] = _PATENT_LOCATOR.get(patent_key, placeholder)
                return get(patent_key)
            return get(key)

        kind = land_field("record_type", "document_type")
        date = land_field("date", "issue_date")
        number = land_field("book_page_or_patent_no", "accession_number")
        if "accession_number" in required:
            number = f"accession no. {number}"
        office, certificate, authority = get("land_office"), get("certificate_number"), get("authority")
        parties = " to ".join(p for p in (get("grantor_or_patentee"), get("grantee")) if p)
        short = _commas(get("county_state"), kind, number, parties)
        note = _commas(
            short,
            date,
            f"land office {office}" if office else "",
            f"certificate no. {certificate}" if certificate else "",
            get("legal_land_description"),
            f"authority {authority}" if authority else "",
        )
        listed = [*_largest_first(get("county_state")), f"{kind} records"]

    elif stype == "military":
        record, number = get("record_type"), get("file_number")
        note = short = _commas(
            record[:1].upper() + record[1:],
            get("soldier"),
            get("conflict_or_unit"),
            f"file {number}" if number else "",
        )
        listed = []

    elif stype == "dawes_roll":
        roll, title = get("roll_number"), get("series") or _DAWES_RECORDS[dawes_record]
        fields["series"] = ""  # already in the title
        entry = _commas(
            f"{get('nation')} {get('roll_category')}",
            f"roll no. {roll}" if roll else "",
            f"census card no. {get('census_card')}",
            get("enrollee"),
        )
        note = _commas("Commission to the Five Civilized Tribes (Dawes Commission)", title, entry)
        short = _commas(f"Dawes {dawes_record}", entry)
        listed = ["Commission to the Five Civilized Tribes", title, get("nation")]

    elif stype == "newspaper":
        article, issue = f'"{get("article_title")}"', (get("date"), get("page_column"))
        note = _commas(article, f"{get('newspaper')} ({get('city_state')})", *issue)
        short = _commas(article, get("newspaper"), *issue)
        listed = [*_largest_first(get("city_state")), get("newspaper"), get("date")]

    elif stype == "cemetery":
        cemetery, dates = f"{get('cemetery')} ({get('place')})", get("marker_dates")
        short = _commas(cemetery, f"{get('deceased')} marker")
        note = _commas(short + (f" ({dates})" if dates else ""), get("observed"))
        listed = [cemetery, "Grave markers"]

    elif stype == "church":
        church = f"{get('church_name')} ({get('place')})"
        register = f'"{get("register_title")}"' if get("register_title") else ""
        note = short = _commas(church, register, get("page_or_entry"), f"{get('subject')} {get('event_type')} ({get('date')})")
        listed = [church, register or "Church registers"]

    else:  # online_database
        title = f'"{get("database_title")}"'
        note = title
        short = _commas(title, get("website"), get("entry_detail"))
        listed = [title, "Database"]

    # --- Where the record was used, and what the website cites ---
    url, access_date = get("url"), get("access_date")
    seen = " : ".join(p for p in (url, f"accessed {access_date}" if access_date else "") if p)
    site = f"{get('website')} ({seen})" if seen else get("website")
    year = re.findall(r"\d{4}", access_date)[-1:]
    listed_site = (get("website"), " : ".join([url, *year]) if url else "")
    kept_at = () if stype == "online_database" else ("series", "record_group", "repository")
    holder = [p for p in map(get, kept_at) if p]
    if stype == "online_database":
        origin = get("original_source")
        footnote = _layers(_commas(note, "database", site, get("entry_detail")), f"citing {origin}" if origin else "")
        bibliography = _entries(*listed, *listed_site)
    elif online:
        memorial = get("memorial_id")
        image = _commas("digital image", site, f"memorial {memorial}" if memorial else "")
        footnote = _layers(note, image, f"citing {'; '.join(holder)}" if holder else "")
        bibliography = _entries(*listed, *holder, "Digital images", *listed_site)
    else:
        footnote = _layers(note, *holder)
        bibliography = _entries(*listed, *holder)

    return {
        "source_type": stype,
        "footnote": footnote,
        "short_note": _layers(short),
        "bibliography": bibliography,
        "missing_fields": [k for k in required if not _val(fields, k)],
        "unused_fields": [k for k in given if k not in used],
    }
