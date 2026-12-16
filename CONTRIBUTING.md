# Contributing to `edu-oss`

Thank you for contributing to **edu-oss**!

## Development Setup & Branching Workflow
1. Follow [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) to install prerequisites and run `make quickstart`.
2. Never commit real student PII, PHI, RHI, SSNs, or institutional credentials — use synthetic fixtures (`--scale ci --seed 42`) and `.env.example` placeholders only.
3. **Use short-lived issue branches off `main` (never a long-lived `v0.2` branch):**
   ```bash
   git checkout main && git pull origin main
   git checkout -b feat/<issue-number>-<short-slug>
   ```
   Keep every PR additive and non-breaking so `EDUOSS_ENV=dev` + `SOURCE_MODE=synthetic` (`make quickstart` / `make quickstart-full`) remain working on `main` at all times. Target `main` with `Closes #<issue-number>` in the PR body and squash-merge after CI passes.
4. **Release cadence:** `v0.1.0` stays pinned by tag (`release/v0.1` branch only for isolated `v0.1.x` hotfixes). Each `v0.2.0` milestone (`M0.2.1`–`M0.2.5`) ships as a `--prerelease` (`v0.2.0-rc.1`..`rc.5`) only after passing `make live-e2e`.

## Pull Request Checklist
Before opening a PR, run all automated quality gates locally:

```bash
make dbt-build   # Unified dbt Core models, snapshots & 33 data tests
make lint        # ruff (Python) + sqlfluff (DuckDB/dbt SQL)
make test        # pytest guardrails (RLS, glossary parity, BI, SLDS)
```

For milestone checkpoints (`M0.2.1`–`M0.2.5`), also run the live injection & E2E verification against the running stack:

```bash
make live-e2e STAGE=m0.2.1   # Verifies live data delta, Frappe ticket, Superset viz/query & EduAI submission
```

## Governance & Attribution
- New Gold/Semantic models should declare `meta.ferpa_tier` (`T1`–`T4`), `meta.sensitivity_level` (`L1`–`L4`), `meta.domain_owner`, and `meta.accreditation_standards` in `schema.yml`, and register in `03-data-governance/scripts/load_openmetadata_governance.py`.
- All contributions are licensed under the **Apache License, Version 2.0** (`LICENSE` + `NOTICE`).
