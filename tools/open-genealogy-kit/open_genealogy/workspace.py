"""Explicit local SQLite workspaces. The database contains unredacted family data.

Write transactions use BEGIN IMMEDIATE. Every change to research data and its
compensating operation belong to the same transaction as their audit event.
"""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import re
import sqlite3
import stat
import tempfile
import uuid
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PureWindowsPath
from typing import Any

from . import _workspace_research as research
from ._workspace_edits import apply_changes, plan_edits
from ._workspace_questions import render_questions
from ._workspace_research import _json as _json
from ._workspace_research import _now as _now
from ._workspace_research import decision, required
from .epistemic import compute_revision
from .pii_guard import _is_link as _is_link
from .privacy import is_likely_living, redact_person

SCHEMA_VERSION = 1
PRIVACY_NOTICE = (
    "This SQLite database stores living people UNREDACTED, including raw GEDCOM nodes "
    "and canonical entity fields. Keep the database, its sidecar files and backups "
    "private, outside shared or synced folders."
)
WINDOWS_ACL_NOTE = (
    "On Windows, chmod does not restrict access to the owner. Use your private NTFS "
    "profile ACLs and BitLocker. Keep the workspace outside shared or synced folders."
)
_GENESIS = "0" * 64
_WINDOWS = os.name == "nt"

# Records and facts belong to the batch that supplied them. A later import
# can refer to an older entity without taking ownership of its canonical data.
_SCHEMA = """
CREATE TABLE workspace_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE id_counters (prefix TEXT PRIMARY KEY, last_number INTEGER NOT NULL);

CREATE TABLE import_batches (
    batch_id TEXT PRIMARY KEY, platform TEXT NOT NULL, source_filename TEXT NOT NULL,
    source_sha256 TEXT NOT NULL, gedcom_version TEXT NOT NULL, imported_at_utc TEXT NOT NULL,
    warning_count INTEGER NOT NULL, warnings_json TEXT NOT NULL,
    event_id TEXT NOT NULL UNIQUE REFERENCES audit_events(event_id) DEFERRABLE INITIALLY DEFERRED,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);
CREATE TABLE entities (
    entity_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('INDI','FAM','SOUR','REPO','NOTE','OBJE')),
    canonical_json TEXT NOT NULL, research_status TEXT NOT NULL DEFAULT 'extend',
    source_type TEXT, merged_into TEXT REFERENCES entities(entity_id),
    deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0,1)),
    active INTEGER GENERATED ALWAYS AS (deleted = 0 AND merged_into IS NULL) VIRTUAL,
    created_batch_id TEXT REFERENCES import_batches(batch_id), updated_rev TEXT
);
CREATE INDEX entities_batch ON entities(created_batch_id);
CREATE TABLE import_records (
    record_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES import_batches(batch_id),
    platform TEXT NOT NULL, ordinal INTEGER NOT NULL, record_type TEXT NOT NULL,
    original_xref TEXT NOT NULL, platform_external_id TEXT,
    entity_id TEXT REFERENCES entities(entity_id), origin_entity_id TEXT REFERENCES entities(entity_id),
    raw_node_json TEXT NOT NULL, record_sha256 TEXT NOT NULL,
    name_key TEXT, phonetic_key TEXT, birth_year INTEGER, death_year INTEGER,
    redaction TEXT CHECK (redaction IN ('Living', 'Private')), active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(batch_id, ordinal)
);
CREATE INDEX record_entity ON import_records(entity_id, active);
CREATE INDEX record_names ON import_records(name_key) WHERE active = 1 AND name_key IS NOT NULL;
CREATE INDEX record_sounds ON import_records(phonetic_key, birth_year) WHERE active = 1 AND phonetic_key IS NOT NULL;
CREATE INDEX record_deaths ON import_records(phonetic_key, death_year) WHERE active = 1 AND death_year IS NOT NULL;

CREATE TABLE entity_external_ids (
    entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    origin_entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    platform TEXT NOT NULL, id_type TEXT NOT NULL, external_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES import_batches(batch_id),
    record_id TEXT NOT NULL REFERENCES import_records(record_id),
    identity_key TEXT, verified INTEGER NOT NULL CHECK (verified = (identity_key IS NOT NULL)),
    active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(record_id, id_type, external_id)
);
CREATE INDEX external_match ON entity_external_ids(platform, identity_key, entity_id)
    WHERE verified = 1 AND active = 1;
CREATE INDEX external_batch ON entity_external_ids(batch_id);

CREATE TABLE citations (
    citation_id TEXT PRIMARY KEY, source_entity_id TEXT REFERENCES entities(entity_id),
    source_type TEXT NOT NULL, fields_json TEXT NOT NULL,
    formatted_footnote TEXT, formatted_short_note TEXT, formatted_bibliography TEXT,
    missing_fields_json TEXT NOT NULL DEFAULT '[]',
    created_event_id TEXT REFERENCES audit_events(event_id) DEFERRABLE INITIALLY DEFERRED,
    origin_batch_id TEXT REFERENCES import_batches(batch_id),
    origin_record_id TEXT REFERENCES import_records(record_id), active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX citations_batch ON citations(origin_batch_id);
CREATE TABLE assertions (
    assertion_id TEXT PRIMARY KEY, entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    origin_entity_id TEXT REFERENCES entities(entity_id),
    claim_type TEXT NOT NULL, value_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate', basis TEXT NOT NULL DEFAULT 'unverified',
    parent_kind TEXT, source_id TEXT, citation_id TEXT REFERENCES citations(citation_id),
    information_type TEXT, evidence_type TEXT, derived_from TEXT, analysis TEXT,
    resolved INTEGER NOT NULL DEFAULT 0, resolution_rationale TEXT,
    origin_batch_id TEXT REFERENCES import_batches(batch_id),
    origin_record_id TEXT REFERENCES import_records(record_id),
    origin_event_id TEXT REFERENCES audit_events(event_id) DEFERRABLE INITIALLY DEFERRED,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX assertions_entity ON assertions(entity_id, active);
CREATE INDEX assertions_batch ON assertions(origin_batch_id);
CREATE TABLE assertion_citations (
    assertion_id TEXT NOT NULL REFERENCES assertions(assertion_id),
    citation_id TEXT NOT NULL REFERENCES citations(citation_id),
    PRIMARY KEY(assertion_id, citation_id)
);
CREATE TABLE relationships (
    rel_id TEXT PRIMARY KEY, child_entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    parent_entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    family_entity_id TEXT REFERENCES entities(entity_id), parent_kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate', basis TEXT NOT NULL DEFAULT 'unverified',
    citation_ids_json TEXT NOT NULL DEFAULT '[]', origin_batch_id TEXT REFERENCES import_batches(batch_id),
    active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX relationships_batch ON relationships(origin_batch_id);
CREATE TABLE gps_evaluations (
    eval_id TEXT PRIMARY KEY, subject_entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    originals_extant INTEGER, gps_ready INTEGER, score_pct INTEGER, result_json TEXT NOT NULL,
    evaluated_at_utc TEXT NOT NULL
);
CREATE TABLE search_coverage (
    search_id TEXT PRIMARY KEY, subject_entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    archive_id TEXT, collection TEXT, query TEXT, date_range TEXT, status TEXT, hits INTEGER,
    notes TEXT, logged_at_utc TEXT NOT NULL
);
CREATE TABLE duplicate_resolutions (
    res_id TEXT PRIMARY KEY, entity_a TEXT NOT NULL REFERENCES entities(entity_id),
    entity_b TEXT NOT NULL REFERENCES entities(entity_id), source_detector TEXT NOT NULL,
    ruling TEXT NOT NULL CHECK (ruling IN ('pending_review','distinct','same_person','unresolved')),
    matching_facts_json TEXT, conflicting_facts_json TEXT, conflict_explanation TEXT,
    disambiguation_audit_json TEXT, decided_by TEXT, decided_at_utc TEXT,
    event_id TEXT REFERENCES audit_events(event_id) DEFERRABLE INITIALLY DEFERRED,
    origin_batch_id TEXT REFERENCES import_batches(batch_id), active INTEGER NOT NULL DEFAULT 1,
    CHECK (entity_a <> entity_b)
);
CREATE UNIQUE INDEX duplicate_pair ON duplicate_resolutions(entity_a, entity_b) WHERE active = 1;
CREATE INDEX duplicates_batch ON duplicate_resolutions(origin_batch_id);
CREATE TABLE proposals (
    proposal_id TEXT PRIMARY KEY, created_at_utc TEXT NOT NULL, proposer_id TEXT,
    proposer_kind TEXT, base_revision TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft','pending_approval','approved','rejected','superseded')),
    delta_json TEXT NOT NULL, dry_run_diff_json TEXT, validation_issues_json TEXT,
    reviewed_by TEXT, reviewed_at_utc TEXT, review_notes TEXT
);

CREATE TABLE audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
    created_at_utc TEXT NOT NULL, actor_id TEXT NOT NULL,
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('human','agent')),
    approved_by TEXT NOT NULL, action TEXT NOT NULL, proposal_id TEXT REFERENCES proposals(proposal_id),
    base_revision TEXT NOT NULL, new_revision TEXT NOT NULL, delta_json TEXT NOT NULL,
    inverse_delta_json TEXT NOT NULL, citation_ids_json TEXT NOT NULL, epistemic_audit_json TEXT NOT NULL,
    entity_ids_json TEXT NOT NULL, undo_of_event_id TEXT UNIQUE REFERENCES audit_events(event_id),
    prev_event_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL,
    CHECK ((action = 'undo_event') = (undo_of_event_id IS NOT NULL))
);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
-- REPLACE can otherwise remove a row without running a DELETE trigger.
CREATE TRIGGER audit_no_replace BEFORE INSERT ON audit_events
WHEN EXISTS (SELECT 1 FROM audit_events WHERE seq = NEW.seq OR event_id = NEW.event_id
             OR undo_of_event_id = NEW.undo_of_event_id)
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
"""


def _has_column(db: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})"))


def _research_schema(db: sqlite3.Connection) -> None:
    """Extend v1 in the write transaction. Never rewrite or rehash a legacy event."""
    # Use individual statements: executescript would commit the caller's transaction.
    for table, column, declaration in (
        ("audit_events", "payload_json", "TEXT"),
        ("search_coverage", "active", "INTEGER NOT NULL DEFAULT 1"),
    ):
        if not _has_column(db, table, column):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    db.execute("CREATE INDEX IF NOT EXISTS search_subject ON search_coverage(subject_entity_id,search_id)")
    db.execute("CREATE INDEX IF NOT EXISTS audit_proposal ON audit_events(proposal_id) WHERE proposal_id IS NOT NULL")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _check_windows_path(raw: str, error_message: str) -> None:
    """Reject Windows network/device paths and NTFS streams before Path() touches the OS."""
    if not _WINDOWS:
        return
    norm = ntpath.normpath(raw)
    if norm.startswith(("\\\\", "\\??\\")) or ":" in PureWindowsPath(raw).name:
        raise ValueError(error_message)


def _workspace_path(db_path: str | Path, *, create: bool = False) -> Path:  # noqa: C901 - Validate local path, parents, symlinks and sidecars in one pass.
    raw = str(db_path)
    if "\0" in raw or raw.replace("/", "\\").startswith(("\\\\", "\\??\\")):
        raise ValueError("Choose a local workspace file outside network and device paths.")
    _check_windows_path(raw, "Choose a local workspace file outside network and device paths.")
    candidate_input = Path(db_path).expanduser()
    if candidate_input.suffix.lower() in (".ged", ".gedcom") or candidate_input.name == ":memory:":
        raise ValueError("Choose a separate SQLite workspace file.")
    if _is_link(candidate_input):
        raise ValueError("Symlinks and junctions are not permitted for the workspace or its sidecars.")
    # Resolve the deepest existing parent directory (so macOS /tmp -> /private/tmp and
    # /var -> /private/var succeed) while guarding any newly created subdirectories below it.
    cur = candidate_input.parent
    missing: list[str] = []
    while not cur.exists() and cur != cur.parent:
        missing.append(cur.name)
        cur = cur.parent
    if not cur.exists():
        raise ValueError("Workspace not found. Run workspace init first.")
    if missing and not create:
        raise ValueError("Workspace not found. Run workspace init first.")
    resolved_parent = cur.resolve(strict=True)
    _check_windows_path(
        str(resolved_parent),
        "Choose a local workspace file outside network and device paths.",
    )
    if not resolved_parent.is_dir():
        raise ValueError("The workspace and its sidecars must be regular files with a single link.")
    for segment in reversed(missing):
        resolved_parent = resolved_parent / segment
        if _is_link(resolved_parent):
            raise ValueError("Symlinks and junctions are not permitted in a workspace path.")
        if create:
            resolved_parent.mkdir(mode=0o700, exist_ok=True)
    path = resolved_parent / candidate_input.name
    _check_windows_path(
        str(path),
        "Choose a local workspace file outside network and device paths.",
    )
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(path) + suffix)
        if _is_link(candidate):
            raise ValueError("Symlinks and junctions are not permitted for the workspace or its sidecars.")
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            if not suffix and not create:
                raise ValueError("Workspace not found. Run workspace init first.") from None
            continue
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("Symlinks are not permitted for the workspace or its sidecars.")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("The workspace and its sidecars must be regular files with a single link.")
        if create:
            raise FileExistsError("The workspace or a sidecar already exists.")
    return path


def build_questions_report(
    db_path: str | Path,
    root_entity_id: str | None = None,
    fmt: str = "markdown",
    living_cutoff: int = 110,
    redact_living: bool = True,
) -> str:
    """Render from one read-only snapshot. Only an explicit False requests private text."""
    with _connect(db_path) as db:
        return render_questions(db, root_entity_id, fmt, living_cutoff, redact_living is not False)


def write_questions_report(db_path: str | Path, output: str | Path, report: str) -> None:
    """Publish only a finished UTF-8 file in the destination directory."""
    workspace = _workspace_path(db_path)
    raw = str(output)
    if "\0" in raw or raw.replace("/", "\\").startswith(("\\\\", "\\??\\")):
        raise ValueError("Choose a local report file.")
    _check_windows_path(raw, "Choose a local report file.")
    path = Path(output).expanduser()
    if not path.name or ":" in path.name or path.name.rstrip(" .").lower().endswith((".ged", ".gedcom")):
        raise ValueError("Choose a separate local report file outside GEDCOM and device paths.")
    parent = path.parent.resolve(strict=True)
    _check_windows_path(str(parent), "Choose a local report file.")
    target = parent / path.name
    _check_windows_path(str(target), "Choose a local report file.")
    protected = {Path(str(workspace) + suffix) for suffix in ("", "-wal", "-shm", "-journal")}
    if target in protected or _is_link(target):
        raise ValueError("The report cannot replace the workspace, a sidecar, or a symlink.")
    if target.exists():
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or any(p.exists() and p.samefile(target) for p in protected):
            raise ValueError("Choose a separate regular report file.")
        with target.open("rb") as previous:
            prefix = previous.read(128).replace(b"\0", b"").lstrip(b"\xef\xbb\xbf\xff\xfe \t\n\r")
        if prefix.startswith((b"0 HEAD", b"SQLite format 3")):
            raise ValueError("A report cannot replace a GEDCOM or SQLite file.")
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=parent, delete=False) as temp:
            temp_name = temp.name
            temp.write(report)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_name, target)
    finally:
        if temp_name is not None:
            Path(temp_name).unlink(missing_ok=True)


@contextmanager
def _open(path: Path, *, write: bool) -> Iterator[sqlite3.Connection]:
    # URI modes disallow implicit database creation. as_uri quotes '?' and '#'.
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if not write:
            db.execute("PRAGMA query_only=ON")
        yield db


def init_workspace(db_path: str | Path) -> dict[str, Any]:
    """Exclusively create a local workspace and report its privacy implications."""
    path = _workspace_path(db_path, create=True)
    workspace_id = str(uuid.uuid4())
    revision = compute_revision({"workspace_id": workspace_id})
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            if os.name == "posix" and hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with _open(path, write=True) as db:
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise ValueError("Workspace requires SQLite WAL mode.")
            db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
            _research_schema(db)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.executemany(
                "INSERT INTO workspace_meta VALUES (?, ?)",
                {
                    "workspace_id": workspace_id,
                    "created_at_utc": _now(),
                    "schema_version": str(SCHEMA_VERSION),
                    "current_revision": revision,
                    "last_event_sha256": _GENESIS,
                }.items(),
            )
            db.commit()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    result: dict[str, Any] = {
        "ok": True,
        "workspace_id": workspace_id,
        "schema_version": SCHEMA_VERSION,
        "current_revision": revision,
        "privacy_notice": PRIVACY_NOTICE,
    }
    if os.name == "nt":
        result["windows_acl_note"] = WINDOWS_ACL_NOTE
    return result


def _meta(db: sqlite3.Connection) -> dict[str, str]:
    meta = dict(db.execute("SELECT key, value FROM workspace_meta"))
    # The summary exposes these two fields even over stdio. They must never
    # turn into arbitrary text from a damaged or unrelated SQLite file.
    if (
        not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", str(meta.get("workspace_id")))
        or not re.fullmatch(r"[a-f0-9]{16}", str(meta.get("current_revision")))
        or "last_event_sha256" not in meta
    ):
        raise ValueError("Invalid workspace metadata.")
    return meta


@contextmanager
def _connect(db_path: str | Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Hold one consistent snapshot or one serialized write, rolling back on failure."""
    with _open(_workspace_path(db_path), write=write) as db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if (
            db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
            or db.execute("PRAGMA journal_mode").fetchone()[0] != "wal"
            or _meta(db).get("schema_version") != str(SCHEMA_VERSION)
        ):
            raise ValueError("Unsupported workspace schema or journal mode.")
        if write:
            if not _verify(db)["ok"]:
                raise ValueError("Audit chain verification failed. Workspace left unchanged.")
            _research_schema(db)
        yield db
        db.commit()


def _new_id(db: sqlite3.Connection, prefix: str) -> str:
    """Allocate within the caller's write transaction. Undo never recycles IDs."""
    db.execute(
        "INSERT INTO id_counters VALUES (?, 1) ON CONFLICT(prefix) DO UPDATE SET last_number = last_number + 1",
        (prefix,),
    )
    number = db.execute("SELECT last_number FROM id_counters WHERE prefix = ?", (prefix,)).fetchone()[0]
    return f"{prefix}{number:06d}"


def _next_seq(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT coalesce(max(seq), 0) + 1 FROM audit_events").fetchone()[0])


def _append_event(
    db: sqlite3.Connection,
    *,
    action: str,
    reviewer: str,
    entity_ids: Iterable[str],
    delta: dict[str, Any],
    inverse_delta: dict[str, Any],
    citation_ids: Iterable[str] = (),
    epistemic_audit: dict[str, Any] | None = None,
    proposal_id: str | None = None,
    actor_id: str | None = None,
    actor_kind: str = "human",
    undo_of_event_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Append one accepted change. Include *all* affected entities, also on edits to related facts."""
    if not db.in_transaction:
        raise ValueError("Audit events require a write transaction.")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueError("A reviewer is required.")
    if isinstance(entity_ids, str) or isinstance(citation_ids, str):
        raise TypeError("Pass entity and citation IDs as collections.")
    meta = _meta(db)
    seq = _next_seq(db)
    event_id = f"EV{seq:06d}"
    # Several independent proposals can wait on the same research revision.
    # Staging and rejecting change the ledger head only.
    revision = meta["current_revision"]
    if action not in {"propose_edit", "reject_proposal"}:
        revision = compute_revision({"base_revision": revision, "event_id": event_id, "delta": delta})
    event = {
        "seq": seq,
        "event_id": event_id,
        "created_at_utc": _now(),
        "actor_id": actor_id or reviewer,
        "actor_kind": actor_kind,
        "approved_by": "" if action == "propose_edit" else reviewer,
        "action": action,
        "proposal_id": proposal_id,
        "undo_of_event_id": undo_of_event_id,
        "base_revision": meta["current_revision"],
        "new_revision": revision,
        "delta_json": _json(delta),
        "inverse_delta_json": _json(inverse_delta),
        "citation_ids_json": _json(list(citation_ids)),
        "epistemic_audit_json": _json(epistemic_audit or {}),
        "payload_json": _json(payload or {}),
        "entity_ids_json": _json(sorted(set(entity_ids))),
        "prev_event_sha256": meta["last_event_sha256"],
    }
    digest = _sha256(_json(event))
    event["event_sha256"] = digest
    db.execute(
        f"INSERT INTO audit_events ({','.join(event)}) VALUES ({','.join('?' for _ in event)})",
        tuple(event.values()),
    )
    db.executemany(
        "UPDATE workspace_meta SET value = ? WHERE key = ?",
        [(revision, "current_revision"), (digest, "last_event_sha256")],
    )
    return {"event_id": event_id, "current_revision": revision, "event_sha256": digest}


def _verify(db: sqlite3.Connection) -> dict[str, Any]:
    meta = _meta(db)
    previous = _GENESIS
    revision = compute_revision({"workspace_id": meta["workspace_id"]})
    count = 0
    for count, row in enumerate(db.execute("SELECT * FROM audit_events ORDER BY seq"), 1):
        event = dict(row)
        digest = event.pop("event_sha256")
        if event.get("payload_json") is None:
            # Before research decisions, v1 hashes did not contain this field.
            event.pop("payload_json", None)
        if (
            event["seq"] != count
            or event["event_id"] != f"EV{count:06d}"
            or event["prev_event_sha256"] != previous
            or event["base_revision"] != revision
            or _sha256(_json(event)) != digest
        ):
            return {"ok": False, "error": "invalid_audit_chain", "failed_seq": count}
        previous = digest
        revision = event["new_revision"]
    if previous != meta["last_event_sha256"] or revision != meta["current_revision"]:
        return {"ok": False, "error": "invalid_audit_chain", "failed_seq": count + 1}
    return {"ok": True, "event_count": count, "head_sha256": previous}


def verify_audit_chain(db_path: str | Path) -> dict[str, Any]:
    """Check the event contents, ordering, links, revisions and recorded head."""
    with _connect(db_path) as db:
        return _verify(db)


def _page(limit: int, offset: int) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("Use a limit from 1 to 1000 and a non-negative offset.")
    return limit, offset


def workspace_audit(
    db_path: str | Path,
    *,
    limit: int = 100,
    offset: int = 0,
    include_decisions: bool = False,
) -> dict[str, Any]:
    """Verify the entire chain. Free text requires explicit private decision review."""
    with _connect(db_path) as db:
        result = _verify(db)
        if result["ok"]:
            details = ""
            if include_decisions is True:
                has_payload = _has_column(db, "audit_events", "payload_json")
                details = "e.actor_id, e.actor_kind, e.proposal_id, " + ("e.payload_json," if has_payload else "")
            rows = db.execute(
                f"""SELECT {details} e.event_id, e.created_at_utc, e.action, b.batch_id, e.undo_of_event_id,
                          e.base_revision, e.new_revision, e.prev_event_sha256, e.event_sha256
                   FROM audit_events e LEFT JOIN import_batches b ON b.event_id = coalesce(e.undo_of_event_id, e.event_id)
                   ORDER BY e.seq LIMIT ? OFFSET ?""",
                _page(limit, offset),
            )
            result["events"] = [dict(row) for row in rows]
            if include_decisions is True:
                for event in result["events"]:
                    event["payload"] = json.loads(event.pop("payload_json", None) or "{}")
        return result


def workspace_summary(db_path: str | Path) -> dict[str, Any]:
    """Counts only. Never return imported strings, reviewer names, paths or raw records."""
    with _connect(db_path) as db:
        meta = _meta(db)
        counts = dict(
            db.execute(
                """SELECT count(*) AS entities, count(*) FILTER (WHERE kind='INDI') AS individuals,
                      count(*) FILTER (WHERE kind='FAM') AS families,
                      count(*) FILTER (WHERE kind='SOUR') AS sources
               FROM entities e WHERE active=1"""
            ).fetchone()
        )
        # Include newly added people and canonical dates changed by a reviewer.
        counts["redacted_living"] = sum(
            bool(hidden) or is_likely_living(json.loads(person))
            for hidden, person in db.execute(
                """SELECT EXISTS(SELECT 1 FROM import_records r WHERE r.entity_id=e.entity_id
                   AND r.active=1 AND r.redaction IS NOT NULL),e.canonical_json
                   FROM entities e WHERE e.active=1 AND e.kind='INDI'"""
            )
        )
        for table in ("import_batches", "import_records", "assertions", "citations", "relationships"):
            counts[table] = db.execute(f"SELECT count(*) FROM {table} WHERE active=1").fetchone()[0]
        counts["pending_duplicates"] = db.execute(
            "SELECT count(*) FROM duplicate_resolutions WHERE active=1 AND ruling='pending_review'"
        ).fetchone()[0]
        counts["pending_proposals"] = db.execute("SELECT count(*) FROM proposals WHERE state='pending_approval'").fetchone()[0]
        active = " WHERE active=1" if _has_column(db, "search_coverage", "active") else ""
        counts["search_coverage"] = db.execute("SELECT count(*) FROM search_coverage" + active).fetchone()[0]
        counts["audit_events"] = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
        return {
            "ok": True,
            "workspace_id": meta["workspace_id"],
            "schema_version": SCHEMA_VERSION,
            "current_revision": meta["current_revision"],
            "redact_living": True,
            "counts": counts,
        }


def workspace_entities(db_path: str | Path, *, kind: str | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """List active IDs, withholding names if any contributing record requires it."""
    with _connect(db_path) as db:
        workspace_id = _meta(db)["workspace_id"]
        rows = db.execute(
            """SELECT e.entity_id, e.kind, e.canonical_json, count(r.record_id) AS records,
                      min(r.redaction) AS redaction
               FROM entities e LEFT JOIN import_records r ON r.entity_id=e.entity_id AND r.active=1
               WHERE e.active=1 AND (? IS NULL OR e.kind=?) GROUP BY e.entity_id
               ORDER BY e.entity_id LIMIT ? OFFSET ?""",
            (kind, kind, *_page(limit, offset)),
        )
        entities = []
        for row in rows:
            entity_id = row["entity_id"]
            item = {
                "entity_id": entity_id,
                "urn": f"urn:ogk:{workspace_id}:{entity_id}",
                "kind": row["kind"],
                "records": row["records"],
            }
            if row["kind"] == "INDI":
                # A later record may be more restrictive than the first one.
                # Re-evaluate canonical fields too, in case a reviewer has edited them.
                view = redact_person(json.loads(row["canonical_json"]))
                item["redacted"] = bool(row["redaction"]) or view["redacted"]
                item["name"] = row["redaction"] or view["name"]
            entities.append(item)
        return {"ok": True, "workspace_id": workspace_id, "entities": entities}


def record_gps_assertion(
    db_path: str | Path,
    entity_id: str,
    *,
    claim_type: str,
    value: str,
    source_citation: str | dict[str, Any],
    reasoning: str,
    evidence_refs: list[str] | None = None,
    source_type: str = "derivative",
    information_type: str = "undetermined",
    evidence_type: str = "direct",
    source_id: str | None = None,
    derived_from: str | None = None,
    analysis: str | None = None,
    status: str = "candidate",
    basis: str = "unverified",
    resolved: bool = False,
    resolution_rationale: str | None = None,
    reviewer: str = "local",
) -> dict[str, Any]:
    """Record evidence, its full citation and a GPS snapshot without changing the person's canonical fields."""
    with _connect(db_path, write=True) as db:
        research.entity(db, entity_id)
        assertion_id = _new_id(db, "A")
        citation_id = _new_id(db, "C")
        eval_id = _new_id(db, "G")
        resolved_analysis = reasoning if analysis is None else analysis
        facts: dict[str, Any] = {
            "claim_type": claim_type,
            "value": value,
            "source_citation": source_citation,
            "source_type": source_type,
            "information_type": information_type,
            "evidence_type": evidence_type,
            "source_id": source_id,
            "derived_from": derived_from,
            "analysis": resolved_analysis,
            "status": status,
            "basis": basis,
            "resolved": resolved,
            "resolution_rationale": resolution_rationale,
        }
        audit = research.store_assertion(
            db,
            entity_id,
            assertion_id,
            citation_id,
            f"EV{_next_seq(db):06d}",
            claim_type=claim_type,
            value=value,
            source_citation=source_citation,
            source_type=source_type,
            information_type=information_type,
            evidence_type=evidence_type,
            source_id=source_id,
            derived_from=derived_from,
            analysis=resolved_analysis,
            status=status,
            basis=basis,
            resolved=resolved,
            resolution_rationale=resolution_rationale,
        )
        rationale = decision(db, reasoning, [citation_id] if evidence_refs is None else evidence_refs)
        _, searches = research.coverage(db, entity_id)
        gps = research.gps_ledger(db, entity_id, searches)
        db.execute(
            """INSERT INTO gps_evaluations (eval_id, subject_entity_id, originals_extant,
               gps_ready, score_pct, result_json, evaluated_at_utc) VALUES (?,?,1,?,?,?,?)""",
            (eval_id, entity_id, gps["gps_ready"], gps["score_pct"], _json(gps), _now()),
        )
        ids = {"entity_id": entity_id, "assertion_id": assertion_id, "citation_id": citation_id, "eval_id": eval_id}
        event = _append_event(
            db,
            action="record_gps_assertion",
            reviewer=reviewer,
            entity_ids=[entity_id],
            citation_ids=[citation_id],
            delta={"op": "record_gps_assertion", **ids, **facts},
            inverse_delta={"op": "retire_assertion", "assertion_id": assertion_id, "citation_id": citation_id},
            payload={**rationale, **ids, "source_citation": source_citation},
            epistemic_audit=audit,
        )
        return {"ok": True, **ids, **event}


def record_negative_search(
    db_path: str | Path,
    entity_id: str,
    *,
    archive_id: str,
    collection: str,
    query: str,
    date_range: str = "",
    status: str = "partial",
    hits: int = 0,
    notes: str = "",
    reviewer: str = "local",
    reasoning: str | None = None,
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Log coverage, including blocked and incomplete searches, using epistemic's vocabulary."""
    with _connect(db_path, write=True) as db:
        research.entity(db, entity_id)
        search_id = _new_id(db, "Q")
        entry = {
            "archive_id": archive_id,
            "collection": collection,
            "query": query,
            "date_range": date_range,
            "status": status,
            "hits": hits,
            "notes": notes,
        }
        research.log_search(db, entity_id, search_id, entry)
        ids = {"entity_id": entity_id, "search_id": search_id}
        event = _append_event(
            db,
            action="record_negative_search",
            reviewer=reviewer,
            entity_ids=[entity_id],
            delta={"op": "record_negative_search", **ids, **entry},
            inverse_delta={"op": "retire_search", "search_id": search_id},
            payload={
                **ids,
                "reasoning": notes if reasoning is None else required(reasoning, "reasoning"),
                "evidence_refs": [] if evidence_refs is None else research.references(db, evidence_refs),
            },
        )
        return {"ok": True, **ids, **event}


_RULINGS = {"same_person": "same_person", "distinct_people": "distinct", "deferred": "unresolved"}


def resolve_duplicate(
    db_path: str | Path,
    resolution_id: str,
    *,
    ruling: str,
    reviewer: str,
    reasoning: str,
    evidence_refs: list[str],
    corroborating_facts: list[Any] | None = None,
    conflict_explanation: str = "",
) -> dict[str, Any]:
    """Record a human's identity ruling. Neither person's canonical data is overwritten."""
    if ruling not in _RULINGS:
        raise ValueError("Use same_person, distinct_people or deferred.")
    with _connect(db_path, write=True) as db:
        row = db.execute(
            "SELECT * FROM duplicate_resolutions WHERE res_id=? AND active=1 AND ruling='pending_review'",
            (resolution_id,),
        ).fetchone()
        if not row:
            raise ValueError("Expected a pending duplicate candidate.")
        reviewer = required(reviewer, "reviewer")
        facts = [] if corroborating_facts is None else corroborating_facts
        audit = research.disambiguate(db, row, _RULINGS[ruling], facts, conflict_explanation)
        payload = {
            **decision(db, reasoning, evidence_refs),
            "resolution_id": resolution_id,
            "ruling": ruling,
            "corroborating_facts": facts,
            "conflict_explanation": conflict_explanation,
        }
        event = _append_event(
            db,
            action="resolve_duplicate",
            reviewer=reviewer,
            entity_ids=[row["entity_a"], row["entity_b"]],
            citation_ids=[ref for ref in evidence_refs if ref.startswith("C")],
            delta={"op": "resolve_duplicate", **payload},
            inverse_delta={
                "op": "reopen_duplicate",
                "resolution_id": resolution_id,
                "event_id": row["event_id"],
                "matching_facts_json": row["matching_facts_json"],
            },
            payload=payload,
            epistemic_audit=audit,
        )
        previous = json.loads(row["disambiguation_audit_json"] or "{}")
        history = [*previous.get("history", []), {**payload, "reviewer": reviewer, "event_id": event["event_id"]}]
        db.execute(
            """UPDATE duplicate_resolutions SET ruling=?, decided_by=?, decided_at_utc=?, matching_facts_json=?,
               conflict_explanation=?, disambiguation_audit_json=?, event_id=? WHERE res_id=?""",
            (
                _RULINGS[ruling],
                reviewer,
                _now(),
                _json(facts),
                conflict_explanation,
                _json({**audit, **payload, "history": history}),
                event["event_id"],
                resolution_id,
            ),
        )
        return {"ok": True, "resolution_id": resolution_id, "ruling": ruling, **event}


def _conflict(base: str, current: str) -> dict[str, Any]:
    return {"ok": False, "error": "occ_conflict", "base_revision": base, "current_revision": current}


def _proposal(db: sqlite3.Connection, proposal_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        """SELECT p.*, e.delta_json AS staging_delta, e.payload_json AS staging_payload,
                  e.base_revision AS staged_revision, e.actor_kind AS actor_kind, e.actor_id AS actor_id
           FROM proposals p JOIN audit_events e USING(proposal_id)
           WHERE p.proposal_id=? AND e.action='propose_edit'""",
        (proposal_id,),
    ).fetchone()
    if row is None:
        raise ValueError("Proposal not found.")
    staged = json.loads(row["staging_delta"])
    if (
        row["base_revision"] != row["staged_revision"]
        or row["proposer_id"] != row["actor_id"]
        or row["proposer_kind"] != row["actor_kind"]
        or _sha256(row["dry_run_diff_json"]) != staged["preview_sha256"]
        or row["delta_json"] != _json(staged["delta"])
    ):
        raise ValueError("Proposal does not match its audit event.")
    return row


def _preview(row: sqlite3.Row, current: str) -> dict[str, Any]:
    base = row["base_revision"]
    conflict = row["state"] == "pending_approval" and base != current
    return {
        "ok": True,
        "dry_run": True,
        "proposal_id": row["proposal_id"],
        "state": row["state"],
        "base_revision": base,
        "current_revision": current,
        "conflict": conflict,
        "conflicts": [_conflict(base, current)] if conflict else [],
        **json.loads(row["dry_run_diff_json"]),
    }


def _redacted_preview(preview: dict[str, Any]) -> dict[str, Any]:
    """An agent may propose text about *anyone*. Expose the shape, never quotes from the ledger."""
    result = {
        k: preview[k]
        for k in ("ok", "dry_run", "proposal_id", "state", "base_revision", "current_revision", "conflict", "conflicts")
    }
    result["living_redacted_preview"] = True
    for group in ("added", "modified", "removed"):
        result[group] = [
            {
                **{key: value for key, value in change.items() if key != "before" and key != "after"},
                **{
                    side: dict.fromkeys(change[side], "[withheld]") if change[side] is not None else None
                    for side in ("before", "after")
                },
            }
            for change in preview[group]
        ]
    return result


def propose_edit(
    db_path: str | Path,
    delta: dict[str, Any] | None = None,
    *,
    reasoning: str,
    evidence_refs: list[str],
    proposer_id: str = "local",
    proposer_kind: str = "human",
    expected_revision: str | None = None,
    entity_id: str | None = None,
    changes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stage a validated delta. Allocate only a proposal ID, never an entity, link or citation."""
    proposer_id = required(proposer_id, "proposer_id")
    if proposer_kind not in ("human", "agent"):
        raise ValueError("Use a human or agent proposer.")
    if entity_id is not None or changes is not None:
        if delta is not None:
            raise ValueError("Choose a delta or entity_id and changes.")
        delta = {"operations": [{"op": "update_entity", "entity_id": entity_id, "changes": changes}]}
    elif isinstance(delta, dict) and "op" in delta:
        delta = {"operations": [delta]}
    with _connect(db_path, write=True) as db:
        base = _meta(db)["current_revision"]
        if expected_revision is not None and expected_revision != base:
            return _conflict(expected_revision, base)
        rationale = decision(db, reasoning, evidence_refs)
        plan = plan_edits(db, delta)
        preview = _json({**plan.diff(), **rationale})
        proposal_id = _new_id(db, "P")
        db.execute(
            """INSERT INTO proposals(proposal_id,created_at_utc,proposer_id,proposer_kind,base_revision,state,
               delta_json,dry_run_diff_json,validation_issues_json) VALUES (?,?,?,?,?,'pending_approval',?,?,?)""",
            (
                proposal_id,
                _now(),
                proposer_id,
                proposer_kind,
                base,
                _json(delta),
                preview,
                _json([issue for audit in plan.grades for issue in audit["issues"]]),
            ),
        )
        event = _append_event(
            db,
            action="propose_edit",
            reviewer=proposer_id,
            actor_kind=proposer_kind,
            proposal_id=proposal_id,
            entity_ids=[],
            delta={"op": "propose_edit", "delta": delta, "preview_sha256": _sha256(preview)},
            inverse_delta={},
            payload=rationale,
            epistemic_audit={"claims": plan.grades},
        )
        diff = _preview(_proposal(db, proposal_id), base)
        return {
            "ok": True,
            "proposal_id": proposal_id,
            "base_revision": base,
            "state": "pending_approval",
            "dry_run_diff": _redacted_preview(diff) if proposer_kind == "agent" else diff,
            **event,
        }


def diff_proposal(db_path: str | Path, proposal_id: str) -> dict[str, Any]:
    """For private review: exact staged fields, including rationale and potentially sensitive text."""
    with _connect(db_path) as db:
        return _preview(_proposal(db, proposal_id), _meta(db)["current_revision"])


def workspace_list_proposals(
    db_path: str | Path,
    *,
    state: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """A metadata-only proposal queue. Never disclose even a deceased subject's free-text notes."""
    if state not in (None, "pending_approval", "approved", "rejected", "superseded"):
        raise ValueError("Unknown proposal state.")
    with _connect(db_path) as db:
        current = _meta(db)["current_revision"]
        rows = db.execute(
            """SELECT proposal_id, state, base_revision FROM proposals WHERE (? IS NULL OR state=?)
               ORDER BY created_at_utc, proposal_id LIMIT ? OFFSET ?""",
            (state, state, *_page(limit, offset)),
        )
        proposals = []
        for row in rows:
            if not re.fullmatch(r"P[0-9]{6,}", row["proposal_id"]) or not re.fullmatch(r"[a-f0-9]{16}", row["base_revision"]):
                raise ValueError("Invalid proposal metadata.")
            proposals.append({**dict(row), "conflict": row["state"] == "pending_approval" and row["base_revision"] != current})
        return {"ok": True, "current_revision": current, "redact_living": True, "proposals": proposals}


def _review_proposal(
    db_path: str | Path,
    proposal_id: str,
    reviewer: str,
    reasoning: str,
    evidence_refs: list[str] | None,
    *,
    approve: bool,
) -> dict[str, Any]:
    reviewer = required(reviewer, "reviewer")
    with _connect(db_path, write=True) as db:
        row = _proposal(db, proposal_id)
        if (
            row["state"] != "pending_approval"
            or db.execute(
                "SELECT 1 FROM audit_events WHERE proposal_id=? AND action!='propose_edit'", (proposal_id,)
            ).fetchone()
        ):
            raise ValueError("Proposal is no longer pending approval.")
        base, current = row["base_revision"], _meta(db)["current_revision"]
        if approve and base != current:
            return _conflict(base, current)
        # A stale proposal can still be rejected after the referenced batch has been retired.
        staged = json.loads(row["staging_payload"])
        if not approve and evidence_refs is None:
            rationale = {"reasoning": required(reasoning, "reasoning"), "evidence_refs": staged["evidence_refs"]}
        else:
            rationale = decision(db, reasoning, staged["evidence_refs"] if evidence_refs is None else evidence_refs)
        state = "approved" if approve else "rejected"
        if approve:
            plan = plan_edits(db, json.loads(row["delta_json"]))
            if _json({**plan.diff(), **staged}) != row["dry_run_diff_json"]:
                raise ValueError("The current fields do not match the staged preview.")
            for prefix, key in plan.allocations:
                if _new_id(db, prefix) != key:
                    raise ValueError("The planned ID is no longer available.")
            event = _append_event(
                db,
                action="apply_proposal",
                reviewer=reviewer,
                entity_ids=plan.entities,
                proposal_id=proposal_id,
                delta={"op": "apply_changes", "changes": plan.changes},
                inverse_delta={"op": "apply_changes", "changes": plan.inverse()},
                citation_ids=sorted(plan.citations | {ref for ref in rationale["evidence_refs"] if ref.startswith("C")}),
                payload={**rationale, "assertion_ids": sorted(plan.assertions)},
                epistemic_audit={"claims": plan.grades},
            )
            apply_changes(db, plan.changes, event)
        else:
            event = _append_event(
                db,
                action="reject_proposal",
                reviewer=reviewer,
                entity_ids=[],
                proposal_id=proposal_id,
                delta={"op": "reject_proposal", "proposal_id": proposal_id},
                inverse_delta={},
                payload=rationale,
            )
        notes = [{"state": state, "reviewer": reviewer, "event_id": event["event_id"], **rationale}]
        db.execute(
            "UPDATE proposals SET state=?,reviewed_by=?,reviewed_at_utc=?,review_notes=? WHERE proposal_id=?",
            (state, reviewer, _now(), _json(notes), proposal_id),
        )
        return {"ok": True, "proposal_id": proposal_id, "state": state, **event}


def approve_proposal(
    db_path: str | Path,
    proposal_id: str,
    *,
    reviewer: str,
    reasoning: str,
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Recheck the exact delta and OCC revision under the same write lock as its application."""
    return _review_proposal(db_path, proposal_id, reviewer, reasoning, evidence_refs, approve=True)


def reject_proposal(
    db_path: str | Path,
    proposal_id: str,
    *,
    reviewer: str,
    reasoning: str,
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Record a human refusal. A stale proposal is still eligible for rejection."""
    return _review_proposal(db_path, proposal_id, reviewer, reasoning, evidence_refs, approve=False)


def _blockers(db: sqlite3.Connection, original: sqlite3.Row) -> list[str]:
    """Look only at active writes. A review of a staged change never locks its proposed targets."""
    affected = set(json.loads(original["entity_ids_json"]))
    delta = json.loads(original["delta_json"])
    retiring_people = {c["entity_id"] for c in delta.get("changes", []) if c["kind"] == "entity" and c["before"] is None}
    if original["action"] == "import_batch":
        # A batch owns its suggestions even when it linked to pre-existing people.
        retiring_people = affected
    # Rulings depend on the people existing, but do not modify either person's facts.
    if original["action"] == "resolve_duplicate":
        affected.clear()
    cited = {c["citation_id"] for c in delta.get("changes", []) if c["kind"] == "citation"}
    if original["action"] in ("record_gps_assertion", "import_batch"):
        cited.update(json.loads(original["citation_ids_json"]))
    payload = json.loads(original["payload_json"] or "{}")
    assertions = set(payload.get("assertion_ids", []))
    if "assertion_id" in payload:
        assertions.add(payload["assertion_id"])
    later = db.execute(
        """SELECT e.event_id,e.action,e.entity_ids_json,e.citation_ids_json,e.payload_json FROM audit_events e
           WHERE e.seq > ? AND e.action NOT IN ('undo_event','propose_edit','reject_proposal')
             AND NOT EXISTS (SELECT 1 FROM audit_events u WHERE u.undo_of_event_id=e.event_id)
           ORDER BY e.seq""",
        (original["seq"],),
    )
    conflicts = []
    for row in later:
        later_payload = json.loads(row["payload_json"] or "{}")
        targets = retiring_people if row["action"] == "resolve_duplicate" else affected
        if (
            not targets.isdisjoint(json.loads(row["entity_ids_json"]))
            or not assertions.isdisjoint(later_payload.get("assertion_ids", []))
            or not cited.isdisjoint(json.loads(row["citation_ids_json"]))
        ):
            conflicts.append(row["event_id"])
    return conflicts


def _undo_batch(
    db: sqlite3.Connection,
    batch_id: str,
    reviewer: str,
    reasoning: str,
    evidence_refs: list[str] | None,
) -> dict[str, Any]:
    original = db.execute(
        """SELECT e.*, b.active FROM import_batches b JOIN audit_events e ON e.event_id=b.event_id
           WHERE b.batch_id=? AND e.action='import_batch'""",
        (batch_id,),
    ).fetchone()
    if not original or not original["active"]:
        return {"ok": False, "error": "batch_not_found" if not original else "batch_already_undone"}
    inverse = json.loads(original["inverse_delta_json"])
    if inverse != {"op": "deactivate_batch", "batch_id": batch_id}:
        raise ValueError("Import provenance does not match its audit event.")
    if blockers := _blockers(db, original):
        return {"ok": False, "error": "undo_conflict", "blocking_event_ids": blockers}
    event = _append_event(
        db,
        action="undo_event",
        reviewer=reviewer,
        entity_ids=json.loads(original["entity_ids_json"]),
        delta=inverse,
        inverse_delta={"op": "reactivate_batch", "batch_id": batch_id},
        undo_of_event_id=original["event_id"],
        citation_ids=json.loads(original["citation_ids_json"]),
        payload=decision(db, reasoning, [original["event_id"]] if evidence_refs is None else evidence_refs),
    )
    for table in ("import_batches", "import_records", "entity_external_ids"):
        db.execute(f"UPDATE {table} SET active=0 WHERE batch_id=?", (batch_id,))
    for table in ("assertions", "citations", "relationships", "duplicate_resolutions"):
        db.execute(f"UPDATE {table} SET active=0 WHERE origin_batch_id=?", (batch_id,))
    # Another batch may have suggested a namesake without modifying this person.
    db.execute(
        """UPDATE duplicate_resolutions SET active=0 WHERE active=1 AND ruling='pending_review'
           AND (entity_a IN (SELECT entity_id FROM entities WHERE created_batch_id=?)
             OR entity_b IN (SELECT entity_id FROM entities WHERE created_batch_id=?))""",
        (batch_id, batch_id),
    )
    retired = db.execute(
        "UPDATE entities SET deleted=1, updated_rev=? WHERE created_batch_id=?",
        (event["current_revision"], batch_id),
    ).rowcount
    return {
        "ok": True,
        "batch_id": batch_id,
        "undo_of_event_id": original["event_id"],
        "deactivated_entities": retired,
        **event,
    }


def undo_import_batch(
    db_path: str | Path,
    batch_id: str,
    *,
    reviewer: str,
    reasoning: str = "Withdraw the selected GEDCOM import as a whole.",
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Retire a whole import. Preserve the original CLI's reviewer-only invocation."""
    with _connect(db_path, write=True) as db:
        return _undo_batch(db, batch_id, reviewer, reasoning, evidence_refs)


def undo_event(
    db_path: str | Path,
    event_id: str,
    *,
    reviewer: str,
    reasoning: str,
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Apply an uncompensated event's inverse once, in the same transaction as the new audit event."""
    reviewer = required(reviewer, "reviewer")
    with _connect(db_path, write=True) as db:
        original = db.execute("SELECT * FROM audit_events WHERE event_id=?", (event_id,)).fetchone()
        if not original:
            return {"ok": False, "error": "event_not_found"}
        if db.execute("SELECT 1 FROM audit_events WHERE undo_of_event_id=?", (event_id,)).fetchone():
            return {"ok": False, "error": "event_already_undone"}
        inverse = json.loads(original["inverse_delta_json"])
        if original["action"] == "import_batch":
            return _undo_batch(db, inverse["batch_id"], reviewer, reasoning, evidence_refs)
        if original["action"] not in {"apply_proposal", "resolve_duplicate", "record_gps_assertion", "record_negative_search"}:
            raise ValueError("Only an applied research change can be undone.")
        rationale = decision(db, reasoning, [event_id] if evidence_refs is None else evidence_refs)
        if blockers := _blockers(db, original):
            return {"ok": False, "error": "undo_conflict", "blocking_event_ids": blockers}
        proposal_id = original["proposal_id"]
        event = _append_event(
            db,
            action="undo_event",
            reviewer=reviewer,
            entity_ids=json.loads(original["entity_ids_json"]),
            delta=inverse,
            inverse_delta=json.loads(original["delta_json"]),
            proposal_id=proposal_id,
            undo_of_event_id=event_id,
            citation_ids=json.loads(original["citation_ids_json"]),
            payload=rationale,
        )
        note = {"state": "superseded", "reviewer": reviewer, "event_id": event["event_id"], **rationale}
        if inverse["op"] == "apply_changes":
            row = _proposal(db, proposal_id)
            if row["state"] != "approved":
                raise ValueError("The approval does not match its audit event.")
            apply_changes(db, inverse["changes"], event)
            retired_entities = sorted(
                {c["entity_id"] for c in inverse["changes"] if c["kind"] == "entity" and c["after"] is None}
            )
            if retired_entities:
                placeholders = ",".join("?" for _ in retired_entities)
                db.execute(
                    f"""UPDATE duplicate_resolutions SET active=0 WHERE active=1 AND ruling='pending_review'
                       AND (entity_a IN ({placeholders}) OR entity_b IN ({placeholders}))""",
                    (*retired_entities, *retired_entities),
                )
            notes = [*json.loads(row["review_notes"]), note]
            db.execute(
                "UPDATE proposals SET state='superseded',review_notes=? WHERE proposal_id=?", (_json(notes), proposal_id)
            )
        elif inverse["op"] == "retire_assertion":
            db.execute("UPDATE assertions SET active=0 WHERE assertion_id=?", (inverse["assertion_id"],))
            db.execute("UPDATE citations SET active=0 WHERE citation_id=?", (inverse["citation_id"],))
        elif inverse["op"] == "retire_search":
            db.execute("UPDATE search_coverage SET active=0 WHERE search_id=?", (inverse["search_id"],))
        elif inverse["op"] == "reopen_duplicate":
            row = db.execute(
                "SELECT disambiguation_audit_json FROM duplicate_resolutions WHERE res_id=? AND active=1 AND event_id=?",
                (inverse["resolution_id"], event_id),
            ).fetchone()
            if not row:
                raise ValueError("The ruling does not match its audit event.")
            note["state"] = "pending_review"
            history = [*json.loads(row[0])["history"], note]
            updated = db.execute(
                """UPDATE duplicate_resolutions SET ruling='pending_review',decided_by=NULL,decided_at_utc=NULL,
                   event_id=?,matching_facts_json=?,conflict_explanation=NULL,disambiguation_audit_json=?
                   WHERE res_id=? AND active=1 AND event_id=?""",
                (
                    inverse["event_id"],
                    inverse["matching_facts_json"],
                    _json({"undo": note, "history": history}),
                    inverse["resolution_id"],
                    event_id,
                ),
            )
            if updated.rowcount != 1:
                raise ValueError("The ruling does not match its audit event.")
        else:
            raise ValueError("Unsupported inverse delta.")
        return {"ok": True, "undo_of_event_id": event_id, **event}
