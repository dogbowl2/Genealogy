"""Reconcile edits to the public GEDCOM dictionaries with the original record structures."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from .gedcom import (
    _LIVING_FLAG_TAGS,
    _NEGATIVE_MARKERS,
    _OTHER_EVENT_TAGS,
    _POINTER_RE,
    _VITAL_TAGS,
    GedcomTree,
    _extract_text_with_cont,
    _Node,
    _parse_event,
    _parse_name,
    _read_records,
)

_TABLES = {"INDI": "individuals", "FAM": "families", "SOUR": "sources", "NOTE": "notes", "SNOTE": "notes", "OBJE": "media"}
_EVENTS = {
    "birth": ("BIRT",),
    "christening": ("CHR", "BAPM"),
    "death": ("DEAT",),
    "burial": ("BURI",),
    "cremation": ("CREM",),
    "marriage": ("MARR",),
    "divorce": ("DIV",),
}


def _field(tag: str, value: str = "", *children: _Node) -> _Node:
    return _Node(1, tag, value, children=list(children))


def _set_value(node: _Node, value: str) -> _Node:
    """A changed value replaces its continuations but leaves qualifiers and citations in place."""
    return replace(node, value=value, escaped_at=False, children=[c for c in node.children if c.tag not in ("CONC", "CONT")])


def _set_one(node: _Node, tag: str, value: str, *, first_only: bool = False, last_only: bool = False) -> None:
    """Edit the effective matching field of a detached record.

    By default, edits the last match and removes earlier duplicates (or removes all matches
    when ``value`` is empty). Pass ``first_only=True`` to touch only the first match (primary
    NAME, HUSB, WIFE) or ``last_only=True`` to touch only the last match without deleting
    valid sibling lines (OBJE.FILE, SOUR.REPO, FILE.TITL).
    """
    matches = [i for i, child in enumerate(node.children) if child.tag == tag]
    if not matches:
        if value:
            node.children.append(_field(tag, value))
        return
    if first_only or last_only:
        idx = matches[0] if first_only else matches[-1]
        if value:
            node.children[idx] = _set_value(node.children[idx], value)
        else:
            node.children.pop(idx)
        return
    if not value:
        node.children = [child for child in node.children if child.tag != tag]
        return
    keep = matches[-1]
    node.children = [
        _set_value(child, value) if i == keep else child
        for i, child in enumerate(node.children)
        if child.tag != tag or i == keep
    ]


def _citation(source: dict[str, Any]) -> _Node:
    citation = _field("SOUR", source.get("xref") or source["source_xref"])
    if source.get("page"):
        citation.children.append(_field("PAGE", str(source["page"])))
    data = source.get("data") or {}
    text = data.get("text", source.get("text"))
    if text:
        citation.children.append(_field("DATA", "", _field("TEXT", text)))
    if source.get("quay") is not None:
        citation.children.append(_field("QUAY", str(source["quay"])))
    return citation


def _fill_slots(node: _Node, slots: set[int], wanted: deque[_Node]) -> None:
    """Keep unrelated lines in place when a repeated field grows, shrinks or changes order."""
    children = []
    for i, child in enumerate(node.children):
        if i not in slots:
            children.append(child)
        elif wanted:
            children.append(wanted.popleft())
    node.children = [*children, *wanted]


def _set_many(node: _Node, tags: tuple[str, ...], values: list[Any], *, indirect: set[str] | None = None) -> None:
    """Match by value, including repeated citations. A change in order must move the entire subtree."""
    existing: dict[str, deque[_Node]] = defaultdict(deque)
    slots: set[int] = set()
    for i, child in enumerate(node.children):
        if child.tag in tags:
            slots.add(i)
            existing[_extract_text_with_cont(child)].append(child)
    # Preserve TYPE and other qualifiers on an edited external identifier. Never
    # transplant a description or a citation onto a different pointer.
    unused: deque[_Node] = deque()
    if tags[0] == "EXID":
        retained = set(values)
        unused.extend(c for value, group in existing.items() if value not in retained for c in group)
    wanted: deque[_Node] = deque()
    for value in values:
        if isinstance(value, dict) and tags[0] == "SOUR":
            wanted.append(_citation(value))
        elif existing.get(value):
            wanted.append(existing[value].popleft())
        elif unused:
            wanted.append(_set_value(unused.popleft(), value))
        elif not indirect or value not in indirect:
            wanted.append(_field(tags[0], value))
    _fill_slots(node, slots, wanted)


def _common_fields(node: _Node, old: dict[str, Any], current: dict[str, Any]) -> None:
    """Fields shared by records and events. The parser also counts indirect citations in sources."""
    if current.get("restriction") != old.get("restriction"):
        _set_one(node, "RESN", current.get("restriction") or "")
    if current.get("notes") != old.get("notes"):
        _set_many(node, ("NOTE", "SNOTE"), current.get("notes") or [])
    if current.get("sources") != old.get("sources"):
        direct = {_extract_text_with_cont(c) for c in node.children if c.tag == "SOUR"}
        indirect = set(old.get("sources") or []) - direct
        _set_many(node, ("SOUR",), current.get("sources") or [], indirect=indirect)


def _edit_event(node: _Node, old: dict[str, Any], current: dict[str, Any]) -> _Node:
    event = replace(node, children=node.children.copy())
    if current.get("value") != old.get("value"):
        event = _set_value(event, current.get("value") or "")
    if current.get("date") != old.get("date"):
        _set_one(event, "DATE", current.get("date") or "")
    elif current.get("year") != old.get("year"):
        _set_one(event, "DATE", str(current.get("year") or ""))
    if current.get("place") != old.get("place"):
        _set_one(event, "PLAC", current.get("place") or "")
    _common_fields(event, old, {**old, **current})
    return event


def _event_slots(node: _Node, old: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Locate only the occurrences represented by the public record. Leave other events untouched."""
    slots = {}
    if node.tag == "FAM":
        for key in ("marriage", "divorce"):
            preferred = old.get(key)
            if preferred:
                for i, child in enumerate(node.children):
                    if child.tag == preferred["tag"] and _parse_event(child) == preferred:
                        slots[i] = preferred
                        break
        return dict(sorted(slots.items()))
    events = iter(old.get("events") or [])
    for i, child in enumerate(node.children):
        if child.tag in _LIVING_FLAG_TAGS:
            if child.value.strip().upper() in _NEGATIVE_MARKERS:
                continue
        elif (child.tag not in _VITAL_TAGS and child.tag not in _OTHER_EVENT_TAGS) or (
            child.tag in ("BURI", "CREM") and _extract_text_with_cont(child).upper() in _NEGATIVE_MARKERS
        ):
            continue
        slots[i] = next(events)
    return slots


def _events(node: _Node, old: dict[str, Any], current: dict[str, Any]) -> None:
    slots = _event_slots(node, old)
    previous = list(slots.values())
    events = list(current.get("events") or []) if node.tag == "INDI" else previous.copy()
    for key, tags in _EVENTS.items():
        before, after = old.get(key), current.get(key)
        year = current.get(key + "_year")
        if year != old.get(key + "_year") and after == before:
            after = {**(after or {}), "date": str(year)} if year else None
        if before == after or after in events:
            continue
        # A replacement of the preferred dictionary can leave its old entry in events.
        index = events.index(before) if before and before in events else len(events)
        if before and index < len(events):
            events.pop(index)
        if after:
            tag = after.get("tag") or (before or {}).get("tag", tags[0])
            events.insert(index, {**after, "tag": tag})

    if events == previous:
        return

    # Reserve unchanged occurrences before pairing edits by tag. Removing a census
    # must not attach its vendor fields or citations to the next birth or census.
    def key_for(event: dict[str, Any]) -> tuple[str, ...]:
        return tuple(event.get(k) or "" for k in ("tag", "value", "date", "place"))

    available: dict[tuple[str, ...], deque[int]] = defaultdict(deque)
    for i, event in slots.items():
        available[key_for(event)].append(i)
    matches = [group.popleft() if (group := available.get(key_for(event))) else None for event in events]
    used = set(matches)
    by_tag: dict[str, deque[int]] = defaultdict(deque)
    for i, event in slots.items():
        if i not in used:
            by_tag[event["tag"]].append(i)
    wanted: deque[_Node] = deque()
    for event, match in zip(events, matches, strict=True):
        tag = event["tag"]
        if match is None and by_tag[tag]:
            match = by_tag[tag].popleft()
        if match is None:
            wanted.append(_edit_event(_field(tag), {}, event))
        else:
            raw = node.children[match]
            wanted.append(raw if event == slots[match] else _edit_event(raw, slots[match], event))
    _fill_slots(node, set(slots), wanted)


def _name(node: _Node, old: dict[str, Any], current: dict[str, Any]) -> None:
    name = current.get("name") or ""
    given, surname = current.get("given_name") or "", current.get("surname") or ""
    if name == old.get("name") and given == old.get("given_name") and surname == old.get("surname"):
        return
    if name != old.get("name") and (name or old):
        _, parsed_given, parsed_surname = _parse_name(name, _field("NAME"))
        if not given or given == old.get("given_name"):
            given = parsed_given
        if not surname or surname == old.get("surname"):
            surname = parsed_surname
    if "/" not in name and (name == old.get("name") or not name or name == f"{given} {surname}".strip()):
        name = f"{given} /{surname}/".strip() if surname else given
    _set_one(node, "NAME", name, first_only=True)
    first = next((c for c in node.children if c.tag == "NAME"), None)
    if first and name:
        for tag, value in (("GIVN", given), ("SURN", surname)):
            if any(c.tag == tag for c in first.children):
                _set_one(first, tag, value)


def _alternate_names(node: _Node, old: dict[str, Any], current: dict[str, Any]) -> None:
    """Edit explicit alternate NAMEs without duplicating nicknames or vendor variants as new NAMEs."""
    previous = set(old.get("alt_names") or [])
    names = current.get("alt_names") or []
    removed = previous.difference(names)
    if removed:
        primary = next((c for c in node.children if c.tag == "NAME"), None)
        node.children = [
            c
            for c in node.children
            if c.tag != "NAME" or c is primary or _parse_name(_extract_text_with_cont(c), c)[0] not in removed
        ]
    node.children.extend(_field("NAME", name) for name in names if name not in previous)


def _media(node: _Node, values: list[str]) -> None:
    """The normalized media list flattens inline OBJE.FILE groups and OBJE pointers together."""
    pending = Counter(values)

    def retain(child: _Node) -> bool:
        value = _extract_text_with_cont(child)
        if not pending[value]:
            return False
        pending[value] -= 1
        return True

    children = []
    for child in node.children:
        if child.tag != "OBJE":
            children.append(child)
        elif child.value.strip():
            if retain(child):
                children.append(child)
        else:
            kept = [c for c in child.children if c.tag != "FILE" or retain(c)]
            if len(kept) == len(child.children) or any(c.tag == "FILE" for c in kept):
                children.append(replace(child, children=kept))
    for value in values:
        if pending[value]:
            pending[value] -= 1
            children.append(
                _field("OBJE", value) if _POINTER_RE.fullmatch(value) else _field("OBJE", "", _field("FILE", value))
            )
    node.children = children


def _pedigrees(node: _Node, old: dict[str, Any], current: dict[str, Any]) -> None:
    """A disproven link is a STAT, not a PEDI. Preserve all other link details."""
    previous = old.get("famc_pedi") or {}
    updated = current.get("famc_pedi") or {}
    for i, child in enumerate(node.children):
        if child.tag != "FAMC":
            continue
        ref = child.value.strip()
        value = updated.get(ref)
        if previous.get(ref) == value:
            continue
        link = replace(child, children=child.children.copy())
        if value == "disproven" or previous.get(ref) == "disproven":
            _set_one(link, "STAT", "disproven" if value == "disproven" else "")
        if value != "disproven":
            _set_one(link, "PEDI", value or "")
        node.children[i] = link


def _merge(raw: _Node, old: Any, current: Any) -> _Node:  # noqa: C901 - Merge edits per GEDCOM record tag.
    if raw.tag in ("NOTE", "SNOTE"):
        return _set_value(raw, current)
    record = replace(raw, children=raw.children.copy())
    _common_fields(record, old, current)
    if raw.tag in ("INDI", "FAM"):
        _events(record, old, current)
    fields: dict[str, tuple[str, dict[str, bool]]] = {}
    lists: dict[str, tuple[str, ...]] = {}
    if raw.tag == "INDI":
        _name(record, old, current)
        fields = {"sex": ("SEX", {})}
        lists = {"famc": ("FAMC",), "fams": ("FAMS",), "external_ids": ("EXID", "_EXID")}
        if current.get("alt_names") != old.get("alt_names"):
            _alternate_names(record, old, current)
        if current.get("media") != old.get("media"):
            _media(record, current.get("media") or [])
    elif raw.tag == "FAM":
        fields = {"husband": ("HUSB", {"first_only": True}), "wife": ("WIFE", {"first_only": True})}
        lists = {"children": ("CHIL",)}
    elif raw.tag == "SOUR":
        fields = {
            "title": ("TITL", {}),
            "author": ("AUTH", {}),
            "publication": ("PUBL", {}),
            "repository": ("REPO", {"last_only": True}),
        }
    elif raw.tag == "OBJE":
        fields = {"file": ("FILE", {"last_only": True})}
        if current.get("title") != old.get("title"):
            # Some applications store the title inside the file structure.
            # Edit or remove only the last matching title holder; never delete an earlier FILE's own title.
            title_val = current.get("title") or ""
            target_idx = -1
            for i, child in enumerate(record.children):
                if child.tag == "TITL" or (child.tag == "FILE" and any(c.tag == "TITL" for c in child.children)):
                    target_idx = i
            if target_idx == -1:
                if title_val:
                    record.children.append(_field("TITL", title_val))
            elif record.children[target_idx].tag == "TITL":
                _set_one(record, "TITL", title_val)
            else:
                updated = replace(record.children[target_idx], children=record.children[target_idx].children.copy())
                _set_one(updated, "TITL", title_val, last_only=True)
                record.children[target_idx] = updated
    for key, (tag, opts) in fields.items():
        if current.get(key) != old.get(key):
            _set_one(record, tag, current.get(key) or "", **opts)
    for key, tags in lists.items():
        if current.get(key) != old.get(key):
            _set_many(record, tags, current.get(key) or [])
    if raw.tag == "INDI" and current.get("famc_pedi") != old.get("famc_pedi"):
        _pedigrees(record, old, current)
    return record


def _names(person: dict[str, Any]) -> set[str]:
    """All names that may still appear in another record after an edit."""
    return {person.get("name") or "", *(person.get("alt_names") or [])} - {""}


def _records(tree: GedcomTree, withheld_names: dict[str, set[str]] | None = None) -> Iterator[_Node]:  # noqa: C901 - Project raw records with edit reconciliation.
    """Read one original projection at a time so edits require no second permanent copy of the tree."""
    known: set[str] = set()
    for name in set(_TABLES.values()):
        keys = getattr(tree, name).keys()
        if not known.isdisjoint(keys) or "" in keys:
            raise ValueError("An empty or duplicate GEDCOM identifier cannot be exported.")
        known.update(keys)
    seen: set[str] = set()
    for raw in tree.raw_nodes:
        if raw.tag in ("HEAD", "TRLR") or not raw.tag or raw.level:
            continue
        if raw.xref:
            if raw.xref in seen:
                raise ValueError("Duplicate GEDCOM record identifier. Resolve ambiguous references before exporting.")
            seen.add(raw.xref)
        table = _TABLES.get(raw.tag)
        if not table and raw.xref in known:
            raise ValueError("Duplicate GEDCOM record identifier. Resolve ambiguous references before exporting.")
        if not table or not raw.xref:
            yield raw
            continue
        records = getattr(tree, table)
        if raw.xref not in records and (raw.tag != "INDI" or withheld_names is None):
            continue  # a deleted record
        baseline = GedcomTree(version=tree.version)
        _read_records(baseline, [raw])
        old = getattr(baseline, table)[raw.xref]
        if withheld_names is not None and raw.tag == "INDI":
            for name in _names(old) - _names(records.get(raw.xref, {})):
                withheld_names.setdefault(name, set()).add(raw.xref)
        if raw.xref not in records:
            continue
        current = records[raw.xref]
        yield raw if old == current else _merge(raw, old, current)

    for tag, table in _TABLES.items():
        if tag == "SNOTE":
            continue  # both shared-note spellings use the same table
        for xref, current in getattr(tree, table).items():
            if xref not in seen:
                yield _merge(_Node(0, tag, xref=xref), {}, current)
