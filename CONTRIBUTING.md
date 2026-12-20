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
4. **Release cadence:** `v0.1.0`, `v0.2.0`, `v0.3.0`, and `v0.4.0` remain pinned by release tags (`main` stays green on every commit). Releases and pre-releases (`v0.4.0`, `v0.5.0-rc.1`, etc.) publish multi-arch GHCR images + OCI SBOMs via `.github/workflows/ghcr_images.yml`.

## 5-Minute Local Verification Checklist

Before pushing a documentation, SQL, or Python branch, run the fast local loop:

```bash
make bootstrap    # Creates .venv and copies .env.example -> .env
make quickstart   # Runs core Postgres + MinIO + dlt + dbt + Phase 6 + pytest loop (~60s)
make start        # Fast-resumes an initialized full stack (no re-seeding)
make lint         # Runs ruff, pyright, and sqlfluff (including ERP adapter templates)
make test         # Runs full pytest guardrail suite (RLS, glossary parity, BI, ML, SLDS)
```

## Pull Request Checklist
Before opening a PR, run all automated quality gates locally:

```bash
make dbt-build   # Unified dbt Core models, snapshots & schema/singular tests
make lint        # ruff (Python) + pyright + sqlfluff (DuckDB/dbt SQL)
make test        # pytest guardrails (RLS, glossary parity, BI, ML, SLDS)
```

For milestone checkpoints, also run the live injection & E2E verification against the running stack:

```bash
make live-e2e STAGE=m0.4.0   # Verifies live stack readiness, Portal/OIDC, Superset, Frappe & EduAI
```

## Governance & Attribution
- New Gold/Semantic models should declare `meta.ferpa_tier` (`T1`–`T4`), `meta.sensitivity_level` (`L1`–`L4`), `meta.domain_owner`, and `meta.accreditation_standards` in `schema.yml`, and register in `03-data-governance/scripts/load_openmetadata_governance.py`.
- All contributions are licensed under the **Apache License, Version 2.0** (`LICENSE` + `NOTICE`).
