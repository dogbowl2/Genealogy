#!/usr/bin/env python3
"""Read, check and compare a family tree file (GEDCOM), without network and without living people.

The work is done by open-genealogy-kit (https://github.com/ParaProServices/open-genealogy-kit, MIT,
Copyright (c) 2026 ParaProServices), vendored at commit 2332af613c5d42ed54a4a040f19c84c22c2e95ef
under tools/open-genealogy-kit/. This wrapper runs it with three limits: no network, none of the
tokens in your shell, and living people stay hidden.

  python tools/tree_file.py status                              is the program here?
  python tools/tree_file.py check family.ged                    impossible dates, broken links, and the extra checks in tree_checks.py
  python tools/tree_file.py find family.ged "Lincoln"           people by name, by sound, by place or by year
  python tools/tree_file.py line family.ged @I1@                ancestors (--direction descendants, or both)
  python tools/tree_file.py gaps family.ged @I1@                where the line stops, the closest generation first
  python tools/tree_file.py compare mine.ged theirs.ged         the same people, new people, and dates that differ
  python tools/tree_file.py page family.ged --output tree.html  one web page to look at or to share
  python tools/tree_file.py scan FOLDER                         addresses, numbers and keys in files that you want to share

On Windows use `python`; on Unix use `python3`. The program needs Python 3.11 or newer.

It never changes your tree file. A person counts as living for 110 years, unless the file says that they died.
There is no option that shows living people. To see them, open the file in your own genealogy program.
One limit: the number of a record is shown as it is. In a file that you wrote by hand, do not use a name as a number (@Anna_Berg@).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

NAME = "open-genealogy"
NEEDS = (3, 11)
VERSION = ".".join(map(str, NEEDS))
COMMANDS = {"check": "validate", "find": "search", "line": "trace", "gaps": "ahnentafel", "compare": "diff", "page": "export-atlas", "scan": "pii-scan"}
TREES = {"compare": 2, "scan": 0}  # how many tree files a command reads; the others read one
ASKS = {"find": 'what to look for: find family.ged "Lincoln"', "line": "the number of the person: line family.ged @I1@", "gaps": "the number of the person: gaps family.ged @I1@"}
# What each command takes. A fixed list, because the program also understands a part of the name of an option, and it has
# an option that shows living people.
OPTIONS = {
    "check": {"--json", "--most", "--reference-year"}, "find": {"--limit", "--reference-year"},
    "line": {"--direction", "--max-generations", "--reference-year"}, "gaps": {"--max-generations", "--reference-year", "--format"},
    "compare": {"--reference-year"}, "page": {"--output", "-o", "--root", "--title", "--max-generations", "--reference-year"}, "scan": {"--denylist"},
}
KEEP = ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "LANG", "LC_ALL")

# Runs before the program, in the same process. It takes the network away.
RUNNER = """
import socket, sys
def closed(*args, **more):
    raise OSError("This program runs without network.")
for name in ("connect", "connect_ex", "sendto", "bind"):
    setattr(socket.socket, name, closed)
socket.create_connection = socket.getaddrinfo = socket.gethostbyname = closed
sys.path.insert(0, sys.argv.pop(1))
sys.argv[0] = "tree_file.py"
from open_genealogy.cli import main
sys.exit(main())
"""

# What a person reads for the codes of the program. A code that is not here is shown as it is.
WORDS = {
    "birth_after_death": "Born after they died", "implausible_lifespan": "Older than 120 years", "death_before_marriage": "Died before the marriage",
    "implausible_marriage_age": "Under 12 at the marriage", "parent_too_young": "A parent was under 12", "parent_too_old": "A parent was too old",
    "child_born_after_father_death": "Born long after the father died", "child_born_after_mother_death": "Born after the mother died",
    "ancestry_cycle": "Somebody is their own ancestor", "broken_child_xref": "A family names a child that is not in the file",
    "broken_spouse_xref": "A family names a husband or wife who is not in the file", "broken_source_xref": "A source is not in the file",
    "broken_fams_xref": "Somebody names a family that is not in the file", "broken_famc_xref": "Somebody names a family that is not in the file",
    "no_records": "This may not be a tree file", "parse_warning": "A part of the file could not be read",
    "duplicate_candidate": "Maybe the same person twice", "missing_vital_dates": "No birth and no death", "unsourced_individual": "No source",
    "numeric_tag": "A tag is a number", "misplaced_subtag": "A subtag is at the wrong level", "bad_cont_conc": "CONT or CONC is nested wrongly",
    "repeated_event": "An event or sex is repeated", "repeated_link": "A family link is repeated", "link_not_reciprocal": "A family link is not matched on both sides",
    "child_in_several_families": "A child belongs to more than one family", "burial_before_death": "Buried before death",
    "burial_long_after_death": "Buried long after death", "connected_components": "The tree is not one connected family",
    "isolated_person": "A person is not linked to the main family", "detached_cluster": "A group is detached from the main family",
    "event_after_death": "An event is after death", "long_lifespan": "Lived more than 105 years", "young_marriage": "Married under 14",
    "young_parent": "A parent was young", "old_parent": "A parent was old", "possible_duplicate": "Maybe the same person twice",
}


class TreeError(ValueError):
    """A sentence that the person or the agent can act on."""


def program_home() -> Path:
    return Path(__file__).resolve().parent / "open-genealogy-kit"


def state() -> str:
    """ready, none, or python (this Python is too old for it)."""
    if sys.version_info < NEEDS:
        return "python"
    if not (program_home() / "open_genealogy" / "cli.py").is_file():
        return "none"
    return "ready"


def run(program: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """The program, in a Python that reads no settings of yours, with no tokens and no network."""
    env = {k: os.environ[k] for k in KEEP if k in os.environ}
    return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", RUNNER, str(program), *args], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def names_of(parsed: str) -> dict[str, str]:
    """Number in the file -> name and years. The program has already replaced the name of a living person."""
    def who(p: dict[str, Any]) -> str:
        born, died = p.get("birth_year"), p.get("death_year")
        return p["name"] + (f" ({born or '?'}–{died or '?'})" if born or died else "")

    return {key: who(p) for key, p in json.loads(parsed)["individuals"].items()}


def count_of(number: int, one: str, many: str) -> str:
    return f"{number:,} {one if number == 1 else many}"


def summary(found: dict[str, Any], names: dict[str, str], name: str, most: int) -> str:
    """The answer of `check`, with the worst first and no more than `most` lines for each kind of problem."""
    count = found["summary"]
    lines = [f"{name}: {count_of(count['individuals'], 'person', 'people')}, {count_of(count['families'], 'family', 'families')}, "
             f"{count_of(count['sources'], 'source', 'sources')}. {count_of(count['errors'], 'error', 'errors')}, {count_of(count['warnings'], 'warning', 'warnings')}."]
    kinds: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for issue in found["issues"]:
        kinds.setdefault((issue["severity"], issue["code"]), []).append(issue)
    for (level, code), issues in sorted(kinds.items(), key=lambda k: (k[0][0] != "error", len(k[1]))):
        lines.append(f"\n{level.upper()}: {WORDS.get(code, code.replace('_', ' '))} ({len(issues)})")
        for i in issues[:most]:
            person = names.get(i.get("xref") or "", "")
            said = "" if code == "unsourced_individual" else i["message"]
            said = said if len(said) <= 300 else said[:300].rsplit(" ", 1)[0] + " … (--json shows all of it)"  # one message can name thousands of people
            lines.append("  " + " ".join(x for x in (i.get("xref") or "-", person + (":" if person and said else ""), said) if x))
        if len(issues) > most:
            lines.append(f"  ... and {len(issues) - most} more (--most {len(issues)})")
    if not found["issues"]:
        lines.append("No problem found. That is no proof that the tree is right: read the sources.")
    return "\n".join(lines)


def plain(rest: list[str]) -> list[str]:
    """The files and words of a command, without its options and their values."""
    found, value = [], False
    for given in rest:
        if value:
            value = False
        elif given.startswith("-"):
            value = given != "--json" and "=" not in given
        else:
            found.append(given)
    return found


def all_issues(program: Path, args: list[str], said: str) -> dict[str, Any]:
    """The whole answer of `validate`. Since version 0.2.0 the program gives its issues in pages and lists 25 at first."""
    found = json.loads(said)
    page = found.pop("pagination", None)
    while page and page["next_offset"] is not None:
        more = run(program, [*args, "--limit", "1000", "--offset", str(page["next_offset"])])
        if more.returncode:
            raise TreeError("The program stopped before the end of its list. Run the check again.")
        rest = json.loads(more.stdout)
        found["issues"] += rest["issues"]
        page = rest["pagination"]
    return found


def work(command: str, rest: list[str]) -> int:
    for given in rest:
        if given.startswith("-") and given.partition("=")[0] not in OPTIONS[command]:
            raise TreeError(f"{command} does not know {given}. It takes: {', '.join(sorted(OPTIONS[command]))}. Living people always stay hidden.")
    where = state()
    if where == "python":
        raise TreeError(f"The program for tree files needs Python {VERSION} or newer. This is Python {sys.version_info[0]}.{sys.version_info[1]}.")
    if where == "none":
        raise TreeError("The program for tree files is missing. It belongs in tools/open-genealogy-kit/.")
    words = plain(rest)
    trees = [a for a in words if a.lower().endswith((".ged", ".gedcom"))]
    if len(trees) < TREES.get(command, 1):
        raise TreeError(f"Give {'two tree files' if command == 'compare' else 'the tree file'} (.ged). Any genealogy program or site can export one, as GEDCOM.")
    if command in ASKS and len(words) < 2:  # with one word only, the program would look for a tree file in this folder by itself
        raise TreeError(f"Also give {ASKS[command]}")
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    p.add_argument("--json", action="store_true")
    p.add_argument("--most", type=int, default=10)
    p.add_argument("--output", "-o")
    ours, args = p.parse_known_args(rest) if command in ("check", "page") else (argparse.Namespace(json=True, output=None), rest)
    if command == "page":
        if not ours.output or not ours.output.lower().endswith((".html", ".htm")):
            raise TreeError("Say where the page goes: --output tree.html")
        if Path(ours.output).exists():
            raise TreeError(f"{ours.output} is there already. Choose another name, so that nothing gets lost.")
        args += ["--output", ours.output]
    if command == "gaps" and not any(a.startswith("--format") for a in args):
        args += ["--format", "markdown"]
    done = run(program_home(), [COMMANDS[command], *args])
    if done.returncode:
        said = done.stderr.strip() or done.stdout.strip()
        try:
            said = json.loads(said)["error"]
        except (ValueError, KeyError, TypeError):
            pass
        raise TreeError(said or "The program stopped without a word.")
    if command == "check":
        found = all_issues(program_home(), [COMMANDS[command], *args], done.stdout)
        year = None
        for index, given in enumerate(rest):
            if given == "--reference-year" and index + 1 < len(rest) and rest[index + 1].isdigit():
                year = int(rest[index + 1])
            elif given.startswith("--reference-year=") and given.split("=", 1)[1].isdigit():
                year = int(given.split("=", 1)[1])
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from tree_checks import check_file
        extra = check_file(Path(trees[0]), year, found["issues"])
        found["issues"].extend(extra)
        found["summary"]["errors"] = sum(1 for item in found["issues"] if item["severity"] == "error")
        found["summary"]["warnings"] = sum(1 for item in found["issues"] if item["severity"] == "warning")
        found["ok"] = found["summary"]["errors"] == 0
        if ours.json:
            print(json.dumps(found, indent=2, ensure_ascii=False))
        else:
            parsed = run(program_home(), ["parse", trees[0]])
            print(summary(found, names_of(parsed.stdout) if parsed.returncode == 0 else {}, Path(trees[0]).name, max(1, ours.most)))
            print("\nPeople who may be living are hidden.")
    else:
        print(done.stdout, end="")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help") or args[0] not in (*COMMANDS, "status"):
        print(__doc__ if not args or args[0] in ("-h", "--help") else f"Unknown command {args[0]!r}. Known: status, {', '.join(COMMANDS)}",
              file=sys.stdout if args and args[0] in ("-h", "--help") else sys.stderr)
        return 0 if args and args[0] in ("-h", "--help") else 2
    try:
        if args[0] == "status":
            print({"ready": "The program for tree files is ready.",
                   "none": "The program is missing from tools/open-genealogy-kit/.",
                   "python": f"The program needs Python {VERSION} or newer."}[state()])
        elif {"-h", "--help"} & set(args[1:]):
            if state() != "ready":
                raise TreeError("The program for tree files is not ready: python tools/tree_file.py status")
            print(run(program_home(), [COMMANDS[args[0]], "--help"]).stdout, end="")
        else:
            return work(args[0], args[1:])
        return 0
    except (ValueError, OSError) as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
