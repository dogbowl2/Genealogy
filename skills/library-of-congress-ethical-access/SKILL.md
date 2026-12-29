---
name: library-of-congress-ethical-access
license: MIT
description: Search and download Library of Congress maps, books, directories and newspapers ethically, without bypassing blocks or rate limits. Also covers the official NARA, GovInfo, NYPL and Europeana APIs through tools/archive_apis.py.
---

# Library of Congress and official archive access

Use this skill whenever an agent needs to search, verify, or download materials from the **Library of Congress (LoC)** — including **Chronicling America** historic newspapers, **Sanborn Fire Insurance Maps**, **Selected Digitized Books**, **Telephone & City Directories**, **Stereograph Cards**, **Prints & Photographs**, and **MARC21 catalog records** — cleanly and ethically.

For NARA, GovInfo, NYPL and Europeana, use `tools/archive_apis.py` in this repository. Keys come from the user's environment (`NARA_API_KEY`, `GOVINFO_API_KEY` or `DATA_GOV_API_KEY`, `NYPL_API_TOKEN`, `EUROPEANA_API_KEY`). Never ask for a key in the chat, and never commit a key.

On Windows use `python`; on Unix use `python3`. `scripts/` is beside this file.

## Hard Ethical & Anti-Bypass Firewall (NEVER Violate)

1. **Never bypass Cloudflare, WAF challenges, or CAPTCHAs.** Do not use TLS impersonation (`curl_cffi`), stealth headless browsers, CAPTCHA solvers, proxy rotation, or `cf_clearance` cookie extraction/replay to evade `HTTP 403` / `cf-mitigated: challenge` responses on `www.loc.gov` or `tile.loc.gov/storage-services/`.
2. **Use official, zero-Cloudflare channels first.** Most genealogical and historical tasks can be answered completely via LoC's official AWS Open Data S3 bucket, LC Labs Open Data packages, SRU Catalog API, IIIF Image API, DPLA, Internet Archive, and Harvard `AmericanStories` — with zero bot friction.
3. **Request an official User-Agent allowlist before hitting `www.loc.gov`.** LoC's Computational Data Services team issues official Cloudflare `User-Agent` exceptions by email (`compdataservices@ask.loc.gov`). Its web form (`https://ask.loc.gov/dataservices`) was closed on 28 December 2026, so a person sends **one** email and waits. Never reload the form, repeat the email, or probe `www.loc.gov` to see if something changed: use the zero-Cloudflare channels in the meantime. Until `LOC_USER_AGENT` is issued and saved in the user's environment or a git-ignored `.env` file, the CLI refuses direct `www.loc.gov` requests.
4. **Respect pacing and circuit breakers.** Enforce at least **5 seconds** between requests to `www.loc.gov` (well under LoC's documented 20 req/min JSON cap). Any `HTTP 403` challenge or `HTTP 429` immediately trips a **1-hour per-host circuit breaker** and stops without retrying.
5. **Protect secrets and personal identity.** Keep `LOC_USER_AGENT` (which includes a contact email) and `DPLA_API_KEY` in the user's environment or a git-ignored `.env` file. Never commit `.env`, API keys, or contact emails to Git, logs, or PRs.
6. **Verify downloaded media.** Always check image magic bytes (built into `--download` / `--download-dir`) so HTML error pages are never saved as `.jpg`/`.png`.
7. **A refusal is never "not found".** If a search meets a CAPTCHA, login, paywall, block or rate limit, stop. Name the refusal with `python tools/refusals.py`. Give the search to a person.

---

## Decision Router: Pick the Right Sanctioned Channel

| What you need | Subcommand | Host / Source | Key or Allowlist? |
| --- | --- | --- | --- |
| **Sanborn Fire Insurance Maps** (50,600 maps, 440,048 JPEGs) | `sanborn` | `loc-sanborn-maps.s3.us-west-2.amazonaws.com` (official LoC AWS Open Data) | None |
| **Digitized Books**, **Telephone/City Directories**, **Stereographs**, **Free to Use Sets** | `labs` | `data.labs.loc.gov` (official LC Labs Data Packages) | None |
| **Full LoC Bibliographic Catalog** | `sru` | `lx2.loc.gov/sru/lcdb` (official MARC21 SRU API) | None |
| **Standardized Subject / Name / Place Headings** | `id-suggest` | `id.loc.gov` (official LoC Linked Data Service) | None |
| **High-Res LoC Page / Map / Photo Images** | `iiif` | `tile.loc.gov/image-services/iiif` (official IIIF Image API) | None |
| **LoC + U.S. State Library & Historical Society Collections** | `dpla` | `api.dp.la/v2/items` (DPLA API v2) | Free `DPLA_API_KEY` |
| **Digitized LoC Books & Inside-Book Full-Text OCR** | `ia-loc` | `archive.org` (`collection:library_of_congress`) | None |
| **Chronicling America Newspaper OCR** without `www.loc.gov` | `american-stories` | Hugging Face `dell-research-harvard/AmericanStories` (CC-BY-4.0) | None (optional `HF_TOKEN`) |
| **Live `www.loc.gov` JSON API & Chronicling America Search** | `loc-api`, `chronam` | `www.loc.gov` (`?fo=json`) | Approved `LOC_USER_AGENT` |
| **NARA, GovInfo, NYPL, Europeana** | `tools/archive_apis.py` | official APIs | keys from the environment |

---

## Quick Start Commands

All commands run with standard Python 3.10+ and need no other packages.

```text
python scripts/loc_archive_cli.py doctor --probe
python scripts/loc_archive_cli.py sanborn --state Iowa --city Dubuque --year-from 1880 --year-to 1910
python scripts/loc_archive_cli.py labs digitized-books --query "county history Iowa" --limit 15
python scripts/loc_archive_cli.py sru --title "History of Jasper County" --limit 10
python scripts/loc_archive_cli.py dpla --provider "Library of Congress" --query "Iowa map" --limit 10
python scripts/loc_archive_cli.py ia-loc --query "county history" --year-from 1870 --year-to 1920 --limit 10
python scripts/loc_archive_cli.py american-stories --list-years --year-from 1880 --year-to 1900
python ../../tools/archive_apis.py doctor
python ../../tools/archive_apis.py nara --query "pension" --limit 10
```

Direct live Chronicling America / `www.loc.gov` JSON API only after `LOC_USER_AGENT` is approved:

```text
python scripts/loc_archive_cli.py chronam --query "Dubuque" --state Iowa --date-from 1880 --date-to 1890
python scripts/loc_archive_cli.py loc-api --collection civil-war-maps --query "Virginia" --limit 10
```

---

## Setting Up Official Allowlisted Access & DPLA

Read [`references/ethical-access-guide.md`](references/ethical-access-guide.md) for the Library of Congress email request, the DPLA key, and citation standards.

Before searching any other archive, use the [genealogy-search-links](../genealogy-search-links/SKILL.md) skill to see whether a program may search it.

Adapted from [ethical-genealogy-agent-kit](https://github.com/starl3xx/ethical-genealogy-agent-kit) (MIT, Copyright (c) 2026 starl3xx). See [CITATIONS.md](../../CITATIONS.md).
