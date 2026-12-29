"""Deterministic post-edit validator for Markdown genealogy vaults.

Pure Python stdlib parser for YAML-frontmatter Markdown person/source notes
supporting the 5-stage research pipeline (extend -> enrich -> exhaust -> audit -> distill).
"""

from __future__ import annotations

import datetime
import itertools
import math
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from .epistemic import EPISTEMIC_STATUSES, RESEARCH_STAGES
from .gedcom import _year_range
from .pii_guard import _is_link
from .privacy import _effective_reference_year, _extract_latest_year, _latest_birth_year

_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")  # for fullmatch only, see _link_targets
_LINK_START_RE = re.compile(r"\[\[(?!\[)([^\]|#]+)")  # "[[[Ann]]]" is a link in brackets
_ALLOWED_CONFIDENCES = frozenset(EPISTEMIC_STATUSES) | frozenset({"confirmed", "probable", "uncertain"})
_NOTE_TYPES = frozenset({"person", "source", "hypothesis", "context"})
_PERSON_FIELDS = frozenset({"birth_year", "birth_date", "death_year", "death_date", "deceased", "living"})
_YAML_QUOTED = r"\"[^\"]*\"|'[^']*'"
_YAML_LIST_ITEM_RE = re.compile(rf"\s*({_YAML_QUOTED}|\[\[[^\[\]]*\]\]|[^,]+)\s*(?:,|$)")
_MAX_LIST_DEPTH = 20

DEFAULT_MAX_FILE_BYTES = 512 * 1024
DEFAULT_MAX_TOTAL_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_FILES = 5000
DEFAULT_MAX_ISSUES = 1000  # listed; every issue found is still counted


class _BoundedIssues(list[dict[str, Any]]):
    """The issues of one run: the first ``limit`` of them listed, all of them counted.

    One fault of a vault makes one issue and nothing bounded how many there could be, so a note holding
    a hundred thousand broken links built a hundred thousand entries in memory and then returned them
    all. Appending through this type stops the list at ``limit`` while ``total`` and ``by_severity``
    keep counting, because the counts are the finding: ``valid`` is read from them, and a reader needs
    to be told how much is wrong and not merely how much was printed.
    """

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit
        self.total = 0
        self.by_severity: dict[str, int] = {}

    def append(self, issue: dict[str, Any]) -> None:
        self.total += 1
        severity = str(issue.get("severity", ""))
        self.by_severity[severity] = self.by_severity.get(severity, 0) + 1
        if len(self) < self.limit:
            super().append(issue)


def _strip_comment(raw: str) -> str:
    """``raw`` without a YAML comment. A "#" inside quotes or inside a word belongs to the value."""
    quoted = re.fullmatch(rf"\s*({_YAML_QUOTED})\s*(?:#.*)?", raw)
    return quoted.group(1) if quoted else re.sub(r"(?:^|\s)#.*", "", raw).strip()


def _link_targets(text: str) -> list[str]:
    """Targets of the links ``[[target]]``, ``[[target|name]]`` and ``[[target#heading]]`` in a text.

    A search with one pattern for the whole link reads the rest of the text again for every ``[[`` that nobody
    closed: seconds for 8,000 characters of ``[[``. A link holds no ``]``, so it is enough to look once at each
    piece of text before a ``]]``.
    """
    pieces = text.split("]")
    starts = [_LINK_START_RE.search(piece) for piece, after in itertools.pairwise(pieces[:-1]) if not after]
    return [start.group(1) for start in starts if start]


def _parse_scalar(raw: str, depth: int = 0) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none", "~"):
        return None
    if val.startswith("[") and val.endswith("]") and depth < _MAX_LIST_DEPTH and not _WIKILINK_RE.fullmatch(val):
        return [_parse_scalar(part, depth + 1) for part in _YAML_LIST_ITEM_RE.findall(val[1:-1])]
    if re.fullmatch(r"-?\d{1,18}", val):  # int() refuses a number of more than 4,300 digits
        return int(val)
    return val


def _parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str]:
    """Parse minimal flat/list YAML frontmatter delimited by ``---`` lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return None, text

    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            meta.setdefault(current_list_key, []).append(_parse_scalar(_strip_comment(stripped[2:])))
            continue
        if line[0].isspace():
            continue  # belongs to a nested object or a text block: "deceased: true" there is not about this person
        if ":" in line:
            key, rest = line.split(":", 1)
            k = key.strip()
            rest = _strip_comment(rest)
            if not rest:
                meta[k] = []
                current_list_key = k
            else:
                meta[k] = _parse_scalar(rest)
                current_list_key = None
    body = "\n".join(lines[end_idx + 1 :])
    return meta, body


def _refs(val: Any) -> list[str]:
    """Notes named by a frontmatter field: ``P001``, ``[[P001]]``, ``[[people/P001|Name]]`` or a list of these."""
    if isinstance(val, list):
        return [ref for item in val for ref in _refs(item)]
    text = "" if val is None else str(val).strip()
    link = _WIKILINK_RE.fullmatch(text)
    return [link.group(1).strip() if link else text] if text else []


def _years(meta: dict[str, Any], event: str) -> tuple[float, float]:
    """Earliest and latest year of ``birth`` or ``death`` that the ``_year`` and ``_date`` fields allow."""
    known = [years for part in ("year", "date") if (years := _year_range(meta.get(f"{event}_{part}")))]
    return (min(low for low, _ in known), max(high for _, high in known)) if known else (-math.inf, math.inf)


def _is_deceased(meta: dict[str, Any]) -> bool:
    """True for ``deceased: true`` or a readable death year that is not open-ended (``AFT``) or in the future."""
    found = [_extract_latest_year(meta.get(key)) for key in ("death_year", "death_date")]
    years = [year for year, _ in found if year is not None]
    known = bool(years) and max(years) <= datetime.date.today().year and not any(open_ended for _, open_ended in found)
    return meta.get("deceased") is True or known


def _read_regular_markdown_bounded(fp: Path, max_bytes: int) -> str:
    """Read a regular markdown file safely with O_NOFOLLOW, O_NONBLOCK, S_ISREG, and bounded byte read."""
    # O_NONBLOCK: opening a named pipe must not wait for somebody to write into it. Without it the
    # S_ISREG check below cannot help, because it runs after an open that is already waiting.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(str(fp), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Vault entry is not a regular file: {fp.name}")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Vault markdown file exceeds max_file_bytes ({max_bytes}): {fp.name}")
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8-sig")
    finally:
        os.close(fd)


def validate_markdown_vault(  # noqa: C901 - Cross-note checks share the vault index and issue limits.
    vault_dir: str | Path,
    *,
    reference_year: int | None = None,
    living_cutoff_years: int = 111,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    max_issues: int = DEFAULT_MAX_ISSUES,
) -> dict[str, Any]:
    """Run deterministic post-edit checks over a Markdown genealogy vault directory."""
    if reference_year is not None and (isinstance(reference_year, bool) or not isinstance(reference_year, int)):
        raise ValueError("reference_year must be an integer")
    if isinstance(living_cutoff_years, bool) or not isinstance(living_cutoff_years, int) or living_cutoff_years < 1:
        raise ValueError("living_cutoff_years must be a positive integer")

    orig_root = Path(vault_dir)
    if orig_root.is_symlink():
        raise ValueError("Symlinks are not permitted for vault_dir.")
    try:
        root_resolved = orig_root.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Vault directory not found: {orig_root}") from exc
    if not root_resolved.is_dir():
        raise FileNotFoundError(f"Vault directory not found: {orig_root}")

    ref_year = _effective_reference_year(reference_year)
    issues = _BoundedIssues(max_issues)
    notes: dict[str, dict[str, Any]] = {}
    stems: dict[str, str] = {}
    md_files: list[Path] = []
    attachments: set[str] = set()
    skipped_symlinks = 0

    def unreadable(exc: OSError) -> None:
        folder = Path(exc.filename).relative_to(root_resolved).as_posix()
        issues.append(
            {
                "code": "unreadable_folder",
                "severity": "error",
                "file": folder,
                "message": f"Folder was not checked: {exc.strerror}.",
            }
        )

    for dirpath, dirnames, filenames in os.walk(root_resolved, onerror=unreadable, followlinks=False):
        cur_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.startswith("."):
                continue
            sub = cur_dir / d
            if _is_link(sub):
                skipped_symlinks += 1
                rel_dir = str(sub.relative_to(root_resolved)).replace("\\", "/")
                issues.append(
                    {
                        "code": "symlink_rejected",
                        "severity": "error",
                        "file": rel_dir,
                        "message": "Symlinked subdirectory is not permitted inside vault.",
                    }
                )
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if fname.startswith(".") or not fname.lower().endswith(".md"):
                attachments.add(fname)
                continue
            fp = cur_dir / fname
            rel = str(fp.relative_to(root_resolved)).replace("\\", "/")
            if fp.is_symlink():
                skipped_symlinks += 1
                issues.append(
                    {
                        "code": "symlink_rejected",
                        "severity": "error",
                        "file": rel,
                        "message": "Symlinked markdown file is not permitted inside vault.",
                    }
                )
                continue
            fp_resolved = fp.resolve(strict=True)
            if not fp_resolved.is_relative_to(root_resolved):
                skipped_symlinks += 1
                issues.append(
                    {
                        "code": "path_escape_rejected",
                        "severity": "error",
                        "file": rel,
                        "message": "File resolves outside vault root.",
                    }
                )
                continue
            md_files.append(fp_resolved)
            if len(md_files) > max_files:
                raise ValueError(f"Vault exceeds max_files limit ({max_files}).")

    # Pass 1: parse frontmatter, check required fields and duplicate IDs
    total_bytes_read = 0
    for fp in md_files:
        rel = str(fp.relative_to(root_resolved)).replace("\\", "/")
        try:
            text = _read_regular_markdown_bounded(fp, max_file_bytes)
        except UnicodeDecodeError:
            issues.append(
                {
                    "code": "unreadable_note",
                    "severity": "error",
                    "file": rel,
                    "message": "Note is not UTF-8 text and was not checked.",
                }
            )
            continue
        total_bytes_read += len(text.encode("utf-8"))
        if total_bytes_read > max_total_bytes:
            raise ValueError(f"Vault exceeds max_total_bytes limit ({max_total_bytes}).")
        meta, body = _parse_frontmatter(text)
        if meta is None:
            issues.append(
                {
                    "code": "missing_frontmatter",
                    "severity": "error",
                    "file": rel,
                    "message": "Missing valid --- YAML frontmatter.",
                }
            )
            continue
        raw_id = meta.get("id")
        note_id = (
            raw_id.strip()
            if isinstance(raw_id, str) and raw_id.strip()
            else (str(raw_id) if isinstance(raw_id, int) and not isinstance(raw_id, bool) else fp.stem)
        )
        raw_type = meta.get("type")
        note_type = raw_type.strip().lower() if isinstance(raw_type, str) else ""
        if not note_type:
            issues.append(
                {
                    "code": "missing_note_type",
                    "severity": "error",
                    "file": rel,
                    "message": "Frontmatter missing required 'type' (person|source|hypothesis|context).",
                }
            )
        elif note_type not in _NOTE_TYPES:
            issues.append(
                {
                    "code": "unknown_note_type",
                    "severity": "error" if _PERSON_FIELDS & meta.keys() else "warning",
                    "file": rel,
                    "message": f"Unknown type {note_type!r}; person checks run only for type 'person'.",
                }
            )
        if note_id in notes:
            issues.append(
                {"code": "duplicate_note_id", "severity": "error", "file": rel, "message": f"Duplicate note id {note_id!r}."}
            )
            continue
        notes[note_id] = {"id": note_id, "type": note_type, "file": rel, "meta": meta, "body": body}
        stems[fp.stem] = note_id
    stems.update({note_id: note_id for note_id in notes})  # an id wins over a file name
    if not md_files:
        issues.append(
            {
                "code": "no_notes_found",
                "severity": "error",
                "file": ".",
                "message": "No Markdown note (*.md) found; nothing was checked.",
            }
        )

    def resolve(ref: str) -> str | None:
        """Id of the note a wikilink or a frontmatter field names, with or without folder and ``.md``."""
        name = ref.strip().rstrip("\\")  # "[[P001\\|Name]]" inside a table
        return stems.get(name) or stems.get(re.sub(r"\.md$", "", PurePosixPath(name).name, flags=re.IGNORECASE))

    # Pass 2: cross-reference, chronology, cycle, epistemic, stage, and privacy checks
    people = {nid: n for nid, n in notes.items() if n["type"] == "person"}
    parent_graph: dict[str, dict[str, None]] = {nid: {} for nid in people}  # ids in order, without repeats

    for nid, note in notes.items():
        meta = note["meta"]
        rel = note["file"]

        # Broken wikilinks
        for target in _link_targets(note["body"]):
            clean_target = target.strip()
            if resolve(clean_target) is None and PurePosixPath(clean_target).name not in attachments:
                issues.append(
                    {
                        "code": "broken_wikilink",
                        "severity": "error",
                        "file": rel,
                        "message": f"Broken wikilink [[{clean_target}]].",
                    }
                )

        if note["type"] != "person":
            continue

        raw_name = meta.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            issues.append(
                {"code": "missing_person_name", "severity": "error", "file": rel, "message": "Person note missing 'name'."}
            )

        # Research stage rubric
        raw_stage = meta.get("research_status")
        stage = raw_stage.strip().lower() if isinstance(raw_stage, str) else ""
        if stage and stage not in RESEARCH_STAGES:
            issues.append(
                {
                    "code": "invalid_research_stage",
                    "severity": "error",
                    "file": rel,
                    "message": f"Invalid research_status {stage!r}; expected one of {list(RESEARCH_STAGES)}.",
                }
            )

        # Confidence validation
        raw_conf = meta.get("confidence")
        conf = raw_conf.strip().lower() if isinstance(raw_conf, str) else ""
        if conf and conf not in _ALLOWED_CONFIDENCES:
            issues.append(
                {
                    "code": "invalid_confidence",
                    "severity": "error",
                    "file": rel,
                    "message": f"Invalid confidence {conf!r}.",
                }
            )

        # Duplicate children / broken parent & source links
        parents = _refs(meta.get("parents"))
        children = [resolve(ref) or ref for ref in _refs(meta.get("children"))]
        sources = _refs(meta.get("sources"))

        if len(children) != len(set(children)):
            issues.append(
                {
                    "code": "duplicate_child_link",
                    "severity": "error",
                    "file": rel,
                    "message": "Duplicate child link listed in frontmatter.",
                }
            )
        for child in children:
            if child in people:
                parent_graph[child][nid] = None
            elif child not in notes:
                issues.append(
                    {"code": "broken_child_link", "severity": "error", "file": rel, "message": f"Missing child note {child!r}."}
                )

        for p_ref in parents:
            pid = resolve(p_ref)
            if pid == nid:
                issues.append(
                    {
                        "code": "self_parent",
                        "severity": "error",
                        "file": rel,
                        "message": f"Person {nid!r} lists itself as parent.",
                    }
                )
            elif pid is None:
                issues.append(
                    {
                        "code": "broken_parent_link",
                        "severity": "error",
                        "file": rel,
                        "message": f"Missing parent note {p_ref!r}.",
                    }
                )
            if pid in people:
                parent_graph[nid][pid] = None

        for s_ref in sources:
            if resolve(s_ref) is None:
                issues.append(
                    {
                        "code": "broken_source_link",
                        "severity": "error",
                        "file": rel,
                        "message": f"Missing source note {s_ref!r}.",
                    }
                )

        # Uncited factual claims (birth/death/parents without any source). A person is no source.
        birth, death = _years(meta, "birth"), _years(meta, "death")
        dated = any(math.isfinite(year) for year in (*birth, *death))
        if (dated or parents) and all(resolve(ref) in people for ref in sources):
            issues.append(
                {
                    "code": "uncited_fact",
                    "severity": "warning",
                    "file": rel,
                    "message": "Person asserts dates or parent links with zero cited sources.",
                }
            )

        # Chronology & lifespan checks: only what no reading of the dates allows
        if death[1] < birth[0]:
            issues.append(
                {
                    "code": "death_before_birth",
                    "severity": "error",
                    "file": rel,
                    "message": f"Death year {death[1]} precedes birth year {birth[0]}.",
                }
            )
        elif death[0] - birth[1] > 115:
            issues.append(
                {
                    "code": "implausible_lifespan",
                    "severity": "warning",
                    "file": rel,
                    "message": f"Implausible lifespan ({death[0] - birth[1]} years).",
                }
            )

        # Living-person privacy guard (fail-closed: open-ended AFT/FROM dates and non-True deceased fail closed)
        if not _is_deceased(meta):
            born = _latest_birth_year({"birth": meta.get("birth_date"), "birth_year": meta.get("birth_year")})
            is_living = born is None or born > ref_year - living_cutoff_years
            if is_living and not (meta.get("living") is True or meta.get("redacted") is True):
                issues.append(
                    {
                        "code": "unmarked_living_person",
                        "severity": "error",
                        "file": rel,
                        "message": f"Likely living person (cutoff {living_cutoff_years}y) must set living: true or redacted: true.",
                    }
                )

    # Pass 3: parent-child age sanity and multi-node ancestor cycle detection
    for nid, parent_ids in parent_graph.items():
        child_born = _years(people[nid]["meta"], "birth")
        for pid in parent_ids:
            parent_born = _years(people[pid]["meta"], "birth")
            youngest, oldest = child_born[0] - parent_born[1], child_born[1] - parent_born[0]
            if oldest < 12 or youngest > 70:
                issues.append(
                    {
                        "code": "implausible_parent_age",
                        "severity": "warning",
                        "file": people[nid]["file"],
                        "message": f"Parent {pid!r} age at child birth is {oldest if oldest < 12 else youngest} years.",
                    }
                )

    # Cycle detection (3-color DFS)
    color: dict[str, int] = {}
    for nid in people:
        if color.get(nid, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(nid, 0)]
        path_set: set[str] = set()
        while stack:
            cur, state = stack.pop()
            if state == 0:
                if color.get(cur, 0) == 2:
                    continue
                color[cur] = 1
                path_set.add(cur)
                stack.append((cur, 1))
                for pid in parent_graph[cur]:
                    if pid in path_set:
                        issues.append(
                            {
                                "code": "ancestor_cycle",
                                "severity": "error",
                                "file": people[cur]["file"],
                                "message": f"Ancestor cycle detected involving {cur!r} -> {pid!r}.",
                            }
                        )
                    elif color.get(pid, 0) == 0:
                        stack.append((pid, 0))
            else:
                path_set.discard(cur)
                color[cur] = 2

    # From the counts, never from the list, which stops at max_issues.
    return {
        "valid": issues.by_severity.get("error", 0) == 0,
        "vault_dir": str(root_resolved),
        "notes_checked": len(md_files),
        "people_count": len(people),
        "skipped_symlinks": skipped_symlinks,
        "error_count": issues.by_severity.get("error", 0),
        "warning_count": issues.by_severity.get("warning", 0),
        "issue_count": issues.total,
        "issues_truncated": issues.total > len(issues),
        "issues": list(issues),
    }
