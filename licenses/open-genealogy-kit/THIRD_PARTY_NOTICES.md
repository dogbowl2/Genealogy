# Third-Party Notices & Inspirations

`open-genealogy-kit` and `open-genealogy-mcp` are original, clean-room, pure-Python standard library implementations licensed under the MIT License (see `LICENSE`). No source code files were copied verbatim from external repositories; however, several architectural patterns, privacy invariants, and epistemic research workflows were inspired by the following open-source genealogy projects (verified public on GitHub on 2026-12-24):

---

## 1. `grod220/genealogy-harness` (MIT License)

- **Repository:** https://github.com/grod220/genealogy-harness
- **Verified commit:** `b7dc1116934f3656b2d5b9e3f09af5b1902696cb`
- **License:** MIT License
- **Copyright:** Copyright (c) 2026 Gabriel Rodriguez
- **Patterns inspiring our clean-room Python implementation:**
  - Epistemic Schema v2 (`status` x `basis` + `parent_kind`) with anti-inflation rules
  - Blind second-agent verifier contract (strict author != verifier separation)
  - Namesake disambiguation ledger and negative-search coverage log
  - Atomic delta patch validation with Optimistic Concurrency Control (OCC) and integration lock
  - 90% subscription headroom cap balancer and release PII/artifact scanning

---

## 2. `Tracery-Genealogy/genealogy-toolkit` (MIT License)

- **Repository:** https://github.com/Tracery-Genealogy/genealogy-toolkit
- **Verified commit:** `2bbf5be88181cdd7612b69c797059e662f0bed36`
- **License:** MIT License
- **Copyright:** Copyright (c) 2026 Carsten Hood
- **Patterns inspiring our clean-room Python implementation:**
  - Deterministic post-edit validation checks for Markdown genealogy vaults (`vault_validator.py`)
  - 5-stage genealogical research rubric (`extend -> enrich -> exhaust -> audit -> distill`)

---

## 3. `etienne0101/storigin` (Apache License 2.0)

- **Repository:** https://github.com/etienne0101/storigin
- **Verified commit:** `a82ebaf9d7f4f76d310544f1d529a7bde125f710`
- **License:** Apache License 2.0
- **Patterns inspiring our clean-room Python implementation:**
  - Zero-name outbound API privacy check (`check_zero_name_outbound`)
  - Configurable 111-year living-person cutoff with nameless graph bridges and cross-person note scrubbing (`scrub_living_names_in_notes`)
  - Pure-stdlib EXIF/metadata stripping for JPEG/PNG media (`strip_image_metadata_bytes`)
  - Zero-CDN, self-contained single-file offline HTML family atlas export contract

---

## 4. Shared cM Project 4.0 data (CC BY 4.0)

- **Author:** Blaine T. Bettinger, March 2020, https://thegeneticgenealogist.com
- **License:** Creative Commons Attribution 4.0, https://creativecommons.org/licenses/by/4.0/ (stated on https://dnapainter.com/tools/sharedcmv4, read on 2026-12-25)
- **Used in:** `packages/open-genealogy-kit/src/open_genealogy/data/shared_cm_v4.json`, the ranges behind `dna_shared_cm_relationships`
