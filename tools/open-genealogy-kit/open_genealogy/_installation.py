"""Local package checks and synthetic data shared by demo and doctor."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib import metadata, resources
from typing import Any

from . import __version__
from .gedcom import GedcomTree, decode_gedcom, parse_gedcom


def _read_sample() -> tuple[bytes, GedcomTree]:
    raw = resources.files("open_genealogy").joinpath("data", "sample.ged").read_bytes()
    tree = parse_gedcom(decode_gedcom(raw))
    if tree.warning_count or not (tree.individuals and tree.families and tree.sources):
        raise ValueError("Bundled sample.ged is incomplete")
    return raw, tree


def _installed_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _check_mcp(version: str) -> None:
    """Start the installed server on stdio, send one initialize request, then close stdin."""
    protocol_version = "2025-11-25"
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "open-genealogy", "version": __version__},
        },
    }
    # Keep user-site installs visible while excluding the working directory.
    process = subprocess.run(
        [sys.executable, "-P", "-m", "open_genealogy_mcp.server"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        check=True,
    )
    reply = json.loads(process.stdout)
    result = reply.get("result") if isinstance(reply, dict) else None
    if not (
        isinstance(result, dict)
        and reply.get("jsonrpc") == "2.0"
        and reply.get("id") == request["id"]
        and "error" not in reply
        and result.get("protocolVersion") == protocol_version
        and result.get("serverInfo") == {"name": "open-genealogy-mcp", "version": version}
    ):
        raise ValueError("Invalid MCP initialize response")


def _doctor() -> dict[str, Any]:
    failures = []
    supported = sys.version_info >= (3, 11)
    if not supported:
        failures.append("Python 3.11 or newer is required")
    packages = {name: _installed_version(name) for name in ("open-genealogy-kit", "open-genealogy-mcp")}
    if packages["open-genealogy-kit"] != __version__:
        failures.append("Installed open-genealogy-kit metadata is missing or differs from the loaded version")

    data: dict[str, int | None] = {}
    for name, field in (
        ("sample.ged", "individuals"),
        ("open_archives.json", "archives"),
        ("shared_cm_v4.json", "relationships"),
    ):
        try:
            if name == "sample.ged":
                _, sample = _read_sample()
                count = len(sample.individuals)
            else:
                resource = resources.files("open_genealogy").joinpath("data", name)
                rows = json.loads(resource.read_text(encoding="utf-8"))[field]
                if not isinstance(rows, list) or not rows:
                    raise ValueError("empty data")
                count = len(rows)
            data[name] = count
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            failures.append(f"Missing or invalid bundled {name}")
            data[name] = None

    mcp_startup = "not_installed"
    if version := packages["open-genealogy-mcp"]:
        try:
            _check_mcp(version)
            mcp_startup = "ok"
        except subprocess.TimeoutExpired:
            failures.append("MCP stdio initialization timed out after 10 seconds")
            mcp_startup = "failed"
        except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
            failures.append("MCP stdio initialization failed")
            mcp_startup = "failed"

    result = {
        "ok": not failures,
        "python": {"version": sys.version.split()[0], "supported": supported},
        "packages": packages,
        "data": data,
        "mcp_startup": mcp_startup,
    }
    if failures:
        result["error"] = ". ".join(failures)
    return result
