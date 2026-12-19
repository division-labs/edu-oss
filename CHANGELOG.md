# Changelog

All notable changes to **edu-oss** are documented in this file.

## [0.4.0-rc.1] — 2026-12-19

### Added & Changed — `M0.4.0` Editable Cookbook, Integrated Planning Calendar, MLflow & XGBoost Workbench
- **Editable Zensical Cookbook & macOS WYSIWYG (`#120`, PR `#129`, `#130`):** Added live Visual/Split/Markdown editor with `!!!` callouts, `=== "Tab"` round-tripping, RBAC guard, keyboard shortcuts, and Playwright E2E coverage.
- **Integrated Institutional Planning Calendar (`#121`, PR `#131`, `#132`, `#133`):** Added 4-mode scheduling rule engine (`seed_institutional_planning_events.csv`) with leap-year clamping, floating holidays, `SEMESTER`/`QUARTER`/`TRIMESTER` flexibility, NACUBO/IPEDS ending-year fiscal calendar alignment (`macros/fiscal_calendar.sql`), `34 CFR § 668.22` 60% R2T4 statutory cliff, seed-driven withdrawal/refund tracking, `mart_ipeds_finance_quarterly`, enriched downstream marts, Superset Tab 6, Dagster statutory/milestone sensors, and Frappe survey cooldown guards.
- **Unified Disk Space, `--profile ml` MLflow & `XGBoost` ML Pipeline (`#123`):**
  - Added shared persistent `workspace/` + `data/exports/` mounts across `vscodium`, `dagster-*`, and `eduai`, plus versioned `lakehouse-ml-features` and `lakehouse-ml-models` MinIO buckets (`L2` isolated; `L3`/`L4` warehouse remains unmounted in VSCodium) and `ml-pipeline-rw` IAM policy.
  - Added optional `--profile ml` `mlflow` + `mlflow-db` containers (`deploy/mlflow.Dockerfile`) behind Caddy SSO (`/mlflow/*`, `mlflow.<domain>`) and `ml` extra (`xgboost>=2.1`, `shap`, `scikit-learn`, `mlflow>=2.18,<3.0`, `sqlalchemy>=2.0,<2.1`, `jupyterlab`, `ipykernel`).
  - Built `04-bi-and-analytics/ml/gateway_dfw_xgboost.py` (`QuantileDMatrix`/Arrow zero-copy, Platt calibration, `TreeSHAP` explainability, Pell demographic-parity fairness audit, and MLflow/MinIO dual logging), `mart_ml_gateway_dfw_risk` Gold mart, Dagster `ml_gateway_dfw_scoring` asset, starter notebook `workspace/notebooks/01_gateway_dfw_xgboost_workbench.ipynb`, and OpenMetadata `eduoss_mlflow` `mlModels` lineage.
  - Patched VSCodium Reh-Web (`deploy/vscodium/patch_webview.py`) for same-origin webviews, notebooks, and Markdown previews without external CDN/ServiceWorker dependencies, unified `scripts/brand_tokens.py` across Portal, EduAI, Frappe Kanban, and Cookbook, and redesigned the Portal into a single-screen Apple Bento layout with a pinned, zero-jitter **Where Are We Now?** calendar.

## [0.3.0] — 2026-12-19

### Added & Changed — `M0.3.0` Turnkey Portal, 4-Role Perimeter & Remote Pilot Box
- **Multi-Arch GHCR Container Images (`#94`):** Added `.github/workflows/ghcr_images.yml` building `linux/amd64` + `linux/arm64` images for `eduoss-app`, `eduoss-superset`, `eduoss-cookbook`, `eduoss-tabularis`, and `eduoss-vscodium`, and parameterized `EDUOSS_IMAGE_REGISTRY`, `EDUOSS_IMAGE_TAG`, and `EDUOSS_PULL_POLICY` in `deploy/docker-compose.prod.yml`.
- **Embedded Dex OIDC (`--profile demo-auth`, `#95`):** Added pinned `ghcr.io/dexidp/dex` (`v2.42.1`) under `profiles: ["demo-auth"]` (`deploy/dex/config.yaml.tmpl`, `deploy/dex/entrypoint.sh`, `deploy/dex/templates/password.html`) pre-seeded with 4 consolidated evaluation personas (`provost_user` / `provost`, `dean_eng_user` / `deaneng`, `ir_analyst` / `analyst`, `admin` / `admin`) and clickable login presets, added `OIDC_IDENTITY_ROLE_MAP` in `04-bi-and-analytics/ai_assistant/web_app.py`, and enforced `validate_env.py` rejection of `demo-auth` / `/dex` issuers in `EDUOSS_ENV=production`.
- **EduOSS Platform Portal (`/`), Unified macOS Theme & Subdomain Routing (`#96`):** Added EduOSS Platform Portal (`render_portal_html()`, `/portal`) behind `forward_auth` at `/` in `deploy/Caddyfile`, unified the monochrome + pastel macOS-inspired visual language across Portal (`/`), EduAI (`/eduai/`), Frappe Kanban (`EduOSS Triage Board`), and Data Cookbook (`/cookbook/`), fixed relative `api/` fetches in EduAI for `/eduai/`, and added `deploy/Caddyfile.subdomains` for wildcard-subdomain SSO (`OAUTH2_PROXY_COOKIE_DOMAINS`).
- **4-Role Zero-Trust Perimeter, Dual Tabularis, VSCodium IDE & Seamless SSO (`#97`):**
  - Replaced `code-server` with MIT VSCodium (`Code - OSS` + `jeanp413.open-remote-ssh`, `deploy/vscodium.Dockerfile`) under `--profile ide` (`/ide/*`).
  - Isolated Tabularis Web (`--profile admin`) into `tabularis` (Admin full DBM: Postgres Direct `sis_admin` + PgBouncer + DuckDB) and `tabularis-analyst` (Analyst `managed-only` IR PgBouncer `NOBYPASSRLS` + `L1`/`L2` BI DuckDB).
  - Enforced Caddy `handle`/`route` role checks (`Admin`, `Analyst`, `Provost`, `Dean`), added `EduOSS_IR_Analyst` Certified Dashboard access in `bootstrap_superset.py`, wired seamless `/sso/frappe` and `/sso/openmetadata` (`om-session` JWT) bridges, routed Frappe Desk (`/app/*`, `/desk/*`) and OpenMetadata → Superset cross-links cleanly, and normalized `*_PUBLIC_ORIGIN` links across Frappe, Superset, and EduAI.
- **Cloud-Init Remote Demo VM Provisioner & `make demo-up` (`#97`):** Added `scripts/demo_stack.py` (`make demo-up` / `demo-down` / `demo-reset`), `deploy/cloud-init.yaml`, and [`docs/REMOTE-DEMO-VM.md`](./docs/REMOTE-DEMO-VM.md) targeting Ubuntu 24.04 (`8 vCPU / 32 GB RAM / 100 GB NVMe`) with random secret generation, `ufw` firewall locking (public Caddy ACME or private Tailscale), CPU Ollama default (`gemma3:4b`) with optional `--profile gpu`, `make doctor` preflight, and `make live-e2e STAGE=m0.3.0`.

## [0.2.0] — 2026-12-18

### Production & Campus Migration Package (`M0.2.1`–`M0.2.5`)
Consolidates milestone pre-releases `v0.2.0-rc.1` through `v0.2.0-rc.4` plus `M0.2.5` parallel-run reconciliation and campus cutover tooling into the GA **`v0.2.0`** release:

- **Parallel-Run Shadow Reconciliation (`#15`):** Integrated `dbt-labs/audit_helper` (`0.14.0`) via `02-elt-and-orchestration/university_analytics/packages.yml`, `analyses/reconcile_*.sql`, `macros/reconcile_shadow_run.sql` (`compare_census_totals`, `compare_all_shadow_marts`), and `make reconcile` for row- and column-level legacy ODS vs. Gold reconciliation.
- **Campus Cutover Runbook, `README.md`, `ADR-001` & Playbook (`#16`):** Published [`docs/MIGRATION-V0.2.md`](./docs/MIGRATION-V0.2.md) (`make purge-synthetic` → `make init-campus`, 2–4 week `dbt-audit-helper` parallel run, Domain Steward glossary sign-off, `Sandbox` → `Institutionally Certified` dashboard promotion, legacy report decommission, and optional `v0.1.0` upgrade appendix), completed the production operational readiness checklist in [`01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md`](./01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md), and refreshed `README.md` + `docs/edu-oss-playbook.html` / `edu-oss-playbook.pdf`.
- **Optional `v0.1.0` → `v0.2.0` Volume & DuckDB Migration (`#23`):** Added `scripts/migrate_v0.1_to_v0.2.sh` copying `v0.1.0` separate-network Compose volumes, `.dagster/` run history, and DuckDB snapshots (`data/backups/`) into `deploy/docker-compose.prod.yml` with `--dry-run`, `--skip-up`, `--skip-smoke`, and JSON migration reporting.
- **Zensical Cookbook & `*_PUBLIC_URL` Parity in `deploy/` (`#90`):** Added non-root `deploy/cookbook.Dockerfile` (`nginxinc/nginx-unprivileged:1.27-alpine`, `USER 101:101`) to `deploy/docker-compose.prod.yml` behind `/cookbook/*` in `deploy/Caddyfile`, and parameterized `*_PUBLIC_URL` in `seed_frappe_helpdesk.py`, `build_cookbook.py`, and `bootstrap_superset.py`.
- **`make purge-synthetic`, `.campus_initialized` & `EDUOSS_ENV` Non-Mixing (`#91`):** Added `make purge-synthetic` (`scripts/init_campus.py --purge-synthetic`) to clear synthetic SIS/DuckDB/MinIO/demo ticket records while preserving governance/ITSM structures, and enforced `EDUOSS_ENV=dev|demo|sandbox|production` non-mixing rules in `scripts/validate_env.py`.
- **Read-Only `make doctor` Preflight & Full-Scale dbt Fixes (`#92`, `#93`):** Added `scripts/doctor.py` (`make doctor`, `--json`) checking Docker/Compose, disk/RAM, `.env`/OIDC preflight, marker hygiene, `L1`/`L2` BI perimeter, Bronze schema contracts, PG RLS/`NOBYPASSRLS`, Caddy TLS, live service health, and MinIO backup recency; fixed `--scale full` regional room capacities and `DNP-HLTH` crosswalk start term so `make seed-full && make dbt-build` passes cleanly.

## [0.2.0-rc.4] — 2026-12-18

### Added & Changed — `M0.2.4` Backup, Disaster Recovery & Production Ops
- **Encrypted Volume Backups & Non-Destructive Restore Drill (`#12`, `#13`):**
  - Added `offen/docker-volume-backup` (pinned SHA256 digest) to `deploy/docker-compose.prod.yml` with `docker-volume-backup.stop-during-backup=true` labels on stateful DB/Dagster containers and GPG-encrypted archive uploads to MinIO (`lakehouse-backups`).
  - Added `scripts/restore_drill.sh` (`make restore-drill`) restoring into isolated temporary Docker volumes & DuckDB workspaces, running `pg_isready`, `dbt build`, and `make smoke-test`, and emitting RPO/RTO JSON reports.
- **Production-Safe Bootstrapping & Bounded EduAI Queue (`#14`, `#61`):**
  - Guarded `bootstrap_superset.py`, `load_openmetadata_governance.py`, and `seed_frappe_helpdesk.py` with `EDUOSS_ENV=production` so demo users and synthetic tickets are skipped while roles, SLAs, KB articles, and Kanban/PM workflows remain idempotently provisioned.
  - Replaced synchronous Ollama blocking in `04-bi-and-analytics/ai_assistant/web_app.py` with a bounded FIFO `queue.Queue` (`202 Accepted` / `429 Too Many Requests`) and role-scoped `GET /api/jobs/{job_id}` polling.
- **Zero-SSH Web SQL Portals, Non-Superuser RBAC & Optional Browser IDE (`#62`, `#63`):**
  - Added **WhoDB** (`clidey/whodb`, Apache-2.0, `:8085` / `/sql/`) for analyst self-service SQL & ER exploration and **Tabularis Web** (`deploy/tabularis.Dockerfile`, Apache-2.0, `:8978` TLS / `/dba/` `--profile dba`) for DBM/DBA SQL Notebooks, Visual `EXPLAIN`, and DDL across PostgreSQL and DuckDB (`deploy/tabularis-sync-duckdb.sh` generic `main`-schema view mirror).
  - Hardened PostgreSQL/PgBouncer multi-user RBAC (`AUTH_QUERY`, `role_ir_analyst` `NOBYPASSRLS`, curated `ir_analyst` schema in `sql/rls_policies.sql` & `sql/analyst_rbac_roles.sql`), added `make vscode-setup` (`scripts/setup_vscode_workbench.py`) for dbt/SQLFluff/Ruff/Python + `~/.pgpass`, and added optional `codercom/code-server` (`--profile ide`, `deploy/code-server.Dockerfile`) behind Caddy + `oauth2-proxy` at `/ide/*`.
  - Refreshed `README.md`, `docs/QUICKSTART.md`, `docs/WALKTHROUGH.md`, and `docs/edu-oss-playbook.html` / `edu-oss-playbook.pdf`.

## [0.2.0-rc.3] — 2026-12-17

### Added & Changed — `M0.2.3` Real-Source Campus Connectors, Expanded IR Universe & Statutory Reporting
- **Campus Ingestion Router & Pluggable Connectors (`02-elt-and-orchestration/ingestion/connectors/`):**
  - Added `SOURCE_MODE=synthetic|campus`, `SOURCE_ERP=banner|ethos|peoplesoft|jenzabar|csv`, `INGESTION_TARGET=lakehouse|postgres_ods`, and progressive `INGESTION_TIER=1|2|3` routing (`router.py`) with ERP peak-blackout deferral (`EDUOSS_PEAK_BLACKOUT_WINDOWS`), sequential pacing (`CAMPUS_SQL_WORKERS=1`), `ods_audit.change_history` trigger logging, IT/IR custody boundaries, and weekly PK soft-delete reconciliation (`#8`, `#72`, `#76`, `#77`).
  - Built incremental `dlt` `sql_database` connectors (`sql_sis.py` for Banner 9, PeopleSoft CS 9.2, and Jenzabar One/EX), shared Ellucian Ethos EEDM REST (`ethos.py` for Banner & Colleague, `#59`, `#79`), Canvas/Slate/Workday RaaS REST (`rest_external.py`), and NSC StudentTracker 3.0 / PowerFAIDS filesystem/SFTP (`filesystem_external.py` with `SFTPCredentials`) plus pure-SQL dbt adapters under `models/adapters/{banner,ethos,peoplesoft,jenzabar,csv}/` (`#9`, `#10`, `#75`, `#78`).
  - Enforced `dlt` `schema_contract` (`data_type: freeze` default), pre-dbt Bronze Schema Contract Gate (`bronze_contract_gate.py`, `make bronze-contract-check`), tier-scoped `build_dbt_cli_args()`, `make init-campus` progressive Tier 1–3 onboarding wizard (`scripts/init_campus.py`), Registrar-governed `seed_term_calendar_overrides.csv`, `academic_calendar_milestone_sensor` `RunRequest` triggers, `[campus]` extras in `pyproject.toml`, and offline 5-ERP mocked tests (`#11`, `#22`, `#82`).
- **Expanded Higher-Ed IR Universe & Complete Statutory/Consortia Reporting:**
  - Added parameterized FTE rules (`seed_fte_rules.csv`, `mart_fte_reconciliation`), official 2018 ACT/SAT concordance & test-optional superscoring (`seed_act_sat_concordance.csv`, `int_student_test_superscores`), Bursar-reconciled NTR (`seed_charge_codes.csv`), Faculty Workload & IPEDS HR, Space Utilization, Housing/Auxiliary, Transfer Mobility, Registration Holds, CAE VSE Advancement, and NACE Career Outcomes (`#80`).
  - Added `seed_campuses.csv` (`UNITID` / `OPEID` crosswalk), doctoral/MS programs, complete IPEDS statutory marts (`IC`, `ADM`, `C`, `E12`, `EF` Parts A–G, `GR`/`GR200`/`OM`, `SFA`, `HR`, `Finance`, unified DCS batch upload), CGS/GRE, gated `L4_Restricted` NSF SED + `L2_Internal` summary, U.S. News, CUPA-HR, Delaware Cost Study, SAM, complete CDS Sections B–I (`mart_cds_full_extract`), and `export_reporting_packages.py` (`#81`).
- **Lifecycle, OpenMetadata, Superset & CI Enhancements (Early `M0.2.4` & Docs Hygiene):**
  - Added fast-resume `make start` / `make start-core` (`scripts/start_stack.py`), persistent OpenSearch & Superset volumes with auto-reindexing and RLS persona seeding, Ollama Gemma 4 fallback in EduAI, OpenMetadata column governance descriptions/profiler/column lineage, least-privilege CI `GITHUB_TOKEN` permissions, and Playbook/README sync (`#39`–`#48`, `#64`, `#66`–`#74`).

## [0.2.0-rc.2] — 2026-12-15

### Added & Changed — `M0.2.2` Zero-Trust Security, SSO & Perimeter Hardening
- **Zero-Trust Ingress & OIDC Authentication:** Wired Caddy (`deploy/Caddyfile`) + `oauth2-proxy` reverse-proxy authentication in `deploy/docker-compose.prod.yml` stripping direct backend port exposure (`#6`, `#33`), added `pydantic` production env preflight (`scripts/validate_env.py`) and gated OIDC configurations for Superset, Frappe, and EduAI (`#7`, `#34`).
- **BI & EduAI Guardrails:** Enforced `sqlglot` AST SQL validation (`eduai_engine.py`), dynamic `manifest.json` `L1_Public`/`L2_Internal` parity between Superset BI snapshots and EduAI (`#4`, `#5`, `#19`, `#31`, `#32`), and SHA-256 hash-chained `ai_query_audit.jsonl` rotation (`#37`).
- **Least-Privilege Storage, DB TLS & Compliance Auditing:** Added scoped MinIO IAM service accounts (`bronze-writer`, `gold-reader`, `backup-writer`), Docker `_FILE` secrets, PostgreSQL/PgBouncer TLS & SCRAM `userlist.txt` helpers (`#20`, `#35`), and automated quarterly FERPA / `pg_roles` / `pgaudit` / Sandbox compliance audit reports (`scripts/compliance_audit_report.py`, `#21`, `#36`).

## [0.2.0-rc.1] — 2026-12-15

### Added & Changed — `M0.2.1` Unified Transportable Docker Runtime
- **Containerized Stack & Images:** Built non-root `deploy/Dockerfile` (Dagster webserver/daemon + EduAI) and `deploy/superset.Dockerfile` (pre-baked `duckdb` + `duckdb-engine`) (`#1`, `#2`, `#25`, `#26`, `#30`).
- **Unified Compose & Process Lifecycle:** Created `deploy/docker-compose.prod.yml` on shared `eduoss_internal` network with pinned SHA256 container digests, healthchecks, `:ro` BI mounts, unified `make prod-up` / `make stop` / `make down` / `make reset` (`scripts/stop_stack.py`), `make live-e2e` stage verification (`scripts/verify_stage_e2e.py`), and Trivy / `pip-audit` CI gates (`#3`, `#17`, `#18`, `#24`, `#27`, `#28`, `#30`).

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
  - Production Frappe Helpdesk (`:8089`) with 4-Tier SLAs, 5 Ticket Types, 4 HTML-rendered KB articles, role-scoped `EduOSS Hub`, `EduOSS Triage Board` Kanban, `EduOSS PM Dashboard`, and 12-week Slate CRM Scrumban roadmap.
- **Phase 6 — Statutory Reporting, Accreditation & SEM (`06-federal-reporting-accreditation-plan/`):**
  - IPEDS EF/GR + `EF1` key-value DCS upload mart, NCES ACTS cohort extract, Common Data Set B/C mart, State SLDS `.psv` + 10-rule edit checks, NSC StudentTracker 3.0 `H1`/`D1`/`T1` exchange, 5-year SEM cohort-survival/NTR forecast, and Evidence-as-Code.
- **Phase 7, Quickstart & OSS Community (`07-executive-strategy-and-tco/`, `docs/`, `scripts/`):**
  - 3-Year Modernization Memo, 5-Year TCO Model (`59.6%` savings), 15-point HECVAT 4 rubric, 8-FTE RACI, `make quickstart` / `make quickstart-full`, VS Code pure-OSS workbench, GitHub Actions CI, and Apache-2.0 `LICENSE` + `NOTICE`.
