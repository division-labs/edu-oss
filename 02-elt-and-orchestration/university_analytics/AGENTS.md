# AGENTS.md: dbt Lakehouse (`university_analytics/`)

Applies to dbt Core SQL models, macros, seeds, and YAML schemas under `university_analytics/` (read-only inside `/ide/`, edited in host repo checkout).

## Rules
- Source abstraction: reference Bronze SIS tables with `{{ sis_source('...') }}` and optional feeds with `{{ external_source('...') }}` so Tier 1 and Tier 2 builds stay independent.
- Generated macros: never hand-edit `_generated_canonical_empty_relations.sql` or `_generated_reconciliation_specs.sql`. Update `contracts/canonical_entities.yaml` or `contracts/reconciliation_specs.yaml` and regenerate via `contract_registry.py` or `python -m eduoss.governance.reconcile --sync-macros`.
- Institution neutrality: avoid hardcoded `%3` term suffixes, raw `term_seq` offsets, `SEMESTER`-only joins, single-`UNITID` assumptions, or institution literals (`20253`, `ENG`, `CAMP_ONL`).
- Dimensions & style: keep role-qualified columns distinct (`student_campus_code` vs `class_campus_code`, `cohort_term_code` vs `retention_term_code`), use lowercase DuckDB SQL (`<= 100` chars), and avoid Postgres-only types (`BIGSERIAL`, `TEXT(N)`).

## Verify
- Parse dbt project (from `university_analytics/`): `dbt parse --target lint`
- Lint SQL (from `university_analytics/`): `sqlfluff lint models/`
