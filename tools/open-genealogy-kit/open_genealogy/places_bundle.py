"""Offline, lossless place records and a privacy-filtered RFC 7946 projection.

The ledger keeps identity evidence, GIS metadata and the canonical record
separate. Only the last two can leave the exporter. See docs/PLACES-BUNDLE.md.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from copy import deepcopy
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeGuard

from .gedcom import parse_genealogy_date
from .privacy import _fold_text, _LivingNameScrubber, _name_parts, _plain_reading, is_likely_living

SCHEMA = "open-genealogy-kit.places/1"
PLACE_TYPES = frozenset({"allotment", "deed", "residence", "workplace", "church", "cemetery"})
PRECISIONS = frozenset(
    {
        "exact_parcel",
        "aliquot_parcel",
        "street_address",
        "village_house",
        "townland",
        "parish",
        "section",
        "township",
        "municipality",
        "county",
        "region",
        "approximate",
        "unknown",
        "building",
        "neighborhood",
    }
)
REVIEW_STATES = frozenset({"unreviewed", "verified", "disputed"})
_SOURCE_FIELDS = ("title", "locator", "url", "retrieved_at", "sha256")
_FIELDS = {
    "record_id",
    "person_ids",
    "record",
    "plss",
    "place_type",
    "precision",
    "raw_description",
    "date_text",
    "source",
    "review_state",
    "geometry",
    "geometry_origin",
}
_ID = re.compile(r"[A-Za-z0-9_@-]+")
_FILES = {"records.json": "records", "places.geojson": "places", "redaction_report.json": "redaction_report"}
_ASSERTIONS = {"death", "burial", "cremation", "deceased", "is_deceased"}
_VETOES = {"living", "is_living", "redacted", "private"}
_EVIDENCE = {"name", "alt_names", "restriction", "birth_year", "death_year", "seen_alive"} | _ASSERTIONS | _VETOES
_MAX_LEDGER_BYTES = 50 * 1024 * 1024
_PRECISE = ("exact_parcel", "aliquot_parcel", "street_address", "village_house", "building")


def _text(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _year(value: Any, latest: int) -> TypeGuard[int]:
    return type(value) is int and 1000 <= value <= latest


def _may_show(person: Any, reference_year: int, seen_alive: int, *, unknown_life_date: bool = False) -> bool:
    """Only pass well-formed evidence to the kit's 110-year rule.

    A text such as 'unknown' in a death field is not an assertion of death.
    Unknown fields may be restrictions or contrary evidence. Fail closed.
    """
    if not isinstance(person, dict) or person.keys() - _EVIDENCE:
        return False
    if any(person.get(key, False) is not False for key in _VETOES):
        return False
    if any(person[key] is not True for key in _ASSERTIONS & person.keys()):
        return False
    if not isinstance(person.get("restriction", ""), str) or not isinstance(person.get("name", ""), str):
        return False
    aliases = person.get("alt_names", [])
    if not isinstance(aliases, list) or not all(map(_text, aliases)):
        return False
    for key in ("birth_year", "death_year", "seen_alive"):
        if person.get(key) is not None and not _year(person[key], reference_year):
            return False
    seen_alive = max(seen_alive, person.get("seen_alive") or 0)
    if seen_alive > reference_year:
        return False
    if person.get("death_year") and max(seen_alive, person.get("birth_year") or 0) > person["death_year"]:
        return False
    if unknown_life_date and not (person.get("death_year") or (_ASSERTIONS & person.keys())):
        return False
    return not is_likely_living(person, reference_year=reference_year, seen_alive=seen_alive)


def _life_year(entry: dict[str, Any], reference_year: int) -> tuple[int, bool]:
    """A dated residence or job can contradict a death for *all* of a person's records.

    Returns ``(seen_alive_year, has_unparseable_yearless_date)``. When a
    residence or workplace has a ``date_text`` that does not parse, take the
    largest four-digit year (>= 1000) found in the text so a future year still
    trips ``_may_show()``'s ``seen_alive > reference_year`` fail-closed check;
    if there is none, fail closed as unknown unless death is documented.
    """
    text = entry.get("date_text")
    if entry.get("place_type") not in ("residence", "workplace") or not _text(text):
        return 0, False
    parsed = parse_genealogy_date(text)
    if parsed["valid"]:
        if parsed["qualifier"] == "before":
            return 0, False
        return max(parsed["gregorian_start_year"] or 0, parsed["gregorian_end_year"] or 0), False
    try:
        return date.fromisoformat(text).year, False
    except ValueError:
        pass
    years = [int(y) for y in re.findall(r"(?<!\d)(\d{4})(?!\d)", text) if int(y) >= 1000]
    if years:
        return max(years), False
    return 0, True


def _strings(value: Any) -> Iterator[str]:
    """Inspect even nested survey fields and keys. JSON must round-trip without coercion."""
    if isinstance(value, dict):
        for key, part in value.items():
            if not isinstance(key, str):
                raise ValueError("Record keys must be strings")
            yield key
            yield from _strings(part)
    elif isinstance(value, list):
        for part in value:
            yield from _strings(part)
    elif isinstance(value, str):
        yield value
    elif value is not None and type(value) not in (int, bool) and not (type(value) is float and math.isfinite(value)):
        raise ValueError("Expected a lossless JSON value with finite numbers")


def _canonical(entry: dict[str, Any]) -> dict[str, Any]:
    if ("record" in entry) == ("plss" in entry):
        raise ValueError("Provide exactly one canonical record or plss object")
    record = entry["record"] if "record" in entry else entry["plss"]
    to_dict = getattr(record, "to_dict", None)
    if callable(to_dict):
        record = to_dict()
    if not isinstance(record, dict) or not record:
        raise ValueError("Expected a nonempty canonical record")
    return deepcopy(record)


def _source(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() - set(_SOURCE_FIELDS):
        raise ValueError("Expected source with title, locator and optional url, retrieved_at, sha256")
    source = {key: value.get(key) for key in _SOURCE_FIELDS}
    if not _text(source["title"]) or not _text(source["locator"]):
        raise ValueError("Source title and locator are required")
    if any(field is not None and not _text(field) for field in source.values()):
        raise ValueError("Invalid source text")
    if source["sha256"] is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", source["sha256"]):
        raise ValueError("Expected a 64-digit hexadecimal source sha256")
    return source


def _coordinates(kind: str, coords: Any) -> None:
    """Validate the two-dimensional WGS84 subset. Never guess an axis order or reproject."""
    if not isinstance(coords, list) or not coords:
        raise ValueError("Expected a nonempty GeoJSON coordinate array")
    if kind == "Point":
        if len(coords) != 2 or any(type(number) not in (int, float) for number in coords):
            raise ValueError("Expected [longitude, latitude]")
        if not (-180 <= coords[0] <= 180 and -90 <= coords[1] <= 90):
            raise ValueError("Coordinates outside WGS84 longitude/latitude bounds")
        return
    if kind == "Polygon":
        for index, ring in enumerate(coords):
            _coordinates("LineString", ring)
            if len(ring) < 4 or ring[0] != ring[-1]:
                raise ValueError("Polygon rings must be closed with at least four positions")
            # Translate before summing to retain precision for small survey parcels.
            x, y = ring[0]
            area = math.fsum((a[0] - x) * (b[1] - y) - (b[0] - x) * (a[1] - y) for a, b in zip(ring, ring[1:], strict=False))
            if not area or (area > 0) != (index == 0):
                raise ValueError("Expected counterclockwise exterior and clockwise interior rings")
        return
    if kind == "LineString" and len(coords) < 2:
        raise ValueError("LineString needs at least two positions")
    parts = {"LineString": "Point", "MultiPoint": "Point", "MultiLineString": "LineString", "MultiPolygon": "Polygon"}
    if kind not in parts:
        raise ValueError("Unsupported GeoJSON geometry type")
    for part in coords:
        _coordinates(parts[kind], part)


def _check_geometry(geometry: Any) -> None:
    if not isinstance(geometry, dict) or not _text(geometry.get("type")):
        raise ValueError("Expected a GeoJSON geometry")
    if geometry["type"] == "GeometryCollection":
        parts = geometry.get("geometries")
        if geometry.keys() != {"type", "geometries"} or not isinstance(parts, list) or not parts:
            raise ValueError("Expected a nonempty GeometryCollection")
        for part in parts:
            _check_geometry(part)
    else:
        if geometry.keys() != {"type", "coordinates"}:
            raise ValueError("Supply only type and coordinates in WGS84")
        _coordinates(geometry["type"], geometry["coordinates"])


def _feature(entry: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    if entry.keys() - _FIELDS:
        raise ValueError("Unknown field in place entry")
    props: dict[str, Any] = {"schema": SCHEMA, "record_id": entry["record_id"]}
    for key, choices in (("place_type", PLACE_TYPES), ("precision", PRECISIONS), ("review_state", REVIEW_STATES)):
        value = entry.get(key, "unreviewed" if key == "review_state" else None)
        if not isinstance(value, str) or value not in choices:
            raise ValueError(f"Invalid or missing {key}")
        props[key] = value
    props["source"] = _source(entry.get("source"))
    props["date_text"] = entry.get("date_text")
    if props["date_text"] is not None and not _text(props["date_text"]):
        raise ValueError("Expected date_text to be text or null")

    # A verified place claim alone says nothing about the provenance of coordinates.
    geometry = entry.get("geometry")
    origin = entry.get("geometry_origin")
    if (
        geometry is not None
        and props["review_state"] == "verified"
        and isinstance(origin, dict)
        and origin.get("official") is True
        and origin.get("verified") is True
        and _text(origin.get("authority"))
        and _text(origin.get("locator"))
    ):
        if origin.keys() != {"official", "verified", "authority", "locator"}:
            raise ValueError("Unexpected geometry_origin fields")
        if record.get("geometry") is not None and record["geometry"] != geometry:
            raise ValueError("Canonical geometry conflicts with the ledger")
        if record.get("geometry_origin") is not None and record["geometry_origin"] != origin:
            raise ValueError("Canonical geometry_origin conflicts with the ledger")
        _check_geometry(geometry)
    else:
        geometry = origin = None
    props["geometry_origin"] = deepcopy(origin)
    description = entry.get("raw_description")
    has_plss = "plss" in entry or (isinstance(record.get("plss"), dict) and bool(record["plss"]))
    if not _text(description) and (description is not None or (geometry is None and not has_plss)):
        raise ValueError("A raw_description is required without PLSS or verified geometry")
    props["raw_description"] = description
    for key in ("record_id", "place_type", "precision", "review_state", "raw_description", "date_text"):
        if key in record and record[key] != props[key]:
            raise ValueError(f"Canonical {key} conflicts with the ledger")
    if isinstance(record.get("source"), dict):
        for key in _SOURCE_FIELDS:
            if key in record["source"] and record["source"][key] != props["source"][key]:
                raise ValueError("Canonical source conflicts with the ledger")
    return {"type": "Feature", "id": entry["record_id"], "properties": props, "geometry": deepcopy(geometry)}


def _subjects(entry: dict[str, Any]) -> list[str]:
    ids = entry.get("person_ids")
    return ids if isinstance(ids, list) and all(map(_identifier, ids)) else []


def _names(person: Any) -> Iterator[str]:
    if isinstance(person, dict):
        if _text(person.get("name")):
            yield person["name"]
        aliases = person.get("alt_names")
        if isinstance(aliases, list):
            yield from (name for name in aliases if _text(name))


def _private_links(value: Any, subjects: set[str]) -> bool:
    """A nested party cannot introduce a new person outside the privacy check."""
    if isinstance(value, list):
        return any(_private_links(child, subjects) for child in value)
    if not isinstance(value, dict):
        return False
    if "person_id" in value and (not _identifier(value["person_id"]) or value["person_id"] not in subjects):
        return True
    if "person_ids" in value:
        listed = _subjects(value)
        if not listed or not subjects.issuperset(listed):
            return True
    if any(value.get(key, False) is not False for key in _VETOES) or value.get("restriction"):
        return True
    if any(value.get(key, True) is not True for key in ("deceased", "is_deceased")):
        return True
    return any(_private_links(child, subjects) for child in value.values())


def _place_words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _fold_text(text))


def build_places_bundle(ledger: dict[str, Any]) -> dict[str, Any]:  # noqa: C901 - Validate privacy, geometry and canonical parity in one pass.
    """Return canonical records keyed by ID, a FeatureCollection and anonymous counts.

    Subject IDs refer to private evidence in individuals. Never serialize a
    held subject's record, even to construct a temporary file or an error.
    """
    if not isinstance(ledger, dict) or ledger.keys() - {"reference_year", "individuals", "records"}:
        raise ValueError("Expected a places ledger with reference_year, individuals and records")
    year = ledger.get("reference_year")
    if not _year(year, date.today().year):
        raise ValueError("A four-digit reference_year no later than this year is required")
    people = ledger.get("individuals", {})
    entries = ledger.get("records")
    if not isinstance(people, dict) or not all(map(_identifier, people)):
        raise ValueError("Expected individuals keyed by person ID")
    if not isinstance(entries, list):
        raise ValueError("Expected a records array")

    # Check identity and contrary evidence across the whole ledger before exporting any row.
    by_id: dict[str, dict[str, Any]] = {}
    seen_alive: dict[str, int] = defaultdict(int)
    unknown_life_dates: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not _identifier(entry.get("record_id")):
            raise ValueError("Each place needs a stable record_id")
        rid = entry["record_id"]
        if rid in by_id:
            raise ValueError("Duplicate record_id")
        by_id[rid] = entry
        when, unknown_life = _life_year(entry, year)
        for pid in _subjects(entry):
            seen_alive[pid] = max(seen_alive[pid], when)
            if unknown_life:
                unknown_life_dates.add(pid)
    visible = {
        pid
        for pid, person in people.items()
        if _may_show(person, year, seen_alive[pid], unknown_life_date=pid in unknown_life_dates)
    }
    hidden = (people.keys() | seen_alive.keys()) - visible
    scrubber = _LivingNameScrubber(_name_parts(n) for pid in hidden for n in _names(people.get(pid)))

    withheld = {}
    private_places: dict[str, set[str]] = defaultdict(set)
    for rid, entry in by_id.items():
        subjects = _subjects(entry)
        if subjects and visible.issuperset(subjects):
            continue
        withheld[rid] = "living_or_unknown" if subjects else "missing_subject"
        # Protect copied addresses and exact descriptions even in another record's
        # notes. A shared county name alone does not identify a household.
        description = entry.get("raw_description")
        if entry.get("precision") in _PRECISE and _text(description):
            words = _place_words(_plain_reading(description))
            if words:
                private_places[words[0]].add(" " + " ".join(words) + " ")

    candidates = {}
    private_ids = {pid.lower() for pid in hidden}
    record_ids = {rid.lower() for rid in by_id}
    references: dict[str, set[str]] = defaultdict(set)

    @lru_cache(maxsize=512)
    def links(text: str) -> set[str] | None:
        # Keys, places and citation fields repeat across many records. Keep this cache local.
        text.encode("utf-8")  # JSON may contain an escaped, unpaired surrogate.
        plain = _plain_reading(text)
        tokens = _ID.findall(plain.lower())
        if not private_ids.isdisjoint(tokens) or scrubber.scrub(text) != text:
            return None
        if private_places:
            words = _place_words(plain)
            phrase = " " + " ".join(words) + " "
            if any(place in phrase for word in set(words) for place in private_places.get(word, ())):
                return None
        return record_ids.intersection(tokens)

    for rid, entry in by_id.items():
        if rid in withheld:
            continue
        record = _canonical(entry)
        if _private_links(record, set(entry["person_ids"])):
            withheld[rid] = "private_reference"
            continue
        feature = _feature(entry, record)
        # Inspect the whole canonical record, including keys, and all exported free text.
        # Fixed GeoJSON fields cannot link people (e.g. the "1" in the schema version).
        props = feature["properties"]
        fields = [
            record,
            rid,
            props["raw_description"],
            props["date_text"],
            *props["source"].values(),
            *(props["geometry_origin"] or {}).values(),
        ]
        for text in _strings(fields):
            targets = links(text)
            if targets is None:
                withheld[rid] = "private_reference"
                break
            for token in targets:
                references[token].add(rid)
        else:
            candidates[rid] = (record, feature)

    # Follow reverse links once so chains of references cannot reveal a held ID.
    pending = list(withheld)
    while pending:
        for rid in references.pop(pending.pop().lower(), set()):
            if rid not in withheld:
                withheld[rid] = "private_reference"
                pending.append(rid)
    ids = sorted(candidates.keys() - withheld.keys())
    reasons = Counter(withheld.values())

    return {
        "records": {rid: candidates[rid][0] for rid in ids},
        "places": {"type": "FeatureCollection", "features": [candidates[rid][1] for rid in ids]},
        "redaction_report": {
            "exported_count": len(ids),
            "held_back_count": reasons.total(),
            "reasons": dict(sorted(reasons.items())),
        },
    }


def _local_path(value: str | Path) -> Path:
    # In particular, Windows may contact a server just to check whether a UNC path exists.
    path = Path(value)
    if os.path.normpath(path).replace("\\", "/").startswith(("//", "/??/")):
        raise ValueError("Use a local path for the ledger and bundle")
    return path


def _read_ledger(path: Path, output: Path) -> dict[str, Any]:
    """Reject ambiguous evidence, including duplicate JSON keys at any depth."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON key in ledger")
        return obj

    def finite(token: str) -> float:
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("Non-finite number in ledger")
        return number

    if not path.is_file():
        raise ValueError("Expected a local places ledger file")
    if path.resolve().is_relative_to(output.resolve()):
        raise ValueError("Choose an --output directory separate from the input ledger")
    with path.open("rb") as stream:
        data = stream.read(_MAX_LEDGER_BYTES + 1)
    if len(data) > _MAX_LEDGER_BYTES:
        raise ValueError("Places ledger exceeds 50 MiB")
    ledger = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=finite, parse_float=finite)
    if not isinstance(ledger, dict):
        raise ValueError("Expected a JSON ledger object")
    return ledger


def _check_output(directory: Path, force: bool) -> bool:
    """Only a dedicated bundle directory can be replaced. Never follow an output link."""
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return False
    if not force:
        raise FileExistsError("Output already exists. Use --force to replace a places bundle")
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Output must be a regular directory")
    for path in directory.iterdir():
        if path.name not in _FILES or not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Refusing to replace unrelated files or links in the output directory")
    return True


def _publish(bundle: dict[str, Any], directory: Path, force: bool) -> None:
    if not directory.name or directory.name == "..":
        raise ValueError("Choose a dedicated output directory")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".places-", dir=directory.parent) as scratch:
        staged = Path(scratch) / "ready"
        staged.mkdir(mode=0o700)
        for name, key in _FILES.items():
            with (staged / name).open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(bundle[key], stream, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())

        # Serialise publishers across the two renames needed to replace a nonempty
        # directory. Keep the backup outside scratch in case rollback itself fails.
        lock = directory.with_name(f".{directory.name}.places-lock")
        lock.mkdir(mode=0o700)
        try:
            previous = Path(scratch + ".previous")
            replace = _check_output(directory, force)
            if replace:
                directory.rename(previous)
            try:
                staged.rename(directory)
            except BaseException:
                if replace:
                    previous.rename(directory)
                raise
            if replace:
                for old in previous.iterdir():
                    if old.name in _FILES:
                        old.unlink()
                previous.rmdir()
        finally:
            lock.rmdir()


def export_places_bundle(
    ledger: dict[str, Any] | str | Path, output_dir: str | Path, *, force: bool = False, strict: bool = False
) -> dict[str, Any]:
    """Write three files together and return counts only. Strict refuses any held records."""
    if type(force) is not bool or type(strict) is not bool:
        raise ValueError("force and strict must be booleans")
    directory = _local_path(output_dir)
    if isinstance(ledger, (str, Path)):
        ledger = _read_ledger(_local_path(ledger), directory)
    bundle = build_places_bundle(ledger)
    report = bundle["redaction_report"]
    if strict and report["held_back_count"]:
        return {"ok": False, "written": False, **report, "exported_count": 0}
    _publish(bundle, directory, force)
    return {"ok": True, "written": True, **report}
