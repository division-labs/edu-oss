# `edu-oss` Roadmap (`v0.1.0` to `v0.6.0` GA)

This roadmap tracks the evolution of `edu-oss` from its `v0.1.0` single-workstation reference implementation ("University in a Box") through `v0.2.0` (Production & Campus Migration Package), `v0.3.0` (Turnkey Portal & Remote Pilot Box), `v0.4.0` (Governance, Calendar, ML & Knowledge Base Hardening), `v0.5.0` (Enterprise Security, Multi-User Workspaces, Dual Enterprise IaC, Validation Ledger, IT Sign-Off Packet & Platform Certification), and `v0.6.0` GA (Contract-Driven Ingestion, Composable RBAC, Browser-Native Day-2 Operations, Statutory Retention, Strategic Higher-Ed Analytics, Full MLflow 3.x & Rigorous ML Workbench).

> **Companion Documents:** [`README.md`](./README.md) · [`CHANGELOG.md`](./CHANGELOG.md) · [`01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md`](./01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md) · [`deploy/Caddyfile`](./deploy/Caddyfile)

---

## Release Overview

| Version | Focus | Status |
| :--- | :--- | :--- |
| `v0.1.0` | 7-phase synthetic reference stack (`phase-1-oltp-olap` through `phase-7-executive-capstone`), dbt Core Medallion warehouse, Dagster OSS, OpenMetadata independent Sensitivity (`L1`–`L4`) and FERPA (`T1`–`T4`) tags, Superset Certified BI, local EduAI, Frappe Helpdesk ITSM, IPEDS/ACTS/SLDS/NSC/SEM, and `edu-oss-playbook.pdf` | Released ([`v0.1.0`](https://github.com/division-labs/edu-oss/releases/tag/v0.1.0)) |
| `v0.2.0` | Production & Campus Migration Package: unified Docker runtime, zero-trust OIDC/TLS ingress, incremental campus SIS/API connectors, automated encrypted backups & restore drills, `make doctor` preflight, and shadow parallel-run reconciliation | Released ([`v0.2.0`](https://github.com/division-labs/edu-oss/releases/tag/v0.2.0)) |
| `v0.3.0` | Turnkey Portal & Remote Pilot Box: multi-arch GHCR images, embedded Dex demo OIDC (`--profile demo-auth`), unified EduOSS Platform Portal (`/`), 4-role perimeter, dual Tabularis, optional VSCodium IDE, subdomain Caddy option, and `cloud-init.yaml` VM provisioner | Released ([`v0.3.0`](https://github.com/division-labs/edu-oss/releases/tag/v0.3.0)) |
| `v0.4.0` | Governance, Calendar, ML & Knowledge Base Hardening: `uv.lock` + Arrow zero-copy, declarative JSON provisioning, Playwright E2E, OpenMetadata `1.5.10` showcase + `dim_column_governance`, Editable WYSIWYG Cookbook, 4-mode Integrated Planning Calendar + R2T4/NACUBO finance, `--profile ml` MLflow + `XGBoost`/`TreeSHAP`/Pell fairness in VSCodium, single-screen card Portal, EduAI 3-layer Decider, Superset Tab 3/4/5 charts, and OCI SBOMs + `THIRD_PARTY_NOTICES.md` | Released ([`v0.4.0`](https://github.com/division-labs/edu-oss/releases/tag/v0.4.0)) |
| `v0.5.0` | Enterprise Security, Multi-Office Workspaces, Backup/Rollback Continuity, Policy-Driven Analyst Access, Audited Cookbook & Diamond Validation (`M0.5.1`–`M0.5.3`): Native OIDC SSO + MFA enforcement & Redis session revocation, `eduoss_data_internal` zero-egress + CIS/NIST container hardening, `_FILE`/Vault/KMS secret parity & `/metrics`, full-volume WORM + WAL PITR + atomic rollback, per-user Workspace Broker + office spaces, OpenTofu/Ansible CIS & `k3s`/Helm IaC, `AnalystAccessPolicy` read-only `eduoss_duckdb_analyst`, SQLite WAL Cookbook locks/audit/self-hosted Mermaid/per-cycle SOP → Kanban execution, `make verify SUITE=diamond` + `make security REDTEAM=1`, and HECVAT/NIST/FERPA/GLBA IT sign-off packet | Released ([`v0.5.0`](https://github.com/division-labs/edu-oss/releases/tag/v0.5.0)) (ongoing cross-OS & campus certification tracked in `#246`–`#248`) |
| `v0.6.0` | Architectural Modularity, Contract-Driven Ingestion, Composable RBAC, Browser-Native Day-2 Ops, Statutory Retention, Strategic Intelligence & Full MLflow 3.x (`M0.6.1`–`M0.6.3`): Bronze contract registry & `postgres_ods` default target, Pydantic v2 contracts & dynamic `N`-sensitivity / `M`-privacy `ClassificationTaxonomy`, composable `authz-pdp` + `/settings/`, `/projects/` Epics/Gantt/SOP Cycles/Work Reports, Frappe Helpdesk KB + 7-day/365-day statutory retention & NIST SP 800-88 destruction certificates, isolated `modules/public-collector/` L1 enrichment, EDUCAUSE/SCUP strategic Gold marts & automated Program Review PDFs, full MLflow 3.x (GenAI tracing, Prompt Registry, LLM evals, PSI drift, `@champion` OpenMetadata sync), Pandera + Lifelines + Statsmodels + `dice-ml` ML workbench, and VSCodium Algorithm Playground | Released ([`v0.6.0`](https://github.com/division-labs/edu-oss/releases/tag/v0.6.0)) |

---

## Guiding Design Principles & Non-Breaking Release Rules for `v0.2.0`

1. **Canonical Short-Lived Branching (`main` Always Runnable):**
   - Develop every issue on a short-lived branch (`feat/<id>-<slug>` or `fix/<id>-<slug>`) off `main`, open a PR with `Closes #<id>`, pass required CI (`lint-and-test`), and squash-merge (`delete_branch_on_merge = true`).
   - Do **not** accumulate `v0.2.0` work in a long-lived feature branch; `v0.1.0` remains immutably pinned at tag `v0.1.0` (with `release/v0.1` branched from `v0.1.0` only if an isolated `v0.1.1` hotfix is ever needed).
   - Tag milestone pre-releases (`v0.2.0-rc.1`..`v0.2.0-rc.5`, `--prerelease`) on `main` without displacing `v0.1.0` as `Latest` until `M0.2.5` completes.
2. **Non-Breaking Invariants Between Point Releases:**
   - **Default Playground Preserved:** Keep `EDUOSS_ENV=dev` and `SOURCE_MODE=synthetic` as defaults in `.env.example` so `make quickstart` / `make quickstart FULL=1` remain working on every commit.
   - **Host-Mode URLs Preserved (`M0.2.1-03`):** Python modules retain `http://127.0.0.1:...` defaults; Docker service DNS names are injected strictly via `deploy/docker-compose.prod.yml` environment overrides.
   - **Phase Compose Ports Preserved (`M0.2.2-03`):** Port removal behind Caddy + `oauth2-proxy` applies solely to `deploy/docker-compose.prod.yml`, leaving `01`–`05` Compose overlays untouched.
   - **Gated Production Enforcement & Drivers (`M0.2.2-04`, `M0.2.3-05`, `M0.2.4-03`):** Secret validation, OIDC auth, and demo-seed skipping activate only when `EDUOSS_ENV=production`; Oracle/MSSQL/SFTP drivers stay isolated in `[project.optional-dependencies] campus`.
3. **Synergy-First OSS Footprint:** Reuse packages already in the stack (`dlt`, `sqlglot`, `pydantic`, `MinIO`, `Dagster`, `Frappe Helpdesk`) and introduce only **three** high-leverage open-source additions:
   - **`caddy` + `oauth2-proxy`** (Apache-2.0 / MIT) — zero-trust TLS ingress and verified IdP header auth configured in [`deploy/Caddyfile`](./deploy/Caddyfile)
   - **`offen/docker-volume-backup`** (MPL-2.0) — lightweight sidecar pausing stateful Compose containers and pushing GPG-encrypted, rotated volume archives to MinIO (`lakehouse-backups`)
   - **`dbt-labs/dbt-audit-helper`** (Apache-2.0) — pure Jinja/SQL dbt package for row- and column-level parallel-run reconciliation
4. **Downstream Architectural Boundary, Configurable ODS Mirror & Anti-Corruption Layer (`M0.2.3`):**
   - `edu-oss` is strictly the **downstream analytical, governance, BI, and statutory-reporting platform (Server 2)**; it never replaces campus Systems of Record (Ellucian Banner, Ellucian Colleague, PeopleSoft Campus Solutions, Jenzabar One/EX, Workday Student, Canvas, Slate, or PowerFAIDS). Local Server 1 PostgreSQL (`load_synthetic_sis.py`) is used only in `SOURCE_MODE=synthetic`.
   - **Configurable Landing Target (`INGESTION_TARGET=lakehouse|postgres_ods`):**
     - `lakehouse` *(default)*: `dlt` lands raw vendor schemas (`raw_<erp>.*`, `raw_external.*`) directly into Server 2 DuckDB/MinIO with lowest overhead.
     - `postgres_ods` *(optional)*: `dlt` writes upstream extracts first into an IR-scoped Server 1 PostgreSQL Operational Data Store (ODS) mirror before syncing incrementally (`_dlt_load_id`) to Server 2 DuckDB/MinIO — providing vendor-outage read continuity, ACID merges, PgBouncer row lookups, and PostgreSQL RLS (strictly read-only continuity with zero ERP write-back, under Joint Custody with Central IT/CISO per [`Org-Chart-and-Central-IT-RACI.md`](./07-executive-strategy-and-tco/Org-Chart-and-Central-IT-RACI.md), using sequential `CAMPUS_SQL_WORKERS=1`, `EDUOSS_PEAK_BLACKOUT_WINDOWS` deferral, server-side `ods_audit.change_history`, and weekly PK soft-delete reconciliation).
   - **Two-Layer Anti-Corruption Layer (ACL) with Variable Upstream Schemas:**
     1. **Raw Vendor Landing (`dlt` → `raw_<erp>.*`):** Upstream `raw_<erp>.*` schemas hold whatever number of tables or API child tables a campus ERP exposes (`N` vendor tables/endpoints, not a fixed count). `sql_database`, `rest_api`, and `filesystem` extract data verbatim with `dlt` `schema_contract` checks and zero vendor mapping logic in Python.
     2. **Source-to-Staging SQL Adapters (`dbt` `models/adapters/<erp>/` → `raw_sis`):** Pure-SQL adapter views project arbitrary vendor tables (`SPRIDEN`/`SGBSTDN`/`SFRSTCR`, `PS_STDNT_CAR_TERM`/`PS_ACAD_PROG`, `STUDENT_MASTER`, flattened Ethos EEDM JSON) into the extensible baseline `raw_sis` / `raw_external` staging interface (`models/staging/sources.yml`), while campus crosswalks (`seeds/*.csv`) harmonize local codes so downstream Silver, Gold, and Semantic dbt models require zero rewrite.
   - **Progressive Onboarding (`Tier 1 → Tier 3`):** R2-and-below institutions can go live without seeding using **Tier 1** (core calendar, code crosswalks including `seed_fte_rules` & `seed_act_sat_concordance`, and student/enrollment entities for Census, Headcount/SCH, FTE reconciliation, State SLDS, and IPEDS EF) before enabling **Tier 2** (Completions, Transfer, Faculty/HR, Cohorts/Holds/Advisors) and **Tier 3** (Financial Aid/Bursar NTR, Pre-College Testing, Space, Housing, Advancement/Outcomes, Admissions CRM, Canvas LMS, NSC).
   - **ERP Validation Boundary:** Ellucian Ethos EEDM schemas (`v1`–`v17`) are verified against `ellucian-developer/integration-sdk-java-objects`; Banner 9 (`TBBDETC`/`TBRACCD`, `SSRMEET`, `SLBRDEF`) and PeopleSoft CS 9.2 (`PS_ITEM_TYPE_TBL`, `PS_CLASS_MTG_PAT`, `PS_FACILITY_TBL`) alignments are verified against public university SQL/PeopleBooks documentation and mocked SQLite/HTTP → `dbt run` suites, with live campus sandbox validation remaining part of pilot cutover (`M0.2.5`).

---

## Mandatory Per-Stage Live E2E Testing & Injection Gate (`make live-e2e`)

Before tagging any milestone pre-release or cutting a release, run `make verify` ([`scripts/verify_live_seams.py`](./scripts/verify_live_seams.py)), `make verify SUITE=diamond`, and `make security REDTEAM=1` against the **live running stack** to prove end-to-end integration:

| Stage | Live Data / Pipeline Injection | Live Frappe Ticket Injection | Live Superset Visualization / Query | Live EduAI Validation Submission |
| :--- | :--- | :--- | :--- | :--- |
| **`M0.2.1`** | Insert synthetic registration delta in Postgres, trigger containerized Dagster ELT (`:3000`), verify OpenSearch index persists across restart | Trigger synthetic `quarantine_*` / sensor event and verify a new `HD Ticket` lands on `EduOSS Triage Board` | Verify `bi_duckdb_snapshot` updates `university_lakehouse_bi.duckdb` (`:ro`) and refreshes KPI totals | Submit a live `EduAI` query reflecting the delta + verify `make stop` cleanly stops containers & PIDs |
| **`M0.2.2`** | Confirm `university_lakehouse_bi.duckdb` + `eduai_engine.py` exclude `L3`/`L4` models; confirm `EDUOSS_ENV=production` rejects placeholder secrets | Click **Submit for verification** in EduAI behind Caddy + `oauth2-proxy` and verify steward ticket creation | Open the escalated `[Sandbox]` Saved Query in **Superset SQL Lab** and save/render a chart slice over `L1`/`L2` data | Submit (a) valid `dean_eng_user` query (`sqlglot` AST pass), (b) CTE injection block, and (c) `L4_Restricted` prompt logged in `ai_query_audit.jsonl` |
| **`M0.2.3`** | Run `SOURCE_MODE=campus` incremental extract + trigger `academic_calendar_milestone_sensor` `RunRequest` into `'census'` & `dbt build` | Inject missing-column drift fixture to trigger Bronze contract gate + steward triage ticket in Frappe | Create/refresh a **new Superset chart** reflecting the incremental batch and sync to OpenMetadata lineage | Query the new incremental cohort in **EduAI** and escalate **Submit for verification** to `University_Registrar` |
| **`M0.2.4`** | Insert fresh Postgres rows, run `offen/docker-volume-backup` → MinIO `lakehouse-backups`, and execute `scripts/restore_drill.sh` | Create a live Frappe ticket (`DR-TEST`) before backup, restore to temp volumes, and confirm survival; confirm `production` skips demo tickets | Confirm Superset dashboards, charts & 5 SQL Lab queries survive restore via `make verify SUITE=smoke` | Confirm EduAI `ai_query_audit.jsonl`, `/healthz`, and `Submit for verification` work post-restore |
| **`M0.2.5`** | Run `dbt-labs/dbt-audit-helper` (`compare_census_totals`) against legacy ODS vs. Gold (`0` variance) + `scripts/migrate_v0.1_to_v0.2.sh` | Open and resolve a Frappe **Steward Sign-Off** ticket across `Open → In Progress → QA → Closed` on Kanban | Promote a **new certified visualization** (Parallel-Run Reconciliation chart) from `Sandbox` → `Institutionally Certified` | Run final `EduAI` control-total check and submit certification ticket to `IR_Director` |

---

## Dependency Graph

```text
M0.2.1 (Docker Runtime) ──► M0.2.2 (Zero-Trust, OIDC & BI Filter) ──► M0.2.4 (Backups, DR & Prod Bootstrap)
        │                                                                      │
        └──────────────────► M0.2.3 (Real Campus dlt Connectors) ──► M0.2.5 (Parallel Cutover & make doctor) ──► M0.3.0 (Remote Demo & Pilot Box)
```

### Issue Dependency & Safe Parallelism Map

GitHub native **Blocked by / Blocking** links are wired directly on the issues below. Contributors should pick from **Ready Now** and avoid blocked issues until their prerequisites merge:

| Track | Ready Now (Safe Parallel Work) | Blocked / Sequenced (Wait for Prerequisites) |
| :--- | :--- | :--- |
| **Good First Issues (`M0.2.4`)** | [#49](https://github.com/division-labs/edu-oss/issues/49), [#50](https://github.com/division-labs/edu-oss/issues/50), [#51](https://github.com/division-labs/edu-oss/issues/51), [#52](https://github.com/division-labs/edu-oss/issues/52), [#53](https://github.com/division-labs/edu-oss/issues/53) (OpenMetadata), [#54](https://github.com/division-labs/edu-oss/issues/54), [#55](https://github.com/division-labs/edu-oss/issues/55) *(coordinate `chart_specs` / `position_json`)*, [#56](https://github.com/division-labs/edu-oss/issues/56) (dbt YAML), [#58](https://github.com/division-labs/edu-oss/issues/58) (docs) | [#57](https://github.com/division-labs/edu-oss/issues/57) ← blocked by [#11](https://github.com/division-labs/edu-oss/issues/11) (`#11` rewrites `academic_calendar_milestone_sensor` in `definitions.py`) |
| **`M0.2.3` Connectors** | [#9](https://github.com/division-labs/edu-oss/issues/9) (`sql_database` + Banner/PS/Jenzabar adapters), [#10](https://github.com/division-labs/edu-oss/issues/10) (`rest_api`/`filesystem`), [#59](https://github.com/division-labs/edu-oss/issues/59) (Ethos EEDM) *(all unblocked by [#8](https://github.com/division-labs/edu-oss/issues/8))* | [#11](https://github.com/division-labs/edu-oss/issues/11) ← blocked by [#9](https://github.com/division-labs/edu-oss/issues/9), [#10](https://github.com/division-labs/edu-oss/issues/10), [#59](https://github.com/division-labs/edu-oss/issues/59)<br/>[#22](https://github.com/division-labs/edu-oss/issues/22) ← blocked by [#9](https://github.com/division-labs/edu-oss/issues/9), [#10](https://github.com/division-labs/edu-oss/issues/10), [#59](https://github.com/division-labs/edu-oss/issues/59), [#11](https://github.com/division-labs/edu-oss/issues/11) |
| **`M0.2.4` Ops & Remote** | [#12](https://github.com/division-labs/edu-oss/issues/12) (encrypted backups), [#14](https://github.com/division-labs/edu-oss/issues/14) (prod-safe bootstrap), [#61](https://github.com/division-labs/edu-oss/issues/61) (EduAI FIFO queue), [#62](https://github.com/division-labs/edu-oss/issues/62) (VDI/`Remote - SSH` VS Code SQL) | [#13](https://github.com/division-labs/edu-oss/issues/13) ← blocked by [#12](https://github.com/division-labs/edu-oss/issues/12)<br/>[#63](https://github.com/division-labs/edu-oss/issues/63) ← blocked by [#62](https://github.com/division-labs/edu-oss/issues/62) |
| **`M0.2.5` Cutover** | [#15](https://github.com/division-labs/edu-oss/issues/15) (`dbt-audit-helper`), [#23](https://github.com/division-labs/edu-oss/issues/23) (`v0.1`→`v0.2` migration script), [#90](https://github.com/division-labs/edu-oss/issues/90) (Zensical `deploy/` parity), [#91](https://github.com/division-labs/edu-oss/issues/91) (`make purge-synthetic`), [#93](https://github.com/division-labs/edu-oss/issues/93) (`--scale full` dbt tests) | [#92](https://github.com/division-labs/edu-oss/issues/92) (`make doctor`) ← blocked by [#90](https://github.com/division-labs/edu-oss/issues/90), [#91](https://github.com/division-labs/edu-oss/issues/91)<br/>[#16](https://github.com/division-labs/edu-oss/issues/16) (`MIGRATION-V0.2.md` & `v0.2.0` release) ← blocked by [#11](https://github.com/division-labs/edu-oss/issues/11), [#13](https://github.com/division-labs/edu-oss/issues/13), [#14](https://github.com/division-labs/edu-oss/issues/14), [#15](https://github.com/division-labs/edu-oss/issues/15), [#23](https://github.com/division-labs/edu-oss/issues/23), [#90](https://github.com/division-labs/edu-oss/issues/90), [#91](https://github.com/division-labs/edu-oss/issues/91), [#92](https://github.com/division-labs/edu-oss/issues/92), [#93](https://github.com/division-labs/edu-oss/issues/93) |
| **`M0.3.0` Remote Demo** | — | [#94](https://github.com/division-labs/edu-oss/issues/94) (GHCR images) ← blocked by [#90](https://github.com/division-labs/edu-oss/issues/90)<br/>[#95](https://github.com/division-labs/edu-oss/issues/95) (Dex `--profile demo-auth`) ← blocked by [#91](https://github.com/division-labs/edu-oss/issues/91)<br/>[#96](https://github.com/division-labs/edu-oss/issues/96) (Portal `/` & subdomains) ← blocked by [#90](https://github.com/division-labs/edu-oss/issues/90), [#95](https://github.com/division-labs/edu-oss/issues/95)<br/>[#97](https://github.com/division-labs/edu-oss/issues/97) (`cloud-init.yaml`) ← blocked by [#92](https://github.com/division-labs/edu-oss/issues/92), [#94](https://github.com/division-labs/edu-oss/issues/94), [#95](https://github.com/division-labs/edu-oss/issues/95), [#96](https://github.com/division-labs/edu-oss/issues/96) |
| **External Security** | — | [#223](https://github.com/division-labs/edu-oss/issues/223) ← awaiting PyPI `pillow > 13.0.0` (`#29` `orjson` resolved in `v0.5.0-rc.3` via `dlt 1.34.0`) |

---

## Milestone `M0.2.1` — Unified Transportable Docker Runtime (`v0.2.0-m1-runtime`)

**Goal:** Every service runs cleanly inside one portable, reproducible Docker Compose stack on any Linux/macOS host with persistent volumes, healthchecks, and zero host `.venv` background processes.

### `M0.2.1-01` — Build `deploy/Dockerfile` (Python Runtime for Dagster & EduAI) *(Completed — [#1](https://github.com/division-labs/edu-oss/issues/1))*
- **Labels:** `milestone:v0.2`, `area:docker`, `priority:P1`, `enhancement`
- **Scope:** Packaged Python 3.12, `uv`, [`pyproject.toml`](./pyproject.toml) extras, `dbt-duckdb`, pre-parsed dbt `manifest.json`, `.dockerignore`, and repository code into [`deploy/Dockerfile`](./deploy/Dockerfile) + [`deploy/entrypoint.sh`](./deploy/entrypoint.sh) (`dagster-webserver`, `dagster-daemon`, `eduai` with `IR_AI_HOST` binding).
- **Acceptance Criteria:**
  - `docker compose` runs `dagster-webserver` (`:3000`), `dagster-daemon` (executing `daily_overnight_elt_schedule` and sensors automatically), and [`04-bi-and-analytics/ai_assistant/web_app.py`](./04-bi-and-analytics/ai_assistant/web_app.py) (`:8502`) without host Python setup.

### `M0.2.1-02` — Bake `deploy/superset.Dockerfile` (`duckdb-engine`) *(Completed — [#2](https://github.com/division-labs/edu-oss/issues/2))*
- **Labels:** `milestone:v0.2`, `area:docker`, `priority:P1`, `enhancement`
- **Scope:** Added [`deploy/superset.Dockerfile`](./deploy/superset.Dockerfile) (`FROM apache/superset:4.1.1` with pinned `duckdb==1.5.6` and `duckdb-engine==0.17.0`) and updated [`scripts/quickstart.sh`](./scripts/quickstart.sh) to skip runtime `pip install` when `duckdb_engine` is pre-installed.
- **Acceptance Criteria:**
  - Superset boots reproducibly (including in air-gapped environments) with zero runtime `pip` calls.

### `M0.2.1-03` — Create Unified `deploy/docker-compose.prod.yml` & Shared Network *(Completed — [#3](https://github.com/division-labs/edu-oss/issues/3))*
- **Labels:** `milestone:v0.2`, `area:docker`, `priority:P1`, `enhancement`
- **Scope:**
  - Created [`deploy/docker-compose.prod.yml`](./deploy/docker-compose.prod.yml) unifying all services onto one `eduoss_internal` bridge network with service DNS env overrides (`OPENMETADATA_HOST`, `SUPERSET_URL`, `FRAPPE_URL`, `MINIO_ENDPOINT`), `:rw` `/app/data` on `dagster-*`, `:ro` `/app/data` on `superset` and `eduai`, persistent `om_search_data` for OpenSearch, container healthchecks, log rotation (`50m` × `5`), and optional `--profile gpu` Ollama service.
- **Acceptance Criteria:**
  - `docker compose -f deploy/docker-compose.prod.yml config` validates cleanly and containerized services pass healthchecks.

### `M0.2.1-04` — Unified Process Lifecycle & Clean Teardown (`make stop` / `make down` / `make reset`) *(Completed — [#17](https://github.com/division-labs/edu-oss/issues/17))*
- **Labels:** `milestone:v0.2`, `area:docker`, `priority:P1`, `enhancement`
- **Scope:**
  - Process-group PID tracking (`logs/dagster.pid`, `logs/eduai.pid`) in [`scripts/quickstart.sh`](./scripts/quickstart.sh), `SIGINT`/`SIGTERM` graceful shutdown + `/healthz` in [`04-bi-and-analytics/ai_assistant/web_app.py`](./04-bi-and-analytics/ai_assistant/web_app.py), unified [`scripts/stop_stack.py`](./scripts/stop_stack.py) + `make prod-up` / `make stop` / `make down` / `make reset` managing both local phase Compose stacks and `deploy/docker-compose.prod.yml`, and documented exit/reset flows in [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) & [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md).
- **Acceptance Criteria:**
  - `make stop` cleanly terminates host/containerized Dagster & EduAI with zero orphaned children; `make down` preserves volumes; `make reset` performs a clean factory reset.

### `M0.2.1-05` — Container Image Pinning, Supply-Chain Scanning & Compose CI Gate *(Completed — [#18](https://github.com/division-labs/edu-oss/issues/18))*
- **Labels:** `milestone:v0.2`, `area:docker`, `priority:P1`, `enhancement`
- **Scope:**
  - Pinned mutable container references in [`deploy/docker-compose.prod.yml`](./deploy/docker-compose.prod.yml) (`frappe/helpdesk`, `chainguard/minio`, `edoburu/pgbouncer`) to immutable SHA256 digests and added `test_prod_compose_has_no_mutable_main_or_latest_tags` in [`04-bi-and-analytics/tests/test_bi_semantic_guardrails.py`](./04-bi-and-analytics/tests/test_bi_semantic_guardrails.py).
  - Aligned [`.github/workflows/dbt_ci.yml`](./.github/workflows/dbt_ci.yml) Postgres credentials with `.env.example`, applied `rls_policies.sql` and ran the full `pytest` suite (including `test_rls_isolation.py`), added `docker compose config --quiet` checks across all Compose manifests, and added `pip-audit` + Trivy `config` scanning.
- **Acceptance Criteria:**
  - Zero `:main` or `:latest` mutable tags in production Compose manifests; CI gates Python/SQL/RLS/Compose config/CVEs on every PR.

---

## Milestone `M0.2.2` — Zero-Trust Security, SSO & Perimeter Hardening (`v0.2.0-m2-security`)

**Goal:** Lock down all ports, credentials, OIDC authentication, SQL AST guardrails, and the DuckDB BI export boundary before real student data enters the platform.

### `M0.2.2-01` — Enforce `L1_Public` / `L2_Internal` Filtering in BI DuckDB Snapshot *(Completed — [#4](https://github.com/division-labs/edu-oss/issues/4))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P1`, `bug`
- **Scope:** Updated `build_bi_duckdb_snapshot()` in [`04-bi-and-analytics/superset/bootstrap_superset.py`](./04-bi-and-analytics/superset/bootstrap_superset.py) to filter exported `main_gold` / `main_semantic` tables strictly via `manifest.json` (and YAML fallback) where `meta.sensitivity_level in ("L1_Public", "L2_Internal")` and atomically replace `university_lakehouse_bi.duckdb` so `L4_Restricted` tables (`mart_acts_cohort_extract`, `fct_survey_frame`, `fct_survey_responses`) never enter the BI snapshot.
- **Acceptance Criteria:**
  - Automated `pytest` check (`test_bi_duckdb_snapshot_excludes_restricted_models`) verifies `university_lakehouse_bi.duckdb` contains zero `L3_Confidential` or `L4_Restricted` tables.

### `M0.2.2-02` — Replace Regex-Only SQL Guardrails with `sqlglot` AST Validation *(Completed — [#5](https://github.com/division-labs/edu-oss/issues/5))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P1`, `enhancement`
- **Scope:** Upgrade `validate_role_scoped_sql()` in [`04-bi-and-analytics/ai_assistant/eduai_engine.py`](./04-bi-and-analytics/ai_assistant/eduai_engine.py) using `sqlglot` (already installed via `dbt-core` / `sqlfluff`, DuckDB dialect) to enforce single-statement read-only `SELECT` ASTs and exact allowlisted `Table` nodes instead of relying solely on regex patterns.
- **Acceptance Criteria:**
  - Guardrail tests reject CTE aliasing tricks, multi-statement injection, DDL/DML, and non-allowlisted schemas/tables.

### `M0.2.2-03` — Wire `caddy` + `oauth2-proxy` Zero-Trust Ingress *(Completed — [#6](https://github.com/division-labs/edu-oss/issues/6))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P1`, `enhancement`
- **Scope:**
  - Promote the Caddy reverse-proxy config to [`deploy/Caddyfile`](./deploy/Caddyfile) paired with `oauth2-proxy` in `deploy/docker-compose.prod.yml`, exposing **only `:443` (and `:80` → `:443` redirect)** externally and removing direct host port exposures (`:3000`, `:8088`, `:8089`, `:8502`, `:8585`, `:9000/:9001`).
  - Map verified campus IdP groups to `X-Auth-Request-Role` → `X-Eduoss-Role` for EduAI and `forward_auth` for Dagster.
- **Acceptance Criteria:**
  - Direct unauthenticated requests fail; client-spoofed `X-Eduoss-Role` headers are stripped at ingress.

### `M0.2.2-04` — Native OIDC Configuration & Production Env Preflight (`pydantic`) *(Completed — [#7](https://github.com/division-labs/edu-oss/issues/7))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P2`, `enhancement`
- **Scope:**
  - Add OIDC config templates (`AUTH_TYPE = AUTH_OAUTH`) in [`04-bi-and-analytics/superset/superset_config.py`](./04-bi-and-analytics/superset/superset_config.py), OpenMetadata, and Frappe Helpdesk, gated by `EDUOSS_ENV=production`.
  - Add `scripts/validate_env.py` using `pydantic` (already installed) to fail container startup in `production` mode if any `change_me_*`, `admin`/`admin`, or default secret keys remain.
- **Acceptance Criteria:**
  - `EDUOSS_ENV=production` refuses to boot with `.env.example` placeholder secrets.

### `M0.2.2-05` — Dynamic `manifest.json` `L1_Public` / `L2_Internal` Parity in EduAI *(Completed — [#19](https://github.com/division-labs/edu-oss/issues/19))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P1`, `enhancement`
- **Scope:**
  - Replace hardcoded `ROLE_ALLOWED_TABLES` in [`04-bi-and-analytics/ai_assistant/eduai_engine.py`](./04-bi-and-analytics/ai_assistant/eduai_engine.py) with dynamic `manifest.json` / schema YAML filtering (`meta.sensitivity_level in ("L1_Public", "L2_Internal")`) matching `bootstrap_superset.py` ([#4](https://github.com/division-labs/edu-oss/issues/4)), plus log rotation/retention for `ai_query_audit.jsonl`.
- **Acceptance Criteria:**
  - Adding `L3_Confidential` or `L4_Restricted` metadata to any dbt model automatically excludes it from both Superset BI snapshots and EduAI without editing Python dicts.

### `M0.2.2-06` — Scoped MinIO IAM Service Accounts, Docker `_FILE` Secrets & DB TLS *(Completed — [#20](https://github.com/division-labs/edu-oss/issues/20))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P2`, `enhancement`
- **Scope:**
  - Replace shared `minioadmin` root usage in `dlt`, export, and backup jobs with scoped MinIO service accounts (`bronze-writer`, `gold-reader`, `backup-writer`), support Docker `_FILE` secret mounts, and enforce Postgres/PgBouncer internal TLS (`sslmode=require`) + hardened `userlist.txt`.
- **Acceptance Criteria:**
  - Pipeline jobs operate with least-privilege bucket policies and zero root S3 credentials.

### `M0.2.2-07` — Automated Quarterly FERPA, `pgaudit` & Sandbox Compliance Audit Report *(Completed — [#21](https://github.com/division-labs/edu-oss/issues/21))*
- **Labels:** `milestone:v0.2`, `area:security-sso`, `priority:P2`, `enhancement`
- **Scope:**
  - Implement `scripts/compliance_audit_report.py` (CLI + quarterly Dagster asset) summarizing PostgreSQL `pg_roles` privileges, `pgaudit` DDL/role activity, 90-day stale Superset Sandboxes, and blocked EduAI PII attempts per [`03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md`](./03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md).
- **Acceptance Criteria:**
  - Produces a timestamped Markdown/JSON compliance artifact for CISO & General Counsel review.

---

## Milestone `M0.2.3` — Real-Source Campus Connectors & Onboarding Kit (`v0.2.0-m3-connectors`)

**Goal:** Swap mock extractors and synthetic crosswalks for incremental, contract-validated R2-and-below campus ERP/API/SFTP pipelines + dbt SQL Anti-Corruption adapters without breaking synthetic CI mode.

### `M0.2.3-01` — Introduce `SOURCE_MODE`, `SOURCE_ERP`, `INGESTION_TARGET`, & `INGESTION_TIER` Router *(Completed — [#8](https://github.com/division-labs/edu-oss/issues/8))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `priority:P1`, `enhancement`
- **Scope:** Refactor `sis_and_external_bronze` in [`02-elt-and-orchestration/orchestration/definitions.py`](./02-elt-and-orchestration/orchestration/definitions.py) to route between `synthetic` ([`dlt_sis_bronze.py`](./02-elt-and-orchestration/ingestion/dlt_sis_bronze.py) / [`dlt_external_sources.py`](./02-elt-and-orchestration/ingestion/dlt_external_sources.py)) and pluggable `campus` extractors (`SOURCE_ERP=banner|ethos|peoplesoft|jenzabar|csv`, `INGESTION_TARGET=lakehouse|postgres_ods`, `INGESTION_TIER=1|2|3`) under `02-elt-and-orchestration/ingestion/connectors/`.
- **Acceptance Criteria:**
  - `SOURCE_MODE=synthetic` preserves existing CI behavior; `SOURCE_MODE=campus` invokes configured production connectors, lands either directly to Server 2 (`lakehouse`) or via the IR Postgres ODS mirror (`postgres_ods`), and selects the matching dbt `source_erp` adapter.

### `M0.2.3-02` — Incremental `dlt` `sql_database` Connectors & dbt SQL ERP Adapters (`Banner`, `PeopleSoft`, `Jenzabar`) *(Completed — [#9](https://github.com/division-labs/edu-oss/issues/9))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `priority:P1`, `enhancement`
- **Scope:**
  - Implement incremental watermark (`ACTIVITY_DATE`, `LASTUPDDTTM`/`EFFDT`, `USER_DTTM`) `dlt` `sql_database` connectors landing whatever raw vendor tables a campus exposes into `raw_banner.*`, `raw_peoplesoft.*`, and `raw_jenzabar.*` using explicit `table_names`/`included_columns` (`oracledb`, `pymssql`, `psycopg2`).
  - Add pure-SQL dbt Anti-Corruption adapter views (`models/adapters/banner/`, `models/adapters/peoplesoft/`, `models/adapters/jenzabar/`) projecting vendor schemas into the baseline `raw_sis` staging interface.
- **Acceptance Criteria:**
  - Incremental runs extract only changed rows after initial backfill (`write_disposition="merge"` on natural keys), and dbt adapters translate vendor schemas into `stg_sis__*.sql` with zero downstream Gold rewrites.

### `M0.2.3-03` — Declarative `dlt` `rest_api` & `filesystem` External Connectors *(Completed — [#10](https://github.com/division-labs/edu-oss/issues/10))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `priority:P2`, `enhancement`
- **Scope:** Implement `dlt` `rest_api` pipelines for **Canvas LMS REST v1 / DAP Query API** and **Technolutions Slate Query Web Service** (plus a **Workday Student RaaS / Populi CSV** template), alongside `dlt` `filesystem` (SFTP/MinIO) pipelines for **NSC StudentTracker 3.0** and **PowerFAIDS / COD** flat files.
- **Acceptance Criteria:**
  - Dry-run fixture tests pass against recorded JSON/CSV payloads matching production Canvas, Slate, and NSC schemas.

### `M0.2.3-04` — Bronze Contract Gate, Progressive Tier 1–3 Onboarding Kit & Calendar Sensor Trigger *(Completed — [#11](https://github.com/division-labs/edu-oss/issues/11))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `priority:P2`, `enhancement`
- **Scope:**
  - Enforce `dlt` `schema_contract` checks (`data_type: freeze` default) plus a pre-dbt Bronze schema contract gate ([`bronze_contract_gate.py`](./02-elt-and-orchestration/ingestion/bronze_contract_gate.py)) asserting every column referenced by `models/staging/` or `models/adapters/<erp>/` exists with compatible types before `dbt build` runs, paired with a `make init-campus` checklist ([`scripts/init_campus.py`](./scripts/init_campus.py)) for Progressive Tiers (`Tier 1` Census core → `Tier 2` Retention/Completions/Faculty → `Tier 3` NTR/CRM/LMS/NSC), validating all 11 crosswalk & standard seeds (`seed_campuses.csv`, `seed_program_plan_crosswalk.csv`, `seed_tuition_rates.csv`, `seed_charge_codes.csv`, `seed_term_calendar_overrides.csv`, etc.), and setting institution `UNITID`.
  - Wire `academic_calendar_milestone_sensor` in [`02-elt-and-orchestration/orchestration/definitions.py`](./02-elt-and-orchestration/orchestration/definitions.py) to yield idempotent `RunRequest`s on Registrar-governed census/midterm/EOT dates (rather than returning `SkipReason` only).
- **Acceptance Criteria:**
  - Missing upstream columns fail fast with actionable diagnostics before dbt runs; calendar milestone dates trigger snapshot runs automatically.

### `M0.2.3-05` — Optional `[campus]` Python Extras & Mocked Connector Integration Suite *(Completed — [#22](https://github.com/division-labs/edu-oss/issues/22))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `priority:P2`, `enhancement`
- **Scope:**
  - Add `[project.optional-dependencies] campus` (`oracledb`, `pymssql`, `paramiko`) to [`pyproject.toml`](./pyproject.toml) and CI-safe mocked integration tests for all `SOURCE_MODE=campus` connectors (`banner`, `ethos`, `peoplesoft`, `jenzabar`, `csv`, Canvas, Slate, NSC/PowerFAIDS `sftp://`) and dbt SQL adapters without bloating `make quickstart`.
- **Acceptance Criteria:**
  - `pytest` covers `SOURCE_MODE=campus` routing, incremental watermarks, adapter SQL compilation, and SFTP/REST pagination offline in CI.

### `M0.2.3-06` — Shared Ellucian Ethos EEDM REST Connector (`Banner` & `Colleague`) & dbt `adapters/ethos/` Views *(Completed — [#59](https://github.com/division-labs/edu-oss/issues/59))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `priority:P2`, `enhancement`
- **Scope:**
  - Implement a single declarative `dlt` `rest_api` connector for the **Ellucian Ethos Data Model (EEDM)** (`persons`, `academic-periods`, `student-academic-programs`, `courses`, `sections`, `section-registrations`, `student-transcript-grades`, `admission-applications`, `financial-aid-awards`, `academic-credentials`) supporting API-only **Banner** and **Colleague** campuses.
  - Add dbt SQL adapter views under `models/adapters/ethos/` flattening Ethos JSON payloads into the baseline `raw_sis` staging interface (documenting Ethos vs. direct SQL trade-offs for bulk history and FERPA opt-out/custom fields).
- **Acceptance Criteria:**
  - Mocked Ethos EEDM JSON fixture suite extracts into `raw_ethos.*` and compiles cleanly through `models/adapters/ethos/` into `stg_sis__*.sql`.

---

## Milestone `M0.2.4` — Backup, Disaster Recovery & Production Ops (`v0.2.0-m4-ops`)

**Goal:** Close the remaining production readiness checklist item in [`01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md`](./01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md) with automated encrypted backups, verified restore drills, and idempotent production bootstrapping.

### `M0.2.4-01` — Automated Encrypted Backups via `offen/docker-volume-backup` → MinIO *(Completed — [#12](https://github.com/division-labs/edu-oss/issues/12))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `priority:P1`, `enhancement`
- **Scope:** Add `offen/docker-volume-backup` (`~25 MB`) to `deploy/docker-compose.prod.yml` with `docker-volume-backup.stop-during-backup=true` labels on stateful volumes (`sis-postgres`, `frappe-mariadb`, `openmetadata-mysql`, `.dagster`), GPG encryption, retention rotation, and S3 upload to a versioned `lakehouse-backups` bucket in MinIO (plus optional off-box S3/SSH target).
- **Acceptance Criteria:**
  - Scheduled backups pause stateful DB containers cleanly, rotate old archives, and upload verifiable GPG-encrypted tarballs to `lakehouse-backups`.

### `M0.2.4-02` — Automated Restore Drill & Smoke Verification (`scripts/restore_drill.sh`) *(Completed — [#13](https://github.com/division-labs/edu-oss/issues/13))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `priority:P2`, `enhancement`
- **Scope:** Script and document a non-destructive restore verification spinning up temporary volumes from the latest MinIO backup archive and running `pg_isready`, `dbt build`, and `make verify SUITE=smoke`.
- **Acceptance Criteria:**
  - Restore drill succeeds end-to-end and logs verified RPO/RTO metrics.

### `M0.2.4-03` — Production-Safe Idempotent Governance & ITSM Bootstrapping *(Completed — [#14](https://github.com/division-labs/edu-oss/issues/14))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `priority:P2`, `enhancement`
- **Scope:** Add `EDUOSS_ENV=production` guards to [`bootstrap_superset.py`](./04-bi-and-analytics/superset/bootstrap_superset.py), [`load_openmetadata_governance.py`](./03-data-governance/scripts/load_openmetadata_governance.py), and [`seed_frappe_helpdesk.py`](./05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py) so synthetic demo tickets and local demo accounts are skipped in production while SLA tiers, ticket types, KB articles, and steward queues remain idempotently provisioned.
- **Acceptance Criteria:**
  - Re-running bootstrap scripts with `EDUOSS_ENV=production` leaves real campus tickets and users untouched.

### `M0.2.4-04` — Bounded FIFO EduAI Request Queue & Async Job Polling (`web_app.py`) *(Completed — [#61](https://github.com/division-labs/edu-oss/issues/61))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `priority:P2`, `enhancement`
- **Scope:** Replace synchronous blocking Ollama calls in [`web_app.py`](./04-bi-and-analytics/ai_assistant/web_app.py) with an in-process bounded `queue.Queue` (`EDUOSS_AI_QUEUE_MAX`, default `25`) and worker pool (`EDUOSS_AI_MAX_WORKERS`, default `1`)—zero external message broker. `POST /api/ask` returns `202 Accepted` (`{job_id, status, position}`) or `429 Too Many Requests` when full, and `GET /api/jobs/{job_id}` returns role-scoped status (`Queued (#N)...` → `Generating SQL...` → completed rows) with TTL cleanup and graceful shutdown drain.
- **Acceptance Criteria:**
  - Concurrent `POST /api/ask` requests execute in FIFO order without Ollama VRAM saturation, return `429` at queue capacity, and enforce caller role isolation on `GET /api/jobs/{job_id}`.

### `M0.2.4-05` — WhoDB Analyst SQL Portal (`/sql/`), Tabularis Web DBM (`/dba/`) & Non-Superuser RBAC *(Completed — [#62](https://github.com/division-labs/edu-oss/issues/62))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `area:security-sso`, `priority:P2`, `enhancement`, `documentation`
- **Scope:** Add **WhoDB Community** (`clidey/whodb`, Apache-2.0, `:8085` / `/sql*`) for analyst data-grid exploration and **Tabularis Web** (`ghcr.io/tabularisdb/tabularis`, Apache-2.0, `:8978` TLS / `/dba/` under `--profile admin` in prod) for professional DBM/DBA SQL workloads (SQL Notebooks, Visual `EXPLAIN`, DDL generation) across PostgreSQL and `L1`/`L2` `university_lakehouse_bi.duckdb` behind Caddy + `oauth2-proxy` without requiring SSH tunnels. Add per-analyst non-superuser PostgreSQL RBAC (`role_ir_analyst`, curated `ir_analyst` schema, `analyst_rbac_roles.sql`, PgBouncer `AUTH_QUERY`), add `make vscode-setup` (`scripts/setup_vscode_workbench.py`) keeping VS Code focused on dbt/SQLFluff/Ruff/Python + `~/.pgpass`, and document both workflows in [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) and [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md).
- **Acceptance Criteria:**
  - Remote analysts and DBAs query DuckDB BI and RBAC-scoped PostgreSQL from WhoDB (`/sql/` or `:8085`) and Tabularis Web (`/dba/` or `:8978`) concurrently with zero `BYPASSRLS` defaults, zero DuckDB write-lock conflicts, and zero local PII on laptops.

### `M0.2.4-06` — Optional Browser IDE (`--profile ide`) Behind Caddy + `oauth2-proxy` *(Completed — [#63](https://github.com/division-labs/edu-oss/issues/63))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `area:security-sso`, `priority:P2`, `enhancement`
- **Scope:** Add an optional MIT **VSCodium** (`Code - OSS`) browser IDE service (built via `deploy/vscodium.Dockerfile` in `v0.3.0`, superseding `code-server`) under `profiles: ["ide"]` in [`deploy/docker-compose.prod.yml`](./deploy/docker-compose.prod.yml) pre-baked with `dbt`/Jinja, `SQLFluff`, `Ruff`, and `Python` and exposed exclusively at `/ide/*` in [`deploy/Caddyfile`](./deploy/Caddyfile) behind `forward_auth oauth2-proxy:4180` for R2 campuses without VDI/RDS infrastructure.
- **Acceptance Criteria:**
  - `docker compose -f deploy/docker-compose.prod.yml --profile ide config` and `caddy validate` pass; default `prod-up` omits the browser IDE unless `--profile ide` is enabled, and browser analysts authenticate via OIDC without exposing DB ports off-campus.

---

## Milestone `M0.2.5` — Parallel-Run Reconciliation & Campus Cutover (`v0.2.0-m5-cutover`)

**Goal:** Provide institutional proof that `edu-oss` matches legacy ERP/ODS numbers to the penny and student before retiring legacy reports.

### `M0.2.5-01` — Integrate `dbt-labs/dbt-audit-helper` for Shadow Reconciliation *(Completed — [#15](https://github.com/division-labs/edu-oss/issues/15))*
- **Labels:** `milestone:v0.2`, `area:cutover`, `priority:P1`, `enhancement`
- **Scope:** Add `02-elt-and-orchestration/university_analytics/packages.yml` with `dbt-labs/audit_helper` and author shadow comparison analyses/operations (`legacy_ods` vs. `mart_census_control_totals`, `mart_ipeds_retention`, `mart_net_tuition_aid`).
- **Acceptance Criteria:**
  - `dbt deps && dbt run-operation compare_census_totals` outputs row-count and column-level variance reports during the shadow run.

### `M0.2.5-02` — Author `docs/MIGRATION-V0.2.md` & Update Playbook / ADR-001 *(Completed — [#16](https://github.com/division-labs/edu-oss/issues/16))*
- **Labels:** `milestone:v0.2`, `area:cutover`, `priority:P2`, `documentation`
- **Scope:** Publish the step-by-step campus cutover runbook (2–4 week parallel run, Domain Steward glossary sign-off, dashboard promotion `Sandbox` → `Institutionally Certified`, legacy report decommission), complete the production checklist in [`ADR-001-Dual-Server-Lakehouse.md`](./01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md), and release `v0.2.0` in [`CHANGELOG.md`](./CHANGELOG.md).
- **Acceptance Criteria:**
  - Complete migration walkthrough verified end-to-end and linked from [`README.md`](./README.md) and [`docs/edu-oss-playbook.html`](./docs/edu-oss-playbook.html).

### `M0.2.5-03` — Scripted `v0.1.0` → `v0.2.0` Volume & DuckDB Upgrade Path (`scripts/migrate_v0.1_to_v0.2.sh`) *(Completed — [#23](https://github.com/division-labs/edu-oss/issues/23))*
- **Labels:** `milestone:v0.2`, `area:cutover`, `priority:P2`, `enhancement`
- **Scope:** Provide a non-destructive upgrade script migrating `v0.1.0` separate-network Compose volumes (`sis_postgres_data`, `om_db_data`, `frappe_mariadb_data`), `.dagster/`, and `data/*.duckdb` into the unified `deploy/docker-compose.prod.yml` stack with pre/post `make verify SUITE=smoke` checks.
- **Acceptance Criteria:**
  - Existing `v0.1.0` pilot deployments upgrade to `v0.2.0` without losing Frappe tickets, OpenMetadata lineage, or Superset saved queries.

### `M0.2.5-04` — Zensical Cookbook & `*_PUBLIC_URL` Parity in `deploy/` *(Completed — [#90](https://github.com/division-labs/edu-oss/issues/90))*
- **Labels:** `milestone:v0.2`, `area:docker`, `area:cutover`, `priority:P1`, `enhancement`
- **Scope:** Add `eduoss-cookbook` to [`deploy/docker-compose.prod.yml`](./deploy/docker-compose.prod.yml), expose `/cookbook/*` behind `oauth2-proxy` in [`deploy/Caddyfile`](./deploy/Caddyfile), and parameterize `COOKBOOK_PUBLIC_URL`, `DAGSTER_PUBLIC_URL`, and `OPENMETADATA_PUBLIC_URL` in [`05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py`](./05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py) so `EduOSS Hub` links work behind remote HTTPS.

### `M0.2.5-05` — `make purge-synthetic` Clean-Wipe & Env Mode Guards *(Completed — [#91](https://github.com/division-labs/edu-oss/issues/91))*
- **Labels:** `milestone:v0.2`, `area:connectors`, `area:security-sso`, `area:cutover`, `priority:P1`, `enhancement`
- **Scope:** Add `make purge-synthetic` (`scripts/init_campus.py --purge-synthetic`) to clear synthetic SIS/DuckDB/MinIO data and demo Frappe tickets while preserving teams, SLAs, dashboards, and governance taxonomies, stamp `.campus_initialized`, and extend [`scripts/validate_env.py`](./scripts/validate_env.py) for `EDUOSS_ENV=dev|demo|sandbox|production`.

### `M0.2.5-06` — Read-Only `make doctor` (`scripts/doctor.py`) Operator Preflight *(Completed — [#92](https://github.com/division-labs/edu-oss/issues/92))*
- **Labels:** `milestone:v0.2`, `area:ops-dr`, `area:cutover`, `priority:P1`, `enhancement`
- **Scope:** Non-destructive diagnostic checking Docker/Compose, `.env` & OIDC preflight, synthetic-vs-campus hygiene (`.campus_initialized`), `L1`/`L2`-only `university_lakehouse_bi.duckdb` isolation, `validate_bronze_schema_contract()`, PostgreSQL RLS/`NOBYPASSRLS`, Caddy TLS & port exposure, live service health, and MinIO backup recency (`PASS / WARN / FAIL` + `--json`).

### `M0.2.5-07` — Fix `--scale full` dbt Test Failures *(Completed — [#93](https://github.com/division-labs/edu-oss/issues/93))*
- **Labels:** `milestone:v0.2`, `area:cutover`, `priority:P2`, `bug`
- **Scope:** Resolve `assert_space_capacity_positive` and `assert_100pct_program_plan_crosswalk_coverage` under `load_synthetic_sis.py --scale full` so `make seed SCALE=full && make dbt-build` passes cleanly alongside `--scale ci`.

---

## Milestone `M0.3.0` — Turnkey Remote Demo & Pilot Box (`v0.3.0`)

**Goal:** Enable a single-command remote evaluation box (`EDUOSS_ENV=demo`) that promotes cleanly to a campus data sandbox (`EDUOSS_ENV=sandbox`) and production cutover (`EDUOSS_ENV=production`) on the same immutable container stack.

| Issue | Scope |
| :--- | :--- |
| **`M0.3.0-01`** *(Completed — [#94](https://github.com/division-labs/edu-oss/issues/94))* | Publish multi-arch (`amd64` + `arm64`) GHCR images (`eduoss-app`, `eduoss-superset`, `eduoss-cookbook`, `eduoss-tabularis`, `eduoss-vscodium`) and support `EDUOSS_IMAGE_TAG` in `deploy/docker-compose.prod.yml` |
| **`M0.3.0-02`** *(Completed — [#95](https://github.com/division-labs/edu-oss/issues/95))* | Add `--profile demo-auth` embedded **Dex** local OIDC provider with clickable presets (`provost_user`, `dean_eng_user`, `ir_analyst`, `admin`; rejected in `EDUOSS_ENV=production`) |
| **`M0.3.0-03`** *(Completed — [#96](https://github.com/division-labs/edu-oss/issues/96))* | Serve the unified **EduOSS Platform Portal** at `/` with strict 4-role perimeter, dual Tabularis isolation, seamless `/sso/*` bridges, unified macOS styling, plus optional wildcard-subdomain `deploy/Caddyfile.subdomains` |
| **`M0.3.0-04`** *(Completed — [#97](https://github.com/division-labs/edu-oss/issues/97))* | Ship `make demo-up` (`scripts/demo_stack.py`) and `deploy/cloud-init.yaml` for 8 vCPU / 32 GB remote VMs (public Caddy ACME or private Tailscale) with auto-generated secrets, CPU-friendly Ollama default, and `make doctor` verification |

---

## Milestone `M0.4.0` — Governance, Calendar, ML & Knowledge Base Hardening (`v0.4.0`)

**Goal:** Audit, streamline, harden, and extend `edu-oss` into a production-grade release featuring deterministic `uv.lock` + Arrow zero-copy pipelines, declarative multi-campus JSON provisioning, OpenMetadata `1.5.10` full showcase + downstream QA classification table, editable Zensical Cookbook with unified typography, integrated institutional planning calendar, EduAI defense-in-depth Decider (`PII`/`RHI`/`PHI`/`FERPA`/`TitleIV`), and unified disk + optional MLflow + `XGBoost` ML pipelines in VSCodium.

| Issue | Scope |
| :--- | :--- |
| **`M0.4.0-01`** *(Completed — [#116](https://github.com/division-labs/edu-oss/issues/116), [#57](https://github.com/division-labs/edu-oss/issues/57))* | Commit reproducible `uv.lock` (`uv sync --frozen`), convert `gold_marts_to_minio_parquet` to DuckDB `.to_arrow_table()` zero-copy, add `pyright` static type gate & sensor annotations (`#29` upstream-blocked `orjson` ignored) |
| **`M0.4.0-02`** *(Completed — [#117](https://github.com/division-labs/edu-oss/issues/117))* | Add Pydantic-validated `eduoss.provision.json` schema + templates for multi-campus systems, hardware sizing, profiles (`ml`, `ide`, `admin`, `demo-auth`, `gpu`), and `--config` + CLI override parity |
| **`M0.4.0-03`** *(Completed — [#118](https://github.com/division-labs/edu-oss/issues/118))* | Enforce complete production secret parity in `validate_env.py`/`doctor.py`, add Playwright 4-role E2E suite, structured JSON logging, sensor idempotency, SHA-pinned actions, and live `v0.3.0 -> v0.4.0` upgrade + MinIO restore drill |
| **`M0.4.0-04`** *(Completed — [#119](https://github.com/division-labs/edu-oss/issues/119), [#49](https://github.com/division-labs/edu-oss/issues/49)–[#53](https://github.com/division-labs/edu-oss/issues/53))* | Complete OpenMetadata `1.5.10` showcase (100% descriptions + `PII`/`RHI`/`PHI`/`FERPA`/`TitleIV` tags, native `testDefinitions`, audit suites, Tiers, KPIs, Alerts, Pipelines, Storage Containers, continuous Dagster sync) + downstream `dim_column_governance` QA classification table |
| **`M0.4.0-05`** *(Completed — [#120](https://github.com/division-labs/edu-oss/issues/120))* | Externalize Zensical Cookbook narrative Markdown, add native `content.action.edit`/`view` RBAC-gated WYSIWYG Visual/Split/Markdown editor (`/cookbook-api/save` -> shared `cookbook_site` volume), and align `16px` root typography with Portal/EduAI |
| **`M0.4.0-06`** *(Completed — [#121](https://github.com/division-labs/edu-oss/issues/121))* | Extend `dim_academic_calendar` into 4-mode `dim_institutional_calendar` covering CY/FY quarters, breaks, budget/board/strategic/accreditation/statutory/R2T4/survey+cooldown windows joinable with `fct_survey_frame` and Frappe intake |
| **`M0.4.0-07`** ([#122](https://github.com/division-labs/edu-oss/issues/122), [#99](https://github.com/division-labs/edu-oss/issues/99)) | Implement defense-in-depth EduAI Decider (`sqlglot` + `manifest.json` + `dim_column_governance` + structured-JSON Ollama classifier for `is_pii`, `is_rhi`, `is_phi`, `is_ferpa_non_directory`, `is_title_iv_aid`, `is_reidentification_risk`) |
| **`M0.4.0-08`** *(Completed — [#123](https://github.com/division-labs/edu-oss/issues/123))* | Provision unified disk space (`workspace/` + MinIO `lakehouse-ml-*` with `L2` isolation), upgrade `vscodium.Dockerfile` with same-origin webviews + `uv` + `xgboost>=2.1` + `shap` + `scikit-learn` + `mlflow` + `jupyter`, add optional `mlflow` (`--profile ml`, OpenMetadata `mlModels` lineage, MinIO model-card fallback), ship DFW `XGBoost` pipeline + single-screen card Portal (`Where Are We Now?`) |
| **`M0.4.0-09`** ([#124](https://github.com/division-labs/edu-oss/issues/124), [#58](https://github.com/division-labs/edu-oss/issues/58), [#135](https://github.com/division-labs/edu-oss/pull/135)) | Sync documentation, `CHANGELOG.md`, `edu-oss-playbook.pdf` (`make pdf`), `THIRD_PARTY_NOTICES.md` + `/usr/share/licenses/edu-oss/`, OCI SBOMs/provenance, pull-first `make demo-up`, and full `v0.4.0` release verification |

---

## Release `v0.6.0` — Modularity, Composable RBAC, Day-2 Workflows & Strategic Higher-Ed Intelligence (`M0.6.1`–`M0.6.3`)

**Goal:** Elevate `edu-oss` across three sequenced sub-milestones: (**`M0.6.1`**) platform modularity, composable Roles × Permissions with instant Pause/Revoke & privacy hardening; (**`M0.6.2`**) browser-native Day-2 operational workflows, zero-blame Higher-Ed Helpdesk ticketing desk, and local Cookbook RAG; and (**`M0.6.3`**) free public higher-ed/geospatial enrichment APIs, EDUCAUSE/SCUP strategic & operational marts, full MLflow `3.19.x` observability, and daily point-in-time longitudinal ML.

**`v0.6.0` Dependency & Safe Parallelism Map** *(wired natively via GitHub `Blocked by` links)*:
- **Ready Now (Parallel Tracks):** [#290](https://github.com/division-labs/edu-oss/issues/290) *(Modularity)* · [#276](https://github.com/division-labs/edu-oss/issues/276) *(Cookbook YAML Plumbing)* · [#256](https://github.com/division-labs/edu-oss/issues/256) *(EduAI Prompt Privacy)* · [#298](https://github.com/division-labs/edu-oss/issues/298) *(Helpdesk Ticketing KB)* · [#285](https://github.com/division-labs/edu-oss/issues/285) *(Public Enrichment APIs)*
- **Sequenced / Blocked:** [#293](https://github.com/division-labs/edu-oss/issues/293) ← `#290` · [#292](https://github.com/division-labs/edu-oss/issues/292) ← `#293` · [#301](https://github.com/division-labs/edu-oss/issues/301) ← `#293`, `#276` · [#302](https://github.com/division-labs/edu-oss/issues/302) ← `#293`, `#292` · [#268](https://github.com/division-labs/edu-oss/issues/268) ← `#276` · [#286](https://github.com/division-labs/edu-oss/issues/286) ← `#285`, `#290` · [#287](https://github.com/division-labs/edu-oss/issues/287) ← `#286` · [#288](https://github.com/division-labs/edu-oss/issues/288) ← `#256` · [#289](https://github.com/division-labs/edu-oss/issues/289) ← `#285`, `#288`

### `M0.6.1` — Platform Modularity, Composable RBAC & Privacy Foundations ([`v0.6.0-m1-foundation`](https://github.com/division-labs/edu-oss/milestone/11))

| Issue | Scope |
| :--- | :--- |
| **`M0.6.0-06`** ([#290](https://github.com/division-labs/edu-oss/issues/290)) | Decompose `bootstrap_superset.py` into `superset/{duckdb_snapshots,client,dashboard_specs,rbac}.py`, consolidate reusable Caddy RBAC snippets, and add `scripts/governance_manifest.py` |
| **`M0.6.0-07`** ([#293](https://github.com/division-labs/edu-oss/issues/293)) | Composable **Roles × Permissions Matrix** (`RoleDefinition` + `PrincipalAssignment` with instant **Pause / Resume / Revoke**, optional expirations, Two-Tier Central IT ceiling + IR authority, central `/internal/authz` Caddy PDP, Redis session purge, hash-chained `rbac_audit.jsonl`, 6-FTE starter templates + small/large scaling presets) and **Portal Settings (`/settings/`)** window |
| **Cookbook Plumbing** ([#276](https://github.com/division-labs/edu-oss/issues/276)) | YAML frontmatter & typed SOP specs for Cookbook metadata plumbing (zero UI/editor changes) |
| **EduAI Prompt Privacy** ([#256](https://github.com/division-labs/edu-oss/issues/256)) | Redact or hash EduAI prompts on disk (`DRPV-06` / `AISC-03*` / `AISC-04` alignment, feeding `#288` GenAI Tracing) |
| **`M0.6.0-12`** ([#308](https://github.com/division-labs/edu-oss/issues/308)) | Default `INGESTION_TARGET` to `postgres_ods` across all upstream campus sources (with `lakehouse` as a global or per-source opt-out), separate production `init_postgres_ods.sql` from synthetic demo SIS DDL, and make local `sis-postgres`/`sis-pgbouncer` optional when opted out |
| **`M0.6.0-13`** ([#310](https://github.com/division-labs/edu-oss/issues/310)) | Split monolithic `test_bi_semantic_guardrails.py` into focused domain test modules alongside `#290` modularity work with identical test coverage |

### `M0.6.2` — Browser-Native Day-2 Workflows, Helpdesk Desk & Local RAG ([`v0.6.0-m2-workflows`](https://github.com/division-labs/edu-oss/milestone/12))

| Issue | Scope |
| :--- | :--- |
| **`M0.6.0-08`** ([#292](https://github.com/division-labs/edu-oss/issues/292)) | **Browser-Native Day-2 Operational Workflows & Cookbook/README Overhaul:** Versioned MinIO statutory vault (`lakehouse-statutory-filings`) + Frappe reconciliation attachments, two-principal dual-control restatement (`snapshot_version > 1`), Tabularis reconciliation SQL library, `engineer_full` VSCodium statutory mount, capability-driven 6-FTE starter swimlanes across Cookbook/READMEs/Playbook, and Day-2 E2E tests |
| **`M0.6.0-09`** ([#298](https://github.com/division-labs/edu-oss/issues/298)) | **Higher-Ed Helpdesk Ticketing KB & Response Template Desk:** Retire duplicated Cookbook pages from Frappe `/helpdesk/kb`, fix TipTap HTML rendering, and seed 4 structured categories of higher-ed ticketing policies (FERPA/PTAC, GLBA/FTI, FOIA/Sunshine, IRB/Common Rule, media/rankings/grants) + calm, zero-blame email response templates mirrored into 1-click `HD Saved Reply` |
| **`M0.6.0-10`** ([#301](https://github.com/division-labs/edu-oss/issues/301)) | **Portal Epics, Roadmaps & Interactive Gantt Workspace (`/projects/`):** Zero-extra-container split-pane Gantt, Epics, Academic Terms, and slide-over inspector drawer integrated with Frappe `HD Ticket` (`custom_epic_id`), live Cookbook `- [x]` SOP checklist sync (`cookbook_audit_store.py`), `sem_institutional_calendar` deadline pins, `EDUOSS_OFFICES_JSON` scoping, and Superset/Dagster/OpenMetadata/MLflow artifact chips |
| **`M0.6.0-11`** ([#302](https://github.com/division-labs/edu-oss/issues/302)) | **Daily 7-Day Kanban Sweep, 365-Day Frappe Archive -> SQL Archive & Statutory Retention / Defensible Disposition Engine:** Zero-visual-change daily sweep of `Closed` tickets untouched for 7 days into Frappe `Archived` (coupled with a `#298` closing notice template), 365-day sweep into `archive_itsm.*` + MinIO WORM, and platform-wide statutory retention & scheduled destruction (`16 CFR § 314.4(c)(6)`, `34 CFR § 668.24(e)`, `34 CFR § 99.10(e)`/`§ 99.32`, `45 CFR § 46.115(b)`, NIST SP 800-88 Rev. 2, Legal Hold freezes, and dual-control Certificates of Destruction) |
| **EduAI Cookbook RAG** ([#268](https://github.com/division-labs/edu-oss/issues/268)) | Use governed Cookbook sections as a local SQLite FTS5 RAG knowledge base for EduAI |

### `M0.6.3` — Public API Enrichment, Strategic Higher-Ed Analytics & Full MLflow 3.x ([`v0.6.0-m3-intelligence`](https://github.com/division-labs/edu-oss/milestone/13))

| Issue | Scope |
| :--- | :--- |
| **`M0.6.0-01`** ([#285](https://github.com/division-labs/edu-oss/issues/285)) | Declarative `PublicEnrichmentSource` `dlt` framework (`tenacity` retry + deterministic offline cached fallback) for **Census ACS 5-Year** (ZCTA/County income, education, Gini, broadband, youth cohorts), **DuckDB `spatial` + TIGER/RUCA/SVI** campus-distance & GeoJSON maps, **College Scorecard / Urban Institute IPEDS peers**, **BLS OEWS + CPI-U + CIP-to-SOC**, and **NCES CCD** feeder high schools (queried strictly by public geo/OPEID/CIP codes, never student PII) |
| **`M0.6.0-02`** ([#286](https://github.com/division-labs/edu-oss/issues/286)) | EDUCAUSE & SCUP strategic Gold marts & Superset views: **Academic Program Portfolio Viability Matrix**, **Federal FVT/GE Debt-to-Earnings Readiness**, **Enrollment Cliff & Geospatial Catchment Deck.gl Maps**, and **Curricular Analytics Bottleneck Networks** (via existing `networkx`) |
| **`M0.6.0-03`** ([#287](https://github.com/division-labs/edu-oss/issues/287)) | Closed-loop operational marts & automated briefings: **SCNC Near-Completer Re-Enrollment** (`>= 90` credits, NSC check, `< $1,500` balance blocker, opt-out/cooldown gated), **Prime-Time Space & Deferred Maintenance**, **Transfer Credit-Loss & Articulation Audit**, and **Automated Per-Department Program Review PDFs** (reusing `render_pdf.py`) |
| **`M0.6.0-04`** ([#288](https://github.com/division-labs/edu-oss/issues/288)) | Full **MLflow 3.x** utilization with zero UI drift (`--serve-artifacts`): **EduAI GenAI Traces** (PII-scrubbed, `#256` aligned), **EduAI Prompt Registry** (`@production`/`@staging`), **`eval_eduai_benchmark.py` → MLflow** model comparisons, **Nightly PSI Drift Sensor & `SUCCESS_COACH` Propensity Evaluation**, and **Dynamic MLflow ↔ OpenMetadata `/mlmodels` Auto-Sync** |
| **`M0.6.0-05`** ([#289](https://github.com/division-labs/edu-oss/issues/289)) | **Daily Point-in-Time Longitudinal Retention DB** (reusing `snp_student_term_snapshots` + `lakehouse-ml-{features,models}` + MLflow `step=days_into_term`), shared **`pandera`** Arrow/DataFrame schema contracts, **`lifelines`** Survival Analysis (Kaplan-Meier / Cox PH), ACS/RUCA `adm`-stage enrichment + **Transfer Momentum** & **Aid Price-Elasticity** Fairlearn-audited ML pipelines, and VSCodium `bierner.markdown-mermaid` extension |

---

## Issue Tracking Summary

| Milestone | Issues | Primary Focus |
| :--- | :--- | :--- |
| **`M0.2.1`** ([`v0.2.0-m1-runtime`](https://github.com/division-labs/edu-oss/milestone/1)) | `M0.2.1-01` ([#1](https://github.com/division-labs/edu-oss/issues/1)) .. `M0.2.1-03` ([#3](https://github.com/division-labs/edu-oss/issues/3)), `M0.2.1-04` ([#17](https://github.com/division-labs/edu-oss/issues/17)), `M0.2.1-05` ([#18](https://github.com/division-labs/edu-oss/issues/18)) | Unified Dockerfiles, shared network, OpenSearch persistence, GPU profile, unified stop/down/reset lifecycle, pinning & CI |
| **`M0.2.2`** ([`v0.2.0-m2-security`](https://github.com/division-labs/edu-oss/milestone/2)) | `M0.2.2-01` ([#4](https://github.com/division-labs/edu-oss/issues/4)) .. `M0.2.2-04` ([#7](https://github.com/division-labs/edu-oss/issues/7)), `M0.2.2-05` ([#19](https://github.com/division-labs/edu-oss/issues/19)) .. `M0.2.2-07` ([#21](https://github.com/division-labs/edu-oss/issues/21)) | BI `L1`/`L2` filter fix, `sqlglot` AST, Caddy + `oauth2-proxy`, OIDC & env check, EduAI manifest parity, MinIO IAM/DB TLS, quarterly compliance audit |
| **`M0.2.3`** ([`v0.2.0-m3-connectors`](https://github.com/division-labs/edu-oss/milestone/3)) | `M0.2.3-01` ([#8](https://github.com/division-labs/edu-oss/issues/8)) .. `M0.2.3-04` ([#11](https://github.com/division-labs/edu-oss/issues/11)), `M0.2.3-05` ([#22](https://github.com/division-labs/edu-oss/issues/22)), `M0.2.3-06` ([#59](https://github.com/division-labs/edu-oss/issues/59)) | `SOURCE_MODE`/`SOURCE_ERP` router, `dlt` SIS/REST/SFTP connectors + dbt SQL Anti-Corruption adapters (`Banner`/`Ethos`/`Colleague`/`PeopleSoft`/`Jenzabar`), Tier 1–3 onboarding, calendar trigger & `[campus]` tests |
| **`M0.2.4`** ([`v0.2.0-m4-ops`](https://github.com/division-labs/edu-oss/milestone/4)) | `M0.2.4-01` ([#12](https://github.com/division-labs/edu-oss/issues/12)) .. `M0.2.4-03` ([#14](https://github.com/division-labs/edu-oss/issues/14)), `M0.2.4-04` ([#61](https://github.com/division-labs/edu-oss/issues/61)) .. `M0.2.4-06` ([#63](https://github.com/division-labs/edu-oss/issues/63)), plus community `good first issue` ([#49](https://github.com/division-labs/edu-oss/issues/49)–[#58](https://github.com/division-labs/edu-oss/issues/58)) | `docker-volume-backup` → MinIO, restore drill, production-safe bootstrap, EduAI FIFO queue, VDI/`Remote - SSH` VS Code SQL, optional `--profile ide` (VSCodium) |
| **`M0.2.5`** ([`v0.2.0-m5-cutover`](https://github.com/division-labs/edu-oss/milestone/5)) | `M0.2.5-01` ([#15](https://github.com/division-labs/edu-oss/issues/15)) .. `M0.2.5-07` ([#93](https://github.com/division-labs/edu-oss/issues/93)), `M0.2.5-03` ([#23](https://github.com/division-labs/edu-oss/issues/23)) | `dbt-audit-helper` parallel-run reconciliation, `MIGRATION-V0.2.md`, `v0.1`→`v0.2` volume upgrade, Zensical `deploy/` parity, `make purge-synthetic`, `make doctor`, `--scale full` fix, release |
| **`M0.3.0`** ([`v0.3.0`](https://github.com/division-labs/edu-oss/milestone/6)) | `M0.3.0-01` ([#94](https://github.com/division-labs/edu-oss/issues/94)) .. `M0.3.0-04` ([#97](https://github.com/division-labs/edu-oss/issues/97)) | Multi-arch GHCR images, embedded Dex demo OIDC (`--profile demo-auth`), EduOSS Landing Portal & subdomain Caddy option, `cloud-init.yaml` VM provisioner |
| **`M0.4.0`** ([`v0.4.0`](https://github.com/division-labs/edu-oss/milestone/7)) | `M0.4.0-01` ([#116](https://github.com/division-labs/edu-oss/issues/116)) .. `M0.4.0-09` ([#124](https://github.com/division-labs/edu-oss/issues/124)), plus [#99](https://github.com/division-labs/edu-oss/issues/99), [#49](https://github.com/division-labs/edu-oss/issues/49)–[#53](https://github.com/division-labs/edu-oss/issues/53), [#57](https://github.com/division-labs/edu-oss/issues/57)–[#58](https://github.com/division-labs/edu-oss/issues/58), [#29](https://github.com/division-labs/edu-oss/issues/29) | `uv.lock` & Arrow zero-copy, declarative JSON provisioning, Playwright E2E, OpenMetadata 1.5.10 + QA table, editable Cookbook, integrated calendar, EduAI Decider, unified disk + MLflow + `XGBoost` in VSCodium, SBOM & upgrade verification |
| **`M0.6.1`** ([`v0.6.0-m1-foundation`](https://github.com/division-labs/edu-oss/milestone/11)) | [#290](https://github.com/division-labs/edu-oss/issues/290), [#293](https://github.com/division-labs/edu-oss/issues/293), [#276](https://github.com/division-labs/edu-oss/issues/276), [#256](https://github.com/division-labs/edu-oss/issues/256), [#308](https://github.com/division-labs/edu-oss/issues/308), [#310](https://github.com/division-labs/edu-oss/issues/310) | Superset/Caddy/governance modularity, composable Roles × Permissions matrix + Pause/Revoke `/settings/`, Cookbook YAML plumbing, EduAI prompt redaction/hashing, default `postgres_ods` alignment & clean production ODS DDL, guardrail test suite modularization |
| **`M0.6.2`** ([`v0.6.0-m2-workflows`](https://github.com/division-labs/edu-oss/milestone/12)) | [#292](https://github.com/division-labs/edu-oss/issues/292), [#298](https://github.com/division-labs/edu-oss/issues/298), [#301](https://github.com/division-labs/edu-oss/issues/301), [#302](https://github.com/division-labs/edu-oss/issues/302), [#268](https://github.com/division-labs/edu-oss/issues/268) | Browser-native Day-2 operational workflows (MinIO statutory vault, dual-control restatement, reconciliation SQL, Cookbook/README swimlanes), Higher-Ed Helpdesk ticketing KB & zero-blame Saved Replies, Portal Epics & interactive Gantt (`/projects/`), daily 7-day Kanban sweep + 365-day Frappe->SQL archive & statutory retention/defensible disposition engine, EduAI Cookbook FTS5 RAG |
| **`M0.6.3`** ([`v0.6.0-m3-intelligence`](https://github.com/division-labs/edu-oss/milestone/13)) | [#285](https://github.com/division-labs/edu-oss/issues/285) .. [#289](https://github.com/division-labs/edu-oss/issues/289) | Free public higher-ed/geospatial APIs (ACS, DuckDB spatial/RUCA/SVI, Scorecard/IPEDS, BLS OEWS, CCD), EDUCAUSE/SCUP strategic & operational marts, full MLflow 3.x + PSI drift sensors, daily point-in-time longitudinal ML + `pandera`/`lifelines` |
