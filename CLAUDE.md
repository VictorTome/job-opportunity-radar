# Notes for AI coding agents

## Commands
- Install: `pip install -e ".[dev]"`
- Test: `pytest -q`. Lint: `ruff check .`
- Local run without tokens: `radar run --dry-run -v`

## Rules
- This repository is public. Never commit `profile.yaml`, `.env`, `*.db` or `out/`.
  Never print job titles, companies or personal data in non-verbose output: CI logs are public.
- Secrets come only from environment variables.
- Every new source needs a pure `parse_*` function plus a test with an inline fixture.
  Respect each source's terms (rate limits, attribution). Do not scrape sites that forbid it.
- Spend tokens only on jobs that pass `filters.evaluate`, and never score a job twice.
- Work in small, tested increments: spec → plan → implement → test → review.
