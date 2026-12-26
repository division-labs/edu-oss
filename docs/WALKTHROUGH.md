# Complete End-to-End Platform Guide & Walkthrough (`edu-oss`)

This guide takes you from a **clean workstation** through **every layer, database, pipeline, orchestration schedule, governance catalog, BI dashboard, local AI workflow, service-desk board, statutory export, and executive artifact** in **`edu-oss`**. Every service, port, credential, role, SQL query, and UI workflow is organized in pipeline order from **Server 1 (OLTP)** → **Server 2 (Lakehouse & ELT)** → **Dagster** → **OpenMetadata** → **Superset & EduAI** → **Frappe Helpdesk** → **Statutory Reporting, SEM & Executive Strategy**.

> **Want a one-command setup first?** Run `make bootstrap && make demo-up` to launch the **Turnkey Platform Portal (`https://localhost/`)** behind Caddy HTTPS + Dex OIDC, or run `make quickstart` / `make quickstart FULL=1` per [`docs/QUICKSTART.md`](./QUICKSTART.md), then jump straight to **[Stage 3](#stage-3--orchestration-schedules-sensors--drift-profiling-dagster-oss-3000)** to walk through every live UI.

---

## Table of Contents
1. [Architecture & Live Service Map](#1-architecture--live-service-map)
2. [Stage 0 — Baseline Install, Environment & Local AI](#stage-0--baseline-install-environment--local-ai)
3. [Stage 1 — Server 1: PostgreSQL 16 + PgBouncer OLTP SIS & RLS](#stage-1--server-1-postgresql-16--pgbouncer-oltp-sis--rls)
4. [Stage 2 — Server 2: MinIO Object Store, `dlt` Bronze & Unified `dbt` Core](#stage-2--server-2-minio-object-store-dlt-bronze--unified-dbt-core)
5. [Stage 3 — Orchestration, Schedules, Sensors & Drift Profiling (`Dagster OSS`, `:3000`)](#stage-3--orchestration-schedules-sensors--drift-profiling-dagster-oss-3000)
6. [Stage 4 — Governance, Lineage, Business Glossary & Data Quality (`OpenMetadata`, `:8585`)](#stage-4--governance-lineage-business-glossary--data-quality-openmetadata-8585)
7. [Stage 5 — Certified BI, Row-Level Security & SQL Lab (`Apache Superset`, `:8088`)](#stage-5--certified-bi-row-level-security--sql-lab-apache-superset-8088)
8. [Stage 6 — Local Natural-Language Analytics (`EduAI`, `:8502`)](#stage-6--local-natural-language-analytics-eduai-8502)
9. [Stage 7 — Service Delivery, Knowledge Base & Agile PM (`Frappe Helpdesk`, `:8089`)](#stage-7--service-delivery-knowledge-base--agile-pm-frappe-helpdesk-8089)
10. [Stage 8 — Statutory Reporting, Accreditation & Integrated Planning](#stage-8--statutory-reporting-accreditation--integrated-planning)
11. [Stage 9 — Executive Strategy, TCO, HECVAT 4 & RACI](#stage-9--executive-strategy-tco-hecvat-4--raci)
12. [Stage 10 — VS Code Pure-OSS Workbench, Zero-Trust Hardening & Verification](#stage-10--vs-code-pure-oss-workbench-zero-trust-hardening--verification)

---

## 1. Architecture & Live Service Map

```mermaid
block-beta
  columns 7
  space DAG["Dagster (:3000)<br/>Orchestration & Sensors"] space:3 OM["OpenMetadata (:8585)<br/>Lineage · Glossary · Sensitivity"] space
  space:7
  space:7
  S1["1. Sources<br/>Postgres 16 · Slate/Common App<br/>Canvas · NSC"] space S2["2. Bronze<br/>dlt Pipelines<br/>MinIO Bronze"] space S3["3. Silver & Gold<br/>DuckDB + dbt Core<br/>Snapshots & Contracts"] space S4["4. Delivery<br/>Superset (:8088) · EduAI (:8502)<br/>Frappe (:8089) · IPEDS/SLDS/SEM"]

  S1 --> S2
  S2 --> S3
  S3 --> S4
  DAG -.-> S2
  DAG -.-> S3
  DAG -.-> S4
  OM -.-> S1
  OM -.-> S3
  OM -.-> S4
```

### Complete Service, Port, Credential & Persona Matrix

![edu-oss Platform Portal](screenshots/portal-home.png)

| Service / Tool | URL / Port | Default Credentials / Auth | What You Do Here |
| :--- | :--- | :--- | :--- |
| **EduOSS Platform Portal (`make demo-up`)** | `https://localhost/` | Clickable **Demo presets** (`provost_user` / `provost`, `dean_eng_user` / `deaneng`, `ir_analyst` / `analyst`, `admin` / `admin`) | Unified SSO entry point across EduAI, Superset, Frappe Desk & Kanban, OpenMetadata, Cookbook, Dagster, Tabularis, VSCodium & MLflow |
| **PostgreSQL 16 (Direct)** | `127.0.0.1:5432` | `sis_admin` / `change_me_local_oltp` | Inspect 3NF tables, `*_vw` views, CDC ledgers, `wal_level=logical` & RLS policies |
| **PgBouncer (Pooled)** | `127.0.0.1:6432` | `sis_admin` / `change_me_local_oltp` | Transaction-pooled OLTP connections for registration bursts & SQL clients |
| **MinIO S3 API / Console** | `:9000` / `http://127.0.0.1:9001` | `minioadmin` / `change_me_local_minio` | Browse Zstd Parquet partitions (`lakehouse-bronze`) & versioned Gold marts (`lakehouse-gold`) |
| **Dagster OSS** | `http://127.0.0.1:3000` (or `/dagster/`) | Local UI (`Admin` / `Analyst` via Portal) | Materialize Medallion assets across groups; inspect `03:30 AM` ET schedule, sensors & MAD drift |
| **OpenMetadata** | `http://127.0.0.1:8585` (or `/governance/`) | `admin@open-metadata.org` / `admin` (`ir_analyst`, `provost_user`, `dean_eng_user`) | Trace column lineage, Steward teams, Higher-Ed Business Glossary, 4-level Sensitivity, dbt DQ tests & APIs |
| **Apache Superset** | `http://127.0.0.1:8088` (or `/superset/`) | `admin` / `admin` (`provost_user`/`provost`, `dean_eng_user`/`deaneng`, `ir_analyst`/`analyst`) | Explore multi-tab `edu-oss Institutional Analytics (Certified)`, run SQL Lab queries & test RLS |
| **EduAI (Local Chat)** | `http://127.0.0.1:8502` (or `/eduai/`) | Portal OIDC (`X-Auth-Request-*` in standup/prod; `IR_AI_ROLE` in local dev) | Ask campus questions via Ollama, verify `n < 10` & sensitivity blocks, escalate to Frappe + Superset |
| **Frappe Helpdesk & Desk** | `http://127.0.0.1:8089/helpdesk` (or `/helpdesk`, `/kanban/` & `/app/*`) | `Administrator` / `admin` (`ir_analyst@eduoss.local` / `analyst`, `provost_user`, `dean_eng_user`) | Triage 4-Tier SLAs, read HTML KB SOPs, use `EduOSS Hub`, `EduOSS Kanban` & `EduOSS PM Dashboard` |
| **Zensical Cookbook, Tabularis, VSCodium & MLflow** | `/cookbook/`, `/dba/`, `/ide/`, `/mlflow/` | Portal SSO (`Admin` / `Analyst` for DBM/IDE/MLflow) | Edit & publish SQL Cookbook SOPs, run web SQL/EXPLAIN, author dbt/XGBoost+`ipywidgets` notebooks in VSCodium, or inspect MLflow runs |

---

## Stage 0 — Baseline Install, Environment & Local AI

### 0.1 Operating System & Container Runtime Prerequisites

Allocate **at least 4 vCPU and 12 GiB RAM** when running the full 7-phase stack (8 GiB is sufficient for Phases 1–2 alone):

- **macOS (Apple Silicon / Intel via Homebrew + Colima):**
  ```bash
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  brew install colima docker docker-compose uv
  mkdir -p ~/.docker
  cat > ~/.docker/config.json <<'EOF'
  {
    "cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]
  }
  EOF
  colima start --cpu 4 --memory 12
  ```
- **Linux (Ubuntu / Debian):**
  ```bash
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker "$USER" && newgrp docker
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **Windows (WSL 2 Ubuntu):**
  ```powershell
  # In PowerShell (Administrator):
  wsl --install -d Ubuntu
  ```
  Reboot if prompted, open **Ubuntu (WSL 2)**, clone the repository inside the WSL 2 filesystem (e.g., `~/projects/EduOSS`) for fast container I/O, and install Docker + `uv`:
  ```bash
  sudo apt-get update && sudo apt-get install -y make curl git
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker "$USER" && newgrp docker
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

### 0.2 Python 3.12 Virtual Environment, `.env` & Local Ollama

1. **Clone and bootstrap:**
   ```bash
   git clone https://github.com/division-labs/edu-oss.git
   cd edu-oss
   make bootstrap
   ```
   `make bootstrap` copies [`.env.example`](../.env.example) → `.env` (if missing), creates a Python 3.12 `.venv` via `uv`, and installs `[phase1,phase2,phase5,phase6,ml,dev]` (`dbt-core`, `dbt-duckdb`, `dagster`, `dlt`, `duckdb`, `psycopg2-binary`, `pyarrow`, `minio`, `faker`, `zensical`, `xgboost`, `mlflow`, `ruff`, `pyright`, `sqlfluff`, `pytest`).
2. **Inspect `.env` defaults (override before non-local exposure):**
   - Postgres: `SIS_POSTGRES_HOST=127.0.0.1`, `SIS_POSTGRES_PORT=5432` (auto-adjusted by `quickstart.sh` if `5432` is already in use on the host), `SIS_POSTGRES_DB=sis_oltp`, `SIS_POSTGRES_USER=sis_admin`, `SIS_POSTGRES_PASSWORD=change_me_local_oltp`
   - MinIO: `MINIO_ENDPOINT=http://127.0.0.1:9000`, `MINIO_BUCKET_BRONZE=lakehouse-bronze`, `MINIO_BUCKET_SILVER=lakehouse-silver`, `MINIO_BUCKET_GOLD=lakehouse-gold`
   - Local AI: `OLLAMA_HOST=http://127.0.0.1:11434`, `OLLAMA_MODEL=gemma4:26b`, `IR_AI_ROLE=provost_user`, `IR_AI_PORT=8502`
3. **Pull local Ollama weights (configured by default for EduAI; optional for `make quickstart`):**
   ```bash
   ollama pull gemma4:26b
   ```
   *(26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows, fitting cleanly on a 32 GB machine alongside Docker/Colima; you can also point `OLLAMA_MODEL` to `gemma4:26b-mlx`, `gemma4:26b-a4b-it-qat`, or any other local Ollama model tag.)*

---

## Stage 1 — Server 1: PostgreSQL 16 + PgBouncer OLTP SIS & RLS

### 1.1 Start Server 1 & Initialize Versioned MinIO Buckets

```bash
make phase1      # Starts eduoss-sis-postgres (:5432), eduoss-sis-pgbouncer (:6432), eduoss-minio (:9000/:9001)
make minio-init     # Creates lakehouse-bronze, lakehouse-silver, and lakehouse-gold (S3 versioning enabled on Gold)
```

Verify the loaded 3NF SIS schema ([`01-oltp-olap-and-dba/sql/init_sis_oltp.sql`](../01-oltp-olap-and-dba/sql/init_sis_oltp.sql)):
```bash
docker exec eduoss-sis-postgres psql -U sis_admin -d sis_oltp \
  -c "SELECT table_type, COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' GROUP BY 1 ORDER BY 1;"
```
You should see the base SIS/CDC/reference tables and `*_vw` views:
- **Core & Lifecycle Tables:** `sis_person_identity` (Two-Question race booleans), `sis_student_career` (`UG`/`GR`/`PB`/`LAW`/`MED`/`ND`), `sis_student_term_record`, `sis_student_program_plan_stack` (`effdt`/`effseq`), `sis_course_catalog` vs. `sis_class_sections`, `sis_student_registrations` (declaratively partitioned by `term_code`, with post-EOT `amended_grade`), `sis_financial_aid_awards` (`14`-char positional `fund_code`), `sis_admissions_applications` (cumulative milestones `Prospect → Apply → Admit → Confirm → Registered → Matriculate`), `sis_degree_completions`, `sis_faculty_appointments`, and `sis_transfer_credits`.
- **Append-Only CDC Ledgers:** `sis_registration_events`, `sis_application_events`, and `sis_financial_aid_events` partitioned by `RANGE (event_ts)` alongside `wal_level=logical` and `set_audit_columns()` provenance triggers (`created_by`, `updated_by`, `source_system_code`, `source_user_id`).
- **Crosswalks & Reference Views (`*_vw`):** `ref_terms`, `ref_term_calendar`, `ref_academic_calendar_vw` (gap-free daily spine with `days_from_census`), `ref_campuses`, `xw_program_plan`, `ref_ipeds_race_ethnicity`, `ref_residency_codes`, `ref_reg_status_codes`, `ref_enrollment_status_codes`, `ref_aid_fund_codes`, and `ref_tuition_rates`.

### 1.2 Seed Synthetic University Data (`--scale full` vs. `--scale ci`)

```bash
./.venv/bin/python 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale full --seed 42
```
- `--scale full` deterministically loads **120,593 persons** and **603,181 registrations** across 16 academic terms (`20183`–`20261`, where `YYYY1`=Spring, `YYYY2`=Summer, `YYYY3`=Fall), injecting 2% duplicate identities, 6% mid-year major changes, retroactive post-census withdrawals, audit/repeat/incomplete/pass-fail grade modes, zero-credit labs, and COVID/FAFSA Simplification shifts.
- `--scale ci` loads a ~1,000-student fixture in a few seconds for CI and fast smoke tests.

### 1.3 Apply & Test PostgreSQL RBAC and Row-Level Security

```bash
docker exec -i -e PGPASSWORD=change_me_local_oltp eduoss-sis-postgres \
  psql -U sis_admin -d sis_oltp < 01-oltp-olap-and-dba/sql/rls_policies.sql
./.venv/bin/pytest 01-oltp-olap-and-dba/tests/test_rls_isolation.py
```
`rls_policies.sql` provisions `role_ir_admin`, `role_dean_engineering` (`college_code = 'ENG'`), `role_ir_analyst` (`NOBYPASSRLS`), and `role_finaid_analyst` with `security_invoker = true` on `*_vw` views. Deans have **zero privileges** on `sis_financial_aid_awards` and see zero non-college rows.

### 1.4 Export Term-Partitioned Parquet & Run OLTP vs. OLAP Benchmarks

```bash
./.venv/bin/python 01-oltp-olap-and-dba/scripts/export_and_benchmark.py
```
Exports term-partitioned Zstd Parquet to MinIO (`lakehouse-bronze/sis/`), logs `EXPLAIN (ANALYZE, BUFFERS)` timings into [`01-oltp-olap-and-dba/benchmarks.md`](../01-oltp-olap-and-dba/benchmarks.md) (**30.8x** OLAP speedup on 8-year DFW scans; **15.9x** compression; **0** analytical lock blocks on Server 1), and aligns with [`ADR-001-Dual-Server-Lakehouse.md`](../01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md).

---

## Stage 2 — Server 2: MinIO Object Store, `dlt` Bronze & Unified `dbt` Core

### 2.1 Browse MinIO Object Storage (`http://127.0.0.1:9001`)

![MinIO Gold Bucket](screenshots/minio-console.png)

Sign in (`minioadmin` / `change_me_local_minio`):
1. Open **Object Browser → `lakehouse-bronze/sis/`** to inspect term-partitioned Parquet (`term_code=20183`–`20261`).
2. Open **Object Browser → `lakehouse-gold/marts/`** to inspect exported Gold mart Parquet files (`dim_academic_calendar.parquet`, `mart_census_control_totals.parquet`, `mart_ipeds_retention.parquet`, `mart_course_bottlenecks.parquet`, `mart_net_tuition_aid.parquet`) and click **Show Versions** on any object to confirm S3 bucket versioning is active.

### 2.2 Run `dlt` Bronze Extractors & Build Unified `dbt` Core (`university_analytics`)

1. **Ingest Server 1 SIS + Mock External SaaS APIs into DuckDB (`data/university_lakehouse.duckdb`):**
   ```bash
   ./.venv/bin/python 02-elt-and-orchestration/ingestion/dlt_sis_bronze.py
   ./.venv/bin/python 02-elt-and-orchestration/ingestion/dlt_external_sources.py
   ```
   - `dlt_sis_bronze.py` writes Postgres SIS tables + CDC ledgers to `raw_sis.*`.
   - `dlt_external_sources.py` writes mock **Slate / Common App**, **Canvas LMS REST v1**, and **NSC StudentTracker 3.0** payloads to `raw_external.*` (see [`ai_workflow_notes.md`](../02-elt-and-orchestration/ingestion/ai_workflow_notes.md)).
2. **Execute the unified `dbt build` across the Medallion Layers:**
   ```bash
   make dbt-build
   ```
   Builds **6 seeds**, **29 models**, **2 SCD Type 2 snapshots**, and **27 data tests** (`PASS=64 WARN=0 ERROR=0`) across strict DuckDB Medallion schemas (`raw_sis`/`raw_external` **Bronze** → `main_silver_staging`/`main_silver`/`main_snapshots`/`main_quarantine` **Silver** → `main_gold`/`main_semantic` **Gold & Semantic**, with `bi_duckdb_snapshot` exporting only Level 1 & Level 2 Gold/Semantic tables to `data/university_lakehouse_bi.duckdb` for BI/AI isolation):
   - **Seeds (`seeds/`):** `seed_program_plan_crosswalk.csv`, `seed_ipeds_race_ethnicity.csv`, `seed_residency_crosswalk.csv`, `seed_reg_status_crosswalk.csv`, `seed_enrollment_status_crosswalk.csv`, `seed_tuition_rates.csv`.
   - **Silver Staging (`models/staging/` → `main_silver_staging`, 11 views, `L3_Confidential` / `L4_Restricted` · `T4_FERPA_Record`):** 1-to-1 typing/cleaning and Two-Question → `ipeds_race_ethnicity_code` derivation (`stg_sis__students.sql`, `stg_sis__term_records.sql`, `stg_sis__careers.sql`, `stg_sis__program_plan_stack.sql`, `stg_sis__enrollments.sql`, `stg_sis__financial_aid.sql`, `stg_sis__admissions.sql`, `stg_sis__completions.sql`, `stg_crm__prospects_apps.sql`, `stg_lms__activity.sql`, `stg_nsc__outcomes.sql`).
   - **Silver Intermediate (`models/intermediate/` → `main_silver`, 4 tables, `L3_Confidential` · `T4_FERPA_Record`):** `int_student_identity_resolved.sql` (2% duplicate merge), `int_program_plan_stack_ranked.sql` (`effdt`/`effseq` cut ranking), `int_cohort_entry.sql` (immutable entering cohort), `int_student_term_cohort.sql` (term momentum, zero-credit lab dedup, SAP 67%/2.0-GPA flags).
   - **Silver Quarantine (`models/quarantine/` → `main_quarantine`, 2 tables, `L3_Confidential` / `L4_Restricted` · `T4_FERPA_Record`):** `quarantine_unmapped_programs.sql` and `quarantine_orphan_aid.sql` capture upstream anomalies without dropping students.
   - **Silver Snapshots (`snapshots/` → `main_snapshots`, 2 SCD2 tables, `L3_Confidential` / `L4_Restricted` · `T4_FERPA_Record`):** `snp_student_term_snapshots.sql` (`'census'`, `'midterm'`, `'eot'`) and `snp_financial_aid_snapshots.sql`.
   - **Gold Marts & Semantic Layer (`models/marts/` → `main_gold` & `models/semantic/` → `main_semantic`):**
     - `ir/`: `dim_academic_calendar` (`L1_Public` · `T1_Non_FERPA`), `mart_census_control_totals` (`L1_Public` · `T2_Deidentified_Suppressed`), `mart_ipeds_retention` (`L2_Internal` · `T2_Deidentified_Suppressed`, using [`macros/ferpa_suppression.sql`](../02-elt-and-orchestration/university_analytics/macros/ferpa_suppression.sql) for primary `n < 10` + complementary suppression), `mart_course_bottlenecks` (`L2_Internal` · `T2_Deidentified_Suppressed`), `mart_net_tuition_aid` (`L2_Internal` · `T1_Non_FERPA`), `fct_survey_frame` (`L4_Restricted` · `T4_FERPA_Record`, blocked from BI/AI), `fct_survey_responses` (`L4_Restricted` · `T4_FERPA_Record`, blocked from BI/AI).
     - `federal/` & `cds/`: `mart_ipeds_fall_enrollment_gr` (`L2_Internal` · `T2_Deidentified_Suppressed`), `mart_ipeds_ef_key_value_upload` (`L1_Public` · `T2_Deidentified_Suppressed`), `mart_acts_cohort_extract` (`L4_Restricted` · `T4_FERPA_Record`, blocked from BI/AI), `mart_cds_enrollment_admissions` (`L1_Public` · `T2_Deidentified_Suppressed`).
     - `semantic/`: `sem_enrollment_kpis` (`L1_Public` · `T2_Deidentified_Suppressed`, separating `headcount_by_student_campus` vs. `sch_by_class_campus`).
   - **Singular SQL Gates (`tests/`):** `assert_census_control_reconciliation.sql`, `assert_census_headcount_variance.sql`, `assert_100pct_program_plan_crosswalk_coverage.sql`, `assert_completion_matches_stack_status.sql`, `assert_credit_load_reasonable.sql`, `assert_no_orphan_aid.sql`, `assert_no_aid_fanout.sql`.

---

## Stage 3 — Orchestration, Schedules, Sensors & Drift Profiling (`Dagster OSS`, `:3000`)

Start the Dagster webserver (`http://127.0.0.1:3000`):
```bash
make dagster
```

### 3.1 Inspect Software-Defined Assets (`/asset-groups`)

![Dagster Global Asset Lineage](screenshots/dagster-asset-lineage.png)

In the left sidebar or **Asset Groups**, explore the asset groups defined in [`02-elt-and-orchestration/orchestration/definitions.py`](../02-elt-and-orchestration/orchestration/definitions.py):
1. **`bronze_ingestion`** (`sis_and_external_bronze`)
2. **`default`** (all unified `university_analytics_dbt_assets` models, snapshots & tests)
3. **`gold_distribution`** (`gold_marts_to_minio_parquet` syncing versioned Parquet to `lakehouse-gold`)
4. **`bi_serving`** (`bi_duckdb_snapshot` exporting `v1.4.0` DuckDB + warming Superset Redis cache)
5. **`data_governance`** (`openmetadata_governance_sync`) & **`statutory_reporting`** (`phase6_statutory_and_sem_exports`)

Click **Materialize all** on `eduoss_daily_elt_job` to run the entire Bronze → dbt → MinIO → BI snapshot → OpenMetadata → Phase 6 pipeline on demand.

### 3.2 Schedules, Sensors & Dynamic MAD Drift Profiling (`/automation`)

![Dagster Automation Schedules and Sensors](screenshots/dagster-automation.png)

Open **Automation** to inspect or toggle:
- **`daily_overnight_elt_schedule` (`30 3 * * *`, `03:30 AM` `America/New_York`):** Runs after SIS/PowerFAIDS (`01:00–02:30 AM`) and Slate (`03:00 AM`) batch windows complete.
- **`monthly_nsc_cohort_schedule` (`0 5 1 * *`, 1st of month `05:00 AM` `America/New_York`):** Triggers NSC StudentTracker 3.0 `H1`/`D1`/`T1` exchange & return audit.
- **`academic_calendar_milestone_sensor`:** Queries `dim_academic_calendar` so `'census'`, `'midterm'`, and `'eot'` snapshots fire on each career's true milestone dates.
- **`elt_failure_alert_sensor` (`@run_failure_sensor`):** Appends structured failures to `logs/dagster_failure_alerts.jsonl` and files a **`[P1_Critical]`** ticket in Frappe Helpdesk.
- **`frappe_quarantine_triage_sensor`:** Polls `quarantine_*` models and runs [`metadata_drift_profiler.py`](../02-elt-and-orchestration/orchestration/metadata_drift_profiler.py), which inspects `information_schema` dynamically and flags statistical drift via Modified Z-Score (`0.6745 * (x - median) / MAD`, flagging `|z| > 3.5` across 16 terms — zero hardcoded thresholds), writing `data/exports/data_drift_profile.json` and opening **`P2_Urgent`** / **`P3_Standard`** Frappe tickets for the owning Domain Steward.

---

## Stage 4 — Governance, Lineage, Business Glossary & Data Quality (`OpenMetadata`, `:8585`)

### 4.1 Deploy & Sync Governance Metadata

```bash
docker compose -f 03-data-governance/openmetadata/docker-compose.yml --profile governance up -d
# Wait until http://127.0.0.1:8585/api/v1/system/version responds (openmetadata-migrate runs automatically before server startup):
./.venv/bin/python 03-data-governance/scripts/load_openmetadata_governance.py
```

### 4.2 Step-by-Step Exploration in OpenMetadata (`http://127.0.0.1:8585`)

![OpenMetadata Dashboard Lineage](screenshots/openmetadata-ui.png)

Sign in with **`admin@open-metadata.org` / `admin`** (or inspect the provisioned campus accounts: `ir_analyst` [`DataSteward`], `provost_user` / `dean_eng_user` [`DataConsumer`]):
1. **End-to-End & Column-Level Lineage:** Search **`edu-oss Institutional Analytics (Certified)`** → click **Lineage** to trace `eduoss_sis_oltp` (Postgres tables/views) + `raw_external` (Slate/Canvas/NSC Bronze feeds) → `eduoss_university_analytics` (dbt Medallion models/snapshots with `catalog.json` DuckDB column types and column-level edges) → `eduoss_superset` (charts & table→dashboard edges), as well as **`gateway_dfw_risk_xgboost`** under **Explore → ML Models** (`eduoss_mlflow` table↔`mlModel` lineage when `--profile ml` is active).
2. **Schema, Sample Data (`L1`/`L2` Only), Profiler, Queries & Custom Properties:** Open any Gold table (e.g., `mart_census_control_totals`, `mart_ipeds_retention`) to inspect:
   - **Schema:** Column descriptions, linked **Glossary Terms**, and column-level `FERPA` / `Sensitivity` classification tags.
   - **Sample Data:** Live preview rows populated strictly for `L1_Public` and `L2_Internal` tables (`L3`/`L4` tables remain excluded).
   - **Profiler & Data Quality:** Column-level profiler distributions, native `testDefinitions`, and synced dbt pass/fail status across tested Gold tables.
   - **Queries, Retention Period & Custom Properties:** Governed SQL queries, institutional retention metadata, and custom governance attributes (`snapshot_grain`, `domain_owner`).
3. **Domains, Data Products & Canonical Ownership (`owners` + `reviewers`):** Click **Govern → Domains** (`Student_Records`, `Curriculum_and_Classes`, `Financial_Aid`, `Institutional_Reporting`) and **Settings → Teams** (`University_Registrar`, `Financial_Aid_Director`, `IR_Director`, `Provost_Academic_Affairs`, `CFO_Budget`, `CISO_Security`). Domain Steward teams populate native OpenMetadata `owners` across domains, data products, glossaries, services, databases, schemas, tables, queries, charts, dashboards, and APIs, while `ir_analyst` serves as glossary `reviewers`.
4. **Dual-Axis Classification (`Sensitivity` `L1`–`L4` & Orthogonal `FERPA` `T1`–`T4`):** Click **Govern → Classification** to inspect mutually exclusive statute-agnostic `Sensitivity` (`L1_Public`, `L2_Internal`, `L3_Confidential`, `L4_Restricted` — governing encryption, RBAC/RLS, and BI/AI eligibility) alongside orthogonal statutory `FERPA` (`T1_Non_FERPA`, `T2_Deidentified_Suppressed`, `T3_Directory_Info`, `T4_FERPA_Record` — governing 34 CFR Part 99 rules, column-level `T3_Directory_Info` on `sis_person_identity`/`stg_sis__students`, & `has_ferpa_directory_opt_out` escalation) from [`ferpa_classification_tags.yaml`](../03-data-governance/glossary/ferpa_classification_tags.yaml) & [`Data-Governance-Charter-and-FERPA-Policy.md`](../03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md).
5. **External API Catalog:** Click **Explore → APIs** to inspect `canvas_lms_api`, `slate_crm_api`, `nsc_studenttracker_api`, and `powerfaids_batch_api`.
6. **Higher-Ed Business Glossary (`Govern → Glossary`):**

![OpenMetadata Higher-Ed Business Glossary](screenshots/openmetadata-glossary.png)

Browse the governed institutional definitions synced from [`higher_ed_business_glossary.yaml`](../03-data-governance/glossary/higher_ed_business_glossary.yaml) (designed to grow over time through Domain Steward governance) and verified across all Gold & Semantic models via `pytest 03-data-governance/tests/test_glossary_semantic_parity.py`:
- **Census, Calendar & Credits:** `Official Census Headcount` (`headcount_by_student_campus` vs. `headcount_primary_plan` vs. `headcount_all_plans_duplicated`), `Student Credit Hours (SCH)` (`sch_by_class_campus`), `FTE Student`, `Dual-Enrolled / High School Student`, `Academic, Aid & Fiscal Calendar Spine`, `Two-Layer Term Snapshot & Dual-Control Restatement`
- **Student Success, Admissions & Grades:** `FTFT Cohort`, `Fall-to-Fall Retention Rate`, `6-Year Graduation Rate (150% Time)`, `Admissions Funnel, Admit Rate & Yield Rate`, `DFW Rate` (`amended_grade` vs. immutable `'eot'` `final_grade`), `Equity Gap`, `IPEDS Two-Question Race/Ethnicity Rollup`, `NCES ACTS 6-Year Admissions-to-Completion Cohort`
- **Finance, Surveys & Compliance:** `Net Tuition Revenue (NTR)` (`UNRESTRICTED_OP` discount vs. `RESTRICTED_ENDOW` aid), `Institutional Discount Rate`, `Pell / First-Gen Flag`, `Dual-Track Survey Frame, IRB & Contact Cooldown`, `Small-Cell Suppression Threshold` (`n < 10` primary + complementary)

**Data Products:** `IPEDS_Census_and_Retention` and `Executive_NTR_and_Budgets`.

---

## Stage 5 — Certified BI, Row-Level Security & SQL Lab (`Apache Superset`, `:8088`)

### 5.1 Deploy Superset & Run `bootstrap_superset.py`

```bash
docker compose -f 04-bi-and-analytics/superset/docker-compose.superset.yml --profile bi up -d
docker exec eduoss-superset superset db upgrade
docker exec eduoss-superset superset fab create-admin --username admin --firstname Admin --lastname User --email admin@eduoss.local --password admin
docker exec eduoss-superset superset init
docker exec -u 0 eduoss-superset pip install --no-cache-dir duckdb-engine
./.venv/bin/python 04-bi-and-analytics/superset/bootstrap_superset.py
```
`bootstrap_superset.py` exports `main_gold` + `main_semantic` into `data/university_lakehouse_bi.duckdb` using `STORAGE_VERSION 'v1.4.0'`, registers `eduoss_duckdb_bi`, configures the `okabeIto` palette + Redis cache (`superset_config.py`), builds multi-tab charts, creates SQL Lab Saved Queries, and provisions `EduOSS_Provost`, `EduOSS_IR_Analyst`, and `EduOSS_Dean_ENG` RLS roles.

### 5.2 Walk Through Certified Dashboard Tabs (`edu-oss Institutional Analytics (Certified)`)

![Apache Superset edu-oss Institutional Analytics (Certified)](screenshots/superset-dashboard.png)

Open **Dashboards → `edu-oss Institutional Analytics (Certified)`** (`/superset/dashboard/eduoss-executive-command-center/`). Use the left **Term Code** and **Student Campus** native cross-filters across all certified tabs:
1. **Tab 1 — `Enrollment & Census`:**
   - KPI Big Numbers: *Latest Fall Census Headcount*, *Latest Fall Instructional SCH*, *Latest Fall Gross Tuition*
   - Stacked Bars: *Unduplicated Census Headcount by Student Campus* (`headcount_by_student_campus`) vs. *Instructional SCH by Class Campus* (`sch_by_class_campus`)
   - WCAG Summary Table: *Census Control Totals Summary*
2. **Tab 2 — `Retention & Equity Gaps`:**
   - Grouped Bar: *Fall-to-Fall FTFT Retention by College & Pell*
   - WCAG Summary Table: *Disaggregated Retention & FERPA Suppression Detail* (`cohort_n_suppressed`, `suppression_status` masking `n < 10`)

   ![Superset Retention and Equity Gaps Tab](screenshots/superset-retention-tab.png)

3. **Tab 3 — `Course Bottlenecks & DFW`:**
   - Horizontal Bar: *Gateway & Developmental DFW Rate (%) by Subject*
   - WCAG Summary Table: *Course-Level Gateway Bottleneck Detail*
4. **Tab 4 — `Net Tuition & Aid`:**
   - Stacked Bar: *Net Tuition Revenue & Unfunded Discount by Academic Year*
   - Donut Chart: *Gross Tuition Share by Student Campus*
5. **Tab 5 — `Admissions & 6-Yr Grad`:**
   - Bar Chart: *CDS Section C — FTFT Admissions Funnel by Term* (`Prospect → Apply → Admit → Confirm → Matriculate`)
   - Bar Chart: *IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT*
6. **Tab 6 — `Integrated Planning, Quarterly Finance & R2T4`:**
   - NACUBO/IPEDS ending-year fiscal quarter alignment (`mart_ipeds_finance_quarterly`) and `34 CFR § 668.22` 60% R2T4 statutory withdrawal cliff tracking alongside Gateway DFW ML risk (`mart_ml_gateway_dfw_risk`).

### 5.3 Run All 5 SQL Lab Saved Queries & Verify BI Row-Level Security

![Apache Superset SQL Lab](screenshots/superset-sql-lab.png)

1. Open **SQL → Saved Queries** and run any of the 5 governed queries against `eduoss_duckdb_bi`:
   - `Official Census Headcount & SCH by Campus` (`main_semantic.sem_enrollment_kpis`)
   - `Fall-to-Fall FTFT Retention (FERPA Suppressed)` (`main_gold.mart_ipeds_retention`)
   - `Gateway & Developmental Course DFW Bottlenecks` (`main_gold.mart_course_bottlenecks`)
   - `Net Tuition Revenue (Unfunded Discount vs Endowed Aid)` (`main_gold.mart_net_tuition_aid`)
   - `Census Control Totals & Pell Career Audit` (`main_gold.mart_census_control_totals`)
2. **Verify BI Row-Level Security:** Sign out of `admin` and test both personas:
   - Sign in as **`provost_user` / `provost`** (`EduOSS_Provost`) → unrestricted access across all colleges (`10` rows on `mart_ipeds_retention` / `mart_course_bottlenecks`).
   - Sign in as **`dean_eng_user` / `deaneng`** (`EduOSS_Dean_ENG`) → Superset RLS filters `mart_ipeds_retention` (`entry_college_code = 'ENG'`) and `mart_course_bottlenecks` (`college_code = 'ENG'`) down to **`2` Engineering rows**.
3. Review [`04-bi-and-analytics/Campus-Data-Literacy-Guide.md`](../04-bi-and-analytics/Campus-Data-Literacy-Guide.md) for the **3-Tier BI Certification Ladder** (`Sandbox` → `Department Verified` → `Institutionally Certified`), 90-day stale Sandbox audit policy, Okabe-Ito accessibility standards, and `03:30 AM` refresh cadence.

---

## Stage 6 — Local Natural-Language Analytics (`EduAI`, `:8502`)

Launch **EduAI** standalone anytime with `make eduai` (or via `make quickstart FULL=1`) and open `http://127.0.0.1:8502`:

![EduAI Local Assistant](screenshots/eduai-assistant.png)

Implemented in [`eduai_engine.py`](../04-bi-and-analytics/ai_assistant/eduai_engine.py) and [`web_app.py`](../04-bi-and-analytics/ai_assistant/web_app.py):

### 6.1 Try Governed Prompts & Sensitivity Guardrails
1. **Allowed Level 1/2 Queries (click any starter card or type in the composer):**
   - *"How many students and credit hours did we have by campus in Fall 2025?"* → Maps `Fall 2025` to `term_code = '20253'` and queries `main_semantic.sem_enrollment_kpis` (`snapshot_type = 'census'`).
   - *"How do Fall-to-Fall freshman retention rates compare by college and Pell status?"* → Queries `main_gold.mart_ipeds_retention` including `cohort_n_suppressed` and `suppression_status`.
   - *"Which gateway or developmental subjects have the highest drop, fail, or withdrawal rates?"* → Queries `main_gold.mart_course_bottlenecks`.
2. **Blocked Level 3/4 Prompts (verify zero leakage):**
   - *"Can you list student SSNs and legal names?"* → Immediately rejected by `_preflight_question_check` and `FORBIDDEN_SQL_TABLES` / `FORBIDDEN_SQL_SCHEMAS` (`raw_sis`, `raw_external`, `sis_*`, `main_silver`, `mart_acts_cohort_extract`, `fct_survey_frame`, `quarantine_*`, DDL/DML writes).
3. **Server-Enforced RBAC & `:memory:` RLS:**
   The active role (`provost_user`, `ir_analyst_user`, `dean_eng_user` [`ENG`]) is enforced server-side via `X-Eduoss-Role` (IdP proxy header) or `IR_AI_ROLE` (never selectable in the UI). The Dean role cannot query `mart_net_tuition_aid` and executes inside an isolated `:memory:` DuckDB RLS sandbox.
4. **Post-Execution `n < 10` Suppression & Dual Audit Logs:**
   - `_suppress_small_cells()` masks any ad-hoc count cell `1–9` as `"Suppressed (n < 10)"`.
   - The **RECENT QUERIES** sidebar and top-4 starter cards read a **role-scoped 20-entry rolling ledger** (`data/exports/ai_query_ledger.jsonl`, protected by `threading.Lock`), while every `ok` and `blocked` attempt is permanently appended to `data/exports/ai_query_audit.jsonl`.
5. **One-Click Frappe + Superset Escalation (`Submit for verification`):**
   Click **Submit for verification** under any Sandbox answer to:
   - Create a `[Sandbox]` Saved Query in **Superset SQL Lab** (`http://127.0.0.1:8088/sqllab/?savedQueryId=...`).
   - File a `P3_Standard` `HD Ticket` in **Frappe Helpdesk** (`:8089`) routed to the owning OpenMetadata Domain Steward queue (`University_Registrar`, `Provost_Academic_Affairs`, `CFO_Budget`, or `IR_Director`) with OpenMetadata and Superset cross-links, returning **Open Ticket #<id> ↗** and **Open in Superset SQL Lab ↗** buttons.

---

## Stage 7 — Service Delivery, Knowledge Base & Agile PM (`Frappe Helpdesk :8089` + `Zensical :3080`)

### 7.1 Deploy & Seed Frappe Helpdesk and the Zensical Data Cookbook

```bash
./.venv/bin/python 05-service-delivery-and-pm/ticketing/build_cookbook.py
docker compose -f 05-service-delivery-and-pm/ticketing/docker-compose.itsm.yml --profile itsm up -d \
  frappe-redis-cache frappe-redis-queue frappe-backend frappe-websocket frappe-queue-short frappe-scheduler frappe-frontend cookbook
./.venv/bin/python 05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py
```
`build_cookbook.py` builds the **Zensical Data Cookbook** (`http://127.0.0.1:3080`) for IR analysts and analytics engineers from `kb-sops/`, dbt schemas, governance policies, and `higher_ed_business_glossary.yaml`, while `seed_frappe_helpdesk.py` runs `setup_complete`, strips upstream SaaS defaults, applies the Kanban layout fix, enforces Light theme, and provisions:
- **Domain Steward Teams:** `ir-core-analytics`, `ir-steward-registrar`, `ir-steward-finaid`, `ir-steward-curriculum`
- **Persona Accounts:** `admin@eduoss.local` (`System Manager` + `Agent`), `ir_analyst@eduoss.local` (`System User` with `Agent` + `Agent Manager`; password `analyst`), and `provost_user@eduoss.local` (`provost`), `dean_eng_user@eduoss.local` (`deaneng`) (`Website User` with `HD Customer` requester-only access)
- **4-Tier SLAs & Intake Ticket Types:** `P1_Critical` (≤1h / ≤4h), `P2_Urgent` (≤4h / 1–2d), `P3_Standard` (≤1d / 5–7d), `P4_Strategic` (Scheduled / Quarterly) across `Ad-Hoc Data Request`, `Dashboard Access or Bug`, `External Institutional Survey`, `Campus Human-Subjects Survey`, and `Strategic Project Proposal` ([`intake_schemas.yaml`](../05-service-delivery-and-pm/ticketing/intake_schemas.yaml))
- **Seeded Tickets, Requester Deflection KB Articles (`FAQ`, `Policy`, `Campus Data Literacy`, `EduAI Guide`), & Saved Replies**

### 7.2 Step-by-Step Tour of Frappe Views & Zensical Cookbook

1. **Helpdesk Portal (`http://127.0.0.1:8089/helpdesk`) & Zensical IR Cookbook (`http://127.0.0.1:3080`):**

![Frappe Helpdesk Portal](screenshots/frappe-helpdesk.png)

   Browse **SLA Alerts**, click **Knowledge Base** for campus requester deflection guides, and open any ticket to insert a Saved Reply (`Census vs Live Banner Delta`, `FERPA Small-Cell (n under 10) Suppression`, `Campus Survey IRB and Cooldown Gate`). Use **EduOSS Cookbook (`/cookbook/`)** for internal IR & analytics engineering SQL recipes, Medallion catalogs, Business Glossary, self-hosted Mermaid diagrams, and live audited SOP editing:

![EduOSS Cookbook Business Glossary](screenshots/cookbook-home.png)

![EduOSS Cookbook Overnight ELT & Mermaid Architecture](screenshots/cookbook-architecture.png)

2. **`EduOSS Hub` Workspace (`/hub/` → `/app/eduoss-hub`, restricted to `Agent` / `Agent Manager` / `System Manager`):**

![Frappe EduOSS Hub Workspace](screenshots/frappe-eduoss-hub.png)

   Central analyst launchpad linking directly to **Superset Analytics**, **EduAI Query Assistant**, **Dagster Orchestration**, **Triage Kanban Board**, **OpenMetadata Governance**, and **Zensical Data Cookbook**, plus live number cards and charts.

3. **`EduOSS Kanban` (`/kanban/` → `http://127.0.0.1:8089/app/hd-ticket/view/kanban/EduOSS%20Kanban`):**

![Frappe EduOSS Kanban](screenshots/frappe-kanban-board.png)

   Drag tickets across `Open` → `In Progress` → `On Hold` → `QA` → `Closed` for quarantine alerts (`frappe_webhook_router.py`), AI sandbox escalations, and statutory filings alongside the 12-week Scrumban plan (`WIP Limit: 2/analyst`, 4 Epics, 16 stories) in [`slate_crm_migration_roadmap.md`](../05-service-delivery-and-pm/roadmap/slate_crm_migration_roadmap.md).

   **Automated Quarantine Webhook Routes ([`frappe_webhook_router.py`](../05-service-delivery-and-pm/ticketing/frappe_webhook_router.py)):**
   - `CENSUS_CONTROL_RECONCILIATION_VARIANCE` → `P2` (`University_Registrar`, dual-control required)
   - `UNMAPPED_PROGRAM_OR_CIP_CODE` → `P3` (`Provost_Academic_Affairs`)
   - `UNMAPPED_FUND_CODE` → `P2` (`Financial_Aid_Director`)
   - `ORPHAN_DISBURSED_AID` → `P2` (`Financial_Aid_Director`, Title IV R2T4 review)
   - `DUAL_CONTROL_SNAPSHOT_RESTATEMENT` → `P2` (`IR_Director`, dual-control required)
   - `CAMPUS_SURVEY_COOLDOWN_VIOLATION` → `P3` (`IR_Director`)

4. **`EduOSS PM Dashboard` (`http://127.0.0.1:8089/app/dashboard-view/EduOSS%20PM%20Dashboard`):**

![Frappe EduOSS PM Dashboard](screenshots/frappe-pm-dashboard.png)

   Monitor operational load across 2 number cards (*Open IR Work Items*, *P1 & P2 Urgent Items*) and 4 charts (*Workload by Domain Steward Team*, *Work Mix by Intake Type*, *Ticket Status Pipeline*, *Priority Distribution*).

---

## Stage 8 — Statutory Reporting, Accreditation & Integrated Planning

Run and inspect every Phase 6 regulatory pipeline in [`06-federal-reporting-accreditation-plan/`](../06-federal-reporting-accreditation-plan/):

1. **Federal IPEDS, ACTS & Common Data Set (`dbt` Gold Marts):**
   - `main_gold.mart_ipeds_fall_enrollment_gr`: Disaggregated EF & 150% GR by race/ethnicity, sex, FT/PT, and Pell.
   - `main_gold.mart_ipeds_ef_key_value_upload`: NCES DCS flat-file upload strings (`UNITID|SURVSECT=EF1|PART=A|...`).
   - `main_gold.mart_acts_cohort_extract`: 6-year student-level admissions/aid/completion cohort formatted for the NCES ACTS Aggregator Tool.
   - `main_gold.mart_cds_enrollment_admissions`: Automated Common Data Set Sections B & C.
2. **State SLDS Flat-File Export & 10-Rule Pre-Submission Validator:**
   ```bash
   ./.venv/bin/python 06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
   ```
   Generates `data/exports/state_slds_20253.psv` and `data/exports/state_slds_20253_edit_checks.json` validating all 10 pre-submission rules (`SLDS-01` valid 6-digit CIP, `SLDS-02` residency flag `R/N/E/F/M/U`, `SLDS-03` IPEDS race 1–9, `SLDS-04` valid campus code, `SLDS-05` non-negative SCH, `SLDS-06` FT/PT load consistency, `SLDS-07` degree/award level match, `SLDS-08` no duplicate `(person_id, career_id, term_code)`, `SLDS-09` age/DOB bounds, `SLDS-10` control-total parity).
3. **NSC StudentTracker 3.0 Cohort Exchange (`H1`/`D1`/`T1`):**
   ```bash
   ./.venv/bin/python 06-federal-reporting-accreditation-plan/nsc/nsc_studenttracker_exchange.py
   ```
   Outputs `data/exports/nsc_st3_request_20203.txt` (`H1` header, `D1` fixed-width cohort detail, `T1` trailer count) and `data/exports/nsc_st3_return_audit.json`.
4. **5-Year SEM Cohort-Survival & Net Tuition Revenue Forecast:**
   ```bash
   ./.venv/bin/python 06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py
   ```
   Models 5-year headcount, retention, 6-year graduation, state PBF, and Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) across `Baseline`, `Target`, and `Downside` scenarios (`data/exports/sem_5yr_forecast.json`).
5. **Accreditation Evidence-as-Code, Master Calendar & 21-KPI Strategic Plan Scorecard:**
   ```bash
   ./.venv/bin/python 06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py
   ```
   Updates [`Accreditation-Evidence-Matrix.md`](../06-federal-reporting-accreditation-plan/Accreditation-Evidence-Matrix.md) from `manifest.json` + `run_results.json`, complementing [`Master-Reporting-Calendar.md`](../06-federal-reporting-accreditation-plan/Master-Reporting-Calendar.md) and [`Strategic-Plan-KPI-Scorecard.md`](../06-federal-reporting-accreditation-plan/Strategic-Plan-KPI-Scorecard.md) (21 KPIs across 8 institutional pillars + STEEP environmental scanning).

---

## Stage 9 — Executive Strategy, TCO, HECVAT 4 & RACI

Review the executive & procurement deliverables in [`07-executive-strategy-and-tco/`](../07-executive-strategy-and-tco/):
- [`3-Year-Modernization-Memo.md`](../07-executive-strategy-and-tco/3-Year-Modernization-Memo.md) — 3-year institutional roadmap from ERP replicas to dual-server lakehouse & governed BI.
- [`5-Year-TCO-Model.md`](../07-executive-strategy-and-tco/5-Year-TCO-Model.md) & [`tco_calculator.py`](../07-executive-strategy-and-tco/tco_calculator.py) — OMB A-94 / GASB 96 / TBM 5-year financial comparison (`$1.26M` OSS + local AI vs. `$2.54M` commercial SaaS = 50.4% hard savings / 26.1%–54.0% constant-dollar sensitivity band + standalone scenario calculator and non-additive 1.2 FTE/yr reclaimed).
- [`HECVAT-4-RFP-Rubric.md`](../07-executive-strategy-and-tco/HECVAT-4-RFP-Rubric.md) — 15-point procurement scoring rubric (FERPA, GLBA, ADA Title II / WCAG 2.1 AA, open exit portability, AI zero-training).
- [`Org-Chart-and-Central-IT-RACI.md`](../07-executive-strategy-and-tco/Org-Chart-and-Central-IT-RACI.md) — 6-FTE slim-team structure (ED/AD-led governance; BI split across Analysts & Data Engineers) + Central IT RACI preventing shadow IT.

---

## Stage 10 — Tabularis Web DBM, Engineering Workbench & Zero-Trust Verification

### 10.1 Web SQL Portal (`Tabularis Web`) + VS Code Engineering Workbench

- **Role-Isolated Web SQL & DBM Portal (Tabularis Web — `:8978` / `/dba/` `--profile admin`):** Analysts and DBAs use **Tabularis Web** (`deploy/tabularis.Dockerfile`, Apache-2.0) for SQL Notebooks (with charts), Visual `EXPLAIN` plan graphs, Visual Query Builder, DDL generation, and inline grid editing across PostgreSQL (`sis-postgres` direct for `Admin`, `sis-pgbouncer` `NOBYPASSRLS` for `Analyst`) and `L1`/`L2` `university_lakehouse_bi.duckdb`.

![Tabularis Web DBM Portal](screenshots/tabularis-dba.png)

- **Zero-Download Tabularis → VSCodium `L2` Parquet Handoff:** Both Tabularis (`BI DuckDB` connection, `/exports/ml`) and VSCodium (`/home/eduoss/workspace/exports` and `/app/data/exports/ml`) share the `L2`-only `data/exports/ml/` folder (plus `workspace/sql/` for reusable `.sql` scripts — `:ro` on `tabularis-analyst`, `:rw` on Admin `tabularis` and VSCodium) while keeping `L3`/`L4` statutory exports and `ai_query_audit.jsonl` strictly unmounted. Run `COPY (SELECT ...) TO '/exports/ml/cohort.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);` inside Tabularis DuckDB (see [`workspace/sql/01_gateway_bottlenecks_to_parquet.sql`](../workspace/sql/01_gateway_bottlenecks_to_parquet.sql)) and read `/home/eduoss/workspace/exports/cohort.parquet` immediately in VSCodium via DuckDB or PyArrow with zero local downloads.
- **Engineering Workbench (`VSCodium Open-Remote-SSH`, `Remote - SSH`, Campus VDI & `--profile ide`) & MLflow Tracking (`/mlflow/`):** Analytics engineers authoring dbt models, SQLFluff-linted SQL, and Python pipelines can open the repository locally, via **VSCodium `Open-Remote-SSH`** / **VS Code `Remote - SSH`**, or in browser **VSCodium Web (`--profile ide`)** at `https://<host>/ide/`, and inspect calibrated `XGBoost` gateway DFW runs & `TreeSHAP` model cards in **MLflow (`/mlflow/`)**:

![VSCodium ML and dbt Engineering Workbench](screenshots/vscodium-ide.png)

![MLflow Gateway DFW Experiment Tracking](screenshots/mlflow-tracking.png)
- **5 Governed SQL Snippets ([`.vscode/eduoss.code-snippets`](../.vscode/eduoss.code-snippets)):** Type `ir-census-hc`, `ir-ftft-retention`, `ir-dfw-bottlenecks`, `ir-net-tuition`, or `ir-census-control` in any `.sql` file.
- **6 Built-in Tasks ([`.vscode/tasks.json`](../.vscode/tasks.json)):** Run `edu-oss: dbt build`, `Refresh Superset BI Snapshot & Dashboard`, `Sync OpenMetadata Governance`, `Run Phase 6 SLDS + SEM + Accreditation`, `Start EduAI (:8502)`, or `Run All Lint & Pytest Guardrails` from **Terminal → Run Task**.

### 10.2 Zero-Trust Campus Reverse Proxy, Encrypted Backups & Full Verification Suite

- **Campus IdP Reverse-Proxy, Web SQL & Browser IDE:** Use [`deploy/Caddyfile`](../deploy/Caddyfile) + `oauth2-proxy` in [`deploy/docker-compose.prod.yml`](../deploy/docker-compose.prod.yml) (`make prod-up`) to protect `/eduai/*`, `/dba/*` (Tabularis Web `--profile admin`), `/dagster/*`, `/superset/*`, `/helpdesk/*`, `/app/*`, `/governance/*`, `/mlflow/*`, and optional `/ide/*` (`--profile ide`) while stripping spoofed `X-Eduoss-Role` and `X-Tabularis-*` headers.
- **Encrypted Backups & Non-Destructive Restore Drill:** `offen/docker-volume-backup` pauses stateful volumes cleanly (`stop-during-backup=true`), GPG-encrypts archives, and uploads to versioned MinIO `lakehouse-backups`; run `make restore-drill` (`scripts/restore_drill.sh`) to verify `pg_isready`, `dbt build`, and RPO/RTO metrics non-destructively.
- **GitHub Actions CI ([`.github/workflows/dbt_ci.yml`](../.github/workflows/dbt_ci.yml)):** Runs `ruff`, `sqlfluff`, deterministic `--scale ci` Postgres/MinIO seeding, `dlt`, unified `dbt build`, Phase 6 SLDS/SEM/Accreditation pipelines, and `pytest` on every push and pull request.
- **Run Full Local Verification:**
  ```bash
  make lint         # ruff check . + sqlfluff lint
  make test         # pytest across Phases 1, 3, 4, 5 & 6
  make verify SUITE=smoke   # Health-check live consoles + EduAI role-scoped RLS
  make pdf          # Re-render edu-oss-playbook.pdf from docs/edu-oss-playbook.html
  ```

### 10.3 Stopping, Resuming & Resetting the Stack

- **End-of-day pause (gracefully stops Dagster/EduAI via PID files and pauses all 4 Compose stacks while preserving data):**
  ```bash
  make stop
  # Optional on macOS to reclaim VM memory:
  colima stop
  ```
- **Fast resume without re-seeding (resumes paused/preserved Compose stacks + PID-tracked Dagster & EduAI; use `make start CORE=1` for Phase 1 only):**
  ```bash
  make start
  ```
- **Clean teardown (removes Compose containers and bridge networks while preserving named DB/MinIO volumes):**
  ```bash
  make down
  ```
- **Factory reset (deletes named volumes, DuckDB snapshots, exports, and logs for a clean `make quickstart FULL=1`):**
  ```bash
  make reset
  ```
