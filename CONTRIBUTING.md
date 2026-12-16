# Contributing to `edu-oss`

Thank you for contributing to **edu-oss**!

## Development Setup
1. Follow [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) to install prerequisites and run `make quickstart`.
2. Never commit real student PII, PHI, RHI, SSNs, or institutional credentials — use synthetic fixtures (`--scale ci --seed 42`) and `.env.example` placeholders only.

## Pull Request Checklist
Before opening a PR, run all automated quality gates locally:

```bash
make dbt-build   # Unified dbt Core models, snapshots & 27 data tests
make lint        # ruff (Python) + sqlfluff (DuckDB/dbt SQL)
make test        # pytest guardrails (RLS, glossary parity, BI, SLDS)
```

## Governance & Attribution
- New Gold/Semantic models should declare `meta.ferpa_tier` (`T1`–`T4`), `meta.sensitivity_level` (`L1`–`L4`), `meta.domain_owner`, and `meta.accreditation_standards` in `schema.yml`, and register in `03-data-governance/scripts/load_openmetadata_governance.py`.
- All contributions are licensed under the **Apache License, Version 2.0** (`LICENSE` + `NOTICE`).
