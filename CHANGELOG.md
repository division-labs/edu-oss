# Changelog

All notable changes to **edu-oss** are documented in this file.

## [0.1.0] — 2026-12-14

### Added — Complete 7-Phase Open-Source Higher-Ed Data & Analytics Platform
- **Phase 1 — Dual-Server OLTP/OLAP & DBA (`01-oltp-olap-and-dba/`):**
  - PostgreSQL 16 + PgBouncer (`:5432/:6432`) 29-table / 9-view 3NF SIS DDL with `effdt`/`effseq` program-plan stacks, `YYYY1`/`YYYY2`/`YYYY3` term codes, `ref_aid_fund_codes` FDM hierarchy, and PostgreSQL Row-Level Security (`provost_user`, `dean_eng_user`, `dean_arts_user`).
  - Deterministic synthetic university generator (`--scale ci` / `--scale full` loading 120,593 persons and 603,181 registrations) and MinIO Zstd Parquet benchmark (**30.8x** OLAP speedup, **15.9x** compression).
- **Phase 2 — ELT, Unified dbt Core & Dagster (`02-elt-and-orchestration/`):**
  - `dlt` Bronze extractors (`raw_sis` + Canvas REST v1, Slate/Common App, NSC StudentTracker 3.0).
  - Unified `university_analytics` dbt project (`6` seeds, `29` models across `staging/`, `intermediate/`, `quarantine/`, `marts/{ir,federal,cds}/`, `semantic/`, `2` SCD Type 2 snapshots, `33` data tests — `PASS=70 WARN=0 ERROR=0`).
  - Dagster OSS (`:3000`) with `62` assets, `03:30 AM` overnight schedule, `monthly_nsc_cohort_schedule`, `@run_failure_sensor`, `frappe_quarantine_triage_sensor`, and MAD-based `metadata_drift_profiler.py`.
- **Phase 3 — Governance & 4-Level Sensitivity Taxonomy (`03-data-governance/`):**
  - OpenMetadata (`:8585`) with `6` Domain Steward teams, `4` Domains, `2` Data Products, `59` lineage edges, Higher-Ed Business Glossary, orthogonal 4-tier `FERPA` (`T1_Non_FERPA`–`T4_FERPA_Record`) and 4-level `Sensitivity` (`L1_Public`–`L4_Restricted`) classifications, `33` synced dbt Data Quality results, and `4` API services.
- **Phase 4 — Certified BI & EduAI (`04-bi-and-analytics/`):**
  - Apache Superset + Redis (`:8088`) **5-tab / 14-chart** `edu-oss Institutional Analytics (Certified)` dashboard (Okabe-Ito WCAG 2.1 AA, `provost_user` vs. `dean_eng_user` RLS, `5` SQL Lab saved queries).
  - **EduAI (`:8502`):** Model-agnostic, sensitivity-gated local Ollama chat UI with server-enforced RBAC/RLS, 20-query history, glossary aliases, and one-click Frappe + Superset SQL Lab verification routing.
- **Phase 5 — Service Delivery (ITSM) & Agile PM (`05-service-delivery-and-pm/`):**
  - Production Frappe Helpdesk (`:8089`) with 4-Tier SLAs, 5 Ticket Types, 4 HTML-rendered KB articles, role-scoped `edu-oss Hub`, `edu-oss Triage Board` Kanban, `edu-oss PM Dashboard`, and 12-week Slate CRM Scrumban roadmap.
- **Phase 6 — Statutory Reporting, Accreditation & SEM (`06-federal-reporting-accreditation-plan/`):**
  - IPEDS EF/GR + `EF1` key-value DCS upload mart, NCES ACTS cohort extract, Common Data Set B/C mart, State SLDS `.psv` + 10-rule edit checks, NSC StudentTracker 3.0 `H1`/`D1`/`T1` exchange, 5-year SEM cohort-survival/NTR forecast, and Evidence-as-Code.
- **Phase 7, Quickstart & OSS Community (`07-executive-strategy-and-tco/`, `docs/`, `scripts/`):**
  - 3-Year Modernization Memo, 5-Year TCO Model (`59.6%` savings), 15-point HECVAT 4 rubric, 8-FTE RACI, `make quickstart` / `make quickstart-full`, VS Code pure-OSS workbench, GitHub Actions CI, and Apache-2.0 `LICENSE` + `NOTICE`.
