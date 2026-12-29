"""Offline U.S. patent searches and leads to the records behind and after a patent."""

from __future__ import annotations

import re
from datetime import date
from typing import Any
from urllib.parse import quote, quote_plus, urlencode, urlsplit

from .archives import MAX_QUERY_CHARS, _archive_map
from .citations import format_citation

# The states and DC offered by GLO Advanced Search. Coverage varies by record type.
_STATES = frozenset(
    {
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
    }
)
_NATIONS = ("Cherokee", "Chickasaw", "Choctaw", "Creek", "Seminole")

_VALID_SECTION = r"(?:0?[1-9]|[12][0-9]|3[0-6])"
_NOT_ALIQUOT_OR_UNIT = r"(?!\s*(?:/\s*(?:2|4)\b|acres?\b|ac\b|chains?\b|ch\b|rods?\b|poles?\b|links?\b|feet\b|ft\b|miles?\b))"
_PLSS_PART = re.compile(
    rf"\b(?:T(?:ownship|wp)?\.?\s*(?P<township>[0-9]{{1,4}}\s*(?:N(?:orth)?|S(?:outh)?))"
    rf"|R(?:ange|ge)?\.?\s*(?P<range>[0-9]{{1,4}}\s*(?:E(?:ast)?|W(?:est)?))"
    rf"|(?P<sec_label>Sec(?:tion)?s?\.?|(?<!\bU\.)(?<!\bU\.\s)S\.?)\s*(?P<section>{_VALID_SECTION})\b{_NOT_ALIQUOT_OR_UNIT})",
    re.IGNORECASE | re.ASCII,
)
_MORE_SECTIONS = re.compile(
    rf"(?:\s*(?:[-–—/+&,;.]\s*(?:and\s+)?|\s+(?:(?:and|or|to|thru|through)\s+)?){_VALID_SECTION}\b{_NOT_ALIQUOT_OR_UNIT}"
    rf"|(?:\s*(?:,|&|\band\b|\bor\b)\s*(?:the\s+)?(?:[NSEW]{{1,2}}\s+1/[24]\s+)?|\s+)of\s+{_VALID_SECTION}\b{_NOT_ALIQUOT_OR_UNIT})",
    re.IGNORECASE | re.ASCII,
)


def _legal_land_description(value: str, notes: list[str]) -> dict[str, Any] | None:
    """Keep the first explicit description on a PROP or RESI. Never interpret a street address."""
    for index, raw in enumerate((value, *notes)):
        if re.match(r"metes[ -]and[ -]bounds\s*:\s*\S", raw, re.IGNORECASE):
            return {"system": "metes_and_bounds", "raw": raw}
        labelled = re.match(r"PLSS\s*:\s*\S", raw, re.IGNORECASE)
        if index and not labelled:  # ordinary notes may refer to other people's land
            continue
        parts: dict[str, Any] = {}
        ambiguous = False
        for match in _PLSS_PART.finditer(raw):
            key = match.lastgroup or ""
            if key == "section":
                label = match["sec_label"].lower()
                if not label.startswith("sec"):
                    tail = raw[match.end() :]
                    before_t = re.match(r"\s+T(?:ownship|wp)?\.?\s*[0-9]{1,4}\s*[NS]\b", tail, re.IGNORECASE | re.ASCII)
                    at_boundary = re.match(r"\s*(?:$|;)", tail)
                    after_tr_comma = "township" in parts and "range" in parts and re.match(r"\s*,", tail)
                    if not (before_t or at_boundary or after_tr_comma):
                        continue
                if key in parts:
                    ambiguous = True
                if label.startswith(("secs", "sections")) or _MORE_SECTIONS.match(raw, match.end()):
                    ambiguous = True
                parts[key] = int(match[key])
            else:
                if key in parts:
                    ambiguous = True
                number, direction = re.split(r"\s*(?=[A-Za-z])", match[key], maxsplit=1)
                parts[key] = number + direction[0].upper()
        if labelled or len(parts) == 3:
            if ambiguous:  # multiple parcels or conflicting readings: keep only the transcription
                parts.clear()
            return {"system": "PLSS", "raw": raw, **parts}
    return None


def _text(value: str, field: str) -> str:
    if not isinstance(value, str) or len(value) > MAX_QUERY_CHARS or not value.isprintable():
        raise ValueError(f"{field} must be text of at most {MAX_QUERY_CHARS} printable characters")
    return value.strip()


def _plss(value: str, field: str, directions: str) -> str:
    """Accept whole numbers with direction or preserve a GLO code, including its fraction digit."""
    text = _text(value, field).upper()
    if not text:
        return ""
    match = re.fullmatch(rf"{field[0].upper()}? *([0-9]{{1,4}}) *([{directions}])", text)
    if not match or not int(match[1]):
        raise ValueError(f"{field} needs a number and direction, e.g. 3{directions[0]} or 0030{directions[0]}")
    number = match[1] if len(match[1]) == 4 else match[1].zfill(3) + "0"
    return number + match[2]


def _date_bound(value: str, field: str) -> date | None:
    text = _text(value, field)
    if not text:
        return None
    if re.fullmatch("[0-9]{4}", text):
        text += "-01-01" if field == "date_from" else "-12-31"
    if re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    raise ValueError(f"{field} must be a year or a valid YYYY-MM-DD date")


def _checked_url(entry: dict[str, Any], url: str) -> str:
    """Only hand out links on the catalogue entry's own hosts. No DNS or network I/O."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in entry["allowed_hosts"]:
        raise ValueError(f"Unexpected link host for {entry['id']}")
    return url


def _link(entry: dict[str, Any], url: str, uses: list[str] | None = None, *, name: str = "") -> dict[str, Any]:
    return {
        "archive_id": entry["id"],
        "name": name or entry["name"],
        "region": entry["region"],
        "url": _checked_url(entry, url),
        "uses": uses or [],
    }


def _county_deeds(entry: dict[str, Any]) -> dict[str, Any]:
    link = _link(entry, entry["search_url_template"])
    if entry.get("docs_url") and entry["docs_url"] != link["url"]:
        link["guide_url"] = _checked_url(entry, entry["docs_url"])
    return {**link, "county": entry["county"], "guidance": entry["license_tos"]}


def _patents(glo: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    # GLO's Advanced Search form (2026-12-29) puts a URL-encoded search route
    # inside searchTerm. Each layer needs its own encoding, including spaces.
    params = {"q": "*", "s-name": " ".join(filter(None, (query.get("given_name"), query["surname"])))}
    for key, param in (("date_from", "fromdate"), ("date_to", "todate")):
        if query.get(key):
            year, month, day = query[key].split("-")
            params[param] = f"{month}/{day}/{year}"
    for key in ("meridian", "township", "range", "section"):
        if query.get(key):
            params[key + "s"] = str(query[key]).zfill(2)
    params["documenttype"] = "Patent"
    if query.get("state"):
        params["geostatecodes"] = query["state"]
    if query.get("county"):
        params["counties"] = query["county"]
    params.update(page="1", pageSize="25")
    route = "/search?" + urlencode(params, quote_via=quote, safe="*")
    outer = urlencode({"searchTerm": route}, quote_via=quote, safe="*")
    url = urlsplit(glo["search_url_template"])._replace(query=outer, fragment="").geturl()
    return _link(glo, url, [key for key, value in query.items() if value])


def _allotments(
    catalog: dict[str, dict[str, Any]], surname: str, given_name: str, nation: str, dawes_roll: str
) -> dict[str, Any]:
    """Use the existing Five Tribes identifiers. A roll number is a browse key, not a jacket URL."""
    links = []
    if ohs := catalog.get("oklahoma_historical_society_dawes"):
        url = ohs["search_url_template"].format(surname=quote_plus(surname), given_name=quote_plus(given_name))
        uses = ["surname"] + (["given_name"] if given_name else [])
        if nation:
            url += "&tribe=" + quote_plus(nation)
            uses.append("nation")
        if dawes_roll:
            url += "&rollnum=" + quote_plus(dawes_roll)
            uses.append("dawes_roll")
        links.append(_link(ohs, url, uses))
    if nara := catalog.get("nara_dawes_five_tribes"):
        links.append(_link(nara, nara["homepage"]))
        for key, label in (
            ("land_allotment_jackets_naid", "Applications for Allotment"),
            ("allotment_maps_naid", "Allotment Maps"),
        ):
            naid = nara["join_keys"][key]
            links.append(_link(nara, f"https://catalog.archives.gov/id/{naid}", name=f"{label} (NAID {naid})"))
    if familysearch := catalog.get("familysearch_catalog"):
        links.append(
            _link(
                familysearch,
                familysearch["allotment_jackets_url"],
                name="FamilySearch — Oklahoma, Applications for Allotment, Five Civilized Tribes, 1899–1907",
            )
        )
    return {
        "nation": nation,
        "dawes_roll": dawes_roll,
        "urls": links,
        "guidance": (
            "For Five Tribes research in Indian Territory, verify the nation, roll category and approved "
            "Dawes roll (enrollment) number. Use them to find the land allotment jacket in the FamilySearch "
            "collection. The census card number leads to the enrollment application instead. Rejected applicants "
            "have no allotment jacket. Use the jacket's legal description to check the allotment maps and county deeds."
        ),
    }


def build_land_search_links(  # noqa: C901 - Validate GLO, PLSS and Five Tribes filters and build all manual leads together.
    surname: str,
    given_name: str = "",
    state: str = "",
    county: str = "",
    *,
    township: str = "",
    range: str = "",
    section: int | None = None,
    meridian: str = "",
    date_from: str = "",
    date_to: str = "",
    nation: str = "",
    dawes_roll: str = "",
) -> dict[str, Any]:
    """Plan a manual GLO patent search. Nothing is fetched and no search term is evidence."""
    surname = _text(surname, "surname")
    if not surname:
        raise ValueError("Provide a surname")
    given_name = _text(given_name, "given_name")
    state = _text(state, "state").upper()
    if state and state not in _STATES:
        raise ValueError("state must be a two-letter US state code, e.g. OK")
    county = re.sub(r" +County$", "", _text(county, "county"), flags=re.IGNORECASE)
    township = _plss(township, "township", "NS")
    range = _plss(range, "range", "EW")
    meridian = _text(meridian, "meridian")
    if meridian and not re.fullmatch("[0-9]{2}", meridian):
        raise ValueError("meridian must be a two-digit GLO meridian code")
    if not state and (county or township or range or meridian or section is not None):
        raise ValueError("Choose a state for county or PLSS filters")
    if section is not None:
        if isinstance(section, bool) or not isinstance(section, int) or not 1 <= section <= 36:
            raise ValueError("section must be an integer from 1 to 36")
        if not township or not range:
            raise ValueError("Choose both township and range for a section search")
    start, end = _date_bound(date_from, "date_from"), _date_bound(date_to, "date_to")
    if start and end and end < start:
        raise ValueError("date_to must be on or after date_from")
    nation = _text(nation, "nation").title()
    if nation in ("Muscogee", "Muscogee (Creek)"):
        nation = "Creek"
    if nation and nation not in _NATIONS:
        raise ValueError(f"nation must be one of {', '.join(_NATIONS)}")
    dawes_roll = _text(dawes_roll, "dawes_roll")
    if (nation or dawes_roll) and state and state != "OK":
        raise ValueError("For Dawes allotments in Indian Territory use state OK")

    catalog = {
        key: entry
        for key, entry in _archive_map().items()
        if entry.get("search_url_template")
        and entry.get("automation_prohibited") is False
        and entry.get("automation_decision") in ("allow", "live-only", "manual-only")
    }
    if "us_blm_glo" not in catalog:
        raise ValueError("The archive catalogue does not permit GLO search links")
    deeds = [
        entry
        for entry in catalog.values()
        if "deeds" in entry["categories"]
        and entry.get("county")
        and (not state or entry["region"] == f"US-{state}")
        and (not county or entry["county"].casefold() == county.casefold())
    ]
    # GLO matches the county's case. Preserve unknown spellings such as McClain.
    if county and deeds:
        county = deeds[0]["county"]
    query = {
        "surname": surname,
        "given_name": given_name,
        "state": state,
        "county": county,
        "township": township,
        "range": range,
        "section": section,
        "meridian": meridian,
        "date_from": start.isoformat() if start else "",
        "date_to": end.isoformat() if end else "",
    }
    glo = catalog["us_blm_glo"]
    urls = [_patents(glo, query)]
    if len(urls[0]["uses"]) > 1:
        urls.append(_patents(glo, {"surname": surname}))

    # Send the completed stub unchanged to citation_format or format_citation(**stub).
    stub_fields: dict[str, str] = {
        "grantor_or_patentee": "",
        "county_state": "",
        "accession_number": "",
        "document_type": "",
        "land_office": "",
        "issue_date": "",
        "certificate_number": "",
        "legal_land_description": "",
        "authority": "",
        "repository": "",
        "website": "",
        "url": "",
        "access_date": "",
    }
    stub: dict[str, Any] = {"source_type": "land", "fields": stub_fields}
    result: dict[str, Any] = {
        "query": query,
        "urls": urls,
        "guidance": (
            "Open the links manually. Match the county spelling and capitalization in GLO. "
            "Fill the citation stub only after checking the patent image and its source details. "
            "Check both grantor and grantee indexes in the county of record, "
            "then compare deed descriptions with plat maps and tax lists. County coverage here is selective."
        ),
        "citation_stub": stub,
        "citation_draft": format_citation("land", stub_fields),
        "county_deeds": [_county_deeds(entry) for entry in deeds],
    }
    if nara := catalog.get("nara_land_entry_files"):
        result["land_entry_files"] = {
            **_link(nara, nara["homepage"]),
            "form_url": _checked_url(nara, nara["docs_url"]),
            "guidance": (
                "Request the RG 49 homestead or cash-entry file from NARA online or with NATF Form 84. "
                "Give the patentee, state and legal description. Before July 1908 include the issuing land office, "
                "entry type (authority) and final certificate or entry number (often Document Nr.). For a serial "
                "patent from July 1908 onward give the serial patent number (usually Accession Nr.). "
                "A GLO patent search does not cover cancelled entries."
            ),
        }
    if state == "OK" or nation or dawes_roll:
        result["allotments"] = _allotments(catalog, surname, given_name, nation, dawes_roll)
    return result
