# Contributing to `edu-oss`

Thank you for contributing to **edu-oss**!

## Development Setup & Branching Workflow
1. Follow [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) to install prerequisites and run `make bootstrap && make demo-up`.
2. Never commit real student PII, PHI, RHI, SSNs, or institutional credentials — use synthetic fixtures (`--scale ci --seed 42`) and `.env.example` placeholders only.
3. **Use short-lived issue branches off `main` (never a long-lived `v0.2` branch):**
   ```bash
   git checkout main && git pull origin main
   git checkout -b feat/<issue-number>-<short-slug>
   ```
   Keep every PR additive and non-breaking so `EDUOSS_ENV=demo` + `SOURCE_MODE=synthetic` (`make demo-up` / `make demo-up DEV=1`) remain working on `main` at all times. Target `main` with `Closes #<issue-number>` in the PR body and squash-merge after CI passes.
4. **Release cadence:** `v0.1.0`, `v0.2.0`, `v0.3.0`, and `v0.4.0` remain pinned by release tags (`main` stays green on every commit). Releases and pre-releases (`v0.4.0`, `v0.5.0-rc.1`, etc.) publish multi-arch GHCR images + OCI SBOMs via `.github/workflows/ghcr_images.yml`.

## 5-Minute Local Verification Checklist (Zero Extra Global Installs)

`make bootstrap` creates a self-contained `.venv/` from `uv.lock` bundling `ruff`, `pyright`, `sqlfluff`, `pytest`, `dbt`, `dlt`, and `duckdb`. Contributors do **not** need to install `tofu`, `helm`, `ansible-lint`, `trivy`, `cosign`, or Windows locally — GitHub Actions runs those checks automatically on every PR (including fork PRs).

Before pushing a documentation, SQL, or Python branch, run the fast local loop:

```bash
make bootstrap    # Creates .venv from uv.lock and copies .env.example -> .env
make lint         # Runs ruff, pyright, and sqlfluff (including ERP adapter templates)
make test         # Runs full pytest guardrail suite (RLS, glossary parity, BI, ML, SLDS)
make iac CHECK=1   # Pure-Python parity check for OpenTofu/Ansible/Helm/cloud-init templates
```

If you are iterating on live containers locally, use:

```bash
make demo-up      # Starts the turnkey Portal stack (pulls GHCR images first)
make doctor       # Read-only host, FERPA, RLS, TLS, and backup preflight diagnostic
make verify # Runs all live cross-service seams (including multi-user/multi-admin isolation)
```

## Pull Request Checklist
Before opening a PR, run the core local quality gates:

```bash
make dbt-build   # Unified dbt Core models, snapshots & schema/singular tests
make lint        # ruff (Python) + pyright + sqlfluff (DuckDB/dbt SQL)
make test        # pytest guardrails (RLS, glossary parity, BI, ML, SLDS)
```

For milestone / release-candidate checkpoints against a running stack, maintainers also run:

```bash
make verify SUITE=diamond  # Diamond service-delivery contract suite -> verification_ledger.jsonl
make security REDTEAM=1  # Adversarial security red-team probes -> verification_ledger.jsonl
```

## Governance & Attribution
- New Gold/Semantic models should declare `meta.ferpa_tier` (`T1`–`T4`), `meta.sensitivity_level` (`L1`–`L4`), `meta.domain_owner`, and `meta.accreditation_standards` in `schema.yml`, and register in `03-data-governance/scripts/load_openmetadata_governance.py`.
- All contributions are licensed under the **Apache License, Version 2.0** (`LICENSE` + `NOTICE`).
