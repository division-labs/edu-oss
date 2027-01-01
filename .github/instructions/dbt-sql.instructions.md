---
applyTo: "**/models/**/*.sql,**/macros/**/*.sql"
---

# dbt SQL & Macro Guidelines

- **Tier & Source Abstraction:** Always reference Bronze SIS tables through `{{ sis_source('...') }}` and optional external feeds through `{{ external_source('...') }}` so Tier 1 and Tier 2 builds never pull missing higher-tier adapter nodes or unconfigured optional feeds.
- **Generated Macro Parity:** Never hand-edit `_generated_canonical_empty_relations.sql` or `_generated_reconciliation_specs.sql`. Update `contracts/canonical_entities.yaml` or `contracts/reconciliation_specs.yaml` and sync via `contract_registry.py` or `python -m eduoss.governance.reconcile --sync-macros`.
- **Multi-Calendar & Multi-UNITID Neutrality:** Avoid hardcoded `%3` term suffix fallbacks, raw `term_seq` offsets, `SEMESTER`-only joins, single-`UNITID` assumptions, or hardcoded institution literals (`20253`, `ENG`, `CAMP_ONL`) in new or updated models.
- **Role-Qualified Dimensions:** Keep Higher Ed role-qualified dimensions distinct (`student_campus_code` vs `class_campus_code`, `cohort_term_code` vs `retention_term_code`) rather than collapsing them.
- **DuckDB & SQLFluff Compliance:** Use lowercase SQL keywords, identifiers, and functions, stay within the `.sqlfluff` line limit (`100` chars), normalize DuckDB cast types (no Postgres-only `BIGSERIAL` or `TEXT(N)`), and verify with `make lint` and `dbt parse --target lint`.
