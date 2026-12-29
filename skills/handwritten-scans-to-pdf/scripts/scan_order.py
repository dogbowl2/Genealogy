"""Page order for a folder of scans, the same as jpg2pdf's."""
from __future__ import annotations

import os
import re


def natural_key(name: str):
    parts = [(0, int(part), "") if part.isdigit() else (1, 0, part.upper())
             for part in re.split(r"(\d+)", name) if part]
    return parts, name


def ordered(folder: str, order: str) -> list[str]:
    names = [n for n in os.listdir(folder)
             if n.lower().endswith((".jpg", ".jpeg")) and os.path.isfile(os.path.join(folder, n))]
    if order == "name":
        return sorted(names, key=natural_key)

    def when(name: str) -> float:
        stat = os.stat(os.path.join(folder, name))
        return stat.st_mtime if order == "modified" else getattr(stat, "st_birthtime", stat.st_ctime)

    return sorted(names, key=lambda n: (when(n), natural_key(n)))
