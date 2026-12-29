"""Compile a workspace delta without writing. Only reviewed, typed changes can be applied."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ._workspace_research import _json, citation_values, entity, grade, references, required
from .epistemic import RESEARCH_STAGES, _refuse_unknown_fields, _would_create_parent_cycle
from .gedcom import _NEGATIVE_MARKERS, parse_genealogy_date

_PERSON_FIELDS = {"name", "given_name", "surname", "sex", "birth_year", "death_year", "research_status"}
_EVENT_TAGS = {
    "birth": "BIRT",
    "death": "DEAT",
    "christening": "CHR",
    "burial": "BURI",
    "cremation": "CREM",
    "marriage": "MARR",
    "divorce": "DIV",
}
_REL_FIELDS = {"parent_kind", "status", "basis", "citations"}
_CITATION_FIELDS = (
    "source_type",
    "fields_json",
    "formatted_footnote",
    "formatted_short_note",
    "formatted_bibliography",
    "missing_fields_json",
)


def _event(person: dict[str, Any], event_type: str, changes: dict[str, Any]) -> None:
    """Keep the preferred event, year shorthand, and event list consistent."""
    _refuse_unknown_fields("event", changes, ("date", "place", "value"))
    old = person.get(event_type)
    event = {
        **(
            old
            or {
                "tag": _EVENT_TAGS[event_type],
                "value": "",
                "place": "",
                "date": "",
                "restriction": "",
                "sources": [],
                "notes": [],
            }
        ),
        **{k: required(v, k) for k, v in changes.items()},
    }
    date = parse_genealogy_date(event["date"]) if event["date"] else None
    if "date" in changes and (date is None or not date["valid"]):
        raise ValueError("Use a valid GEDCOM event date.")
    if not event["date"] and not event["place"] and not event["value"]:
        raise ValueError("Provide an event date, place or value.")
    occurred = event["value"].upper() not in _NEGATIVE_MARKERS and bool(
        event["value"].upper() == "Y" or event["date"] or event["place"]
    )
    event.update(date_parsed=date, year=date["gregorian_start_year"] if date else None, occurred=occurred)
    person[event_type] = event
    if event_type in {"marriage", "divorce"}:
        return
    if event_type in {"birth", "death"}:
        person[event_type + "_year"] = event["year"] if event["occurred"] else None
    events = list(person.get("events", []))
    if old and old in events:
        events[events.index(old)] = event
    else:
        events.append(event)
    person["events"] = events


def _person_fields(person: dict[str, Any], changes: dict[str, Any]) -> None:
    _refuse_unknown_fields("person", changes, _PERSON_FIELDS)
    # Replaying sorted JSON at approval must build the same event order as staging.
    for key, value in sorted(changes.items()):
        if key in {"birth_year", "death_year"}:
            if type(value) is not int or not 1 <= value <= 9999:
                raise ValueError("A year must be a positive integer from 1 to 9999.")
            _event(person, key.removesuffix("_year"), {"date": f"{value:04d}"})
        else:
            value = required(value, key)
            if key == "sex" and value not in ("M", "F", "X", "U"):
                raise ValueError("Use a GEDCOM sex code M, F, X or U.")
            if key == "research_status" and value not in RESEARCH_STAGES:
                raise ValueError("Invalid research_status.")
            person[key] = value


def _updates(op: dict[str, Any], keys: set[str]) -> dict[str, Any]:
    if "changes" in op:
        _refuse_unknown_fields("operation", op, keys | {"op", "changes"})
        if not isinstance(op["changes"], dict) or not op["changes"]:
            raise ValueError("changes must be a non-empty object.")
        return op["changes"]
    return {k: v for k, v in op.items() if k not in keys | {"op"}}


def _relationship_fields(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "parent_kind": row["parent_kind"],
        "status": row["status"],
        "basis": row["basis"],
        "citations": json.loads(row["citation_ids_json"]),
    }


@dataclass
class Plan:
    db: sqlite3.Connection
    changes: list[dict[str, Any]] = field(default_factory=list)
    entities: set[str] = field(default_factory=set)
    assertions: set[str] = field(default_factory=set)
    citations: set[str] = field(default_factory=set)
    grades: list[dict[str, Any]] = field(default_factory=list)
    allocations: list[tuple[str, str]] = field(default_factory=list)
    _people: dict[str, dict[str, Any]] = field(default_factory=dict)
    _parents: dict[str, dict[str, Any]] | None = None
    _counters: dict[str, int] = field(default_factory=dict)
    _targets: set[tuple[str, ...]] = field(default_factory=set)

    def allocate(self, prefix: str) -> str:
        # Preview only. Allocate for real under the approval lock after checking the revision.
        if prefix not in self._counters:
            row = self.db.execute("SELECT last_number FROM id_counters WHERE prefix=?", (prefix,)).fetchone()
            self._counters[prefix] = row[0] if row else 0
        self._counters[prefix] += 1
        key = f"{prefix}{self._counters[prefix]:06d}"
        self.allocations.append((prefix, key))
        return key

    def once(self, *key: str) -> None:
        if key in self._targets:
            raise ValueError("Repeated edit of the same record in a delta.")
        self._targets.add(key)

    def person(self, key: str, kind: str = "INDI") -> dict[str, Any]:
        if not key.startswith("F" if kind == "FAM" else "E"):
            raise ValueError("An event or relationship has the wrong entity kind.")
        if key not in self._people:
            row = entity(self.db, key, kind)
            self._people[key] = {**json.loads(row["canonical_json"]), "research_status": row["research_status"]}
        return self._people[key]

    def edit_person(self, op: dict[str, Any]) -> None:
        action = op["op"]
        if action == "add_person":
            key = self.allocate("E")
            old = {}
            updated: dict[str, Any] = {
                "name": "",
                "given_name": "",
                "surname": "",
                "sex": "",
                "birth": None,
                "death": None,
                "birth_year": None,
                "death_year": None,
                "events": [],
                "research_status": "extend",
            }
            _person_fields(updated, _updates(op, set()))
            required(updated["name"], "name")
        else:
            key = required(op.get("entity_id"), "entity_id")
            if action == "update_entity":
                old = self.person(key)
                updated = old.copy()
                _person_fields(updated, _updates(op, {"entity_id"}))
            else:
                event_type = required(op.get("event_type"), "event_type")
                if event_type not in _EVENT_TAGS:
                    raise ValueError("Unsupported event_type.")
                old = self.person(key, "FAM" if event_type in {"marriage", "divorce"} else "INDI")
                if (action == "add_event") == bool(old.get(event_type)):
                    raise ValueError("Use add_event for a missing event or update_event for an existing event.")
                updated = old.copy()
                _event(updated, event_type, _updates(op, {"entity_id", "event_type"}))
        # Preserve the distinction between a missing field and a JSON null on undo.
        fields = sorted(k for k in updated if k not in old or updated[k] != old[k])
        if not fields:
            raise ValueError("The edit would not change any fields.")
        self._people[key] = updated
        self.entities.add(key)
        self.changes.append(
            {
                "kind": "entity",
                "entity_id": key,
                "before": {k: old[k] for k in fields if k in old} if old else None,
                "after": {k: updated[k] for k in fields},
            }
        )

    def edit_relationship(self, op: dict[str, Any]) -> None:
        if self._parents is None:
            self._parents = {}
            for child, parent, kind in self.db.execute(
                "SELECT child_entity_id, parent_entity_id, parent_kind FROM relationships WHERE active=1"
            ):
                self._parents.setdefault(child, {"parents": []})["parents"].append({"parent_id": parent, "parent_kind": kind})
        old = None
        if op["op"] == "link_parent":
            rel_id = self.allocate("L")
            child = required(op.get("child_id"), "child_id")
            parent = required(op.get("parent_id"), "parent_id")
            self.person(child)
            self.person(parent)
            updates = _updates(op, {"child_id", "parent_id"})
        else:
            rel_id = required(op.get("rel_id"), "rel_id")
            row = self.db.execute("SELECT * FROM relationships WHERE rel_id=? AND active=1", (rel_id,)).fetchone()
            if not row:
                raise ValueError("Expected an active relationship.")
            child, parent = row["child_entity_id"], row["parent_entity_id"]
            old = _relationship_fields(row)
            self._parents[child]["parents"].remove({"parent_id": parent, "parent_kind": old["parent_kind"]})
            updates = _updates(op, {"rel_id"})
        self.once(rel_id)
        self.entities.update((child, parent))
        updated = None
        if op["op"] == "unlink_parent":
            _refuse_unknown_fields("unlink_parent", op, ("op", "rel_id"))
        else:
            _refuse_unknown_fields("relationship", updates, _REL_FIELDS)
            values = {
                "status": "candidate",
                "basis": "unverified",
                "parent_kind": "unknown",
                "citations": [],
                **(old or {}),
                **updates,
            }
            refs = values["citations"]
            refs = [] if refs == [] else references(self.db, refs, citations_only=True)
            audit = grade(rel_id, values["status"], values["basis"], refs, values["parent_kind"])
            self.grades.append(audit)
            self.citations.update(refs)
            updated = {
                "status": audit["effective_status"],
                "basis": audit["basis"],
                "parent_kind": audit["parent_kind"],
                "citations": refs,
            }
            parents = self._parents.setdefault(child, {"parents": []})["parents"]
            link = {"parent_id": parent, "parent_kind": audit["parent_kind"]}
            if link in parents or _would_create_parent_cycle(self._parents, child, parent):
                raise ValueError("Duplicate parent link or ancestry cycle.")
            parents.append(link)
        if updated == old:
            raise ValueError("The relationship would not change.")
        self.changes.append(
            {"kind": "relationship", "rel_id": rel_id, "child_id": child, "parent_id": parent, "before": old, "after": updated}
        )

    def edit_citation(self, op: dict[str, Any]) -> None:
        if op["op"] == "update_citation":
            key = required(op.get("citation_id"), "citation_id")
            updates = _updates(op, {"citation_id"})
            _refuse_unknown_fields("citation", updates, ("source_citation", "source_type"))
            row = self.db.execute("SELECT * FROM citations WHERE citation_id=? AND active=1", (key,)).fetchone()
            if not row:
                raise ValueError("Expected an active citation.")
            self.once(key)
            old = {field: row[field] for field in _CITATION_FIELDS}
            updated = citation_values(
                updates.get("source_citation"),
                updates.get("source_type", row["source_type"]),
                preserve_unknown="source_type" not in updates,
            )
            if old == updated:
                raise ValueError("The citation would not change.")
            for assertion, person in self.db.execute(
                """SELECT a.assertion_id, a.entity_id FROM assertions a WHERE a.active=1 AND
                   (a.citation_id=? OR a.assertion_id IN
                   (SELECT assertion_id FROM assertion_citations WHERE citation_id=?))""",
                (key, key),
            ):
                self.assertions.add(assertion)
                self.entities.add(person)
            self.changes.append({"kind": "citation", "citation_id": key, "before": old, "after": updated})
        else:
            _refuse_unknown_fields(
                "attach_citation", op, ("op", "assertion_id", "citation_id", "source_citation", "source_type")
            )
            assertion = required(op.get("assertion_id"), "assertion_id")
            target = self.db.execute("SELECT * FROM assertions WHERE assertion_id=? AND active=1", (assertion,)).fetchone()
            if not target:
                raise ValueError("Expected an active assertion.")
            self.once(assertion)
            self.assertions.add(assertion)
            self.entities.add(target["entity_id"])
            if "citation_id" in op:
                if "source_citation" in op or "source_type" in op:
                    raise ValueError("Choose an existing citation_id or supply a new source_citation.")
                key = references(self.db, [op["citation_id"]], citations_only=True)[0]
                if self.db.execute(
                    "SELECT 1 FROM assertion_citations WHERE assertion_id=? AND citation_id=?", (assertion, key)
                ).fetchone():
                    raise ValueError("This citation is already attached.")
            else:
                key = self.allocate("C")
                updated = citation_values(op.get("source_citation"), op.get("source_type", "derivative"))
                self.changes.append({"kind": "citation", "citation_id": key, "before": None, "after": updated})
            self.changes.append(
                {
                    "kind": "assertion_citation",
                    "assertion_id": assertion,
                    "citation_id": key,
                    "before": None,
                    "after": {"primary": target["citation_id"] is None},
                }
            )
        self.citations.add(key)

    def diff(self) -> dict[str, Any]:
        return {
            "added": [c for c in self.changes if c["before"] is None],
            "modified": [c for c in self.changes if c["before"] is not None and c["after"] is not None],
            "removed": [c for c in self.changes if c["after"] is None],
            "epistemic_warnings": [issue for audit in self.grades for issue in audit["issues"]],
        }

    def inverse(self) -> list[dict[str, Any]]:
        return [{**c, "before": c["after"], "after": c["before"]} for c in reversed(self.changes)]


def plan_edits(db: sqlite3.Connection, delta: dict[str, Any] | None) -> Plan:
    if not isinstance(delta, dict):
        raise ValueError("A workspace delta must be an object.")
    _refuse_unknown_fields("delta", delta, ("operations",))
    ops = delta.get("operations")
    if not isinstance(ops, list) or not ops:
        raise ValueError("delta.operations must be a non-empty list.")
    plan = Plan(db)
    for op in ops:
        if not isinstance(op, dict):
            raise ValueError("Each operation must be an object.")
        action = required(op.get("op"), "op")
        if action != op["op"]:
            raise ValueError("Invalid operation name.")
        if action in {"update_entity", "add_person", "add_event", "update_event"}:
            plan.edit_person(op)
        elif action in {"link_parent", "unlink_parent", "update_relationship"}:
            plan.edit_relationship(op)
        elif action in {"attach_citation", "update_citation"}:
            plan.edit_citation(op)
        else:
            raise ValueError("Unsupported workspace edit operation.")
    return plan


def _apply_entity(db: sqlite3.Connection, change: dict[str, Any], revision: str) -> None:
    key, before, after = change["entity_id"], change["before"], change["after"]
    if before is None:
        person = after.copy()
        stage = person.pop("research_status")
        db.execute(
            "INSERT INTO entities(entity_id,kind,canonical_json,research_status,updated_rev) VALUES (?,'INDI',?,?,?)",
            (key, _json(person), stage, revision),
        )
    else:
        row = db.execute("SELECT * FROM entities WHERE entity_id=? AND active=1", (key,)).fetchone()
        if not row:
            raise ValueError("Missing active entity.")
        person = json.loads(row["canonical_json"])
        person["research_status"] = row["research_status"]
        if any(k not in person or person[k] != v for k, v in before.items()):
            raise ValueError("The entity no longer matches the reviewed change.")
        if after is None:
            db.execute("UPDATE entities SET deleted=1,updated_rev=? WHERE entity_id=? AND active=1", (revision, key))
            return
        for field_name in before.keys() - after.keys():
            person.pop(field_name)
        person.update(after)
        stage = person.pop("research_status")
        db.execute(
            "UPDATE entities SET canonical_json=?,research_status=?,updated_rev=? WHERE entity_id=?",
            (_json(person), stage, revision, key),
        )


def _apply_relationship(db: sqlite3.Connection, change: dict[str, Any]) -> None:
    key, before, after = change["rel_id"], change["before"], change["after"]
    row = db.execute("SELECT * FROM relationships WHERE rel_id=?", (key,)).fetchone()
    if (before is not None and row is None) or (
        row is not None
        and (
            bool(row["active"]) != (before is not None)
            or row["child_entity_id"] != change["child_id"]
            or row["parent_entity_id"] != change["parent_id"]
            or _relationship_fields(row) != (before or after)
        )
    ):
        raise ValueError("The relationship no longer matches the reviewed change.")
    if after is None:
        db.execute("UPDATE relationships SET active=0 WHERE rel_id=? AND active=1", (key,))
        return
    args = (after["parent_kind"], after["status"], after["basis"], _json(after["citations"]), key)
    if row is None:
        db.execute(
            """INSERT INTO relationships(parent_kind,status,basis,citation_ids_json,rel_id,child_entity_id,parent_entity_id)
               VALUES (?,?,?,?,?,?,?)""",
            (*args, change["child_id"], change["parent_id"]),
        )
    else:
        db.execute("UPDATE relationships SET parent_kind=?,status=?,basis=?,citation_ids_json=?,active=1 WHERE rel_id=?", args)


def _apply_citation(db: sqlite3.Connection, change: dict[str, Any], event_id: str) -> None:
    key, before, after = change["citation_id"], change["before"], change["after"]
    if before is not None:
        row = db.execute("SELECT * FROM citations WHERE citation_id=? AND active=1", (key,)).fetchone()
        if row is None or any(row[k] != before[k] for k in _CITATION_FIELDS):
            raise ValueError("The citation no longer matches the reviewed change.")
    if after is None:
        db.execute("UPDATE citations SET active=0 WHERE citation_id=? AND active=1", (key,))
    elif before is None:
        db.execute(
            """INSERT INTO citations(citation_id,source_type,fields_json,formatted_footnote,formatted_short_note,
               formatted_bibliography,missing_fields_json,created_event_id) VALUES (?,?,?,?,?,?,?,?)""",
            (key, *(after[k] for k in _CITATION_FIELDS), event_id),
        )
    else:
        db.execute(
            """UPDATE citations SET source_type=?,fields_json=?,formatted_footnote=?,formatted_short_note=?,
               formatted_bibliography=?,missing_fields_json=? WHERE citation_id=? AND active=1""",
            (*(after[k] for k in _CITATION_FIELDS), key),
        )


def apply_changes(db: sqlite3.Connection, changes: list[dict[str, Any]], event: dict[str, str]) -> None:
    """Apply only the compiler's changes or the hash-verified inverse. No client-supplied SQL."""
    for change in changes:
        kind = change["kind"]
        if kind == "entity":
            _apply_entity(db, change, event["current_revision"])
        elif kind == "relationship":
            _apply_relationship(db, change)
        elif kind == "citation":
            _apply_citation(db, change, event["event_id"])
        elif kind == "assertion_citation":
            aid, cid = change["assertion_id"], change["citation_id"]
            if change["after"] is None:
                deleted = db.execute("DELETE FROM assertion_citations WHERE assertion_id=? AND citation_id=?", (aid, cid))
                if deleted.rowcount != 1:
                    raise ValueError("The reviewed citation link is missing.")
                if change["before"]["primary"]:
                    updated = db.execute(
                        "UPDATE assertions SET citation_id=NULL WHERE assertion_id=? AND citation_id=? AND active=1",
                        (aid, cid),
                    )
                    if updated.rowcount != 1:
                        raise ValueError("The reviewed assertion has changed.")
            else:
                db.execute("INSERT INTO assertion_citations VALUES (?,?)", (aid, cid))
                if change["after"]["primary"]:
                    db.execute("UPDATE assertions SET citation_id=? WHERE assertion_id=?", (cid, aid))
        else:
            raise ValueError("Invalid workspace change.")
