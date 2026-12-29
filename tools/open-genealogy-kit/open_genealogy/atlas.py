"""Self-contained, offline, zero-CDN single-file HTML genealogy atlas exporter.

Security & privacy posture:
- Redacts likely-living individuals by default (``redact_living=True``) BEFORE building
  the embedded payload so living PII never enters the exported HTML file.
- Zero external network requests, zero CDN scripts/fonts, strict CSP meta tag
  (``default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;
  base-uri 'none'; form-action 'none';``).
- Escapes ``</`` and Unicode line separators inside embedded JSON and HTML-escapes all
  rendered strings in both Python and client-side JS (``textContent`` / explicit escaping).
"""

from __future__ import annotations

import html
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .ahnentafel import _distinct_sources, build_ahnentafel_tracker
from .gedcom import GedcomTree, _build_parent_map, resolve_xref, validate_gedcom
from .privacy import redact_tree


def _safe_json_for_script(obj: Any) -> str:
    """Serialize ``obj`` to JSON safe for embedding inside an HTML ``<script>`` tag."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _pick_default_root(individuals: dict[str, dict[str, Any]], families: dict[str, dict[str, Any]] | None = None) -> str | None:
    """Pick the most informative default root XREF (preferring someone with parents/FAMC)."""
    parents = _build_parent_map(individuals, families or {})
    return min(
        individuals,
        key=lambda xref: (not any(parents.get(xref, ())), not individuals[xref].get("famc"), xref),
        default=None,
    )


def build_atlas_payload(  # noqa: C901 - Build the timeline and place index from the same redacted records.
    tree: GedcomTree,
    *,
    root_xref: str | None = None,
    redact_living: bool = True,
    reference_year: int | None = None,
    max_lifespan: int = 110,
    max_generations: int = 6,
    title: str = "Genealogy Research Atlas",
) -> dict[str, Any]:
    """Assemble the offline JSON payload powering the multi-view HTML atlas."""
    redact_living = redact_living is not False
    data = redact_tree(tree, reference_year=reference_year, max_lifespan=max_lifespan) if redact_living else tree.to_dict()
    individuals: dict[str, dict[str, Any]] = data.get("individuals", {})
    families: dict[str, dict[str, Any]] = data.get("families", {})
    sources: dict[str, dict[str, Any]] = data.get("sources", {})

    validation = validate_gedcom(tree, redact_living=redact_living, reference_year=reference_year, max_lifespan=max_lifespan)

    # Resolved here as well as in the tracker, because this name is answered back to the caller.
    resolved_root = resolve_xref(tree, root_xref) if root_xref else _pick_default_root(tree.individuals, tree.families)
    ahnentafel: dict[str, Any] | None = None
    if resolved_root is not None:
        ahnentafel = build_ahnentafel_tracker(
            tree,
            resolved_root,
            max_generations=max_generations,
            redact_living=redact_living,
            reference_year=reference_year,
            max_lifespan=max_lifespan,
        )

    people_rows: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []
    place_index: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"place": "", "count": 0, "min_year": None, "max_year": None, "people": []}
    )

    redacted_count = 0
    sourced_count = 0

    for xref in sorted(individuals.keys()):
        p = individuals[xref]
        is_red = bool(p.get("redacted", False))
        if is_red:
            redacted_count += 1
        src_count = 0 if is_red else len(_distinct_sources(p))
        if src_count > 0:
            sourced_count += 1

        b_ev = p.get("birth")
        d_ev = p.get("death")
        b_year = None if is_red else p.get("birth_year")
        d_year = None if is_red else p.get("death_year")
        b_place = str(b_ev.get("place") or "") if not is_red and isinstance(b_ev, dict) else ""
        d_place = str(d_ev.get("place") or "") if not is_red and isinstance(d_ev, dict) else ""
        state = "redacted" if is_red else ("source_backed" if src_count > 0 else "proposed")

        people_rows.append(
            {
                "xref": xref,
                "name": str(p.get("name") or ""),
                "sex": str(p.get("sex") or ""),
                "birth_year": b_year,
                "death_year": d_year,
                "birth_place": b_place,
                "death_place": d_place,
                "source_count": src_count,
                "evidence_state": state,
                "redacted": is_red,
            }
        )

        if not is_red:
            if b_year is not None:
                timeline.append({"year": b_year, "event": "Birth", "xref": xref, "name": p.get("name", ""), "place": b_place})
            if d_year is not None:
                timeline.append({"year": d_year, "event": "Death", "xref": xref, "name": p.get("name", ""), "place": d_place})
            for pl, yr in ((b_place, b_year), (d_place, d_year)):
                pl_clean = pl.strip()
                if not pl_clean:
                    continue
                bucket = place_index[pl_clean]
                bucket["place"] = pl_clean
                bucket["count"] += 1
                if yr is not None:
                    bucket["min_year"] = yr if bucket["min_year"] is None else min(bucket["min_year"], yr)
                    bucket["max_year"] = yr if bucket["max_year"] is None else max(bucket["max_year"], yr)
                if bucket["people"][-1:] != [xref]:  # born and died there
                    bucket["people"].append(xref)

    for fxref in sorted(families.keys()):
        fam = families[fxref]
        marr = fam.get("marriage")
        if not isinstance(marr, dict):
            continue
        h = individuals.get(fam.get("husband", "")) or {}
        w = individuals.get(fam.get("wife", "")) or {}
        if h.get("redacted") or w.get("redacted"):
            continue
        myr = marr.get("year")
        mplace = str(marr.get("place") or "")
        if myr is not None:
            couple = " & ".join(n for n in (h.get("name", ""), w.get("name", "")) if n) or fxref
            timeline.append({"year": myr, "event": "Marriage", "xref": fxref, "name": couple, "place": mplace})

    timeline.sort(key=lambda item: (item["year"], item["event"], item["name"]))
    places_sorted = sorted(place_index.values(), key=lambda item: (-item["count"], item["place"]))

    non_redacted = max(0, len(individuals) - redacted_count)
    sourced_pct = round((sourced_count / non_redacted) * 100.0, 1) if non_redacted else 0.0

    val_issues = validation.get("issues", [])
    val_errors = [i for i in val_issues if isinstance(i, dict) and i.get("severity") == "error"]
    val_warnings = [i for i in val_issues if isinstance(i, dict) and i.get("severity") == "warning"]

    return {
        "title": title,
        "gedcom_version": data.get("version", "unknown"),
        "redact_living": redact_living,
        "root_xref": resolved_root,
        "summary": {
            "total_individuals": len(individuals),
            "total_families": len(families),
            "total_sources": len(sources),
            "redacted_living": redacted_count,
            "non_redacted_individuals": non_redacted,
            "sourced_individuals": sourced_count,
            "unsourced_individuals": non_redacted - sourced_count,
            "sourced_pct": sourced_pct,
            "validation_errors": len(val_errors),
            "validation_warnings": len(val_warnings),
        },
        "ahnentafel": ahnentafel,
        "timeline": timeline,
        "places": places_sorted,
        "people": people_rows,
        "validation": {
            "errors": val_errors[:200],
            "warnings": val_warnings[:200],
        },
        "privacy_audit": {
            "redact_living": redact_living,
            "living_cutoff_years": max_lifespan,
            "living_redacted_count": redacted_count,
            "nameless_graph_bridges_preserved": True,
            "zero_external_urls": True,
            "zero_name_api_calls": True,
        },
    }


def render_atlas_html(payload: dict[str, Any]) -> str:
    """Render a zero-CDN, single-file offline HTML atlas from ``build_atlas_payload`` output."""
    safe_title = html.escape(str(payload.get("title") or "Genealogy Research Atlas"), quote=True)
    safe_json = _safe_json_for_script(payload)
    s = {key: html.escape(str(value)) for key, value in payload["summary"].items()}
    cutoff = (payload.get("privacy_audit") or {}).get("living_cutoff_years", 110)
    privacy_badge = (
        f"Living-Person Redaction: ON ({cutoff}-yr fail-closed)"
        if payload.get("redact_living")
        else "Living-Person Redaction: OFF (Local Private Use Only)"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none';">
<title>{safe_title}</title>
<style>
  :root {{
    --bg: #f8f6f1; --surface: #ffffff; --ink: #1e242b; --muted: #5b6570;
    --accent: #22543d; --accent-soft: #e6f2ec; --border: #ddd8ce;
    --warn: #9c4221; --warn-bg: #fef3eb; --ok: #22543d; --ok-bg: #e6f4ea;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: Georgia, 'Times New Roman', serif; background: var(--bg); color: var(--ink); line-height: 1.5; }}
  header {{ background: var(--surface); border-bottom: 1px solid var(--border); padding: 1.25rem 1.5rem; }}
  header h1 {{ margin: 0 0 0.25rem; font-size: 1.6rem; }}
  .meta {{ font-family: system-ui, -apple-system, sans-serif; font-size: 0.85rem; color: var(--muted); display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center; }}
  .badge {{ display: inline-block; padding: 0.15rem 0.55rem; border-radius: 999px; font-size: 0.78rem; font-weight: 600; background: var(--accent-soft); color: var(--accent); }}
  .badge.warn {{ background: var(--warn-bg); color: var(--warn); }}
  main {{ max-width: 1120px; margin: 0 auto; padding: 1.25rem 1.5rem 3rem; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0.75rem; margin-bottom: 1.25rem; font-family: system-ui, -apple-system, sans-serif; }}
  .kpi {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 0.85rem 1rem; }}
  .kpi .num {{ font-size: 1.45rem; font-weight: 700; color: var(--accent); }}
  .kpi .lbl {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
  nav.tabs {{ display: flex; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 1rem; font-family: system-ui, -apple-system, sans-serif; }}
  nav.tabs button {{ border: 1px solid var(--border); background: var(--surface); color: var(--ink); padding: 0.5rem 0.9rem; border-radius: 6px; cursor: pointer; font-size: 0.9rem; font-weight: 600; }}
  nav.tabs button.active {{ background: var(--accent); color: #fff; border-color: var(--accent); }}
  section.panel {{ display: none; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 1rem 1.25rem; }}
  section.panel.active {{ display: block; }}
  input.search {{ width: 100%; max-width: 420px; padding: 0.5rem 0.75rem; border: 1px solid var(--border); border-radius: 6px; margin-bottom: 0.85rem; font-family: system-ui, -apple-system, sans-serif; font-size: 0.92rem; }}
  table {{ width: 100%; border-collapse: collapse; font-family: system-ui, -apple-system, sans-serif; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 0.5rem 0.6rem; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }}
  .state {{ display: inline-block; padding: 0.1rem 0.45rem; border-radius: 4px; font-size: 0.76rem; font-weight: 600; }}
  .state.source_backed {{ background: var(--ok-bg); color: var(--ok); }}
  .state.proposed {{ background: var(--warn-bg); color: var(--warn); }}
  .state.redacted {{ background: #edf2f7; color: #4a5568; }}
  .gen-group {{ margin-bottom: 1rem; }}
  .gen-group h3 {{ margin: 0.5rem 0; font-size: 1rem; font-family: system-ui, -apple-system, sans-serif; color: var(--accent); }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 0.65rem; font-family: system-ui, -apple-system, sans-serif; }}
  .card {{ border: 1px solid var(--border); border-radius: 6px; padding: 0.65rem 0.8rem; background: var(--bg); font-size: 0.85rem; }}
  .card .ahn {{ font-weight: 700; color: var(--accent); margin-right: 0.35rem; }}
  footer {{ text-align: center; font-family: system-ui, -apple-system, sans-serif; font-size: 0.8rem; color: var(--muted); padding: 1rem; }}
</style>
</head>
<body>
<header>
  <h1>{safe_title}</h1>
  <div class="meta">
    <span class="badge">{html.escape(privacy_badge)}</span>
    <span>GEDCOM {html.escape(str(payload.get("gedcom_version", "unknown")))}</span>
    <span>100% Offline &middot; Zero External Requests</span>
  </div>
</header>
<main>
  <div class="kpis">
    <div class="kpi"><div class="num">{s["total_individuals"]}</div><div class="lbl">Individuals</div></div>
    <div class="kpi"><div class="num">{s["total_families"]}</div><div class="lbl">Families</div></div>
    <div class="kpi"><div class="num">{s["redacted_living"]}</div><div class="lbl">Living Redacted</div></div>
    <div class="kpi"><div class="num">{s["sourced_pct"]}%</div><div class="lbl">Non-Living Sourced</div></div>
    <div class="kpi"><div class="num">{s["validation_errors"]} / {s["validation_warnings"]}</div><div class="lbl">Errors / Warnings</div></div>
  </div>
  <nav class="tabs" role="tablist">
    <button type="button" class="active" data-tab="pedigree">Pedigree &amp; Brick Walls</button>
    <button type="button" class="active-off" data-tab="timeline">Timeline</button>
    <button type="button" class="active-off" data-tab="places">Place Index</button>
    <button type="button" class="active-off" data-tab="directory">People &amp; Coverage</button>
  </nav>
  <section id="panel-pedigree" class="panel active"></section>
  <section id="panel-timeline" class="panel"></section>
  <section id="panel-places" class="panel"></section>
  <section id="panel-directory" class="panel"></section>
</main>
<footer>Generated offline by <strong>open-genealogy-kit</strong>. DNA and automated hints never verify a link without documentary records.</footer>
<script id="atlas-data" type="application/json">{safe_json}</script>
<script>
(function() {{
  const data = JSON.parse(document.getElementById("atlas-data").textContent);
  function esc(v) {{
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }}
  function span(b, d) {{ return (b == null ? "?" : b) + "–" + (d == null ? "?" : d); }}

  // Tab switching
  document.querySelectorAll("nav.tabs button").forEach(function(btn) {{
    btn.addEventListener("click", function() {{
      document.querySelectorAll("nav.tabs button").forEach(function(b) {{ b.classList.remove("active"); }});
      document.querySelectorAll("section.panel").forEach(function(p) {{ p.classList.remove("active"); }});
      btn.classList.add("active");
      document.getElementById("panel-" + btn.dataset.tab).classList.add("active");
    }});
  }});

  // 1. Pedigree & Brick Walls
  (function renderPedigree() {{
    const el = document.getElementById("panel-pedigree");
    const ahn = data.ahnentafel;
    if (!ahn || !ahn.slots || !ahn.slots.length) {{
      el.innerHTML = "<p>No root individual available for pedigree view.</p>";
      return;
    }}
    let out = "<h2>Ahnentafel Pedigree (Root: " + esc(ahn.root_xref) + ", up to " + esc(ahn.max_generations) + " generations)</h2>";
    if (ahn.pedigree_collapse_count > 0) {{
      out += '<p><span class="badge warn">Pedigree collapse detected: ' + esc(ahn.pedigree_collapse_count) + " overlapping slot(s)</span></p>";
    }}
    const byGen = {{}};
    ahn.slots.forEach(function(s) {{ (byGen[s.generation] = byGen[s.generation] || []).push(s); }});
    Object.keys(byGen).sort(function(a, b) {{ return Number(a) - Number(b); }}).forEach(function(g) {{
      const gs = ahn.generation_summary.find(function(r) {{ return String(r.generation) === String(g); }});
      out += '<div class="gen-group"><h3>Generation ' + esc(g) + (gs ? " (" + gs.known_slots + "/" + gs.expected_slots + ", " + gs.completeness_pct + "%)" : "") + '</h3><div class="cards">';
      byGen[g].forEach(function(s) {{
        const dup = s.duplicate_of_ahnentafel ? '<div><em>Also #' + esc(s.duplicate_of_ahnentafel) + '</em></div>' : "";
        out += '<div class="card"><div><span class="ahn">#' + esc(s.ahnentafel) + '</span><strong>' + esc(s.name) + '</strong></div>' +
          '<div>' + esc(span(s.birth_year, s.death_year)) + ' &middot; <code>' + esc(s.xref) + '</code></div>' +
          '<div><span class="state ' + esc(s.evidence_state) + '">' + esc(s.evidence_state) + '</span></div>' + dup + '</div>';
      }});
      out += "</div></div>";
    }});
    if (ahn.brick_walls && ahn.brick_walls.length) {{
      out += "<h3>Brick-Wall Frontier</h3><table><thead><tr><th>Gen</th><th>Ahn</th><th>Name</th><th>Lifespan</th><th>Missing</th><th>State</th></tr></thead><tbody>";
      ahn.brick_walls.forEach(function(bw) {{
        out += "<tr><td>" + esc(bw.generation) + "</td><td>#" + esc(bw.ahnentafel) + "</td><td>" + esc(bw.name) +
          "</td><td>" + esc(span(bw.birth_year, bw.death_year)) + "</td><td>" + esc((bw.missing_parents || []).join(", ")) +
          '</td><td><span class="state ' + esc(bw.evidence_state) + '">' + esc(bw.evidence_state) + "</span></td></tr>";
      }});
      out += "</tbody></table>";
    }}
    el.innerHTML = out;
  }})();

  // 2. Timeline
  (function renderTimeline() {{
    const el = document.getElementById("panel-timeline");
    el.innerHTML = '<h2>Chronological Timeline (' + data.timeline.length + ' dated events)</h2>' +
      '<input class="search" id="tl-q" placeholder="Filter timeline by year, name, event, or place...">' +
      '<table><thead><tr><th>Year</th><th>Event</th><th>Person / Couple</th><th>Place</th></tr></thead><tbody id="tl-body"></tbody></table>';
    function draw(q) {{
      const needle = (q || "").toLowerCase();
      const rows = data.timeline.filter(function(r) {{
        return !needle || (String(r.year) + " " + r.event + " " + r.name + " " + r.place).toLowerCase().indexOf(needle) !== -1;
      }});
      document.getElementById("tl-body").innerHTML = rows.map(function(r) {{
        return "<tr><td>" + esc(r.year) + "</td><td>" + esc(r.event) + "</td><td>" + esc(r.name) + "</td><td>" + esc(r.place) + "</td></tr>";
      }}).join("") || '<tr><td colspan="4">No matching events.</td></tr>';
    }}
    document.getElementById("tl-q").addEventListener("input", function(e) {{ draw(e.target.value); }});
    draw("");
  }})();

  // 3. Place Index
  (function renderPlaces() {{
    const el = document.getElementById("panel-places");
    el.innerHTML = '<h2>Place Index (' + data.places.length + ' places)</h2>' +
      '<input class="search" id="pl-q" placeholder="Filter places...">' +
      '<table><thead><tr><th>Place</th><th>Events</th><th>Date Span</th><th>Individuals</th></tr></thead><tbody id="pl-body"></tbody></table>';
    function draw(q) {{
      const needle = (q || "").toLowerCase();
      const rows = data.places.filter(function(p) {{ return !needle || p.place.toLowerCase().indexOf(needle) !== -1; }});
      document.getElementById("pl-body").innerHTML = rows.map(function(p) {{
        return "<tr><td>" + esc(p.place) + "</td><td>" + esc(p.count) + "</td><td>" + esc(span(p.min_year, p.max_year)) + "</td><td>" + esc(p.people.length) + "</td></tr>";
      }}).join("") || '<tr><td colspan="4">No matching places.</td></tr>';
    }}
    document.getElementById("pl-q").addEventListener("input", function(e) {{ draw(e.target.value); }});
    draw("");
  }})();

  // 4. People & Coverage
  (function renderDirectory() {{
    const el = document.getElementById("panel-directory");
    el.innerHTML = '<h2>People &amp; Source Coverage (' + data.people.length + ' individuals)</h2>' +
      '<input class="search" id="dir-q" placeholder="Filter by name, XREF, place, or state...">' +
      '<table><thead><tr><th>XREF</th><th>Name</th><th>Lifespan</th><th>Birth Place</th><th>Sources</th><th>State</th></tr></thead><tbody id="dir-body"></tbody></table>';
    function draw(q) {{
      const needle = (q || "").toLowerCase();
      const rows = data.people.filter(function(p) {{
        return !needle || (p.xref + " " + p.name + " " + p.birth_place + " " + p.evidence_state).toLowerCase().indexOf(needle) !== -1;
      }});
      document.getElementById("dir-body").innerHTML = rows.map(function(p) {{
        return "<tr><td><code>" + esc(p.xref) + "</code></td><td>" + esc(p.name) + "</td><td>" + esc(span(p.birth_year, p.death_year)) +
          "</td><td>" + esc(p.birth_place) + "</td><td>" + esc(p.source_count) +
          '</td><td><span class="state ' + esc(p.evidence_state) + '">' + esc(p.evidence_state) + "</span></td></tr>";
      }}).join("") || '<tr><td colspan="6">No matching people.</td></tr>';
    }}
    document.getElementById("dir-q").addEventListener("input", function(e) {{ draw(e.target.value); }});
    draw("");
  }})();
}})();
</script>
</body>
</html>
"""


def export_atlas_html(
    tree: GedcomTree,
    output_path: str | Path,
    *,
    root_xref: str | None = None,
    redact_living: bool = True,
    reference_year: int | None = None,
    max_lifespan: int = 110,
    max_generations: int = 6,
    title: str = "Genealogy Research Atlas",
) -> dict[str, Any]:
    """Write a self-contained offline HTML atlas to ``output_path`` and return metadata."""
    payload = build_atlas_payload(
        tree,
        root_xref=root_xref,
        redact_living=redact_living,
        reference_year=reference_year,
        max_lifespan=max_lifespan,
        max_generations=max_generations,
        title=title,
    )
    html_text = render_atlas_html(payload)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_text, encoding="utf-8")
    return {
        "ok": True,
        "output_path": str(out),
        "bytes_written": out.stat().st_size,
        "redact_living": payload["redact_living"],
        "root_xref": payload["root_xref"],
        "summary": payload["summary"],
    }
