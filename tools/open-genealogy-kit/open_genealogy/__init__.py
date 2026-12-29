"""open-genealogy-kit: zero-dependency Python stdlib genealogy research toolkit."""

from __future__ import annotations

from .ahnentafel import build_ahnentafel_tracker, render_ahnentafel_markdown
from .archives import build_archive_search_urls, list_open_archives, query_open_archive
from .atlas import build_atlas_payload, export_atlas_html, render_atlas_html
from .citations import SUPPORTED_SOURCE_TYPES, format_citation
from .dna import analyze_shared_cm, check_xdna_inheritance
from .epistemic import (
    EPISTEMIC_BASES,
    EPISTEMIC_STATUSES,
    PARENT_KINDS,
    RESEARCH_STAGES,
    acquire_integration_lock,
    apply_atomic_delta,
    apply_delta_file,
    compute_revision,
    evaluate_blind_verification,
    evaluate_disambiguation,
    evaluate_subscription_headroom,
    grade_epistemic_claim,
    release_integration_lock,
    summarize_negative_coverage,
)
from .gedcom import (
    GedcomTree,
    decode_gedcom,
    diff_trees,
    parse_gedcom,
    parse_genealogy_date,
    search_people,
    soundex,
    trace_lineage,
    validate_gedcom,
)
from .gedcom_writer import export_gedcom_file, export_gedcom_text
from .gps import evaluate_gps
from .land_records import build_land_search_links
from .pii_guard import check_zero_name_outbound, scan_path_for_pii, scan_text_for_pii, strip_image_metadata_bytes
from .places_bundle import build_places_bundle, export_places_bundle
from .privacy import is_likely_living, redact_person, redact_tree, scrub_living_names_in_notes
from .vault_validator import validate_markdown_vault

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "EPISTEMIC_BASES",
    "EPISTEMIC_STATUSES",
    "GedcomTree",
    "PARENT_KINDS",
    "RESEARCH_STAGES",
    "SUPPORTED_SOURCE_TYPES",
    "acquire_integration_lock",
    "analyze_shared_cm",
    "apply_atomic_delta",
    "apply_delta_file",
    "build_ahnentafel_tracker",
    "build_archive_search_urls",
    "build_atlas_payload",
    "build_land_search_links",
    "build_places_bundle",
    "check_xdna_inheritance",
    "check_zero_name_outbound",
    "compute_revision",
    "decode_gedcom",
    "diff_trees",
    "evaluate_blind_verification",
    "evaluate_disambiguation",
    "evaluate_gps",
    "evaluate_subscription_headroom",
    "export_atlas_html",
    "export_gedcom_file",
    "export_gedcom_text",
    "export_places_bundle",
    "format_citation",
    "grade_epistemic_claim",
    "is_likely_living",
    "list_open_archives",
    "parse_gedcom",
    "parse_genealogy_date",
    "query_open_archive",
    "redact_person",
    "redact_tree",
    "release_integration_lock",
    "render_ahnentafel_markdown",
    "render_atlas_html",
    "scan_path_for_pii",
    "scan_text_for_pii",
    "scrub_living_names_in_notes",
    "search_people",
    "soundex",
    "strip_image_metadata_bytes",
    "summarize_negative_coverage",
    "trace_lineage",
    "validate_gedcom",
    "validate_markdown_vault",
]
