"""Command-line interface for open-genealogy-kit (``open-genealogy``).

All commands default to offline execution and living-person privacy redaction.
"""

from __future__ import annotations

import argparse
import csv
import heapq
import io
import json
import os
import sqlite3
import stat
import sys
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Never

from . import __version__
from . import workspace as ws
from ._installation import _doctor, _read_sample
from .ahnentafel import build_ahnentafel_tracker, render_ahnentafel_markdown
from .archives import build_archive_search_urls, list_open_archives, query_open_archive
from .atlas import build_atlas_payload, export_atlas_html, render_atlas_html
from .citations import SUPPORTED_SOURCE_TYPES, format_citation
from .dna import analyze_shared_cm, check_xdna_inheritance
from .epistemic import (
    _refuse_unknown_fields,
    apply_atomic_delta,
    apply_delta_file,
    evaluate_blind_verification,
    evaluate_disambiguation,
    grade_epistemic_claim,
    summarize_negative_coverage,
)
from .gedcom import (
    MAX_GEDCOM_BYTES,
    GedcomTree,
    _build_parent_map,
    decode_gedcom,
    diff_trees,
    parse_gedcom,
    parse_genealogy_date,
    search_people,
    trace_lineage,
    validate_gedcom,
)
from .gedcom_writer import _require_local_path, export_gedcom_file
from .gps import evaluate_gps
from .ingest import PLATFORMS, import_gedcom
from .land_records import build_land_search_links
from .pii_guard import _is_link, scan_path_for_pii
from .places_bundle import export_places_bundle
from .privacy import redact_tree
from .vault_validator import validate_markdown_vault

EXIT_PROBLEM_FOUND = 3  # with --strict; 1 is a command that failed, 2 a wrong option
AUDIT_LIMIT = 5
AUDIT_MESSAGE_CHARS = 200


class _ArgumentParser(argparse.ArgumentParser):
    intermixed = False

    def parse_known_args(self, args: Iterable[str] | None = None, namespace: Any = None) -> tuple[Any, list[str]]:
        # An optional file before a required XREF must also accept "FILE --json XREF".
        # Only leaf parsers can use intermixed parsing. On 3.11 it calls back here
        # and can reinterpret a literal "--no-redact" after the end of options.
        argv = None if args is None else list(args)
        if not self.intermixed or (argv is not None and "--" in argv):
            return super().parse_known_args(argv, namespace)
        self.intermixed = False
        try:
            return self.parse_known_intermixed_args(argv, namespace)
        finally:
            self.intermixed = True


class _JsonArgumentParser(_ArgumentParser):
    """Subparsers inherit this class, including when parsing fails before --json."""

    def error(self, message: str) -> Never:
        raise argparse.ArgumentError(None, message)


def _add_gedcom_input(parser: _ArgumentParser) -> None:
    parser.intermixed = True
    parser.add_argument("file", nargs="?", help="Path to .ged file (default: the only .ged file in the directory)")
    parser.add_argument(
        "--gedcom-dir", type=Path, help="Directory to search (default: OPEN_GENEALOGY_GEDCOM_DIR or current directory)"
    )
    parser.add_argument("--no-redact", action="store_true", help="Disable living-person redaction (unsafe for sharing)")
    parser.add_argument("--reference-year", type=int, help="Reference year for the 110-year living heuristic")


def _gedcom_candidates(directory: Path) -> list[str]:
    """Discover direct, regular files without following links to a different tree."""
    # On Windows even listing a UNC directory can initiate a network connection.
    if os.name == "nt" and (
        os.path.normpath(directory).startswith(("\\\\", "\\??\\")) or str(directory.absolute()).startswith("\\\\")
    ):
        raise ValueError("Automatic GEDCOM selection refuses network or device paths")
    if _is_link(directory):
        raise ValueError("Automatic GEDCOM selection does not follow symbolic links or junctions")
    return sorted(
        str(path) for path in directory.iterdir() if path.suffix.lower() == ".ged" and stat.S_ISREG(path.lstat().st_mode)
    )


def _read_text(path_str: str) -> str:
    return Path(path_str).read_text(encoding="utf-8-sig")


def _load_tree(path_str: str) -> GedcomTree:
    with open(path_str, "rb") as fh:
        data = fh.read(MAX_GEDCOM_BYTES + 1)
    if len(data) > MAX_GEDCOM_BYTES:
        raise ValueError(f"{path_str} exceeds the maximum size of {MAX_GEDCOM_BYTES} bytes")
    return parse_gedcom(decode_gedcom(data))


def _load_people(path_str: str) -> GedcomTree:
    """Like :func:`_load_tree`, but an HTML page or an empty file is an error, not a tree without people."""
    tree = _load_tree(path_str)
    if not tree.individuals:
        raise ValueError(f"No individual record found in {path_str}; this may not be a GEDCOM file")
    return tree


def _living_cutoff(raw: str) -> int:
    years = int(raw)
    if years < 110:
        raise argparse.ArgumentTypeError("must be at least 110; use --no-redact to show living people on purpose")
    return years


def _page_limit(raw: str) -> int:
    limit = int(raw)
    if not 1 <= limit <= 1000:
        raise argparse.ArgumentTypeError("must be between 1 and 1000")
    return limit


def _page_offset(raw: str) -> int:
    offset = int(raw)
    if offset < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return offset


def _validation_page(report: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """Filter before paging. Keep ok and the full summary even on an empty page."""
    issues = report["issues"]
    matches = issues if args.severity == "all" else [i for i in issues if i["severity"] == args.severity]
    end = args.offset + args.limit
    page = matches[args.offset : end]
    return {
        **report,
        "issues": page,
        "pagination": {
            "severity": args.severity,
            "limit": args.limit,
            "offset": args.offset,
            "total": len(issues),
            "matched": len(matches),
            "returned": len(page),
            "omitted": len(matches) - len(page),
            "next_offset": end if end < len(matches) else None,
        },
    }


def _issue_priority(issue: dict[str, Any]) -> int:
    if issue["severity"] == "error":
        return 0 if issue["code"] == "ancestry_cycle" else 1
    return {"parse_warning": 2, "duplicate_candidate": 3}.get(issue["code"], 4)


def _audit(tree: GedcomTree, file: str, *, redact_living: bool = True, reference_year: int | None = None) -> dict[str, Any]:
    """Summarize the entire forest, including disconnected families, without printing profiles."""
    report = validate_gedcom(tree, redact_living=redact_living, reference_year=reference_year)
    issues = report["issues"]
    findings = heapq.nsmallest(AUDIT_LIMIT, issues, key=_issue_priority)
    for issue in findings:
        # One duplicate group can name thousands of records in a single message.
        if len(issue["message"]) > AUDIT_MESSAGE_CHARS:
            issue["message"] = issue["message"][: AUDIT_MESSAGE_CHARS - 1] + "…"
            issue["message_truncated"] = True

    parents = _build_parent_map(tree.individuals, tree.families)
    walls: list[dict[str, Any]] = []
    wall_count = 0
    for xref in tree.individuals:
        pair = parents.get(xref, (None, None))
        if None in pair:
            wall_count += 1
            if len(walls) < AUDIT_LIMIT:
                missing = [role for role, parent in zip(("father", "mother"), pair, strict=True) if parent is None]
                walls.append({"xref": xref, "missing_parents": missing})

    # Supply argv, never shell code. A filename beginning with "-" is still data.
    path = file if len(file) <= 256 else "FILE"
    severity = "all" if report["ok"] else "error"
    commands = [["open-genealogy", "validate", "--json", "--severity", severity, "--", path]]
    if walls:
        commands.append(["open-genealogy", "ahnentafel", "--json", "--", path, walls[0]["xref"]])
    return {
        "ok": report["ok"],
        "redact_living": redact_living,
        "summary": {**report["summary"], "brick_walls": wall_count},
        "parser_warning_count": tree.warning_count,
        "issues": findings,
        "issues_omitted": len(issues) - len(findings),
        "brick_walls": walls,
        "brick_walls_omitted": wall_count - len(walls),
        "next_commands": commands,
    }


def _demo(output_dir: Path | None) -> dict[str, Any]:
    raw, tree = _read_sample()
    payload = build_atlas_payload(tree, title="Open Genealogy Kit — Synthetic Family Atlas")
    html = render_atlas_html(payload)
    if output_dir is None:
        directory = Path(tempfile.mkdtemp(prefix="open-genealogy-demo-", dir=Path.cwd()))
    else:
        directory = output_dir.absolute()
        directory.mkdir(parents=True, exist_ok=True)
    sample = directory / "sample.ged"
    atlas = directory / "atlas.html"
    for path in (sample, atlas):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Refusing to replace {path}. Choose another --output-dir.")
    # Keep the sample available for follow-up commands, even after a temporary uvx install.
    with sample.open("xb") as stream:
        stream.write(raw)
    with atlas.open("x", encoding="utf-8") as page:
        page.write(html)
    return {
        "ok": True,
        "output_dir": str(directory),
        "sample_path": str(sample),
        "output_path": str(atlas),
        "bytes_written": atlas.stat().st_size,
        "redact_living": payload["redact_living"],
        "audit": _audit(tree, str(sample)),
    }


def _found_a_problem(command: str, result: dict[str, Any]) -> bool:
    """What ``--strict`` turns into exit code 3."""
    if command == "pii-scan":
        return not (result["clean"] and result["complete"])  # a file that was not read may hold anything
    return not next(result[key] for key in ("accepted", "valid", "ok") if key in result)


def _text_lines(value: Any, indent: str = "") -> Iterator[str]:
    """Render the same redacted data as a labelled, indented list."""
    if isinstance(value, dict) and value:
        for key, item in value.items():
            label = _text_value(key)
            if label.islower() and label.isidentifier():
                label = label.replace("_", " ").capitalize()
            if isinstance(item, (list, dict)) and item:
                yield f"{indent}{label}:"
                yield from _text_lines(item, indent + "  ")
            else:
                yield f"{indent}{label}: {_text_value(item)}"
    elif isinstance(value, list) and value:
        for item in value:
            if isinstance(item, list):
                # Keep each suggested argv together, without making it a shell command.
                yield f"{indent}- {json.dumps(item, ensure_ascii=False)}"
                continue
            lines = _text_lines(item, indent + "  ")
            yield f"{indent}- {next(lines).lstrip()}"
            yield from lines
    else:
        yield indent + _text_value(value)


def _json_argument(raw: str) -> Any:
    """Workspace options accept inline JSON or a path to a local JSON document."""
    return json.loads(raw if raw.lstrip().startswith(("{", "[")) else _read_text(raw))


def _print_archive_csv(archives: list[dict[str, Any]]) -> None:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("id", "name", "region", "category", "automation", "url"))
    for entry in archives:
        fields = (
            entry["id"],
            entry["name"],
            entry["region"],
            "; ".join(entry["categories"]),
            entry["automation_decision"],
            entry["homepage"],
        )
        writer.writerow("'" + cell if cell.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else cell for cell in fields)
    # Avoid translating CSV's CRLF a second time on Windows.
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(output.getvalue().encode("utf-8"))
    else:
        sys.stdout.write(output.getvalue())


def _workspace_command(args: argparse.Namespace) -> dict[str, Any]:  # noqa: C901 - Dispatch workspace subcommands.
    cmd = args.workspace_cmd
    if cmd == "init":
        return ws.init_workspace(args.db)
    if cmd == "import":
        return import_gedcom(args.db, args.file, platform=args.platform, reviewer=args.reviewer)
    if cmd == "summary":
        return ws.workspace_summary(args.db)
    if cmd == "entities":
        return ws.workspace_entities(args.db, kind=args.kind, limit=args.limit, offset=args.offset)
    if cmd == "audit":
        return ws.workspace_audit(args.db, limit=args.limit, offset=args.offset, include_decisions=args.include_decisions)
    if cmd == "list-proposals":
        return ws.workspace_list_proposals(args.db, state=args.state, limit=args.limit, offset=args.offset)
    if cmd == "diff-proposal":
        return ws.diff_proposal(args.db, args.proposal_id)
    if cmd == "questions":
        report = ws.build_questions_report(args.db, args.root, args.format, args.living_cutoff, not args.no_redact)
        if args.output is not None:
            ws.write_questions_report(args.db, args.output, report)
        return {
            "ok": True,
            "format": args.format,
            "redact_living": not args.no_redact,
            **({"report": report} if args.output is None else {"output": args.output}),
        }
    refs = _json_argument(args.evidence_refs) if args.evidence_refs is not None else args.evidence_ref
    decision = {"reasoning": args.reasoning, "evidence_refs": refs}
    if cmd == "undo-import":
        return ws.undo_import_batch(args.db, args.batch_id, reviewer=args.reviewer, **decision)
    if cmd == "record-evidence":
        citation = args.source_citation
        if citation.lstrip().startswith("{"):
            citation = _json_argument(citation)
        return ws.record_gps_assertion(
            args.db,
            args.entity_id,
            claim_type=args.claim_type,
            value=args.value,
            source_citation=citation,
            source_type=args.source_type,
            information_type=args.information_type,
            evidence_type=args.evidence_type,
            source_id=args.source_id,
            derived_from=args.derived_from,
            analysis=args.analysis,
            status=args.status,
            basis=args.basis,
            resolved=args.resolved,
            resolution_rationale=args.resolution_rationale,
            reviewer=args.reviewer,
            **decision,
        )
    if cmd == "record-negative-search":
        return ws.record_negative_search(
            args.db,
            args.entity_id,
            archive_id=args.archive_id,
            collection=args.collection,
            query=args.query,
            date_range=args.date_range,
            status=args.status,
            hits=args.hits,
            notes=args.notes,
            reviewer=args.reviewer,
            **decision,
        )
    if cmd == "propose":
        if (args.delta is None) == (args.delta_json is None):
            raise ValueError("Supply one delta file or --delta-json.")
        return ws.propose_edit(
            args.db,
            _json_argument(args.delta or args.delta_json),
            proposer_id=args.proposer,
            expected_revision=args.expected_revision,
            **decision,
        )
    if cmd in {"approve", "reject"}:
        review = ws.approve_proposal if cmd == "approve" else ws.reject_proposal
        return review(args.db, args.proposal_id, reviewer=args.reviewer, **decision)
    if cmd == "resolve-duplicate":
        return ws.resolve_duplicate(
            args.db,
            args.resolution_id,
            ruling=args.ruling,
            reviewer=args.reviewer,
            corroborating_facts=_json_argument(args.corroborating_facts),
            conflict_explanation=args.conflict_explanation,
            **decision,
        )
    if cmd == "undo":
        return ws.undo_event(args.db, args.event_id, reviewer=args.reviewer, **decision)
    raise ValueError("Unknown workspace command")


def _text_value(value: Any) -> str:
    if value is None or (isinstance(value, (list, dict)) and not value):
        return "(none)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value)
    return text if text.isprintable() else json.dumps(text, ensure_ascii=False)


def _print_output(data: dict[str, Any], args: argparse.Namespace) -> None:
    if args.as_json:
        print(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    elif args.out_format == "text":
        print("\n".join(_text_lines(data)))
    elif args.out_format == "csv":
        _print_archive_csv(data["archives"])
    elif args.out_format == "markdown":
        print(render_ahnentafel_markdown(data), end="")
        if count := data.get("parser_warning_count"):
            print(f"\n> {count} parts of the GEDCOM file could not be read. Run `open-genealogy validate`.")
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


def build_parser(*, json_errors: bool = False) -> argparse.ArgumentParser:
    parser_class = _JsonArgumentParser if json_errors else _ArgumentParser
    parser = parser_class(
        prog="open-genealogy",
        description="Zero-dependency genealogy toolkit: GEDCOM, GPS evidence, DNA cM, citations, and open archives.",
        allow_abbrev=False,
    )
    version = json.dumps({"version": __version__}) if json_errors else f"open-genealogy {__version__}"
    parser.add_argument("--version", action="version", version=version)
    parser.set_defaults(as_json=False, out_format="json")

    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Audit a bundled synthetic tree and write an offline HTML atlas", allow_abbrev=False)
    p_demo.add_argument("-o", "--output-dir", type=Path, help="Destination (default: new open-genealogy-demo-* directory here)")
    sub.add_parser(
        "doctor", help="Check Python, installed packages, bundled data, and optional MCP startup offline", allow_abbrev=False
    )

    # parse
    p_parse = sub.add_parser("parse", help="Parse a GEDCOM 5.5.1/7.0 file", allow_abbrev=False)
    _add_gedcom_input(p_parse)

    # validate
    p_val = sub.add_parser(
        "validate", help="Audit a GEDCOM file for errors, cycles, and timeline conflicts", allow_abbrev=False
    )
    _add_gedcom_input(p_val)
    p_val.add_argument("--severity", choices=("all", "error", "warning"), default="all", help="Filter before paging")
    p_val.add_argument("--limit", type=_page_limit, default=25, help="Issues to return (1 to 1000, default: 25)")
    p_val.add_argument("--offset", type=_page_offset, default=0, help="Matching issues to skip (default: 0)")

    p_audit = sub.add_parser(
        "audit", help="Summarize a tree, priority findings, missing parents, and next commands", allow_abbrev=False
    )
    _add_gedcom_input(p_audit)

    # trace
    p_trace = sub.add_parser("trace", help="Trace ancestors, descendants, or both from an individual XREF", allow_abbrev=False)
    _add_gedcom_input(p_trace)
    p_trace.add_argument("xref", help="Individual XREF, e.g. @I1@")
    p_trace.add_argument("--direction", choices=("ancestors", "descendants", "both"), default="ancestors")
    p_trace.add_argument("--max-generations", type=int, default=8)

    # search
    p_search = sub.add_parser("search", help="Search individuals in a GEDCOM file", allow_abbrev=False)
    _add_gedcom_input(p_search)
    p_search.add_argument("query", help="Name, Soundex token, place, or year/range")
    p_search.add_argument("--limit", type=int, default=25)

    # diff
    p_diff = sub.add_parser("diff", help="Compare two GEDCOM files", allow_abbrev=False)
    _add_gedcom_input(p_diff)
    p_diff.add_argument("file_b", help="Second .ged file")

    # date
    p_date = sub.add_parser("date", help="Parse and normalize a genealogy date string", allow_abbrev=False)
    p_date.add_argument("raw_date", help="GEDCOM date string, e.g. 'BET 1870 AND 1875'")

    # gps
    p_gps = sub.add_parser("gps", help="Evaluate a JSON GPS evidence ledger file", allow_abbrev=False)
    p_gps.add_argument("ledger_json", help="Path to JSON file with subject, assertions, and searches")

    # dna
    p_dna = sub.add_parser("dna", help="Analyze shared autosomal centiMorgans (Shared cM v4)", allow_abbrev=False)
    p_dna.add_argument("shared_cm", type=float, help="Shared cM value (>0 to 3750)")
    p_dna.add_argument("--segments", type=int, default=None, help="Optional number of shared segments")
    p_dna.add_argument("--endogamy", action="store_true", help="Flag suspected endogamy / pedigree collapse")

    # xdna
    p_xdna = sub.add_parser("xdna", help="Validate an X-DNA inheritance path (e.g. M F M F)", allow_abbrev=False)
    p_xdna.add_argument("path", nargs="+", help="Sequence of M/F biological sexes from tester to ancestor")

    # cite
    p_cite = sub.add_parser("cite", help="Format an Evidence Explained-style genealogy citation", allow_abbrev=False)
    p_cite.add_argument("source_type", choices=SUPPORTED_SOURCE_TYPES)
    p_cite.add_argument("--fields-json", required=True, help="JSON object string or path to JSON file of citation fields")

    # land
    p_land = sub.add_parser(
        "land", help="Build GLO patent links, a citation stub and land research leads offline", allow_abbrev=False
    )
    p_land.add_argument("--surname", required=True)
    p_land.add_argument("--given-name", default="")
    p_land.add_argument("--state", default="", help="Two-letter US state code, e.g. OK")
    p_land.add_argument("--county", default="", help="County name as listed in GLO (requires --state)")
    p_land.add_argument("--township", default="", help="PLSS township, e.g. 10N or 0100N (requires --state)")
    p_land.add_argument("--range", default="", help="PLSS range, e.g. 3E or 0030E (requires --state)")
    p_land.add_argument("--section", type=int, help="Section 1–36 (requires township and range)")
    p_land.add_argument("--meridian", default="", help="Two-digit GLO meridian code (requires --state)")
    p_land.add_argument("--date-from", default="", help="First date, YYYY or YYYY-MM-DD")
    p_land.add_argument("--date-to", default="", help="Last date, YYYY or YYYY-MM-DD")
    p_land.add_argument("--nation", default="", help="Five Tribes nation for the Oklahoma Dawes index")
    p_land.add_argument("--dawes-roll", default="", help="Approved Dawes enrollment number for an allotment jacket")

    # archives
    p_arch = sub.add_parser(
        "archives", help="Browse the archive catalog, build search links, or opt-in query", allow_abbrev=False
    )
    arch_sub = p_arch.add_subparsers(dest="archives_cmd", required=True)

    p_al = arch_sub.add_parser("list", help="List the archives of the catalog", allow_abbrev=False)
    p_al.add_argument("--region", default=None)
    p_al.add_argument("--category", default=None)
    p_al.add_argument("--api-only", action="store_true")

    p_au = arch_sub.add_parser("urls", help="Build search links offline", allow_abbrev=False)
    p_au.add_argument("--surname", default="")
    p_au.add_argument("--given-name", default="")
    p_au.add_argument("--birth-year", type=int, default=None)
    p_au.add_argument("--location", default="")
    p_au.add_argument("--region", default=None)

    p_aq = arch_sub.add_parser("query", help="Opt-in online query against an allowlisted API archive", allow_abbrev=False)
    p_aq.add_argument("archive_id", help="Archive ID from `archives list --api-only`")
    p_aq.add_argument("--query", default="")
    p_aq.add_argument("--surname", default="")
    p_aq.add_argument("--given-name", default="")
    p_aq.add_argument("--limit", type=int, default=10)
    p_aq.add_argument("--online", action="store_true", help="Explicitly opt in to HTTPS query")
    p_aq.add_argument("--timeout", type=float, default=10.0)

    # ahnentafel
    p_ahn = sub.add_parser(
        "ahnentafel", help="Build a backward-only Ahnentafel ancestor & brick-wall tracker", allow_abbrev=False
    )
    _add_gedcom_input(p_ahn)
    p_ahn.add_argument("xref", help="Root individual XREF, e.g. @I1@")
    p_ahn.add_argument("--max-generations", type=int, default=6)

    # export-atlas
    p_atl = sub.add_parser(
        "export-atlas", help="Export a self-contained offline zero-CDN HTML genealogy atlas", allow_abbrev=False
    )
    _add_gedcom_input(p_atl)
    p_atl.add_argument("--output", "-o", required=True, help="Output .html file path")
    p_atl.add_argument("--root", default=None, help="Optional root individual XREF for pedigree tab")
    p_atl.add_argument("--title", default="Genealogy Research Atlas", help="HTML document title")
    p_atl.add_argument("--max-generations", type=int, default=6)
    p_atl.add_argument(
        "--living-cutoff",
        type=_living_cutoff,
        default=110,
        help="Years after a birth until which a person counts as living (110 or more)",
    )

    # Require the full spelling of --no-redact and --overwrite.
    p_ged = sub.add_parser(
        "export-gedcom", allow_abbrev=False, help="Write a GEDCOM copy with living people redacted by default"
    )
    _add_gedcom_input(p_ged)
    p_ged.add_argument("--output", "-o", required=True, help="Destination file, separate from the source")
    p_ged.add_argument("--gedcom-version", choices=("5.5.1", "7.0"), required=True)
    p_ged.add_argument("--root", help="Export a branch starting at this individual XREF")
    p_ged.add_argument("--direction", choices=("ancestors", "descendants", "both"), default="both")
    p_ged.add_argument("--max-generations", type=int, default=20, help="Steps from the root (0 to 20)")
    p_ged.add_argument("--living-cutoff", type=_living_cutoff, default=110, help="Years after birth to protect (at least 110)")
    p_ged.add_argument("--overwrite", action="store_true", help="Replace an existing destination file")

    # export-places-bundle
    p_places = sub.add_parser(
        "export-places-bundle",
        allow_abbrev=False,
        help="Export grounded records, GeoJSON and an anonymous redaction report offline",
    )
    p_places.add_argument("ledger_json", help="Local JSON ledger with reference_year, individuals and records")
    p_places.add_argument("--output", "-o", required=True, help="Dedicated bundle directory")
    p_places.add_argument("--force", action="store_true", help="Replace an existing places bundle")
    p_places.add_argument("--strict", action="store_true", help="Write nothing and exit 3 if any record is held back")

    # epistemic-check
    p_epi = sub.add_parser(
        "epistemic-check", help="Audit an Epistemic Schema v2 claim or blind verifier JSON file", allow_abbrev=False
    )
    p_epi.add_argument("claim_json", help="Path to JSON file containing a claim (and optional verifier_packet)")

    # disambiguate-check
    p_dis = sub.add_parser("disambiguate-check", help="Audit a namesake disambiguation ledger JSON file", allow_abbrev=False)
    p_dis.add_argument("ledger_json", help="Path to JSON file with candidate_a, candidate_b, ruling, and facts")

    # coverage-report
    p_cov = sub.add_parser("coverage-report", help="Summarize negative-search coverage log JSON file", allow_abbrev=False)
    p_cov.add_argument("coverage_json", help="Path to JSON file containing a list of search coverage entries")

    # vault-validate
    p_vault = sub.add_parser(
        "vault-validate", help="Run deterministic post-edit checks on a Markdown genealogy vault", allow_abbrev=False
    )
    p_vault.add_argument("vault_dir", help="Path to Markdown vault directory")
    p_vault.add_argument("--reference-year", type=int, default=None)
    p_vault.add_argument("--living-cutoff", type=_living_cutoff, default=111)

    # pii-scan
    p_pii = sub.add_parser(
        "pii-scan", help="Scan a file, directory, .zip/.whl, or .tar.gz for PII and secrets", allow_abbrev=False
    )
    p_pii.add_argument("target", help="File, directory, or archive path to scan")
    p_pii.add_argument("--denylist", action="append", default=[], help="Optional denylisted name/term (repeatable)")

    # delta-apply
    p_del = sub.add_parser(
        "delta-apply", help="Apply an atomic JSON delta patch to a snapshot file with SHA-256 OCC", allow_abbrev=False
    )
    p_del.add_argument("snapshot_json", help="Path to the snapshot JSON file; it is updated unless --dry-run is given")
    p_del.add_argument("delta_json", help="Path to delta operations JSON file")
    p_del.add_argument("--expected-revision", default=None)
    p_del.add_argument("--dry-run", action="store_true")

    p_ws = sub.add_parser("workspace", allow_abbrev=False, help="Manage a private local SQLite research workspace")
    ws_sub = p_ws.add_subparsers(dest="workspace_cmd", required=True)
    ws_sub.add_parser("init", allow_abbrev=False, help="Create a database that stores living people unredacted")
    p_import = ws_sub.add_parser("import", allow_abbrev=False, help="Read one GEDCOM export as an evidence batch")
    ws_sub.add_parser("summary", allow_abbrev=False, help="Count active data and pending duplicate reviews")
    p_entities = ws_sub.add_parser("entities", allow_abbrev=False, help="List canonical IDs and redact living people")
    p_ws_audit = ws_sub.add_parser("audit", allow_abbrev=False, help="Verify the full audit chain and list events")
    p_undo = ws_sub.add_parser("undo-import", allow_abbrev=False, help="Reverse one whole import batch")
    evidence = ws_sub.add_parser("record-evidence", allow_abbrev=False, help="Log a GPS assertion and citation")
    search = ws_sub.add_parser("record-negative-search", allow_abbrev=False, help="Record search coverage and gaps")
    propose = ws_sub.add_parser("propose", allow_abbrev=False, help="Stage a delta for private review")
    queue = ws_sub.add_parser("list-proposals", allow_abbrev=False, help="List proposal IDs and review states")
    diff = ws_sub.add_parser("diff-proposal", allow_abbrev=False, help="Inspect a private, unredacted dry-run diff")
    approve = ws_sub.add_parser("approve", allow_abbrev=False, help="Approve and apply an unchanged proposal")
    reject = ws_sub.add_parser("reject", allow_abbrev=False, help="Reject a pending proposal")
    undo = ws_sub.add_parser("undo", allow_abbrev=False, help="Compensate a research event by ID")
    resolve = ws_sub.add_parser("resolve-duplicate", allow_abbrev=False, help="Decide a pending duplicate candidate")
    questions = ws_sub.add_parser("questions", allow_abbrev=False, help="Build a prioritized offline interview checklist")
    for command in ws_sub.choices.values():
        command.add_argument("db", help="Local SQLite workspace path")
    p_import.add_argument("file", help="GEDCOM export to read")
    p_import.add_argument("--platform", choices=PLATFORMS, default="auto")
    p_import.add_argument("--reviewer", default="local", help="Self-reported reviewer (default: local)")
    p_undo.add_argument("batch_id", help="Import batch ID, e.g. B000001")
    p_ws_audit.add_argument("--include-decisions", action="store_true", help="Show private unredacted decision payloads")
    p_entities.add_argument("--kind", type=str.upper, choices=("INDI", "FAM", "SOUR", "REPO", "NOTE", "OBJE"))
    for command in (p_entities, p_ws_audit, queue):
        command.add_argument("--limit", type=int, default=100)
        command.add_argument("--offset", type=int, default=0)
    queue.add_argument("--state", choices=("pending_approval", "approved", "rejected", "superseded"))
    for command in (evidence, search):
        command.add_argument("entity_id", help="Canonical person ID, e.g. E000001")
        command.add_argument("--reviewer", default="local")
    evidence.add_argument("--claim-type", required=True)
    evidence.add_argument("--value", required=True)
    evidence.add_argument(
        "--source-citation", required=True, help="Full citation text or inline JSON with source_type and fields"
    )
    evidence.add_argument("--source-type", default="derivative", choices=("original", "derivative", "authored"))
    evidence.add_argument("--information-type", default="undetermined")
    evidence.add_argument("--evidence-type", default="direct")
    evidence.add_argument("--analysis")
    evidence.add_argument("--source-id")
    evidence.add_argument("--derived-from")
    evidence.add_argument("--basis", default="unverified")
    evidence.add_argument("--status", default="candidate")
    evidence.add_argument("--resolved", action="store_true")
    evidence.add_argument("--resolution-rationale")
    search.add_argument("--archive-id", required=True)
    search.add_argument("--collection", required=True)
    search.add_argument("--query", required=True)
    search.add_argument("--date-range", default="")
    search.add_argument("--status", default="partial")
    search.add_argument("--hits", type=int, default=0)
    search.add_argument("--notes", default="")
    propose.add_argument("delta", nargs="?", help="Delta JSON file")
    propose.add_argument("--delta-json", help="Inline JSON or a path to a delta file")
    propose.add_argument("--proposer", default="local")
    propose.add_argument("--expected-revision")
    for command in (diff, approve, reject):
        command.add_argument("proposal_id")
    undo.add_argument("event_id", help="Approved edit, import, ruling or research event ID")
    resolve.add_argument("resolution_id")
    resolve.add_argument("--ruling", required=True, choices=("same_person", "distinct_people", "deferred"))
    resolve.add_argument("--corroborating-facts", default="[]", help="JSON list or path to a list of typed facts")
    resolve.add_argument("--conflict-explanation", default="")
    for command in (approve, reject, undo, resolve, p_undo):
        command.add_argument("--reviewer", required=True, help="Self-reported human reviewer")
    for command in (evidence, search, propose, approve, reject, undo, resolve, p_undo):
        command.add_argument("--reasoning", required=command not in (search, p_undo), help="Rationale for the audit ledger")
        refs = command.add_mutually_exclusive_group(required=command in (propose, resolve))
        refs.add_argument("--evidence-ref", action="append", help="Citation, record or event ID (repeatable)")
        refs.add_argument("--evidence-refs", help="JSON list of evidence IDs or a path to a list")
    p_undo.set_defaults(reasoning="Withdraw the selected GEDCOM import as a whole.")
    questions.add_argument("--root", help="Limit to this canonical person and their ancestors")
    questions.add_argument("--format", choices=("markdown", "html"), default="markdown")
    questions.add_argument("--output", "-o", help="Write a local report atomically")
    questions.add_argument("--living-cutoff", type=_living_cutoff, default=110)
    questions.add_argument("--no-redact", action="store_true", help="Show living people and private search text")

    for command in (p_val, p_audit, p_vault, p_pii, p_epi, p_dis):
        command.add_argument(
            "--strict", action="store_true", help="End with exit code 3 when the answer reports a problem (default: 0)"
        )
    for command in (parser, *sub.choices.values(), *arch_sub.choices.values(), *ws_sub.choices.values()):
        command.add_argument(
            "--json", action="store_true", dest="as_json", default=argparse.SUPPRESS, help="Compact JSON, overriding --format"
        )
        if command is not questions:
            extra = {p_ahn: ("markdown",), p_al: ("csv",)}.get(command, ())
            command.add_argument(
                "--format",
                choices=("json", "text", *extra),
                dest="out_format",
                default=argparse.SUPPRESS,
                help="Output format (default: json)",
            )
    return parser


def main(argv: Sequence[str] | None = None) -> int:  # noqa: C901 - Dispatch the CLI subcommands and their exit codes together.
    argv = list(sys.argv[1:] if argv is None else argv)
    options = argv[: argv.index("--")] if "--" in argv else argv
    json_errors = (
        "--json" in options or "--format=json" in options or ("--format", "json") in zip(options, options[1:], strict=False)
    )
    parser = build_parser(json_errors=json_errors)
    try:
        args = parser.parse_args(argv)
    except argparse.ArgumentError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    if hasattr(sys.stdout, "reconfigure"):
        # Windows writes redirected output in the system code page, which lacks most letters outside Western Europe.
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

    trees: list[GedcomTree] = []
    try:
        if hasattr(args, "file") and args.file is None:
            directory = args.gedcom_dir or Path(os.environ.get("OPEN_GENEALOGY_GEDCOM_DIR", "."))
            candidates = _gedcom_candidates(directory)
            if len(candidates) != 1:
                message = f"Expected one .ged file in {directory}, found {len(candidates)}. Supply a file path."
                print(json.dumps({"ok": False, "error": message, "candidates": candidates}), file=sys.stderr)
                return 1
            args.file = candidates[0]
            if args.command == "diff" and Path(args.file).samefile(args.file_b):
                raise ValueError("The only .ged file is the comparison file. Supply two different paths.")

        if args.command == "demo":
            result = _demo(args.output_dir)
        elif args.command == "doctor":
            result = _doctor()
        elif args.command == "parse":
            tree = _load_tree(args.file)
            result = tree.to_dict() if args.no_redact else redact_tree(tree, reference_year=args.reference_year)
        elif args.command == "validate":
            trees = [tree := _load_tree(args.file)]
            report = validate_gedcom(tree, redact_living=not args.no_redact, reference_year=args.reference_year)
            result = _validation_page(report, args)
        elif args.command == "audit":
            tree = _load_tree(args.file)
            result = _audit(tree, args.file, redact_living=not args.no_redact, reference_year=args.reference_year)
        elif args.command == "trace":
            trees = [tree := _load_people(args.file)]
            result = trace_lineage(
                tree,
                args.xref,
                direction=args.direction,
                max_generations=args.max_generations,
                redact_living=not args.no_redact,
                reference_year=args.reference_year,
            )
        elif args.command == "search":
            trees = [tree := _load_people(args.file)]
            result = search_people(
                tree,
                args.query,
                limit=args.limit,
                redact_living=not args.no_redact,
                reference_year=args.reference_year,
            )
        elif args.command == "diff":
            left, right = _load_people(args.file), _load_people(args.file_b)
            trees = [left, right]
            result = diff_trees(
                left,
                right,
                redact_living=not args.no_redact,
                reference_year=args.reference_year,
            )
        elif args.command == "date":
            result = parse_genealogy_date(args.raw_date)
        elif args.command == "gps":
            payload = json.loads(_read_text(args.ledger_json))
            if not isinstance(payload, dict):
                raise ValueError("GPS ledger JSON must be a top-level object")
            _refuse_unknown_fields("GPS ledger", payload, ("subject", "assertions", "searches", "originals_extant", "notes"))
            result = evaluate_gps(
                subject=payload.get("subject", ""),
                assertions=payload.get("assertions", []),
                searches=payload.get("searches"),
                originals_extant=bool(payload.get("originals_extant", True)),
            )
        elif args.command == "dna":
            result = analyze_shared_cm(
                args.shared_cm,
                segments=args.segments,
                endogamy_suspected=args.endogamy,
            )
        elif args.command == "xdna":
            result = check_xdna_inheritance(args.path)
        elif args.command == "cite":
            raw_fields = args.fields_json
            # Preserve file precedence, including filenames beginning with "{".
            try:
                is_file = Path(raw_fields).is_file()
            except OSError:
                # Inline objects can exceed the filesystem's filename length limit.
                if not raw_fields.lstrip().startswith("{"):
                    raise
                is_file = False
            if is_file:
                raw_fields = _read_text(raw_fields)
            fields_obj = json.loads(raw_fields)
            result = format_citation(args.source_type, fields_obj)
        elif args.command == "land":
            result = build_land_search_links(
                surname=args.surname,
                given_name=args.given_name,
                state=args.state,
                county=args.county,
                township=args.township,
                range=args.range,
                section=args.section,
                meridian=args.meridian,
                date_from=args.date_from,
                date_to=args.date_to,
                nation=args.nation,
                dawes_roll=args.dawes_roll,
            )
        elif args.command == "archives":
            if args.archives_cmd == "list":
                result = list_open_archives(region=args.region, category=args.category, api_only=args.api_only)
            elif args.archives_cmd == "urls":
                result = build_archive_search_urls(
                    surname=args.surname,
                    given_name=args.given_name,
                    birth_year=args.birth_year,
                    location=args.location,
                    region=args.region,
                )
            else:
                result = query_open_archive(
                    args.archive_id,
                    {
                        "q": args.query,
                        "surname": args.surname,
                        "given_name": args.given_name,
                        "limit": args.limit,
                    },
                    allow_online=args.online,
                    timeout_s=args.timeout,
                )
        elif args.command == "ahnentafel":
            trees = [tree := _load_people(args.file)]
            result = build_ahnentafel_tracker(
                tree,
                args.xref,
                max_generations=args.max_generations,
                redact_living=not args.no_redact,
                reference_year=args.reference_year,
            )
        elif args.command == "export-atlas":
            if Path(args.output).exists() and Path(args.output).samefile(args.file):
                raise ValueError("--output is the GEDCOM file itself; choose another path")
            trees = [tree := _load_people(args.file)]
            result = export_atlas_html(
                tree,
                args.output,
                root_xref=args.root,
                redact_living=not args.no_redact,
                reference_year=args.reference_year,
                max_lifespan=args.living_cutoff,
                max_generations=args.max_generations,
                title=args.title,
            )
        elif args.command == "export-gedcom":
            _require_local_path(args.file)
            _require_local_path(args.output)
            trees = [tree := _load_people(args.file)]
            result = export_gedcom_file(
                tree,
                args.output,
                source_path=args.file,
                overwrite=args.overwrite,
                gedcom_version=args.gedcom_version,
                root_xref=args.root,
                direction=args.direction,
                max_generations=args.max_generations,
                redact_living=not args.no_redact,
                max_lifespan=args.living_cutoff,
                reference_year=args.reference_year,
            )
        elif args.command == "export-places-bundle":
            result = export_places_bundle(args.ledger_json, args.output, force=args.force, strict=args.strict)
        elif args.command == "epistemic-check":
            payload = json.loads(_read_text(args.claim_json))
            if isinstance(payload, dict) and "verifier_packet" in payload:
                claim = {key: value for key, value in payload.items() if key != "verifier_packet"}
                if "claim" in claim:
                    _refuse_unknown_fields("the file", claim, ("claim", "verifier_packet"))
                    claim = claim["claim"]
                result = evaluate_blind_verification(claim, payload["verifier_packet"])
            else:
                result = grade_epistemic_claim(payload)
        elif args.command == "disambiguate-check":
            payload = json.loads(_read_text(args.ledger_json))
            result = evaluate_disambiguation(payload)
        elif args.command == "coverage-report":
            payload = json.loads(_read_text(args.coverage_json))
            if isinstance(payload, dict) and "entries" in payload:
                _refuse_unknown_fields("the file", payload, ("entries", "notes"))
                payload = payload["entries"]
            result = summarize_negative_coverage(payload)
        elif args.command == "vault-validate":
            result = validate_markdown_vault(
                args.vault_dir,
                reference_year=args.reference_year,
                living_cutoff_years=args.living_cutoff,
            )
        elif args.command == "pii-scan":
            result = scan_path_for_pii(args.target, denylist=args.denylist, max_file_bytes=MAX_GEDCOM_BYTES)
        elif args.command == "workspace":
            result = _workspace_command(args)
            if args.workspace_cmd == "questions" and args.output is None and not args.as_json:
                print(result["report"], end="")
                return 0
        elif args.command == "delta-apply":
            delta = json.loads(_read_text(args.delta_json))
            if args.dry_run:
                snap = json.loads(_read_text(args.snapshot_json))
                result = apply_atomic_delta(snap, delta, expected_revision=args.expected_revision, dry_run=True)
            else:
                result = apply_delta_file(args.snapshot_json, delta, expected_revision=args.expected_revision)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    # RuntimeError: encrypted archives, JSON nested too deeply.
    except (
        OSError,
        ValueError,
        TypeError,
        OverflowError,
        EOFError,
        RuntimeError,
        sqlite3.Error,
        zipfile.BadZipFile,
        tarfile.TarError,
        zlib.error,
    ) as exc:
        message = str(exc)
        if args.command == "export-places-bundle" and isinstance(exc, OSError) and exc.filename:
            # A local folder or file name can itself identify someone who was held back.
            message = exc.strerror or "Could not read the ledger or publish the bundle"
        print(json.dumps({"ok": False, "error": message}), file=sys.stderr)
        return 1

    if args.command in ("trace", "delta-apply", "doctor", "workspace") and result.get("ok") is False:
        if args.command == "delta-apply":
            result.setdefault("error", "Delta could not be applied")
        print(json.dumps(result), file=sys.stderr)
        return 1
    if any(tree.warning_count for tree in trees):  # the count, never len(warnings), which is capped
        result["parser_warning_count"] = sum(tree.warning_count for tree in trees)
    _print_output(result, args)
    return EXIT_PROBLEM_FOUND if getattr(args, "strict", False) and _found_a_problem(args.command, result) else 0


if __name__ == "__main__":
    raise SystemExit(main())
