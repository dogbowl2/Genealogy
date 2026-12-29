# Library of Congress Ethical Access

An ethical, zero-dependency skill and Python 3.10+ CLI that lets a coding agent search and retrieve Library of Congress archives **without ever bypassing Cloudflare, CAPTCHAs, or rate limits**.

On Windows use `python`; on Unix use `python3`.

## Why This Exists

Since the 2025–2026 platform consolidation of *Chronicling America* into `www.loc.gov`, cold automated requests to `www.loc.gov/?fo=json` routinely receive `HTTP 403` Cloudflare Managed Challenges (`cf-mitigated: challenge`).

Instead of fighting bot defenses or scraping around gates, this skill gives humans and agents a sanctioned, two-part architecture:

1. **Immediate zero-Cloudflare official channels** that work out of the box with no API key.
2. **Sanctioned authenticated/allowlisted channels** loaded from the user's environment or a git-ignored `.env`.

## Setup (Optional Keys & Official LoC Allowlist)

1. Put keys in the environment, or copy `.env.example` to `.env` in the research folder. Do not commit `.env`.
2. Optional DPLA key: `DPLA_API_KEY`.
3. Optional LoC allowlist: email `compdataservices@ask.loc.gov` once, then set `LOC_USER_AGENT`.
4. Verify: `python scripts/loc_archive_cli.py doctor --probe`

NARA, GovInfo, NYPL and Europeana keys are read by `tools/archive_apis.py` from the same environment.

## Tests

```text
python -m unittest discover -s tests -v
```

All tests in this skill run offline with mocked HTTP responses.

## License

MIT. See [CITATIONS.md](../../CITATIONS.md). Archival materials remain subject to their Library of Congress / partner rights statements.

Adapted from ethical-genealogy-agent-kit, Copyright (c) 2026 starl3xx.
