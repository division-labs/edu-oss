# Pipeline Workflow Walkthrough (`edu-oss`)

This walkthrough follows data through the standard `edu-oss` institutional pipeline from source to decision:

**Server 1 (PostgreSQL ODS & RLS)** -> **Server 2 (MinIO, `dlt` & dbt Medallion)** -> **Dagster Orchestration** -> **OpenMetadata Governance** -> **Superset BI & EduAI** -> **Frappe Helpdesk & Cookbook** -> **Analyst Workbench, Statutory Filings & Operations**

Every console sits behind Caddy HTTPS and OIDC at `https://localhost/`. For host prerequisites, Windows PowerShell verbs, and optional Compose profiles, see [`docs/QUICKSTART.md`](./QUICKSTART.md). For connecting live campus ERPs and running parallel shadow reconciliation, see [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md).

---

## Launch & Portal Entry Point (`https://localhost/`)

Clone the repository and bring up the full demo stack in two commands:

```bash
make bootstrap
make demo-up
```

On Windows PowerShell (no `make` required), run `python scripts/eduoss_cli.py bootstrap` followed by `python scripts/eduoss_cli.py demo-up`. `demo-up` pulls prebuilt multi-arch GHCR images, loads the synthetic university dataset, builds the dbt Medallion lakehouse, and provisions every console behind Caddy TLS (`:443`).

Open `https://localhost/`, accept Caddy's local self-signed certificate once, and sign in with any of the four clickable Demo personas on the Dex login screen:

![edu-oss Platform Portal](screenshots/portal-home.png)

| Portal Route | Console | Demo Personas | Pipeline Role |
| :--- | :--- | :--- | :--- |
| `/` | Platform Portal | All roles | Role-scoped launchpad, calendar status, and Sign out |
| `/minio/` | MinIO Console | `admin` | Versioned Bronze, Gold, ML, and encrypted backup buckets |
| `/dagster/` | Dagster OSS | `admin`, `ir_analyst` | Term-partitioned ELT runs, overnight schedules, and drift sensors |
| `/governance/` | OpenMetadata | `admin`, `ir_analyst`, `provost_user` | End-to-end lineage, Domain Stewards, glossary, and sensitivity tags |
| `/superset/` | Apache Superset | All roles | Certified multi-tab dashboards, college RLS, and SQL Lab |
| `/eduai/` | EduAI | All roles | Local Ollama Text-to-SQL gated to `L1`/`L2` views with ticket escalation |
| `/helpdesk/`, `/help/`, `/kanban/`, `/hub/` | Frappe Helpdesk | All roles (agents vs. customers) | 4-tier SLA intake, customer portal, Scrumban board, and analyst hub |
| `/projects/` | Projects | `admin`, `ir_analyst` | Internal IR/data team Epics, term-card Gantt timeline, SOP cycles, Work Reports, and effort scales (hidden from `provost_user`/`dean_eng_user` by default) |
| `/cookbook/` | EduOSS Cookbook | All roles | Editable SQL recipes, Medallion catalog, glossary, and SOP runbooks |
| `/dba/` | Tabularis Web | `admin` (full), `ir_analyst` (RO) | Role-isolated web SQL, visual EXPLAIN, and `L2` Parquet export |
| `/ide/` | VSCodium Web | `admin`, `ir_analyst` | Browser workbench for dbt, SQLFluff, Python, and `L2` ML notebooks |
| `/mlflow/` | MLflow | `admin`, `ir_analyst` | Experiment tracking, model registry, and fairness artifacts |

Demo credentials: `admin@eduoss.local` / `admin` (`Admin`), `ir_analyst@eduoss.local` / `analyst` (`Analyst`), `provost_user@eduoss.local` / `provost` (`Provost`), and `dean_eng_user@eduoss.local` / `deaneng` (`Dean`).

---

## Step 1: Source & Reporting Copy (Server 1: PostgreSQL 16 + PgBouncer)

In production, `edu-oss` never replaces or writes back to campus ERPs. Read-only extracts land in PostgreSQL 16 behind PgBouncer (`postgres_ods`) so heavy reporting queries stay off live registration systems while IR governs conformed views and row-level change history (`ods_audit.change_history`).

In demo mode, Server 1 runs a deterministic 3NF synthetic university schema ([`01-oltp-olap-and-dba/sql/init_sis_oltp.sql`](../01-oltp-olap-and-dba/sql/init_sis_oltp.sql)) covering person identity, academic careers, term records, effective-dated program/plan stacks, declaratively partitioned course registrations, financial aid awards, admissions milestones, completions, transfer credits, and append-only CDC event ledgers.

Database-layer RBAC and Row-Level Security ([`01-oltp-olap-and-dba/sql/rls_policies.sql`](../01-oltp-olap-and-dba/sql/rls_policies.sql)) enforce boundaries before data ever reaches BI:
- `role_ir_admin` administers the schema.
- `role_ir_analyst` (`NOBYPASSRLS`) queries curated views via PgBouncer.
- `role_dean_engineering` is restricted to `college_code = 'ENG'` and holds zero privileges on `sis_financial_aid_awards`.

To verify database-layer isolation live against the running Postgres and PgBouncer containers:

```bash
make test LIVE=1
```

---

## Step 2: Bronze Extraction, Object Storage & Medallion Transformation (Server 2)

Server 2 separates columnar analytical scans from Server 1 by pairing MinIO object storage with DuckDB and dbt Core (`02-elt-and-orchestration/`).

### Versioned Object Storage (`https://localhost/minio/`)

Sign in as `admin` and open `/minio/`:
- `lakehouse-bronze` stores raw term-partitioned Zstd Parquet extracts.
- `lakehouse-gold` stores versioned Gold mart Parquet snapshots (click **Show Versions** on any object to confirm versioning).
- `lakehouse-backups` receives GPG-encrypted volume archives from `offen/docker-volume-backup`.

![MinIO Gold Bucket](screenshots/minio-console.png)

### `dlt` Bronze Ingestion & dbt Core Medallion Models

`dlt` extracts Server 1 SIS tables (`raw_sis.*`) alongside external campus feeds (Canvas LMS, Slate CRM, NSC StudentTracker 3.0, and PowerFAIDS in `raw_external.*`). Unified dbt Core (`02-elt-and-orchestration/university_analytics/`) then builds the Medallion schemas inside `data/university_lakehouse.duckdb`:

- **Silver Staging (`main_silver_staging`):** 1-to-1 typing, standardization, and IPEDS two-question race/ethnicity rollup (`L3_Confidential` / `L4_Restricted`).
- **Silver Intermediate & Quarantine (`main_silver`, `main_quarantine`):** Identity resolution, effective-dated program stack ranking, entering cohort assignment, and quarantine tables that isolate unmapped programs or orphan aid without silently dropping students.
- **Silver Snapshots (`main_snapshots`):** Immutable SCD Type 2 `'census'`, `'midterm'`, and `'eot'` snapshots so historical filings remain reproducible even after post-term grade changes.
- **Gold Marts & Semantic Layer (`main_gold`, `main_semantic`):** Institutional census control totals, retention and graduation marts with `n < 10` primary and complementary FERPA suppression (`macros/ferpa_suppression.sql`), course DFW bottlenecks, Net Tuition Revenue, integrated planning and refresh calendars, statutory IPEDS/ACTS/CDS marts, and role-qualified Semantic views separating `student_campus_code` from `class_campus_code`.
- **Certified BI Perimeter:** `bi_duckdb_snapshot` exports only `L1_Public` and `L2_Internal` Gold and Semantic views into `data/bi/university_lakehouse_bi.duckdb` (`:ro` for Superset and EduAI), while `L3`/`L4` student-level tables stay strictly isolated.

To rebuild and test all dbt models, snapshots, and singular reconciliation gates locally:

```bash
make dbt-build
make reconcile
```

---

## Step 3: Overnight Orchestration, Schedules & Drift Sensors (`https://localhost/dagster/`)

Dagster OSS coordinates the full pipeline as software-defined assets (`02-elt-and-orchestration/orchestration/definitions.py`). Sign in as `admin` or `ir_analyst` and open `/dagster/`.

### Asset Catalog & On-Demand Materialization

Open **Assets** to inspect asset groups across the pipeline (`bronze_ingestion`, dbt Medallion models, `gold_distribution`, `bi_serving`, `data_governance`, and `statutory_reporting`). You can materialize the full `eduoss_daily_elt_job` on demand or inspect individual asset freshness and lineage.

![Dagster Asset Catalog](screenshots/dagster-asset-lineage.png)

### Schedules, Calendar Milestones & Automated Drift Triage

Open **Automation** to review the recurring schedules and event sensors:
- **`daily_overnight_elt_schedule` (`03:30 AM`):** Runs after overnight ERP and SaaS batch windows finish.
- **`monthly_nsc_cohort_schedule`:** Runs the monthly NSC StudentTracker 3.0 exchange and return audit.
- **`academic_calendar_milestone_sensor`:** Watches `dim_academic_calendar` so `'census'`, `'midterm'`, and `'eot'` snapshots trigger on each career's official milestone dates.
- **`elt_failure_alert_sensor`:** Logs structured failures and opens a `P1_Critical` ticket in Frappe Helpdesk.
- **`frappe_quarantine_triage_sensor`:** Polls quarantine models and runs [`metadata_drift_profiler.py`](../02-elt-and-orchestration/orchestration/metadata_drift_profiler.py) (Modified Z-Score via Median Absolute Deviation across terms, zero hardcoded thresholds), routing anomalies to the owning Domain Steward queue in Frappe.

![Dagster Automation Schedules and Sensors](screenshots/dagster-automation.png)

---

## Step 4: Governance, Lineage & Shared Definitions (`https://localhost/governance/`)

OpenMetadata keeps the technical pipeline tied to campus ownership and shared definitions. Sign in as `admin`, `ir_analyst`, or `provost_user` and open `/governance/`.

### End-to-End Lineage & Dual-Axis Classification

Search for **`edu-oss Institutional Analytics (Certified)`** and open its **Lineage** tab to trace data from Postgres and external APIs through dbt Medallion models into Superset charts and dashboards (and MLflow models when `--profile ml` is active).

![OpenMetadata Dashboard Lineage](screenshots/openmetadata-ui.png)

While exploring tables and domains:
- **Sample Data & Profiler:** Live sample rows appear only for `L1_Public` and `L2_Internal` Gold tables. `L3_Confidential` and `L4_Restricted` tables remain excluded.
- **Dual-Axis Tags:** Inspect **Govern -> Classification** for orthogonal `Sensitivity` (`L1_Public` through `L4_Restricted`) and statutory `FERPA` (`T1_Non_FERPA` through `T4_FERPA_Record`) classifications defined in [`Data-Governance-Charter-and-FERPA-Policy.md`](../03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md).
- **Domains & Teams:** Inspect **Govern -> Domains** and **Settings -> Teams** to see how Domain Steward teams (`University_Registrar`, `Financial_Aid_Director`, `Provost_Academic_Affairs`, `CFO_Budget`, `IR_Director`, `CISO_Security`) own schemas, tables, dashboards, and glossary terms.

### Higher-Ed Business Glossary

Open **Govern -> Glossary** to review institutional definitions synced from [`higher_ed_business_glossary.yaml`](../03-data-governance/glossary/higher_ed_business_glossary.yaml) (headcount variants, SCH by class campus, FTFT cohorts, DFW rates, Net Tuition Revenue, small-cell suppression, and snapshot restatement policy), enforced in CI by `test_glossary_semantic_parity.py`.

![OpenMetadata Higher-Ed Business Glossary](screenshots/openmetadata-glossary.png)

---

## Step 5: Certified BI, Row-Level Security & Local AI

Once data is built, tested, and cataloged, campus leaders and analysts consume it through Apache Superset and EduAI, both restricted to the `L1`/`L2` BI snapshot.

### Certified Dashboards & Row-Level Security (`https://localhost/superset/`)

Open **Dashboards -> `edu-oss Institutional Analytics (Certified)`**. The dashboard uses colorblind-safe Okabe-Ito palettes, WCAG-accessible summary tables, and tab-scoped native filters across six tabs:

1. **Enrollment & Census:** Unduplicated headcount by student campus alongside instructional SCH by class campus.
2. **Retention & Equity Gaps:** Fall-to-fall FTFT retention by college and Pell status with `n < 10` FERPA suppression.
3. **Course Bottlenecks & DFW:** Gateway and developmental DFW rates by subject and course.
4. **Net Tuition & Aid:** Unfunded institutional discount vs. restricted endowed aid across academic years.
5. **Admissions & 6-Yr Grad:** CDS Section C admissions funnel and IPEDS 150% 6-year graduation rates.
6. **Integrated Planning, Quarterly Finance & R2T4:** NACUBO fiscal quarters, `34 CFR § 668.22` R2T4 withdrawal cliff tracking, and gateway DFW ML risk.

![Apache Superset edu-oss Institutional Analytics (Certified)](screenshots/superset-dashboard.png)

Switch to the **Retention & Equity Gaps** tab to inspect suppressed small cells (`cohort_n_suppressed` and `suppression_status`). To verify BI Row-Level Security live, sign out at `/` and sign back in as `dean_eng_user@eduoss.local` (`deaneng`). Superset restricts the Engineering Dean strictly to `ENG` rows across retention and bottleneck charts, while `provost_user@eduoss.local` (`provost`) sees all colleges.

![Superset Retention and Equity Gaps Tab](screenshots/superset-retention-tab.png)

### Governed SQL Lab (`https://localhost/sqllab/`)

Sign in as `admin` or `ir_analyst` and open **SQL -> Saved Queries** (or `/sqllab/?savedQueryId=1`) to run governed starter queries directly against `eduoss_duckdb_bi` (or `eduoss_duckdb_analyst` for read-only analyst Silver/snapshot access). Click **Run** to execute and export governed results or promote a query into a chart slice.

![Apache Superset SQL Lab](screenshots/superset-sql-lab.png)

### Local Natural-Language Analytics & Escalation (`https://localhost/eduai/`)

Open `/eduai/` to ask campus questions in plain English via local Ollama (model-agnostic, defaulting to `gemma4:26b` on campus hardware so zero prompts leave the institution):

![EduAI Local Assistant](screenshots/eduai-assistant.png)

Try three tests to verify routing and guardrails:
1. **Allowed `L1`/`L2` Data prompt (`Auto` or `Data`):** Ask *"How many students and credit hours did we have by campus in Fall 2025?"* EduAI resolves `Fall 2025` to `term_code = '20253'`, validates the generated SQL via `sqlglot` AST checks against `manifest.json`, queries only `L1`/`L2` Gold/Semantic views, and masks any count cell `1–9` as `"Suppressed (n < 10)"`.
2. **Cookbook Policy Q&A (`Auto` or `Cookbook`):** Ask *"How do we handle a post-freeze census restatement?"* One-shot System-1 routing retrieves the SOP section via hybrid SQLite FTS5 + EmbeddingGemma RAG, cites deep-linked Cookbook `Sources` chips, and records `👍 / 👎` feedback keyed to a zero-PII `query_id`.
3. **Blocked `L3`/`L4` prompt & one-click escalation:** Ask *"Can you list student SSNs and legal names?"* EduAI rejects the request preflight and appends the blocked attempt to the hash-chained audit ledger (`data/audit/ai_query_audit.jsonl`). Click **Submit for verification** under any Data answer to save a `[Sandbox]` query in Superset SQL Lab and open a `P3_Standard` verification ticket in Frappe Helpdesk routed to the owning Domain Steward team. Both `/` and `/eduai/` display a quiet freshness line backed by `platform_status.json`.

---

## Step 6: Service Delivery, Team Triage & Institutional Memory

Questions, escalations, and automated Dagster quarantine alerts all converge in Frappe Helpdesk and the EduOSS Cookbook so institutional knowledge stays searchable instead of trapped in email threads.

### Ticket Queue & Customer Portal (`https://localhost/helpdesk/` and `/help/`)

Requesters (`provost_user`, `dean_eng_user`) land on the clean Customer Portal (`/help/`), where typing a subject like `Census` surfaces RediSearch Knowledge Base deflection articles before a ticket is even filed. Analysts and admins triage incoming work in `/helpdesk/tickets` across 4 SLA tiers (`P1_Critical` through `P4_Strategic`), Domain Steward teams, and prebuilt Saved Replies.

![Frappe Helpdesk Ticket Queue](screenshots/frappe-helpdesk.png)

### Projects & SOP Cycles (`https://localhost/projects/`)

Open `/projects/` (or the lower-left **Projects** corner trigger on the Portal) to plan Epics on a calendar-anchored Gantt timeline (`Month`, `Term`, and `Year` views with rolling lookbacks), launch recurring statutory or operational cycles from `SOP Cycles`, toggle per-Epic Cookbook SOP checklists without altering shared templates, review flow-derived `Work Report` metrics across `Month`, `Term`, `Fiscal Qtr`, and `Fiscal Year` slices, and configure opt-in `Effort Scales`. Linked Frappe tickets sync bidirectionally via `custom_epic_id` and date fields, and concurrent edits use shared SQLite WAL leases (`60s` inactivity release) with non-destructive conflict recovery.

### Scrumban Triage Board (`https://localhost/kanban/`)

Open `/kanban/` to drag tickets across `Open` -> `In Progress` -> `On Hold` -> `QA` -> `Closed` while keeping analyst work-in-progress bounded (see [`campus_source_onboarding_roadmap.md`](../05-service-delivery-and-pm/roadmap/campus_source_onboarding_roadmap.md)). Automated quarantine webhooks ([`frappe_webhook_router.py`](../05-service-delivery-and-pm/ticketing/frappe_webhook_router.py)) route census variances, unmapped CIP/fund codes, orphan aid, and survey cooldown violations straight onto this board.

![Frappe EduOSS Kanban](screenshots/frappe-kanban-board.png)

### Analyst Launchpad (`https://localhost/hub/`)

Open `/hub/` for the analyst workspace combining live workload charts, SLA counters, and one-click shortcuts into Superset, EduAI, Dagster, OpenMetadata, Kanban, and Cookbook.

![Frappe EduOSS Hub Workspace](screenshots/frappe-eduoss-hub.png)

### EduOSS Data Cookbook (`https://localhost/cookbook/`)

Open `/cookbook/` for the platform's active, typed knowledge base: Pydantic-validated SOP runbooks that trigger live Projects Epics and Kanban cycles, governed Business Glossary definitions synced into BI, OpenMetadata, and SQL prompts, certified DuckDB SQL recipes, and automatic SQLite FTS5 + local Ollama hybrid RAG indexing for cited answers in EduAI.

![EduOSS Cookbook Business Glossary](screenshots/cookbook-home.png)

Every architecture diagram in the Cookbook renders locally via self-hosted Mermaid SVGs (zero external CDN calls), keeping operational runbooks and overnight ELT schedules documented right alongside the code.

![EduOSS Cookbook Overnight ELT and Mermaid Architecture](screenshots/cookbook-architecture.png)

---

## Step 7: Analyst Workbench, Predictive Modeling, Statutory Filings & Operations

### Role-Isolated Web SQL & Zero-Download `L2` Handoff (`https://localhost/dba/`)

Sign in as `admin` or `ir_analyst` and open `/dba/` (**Tabularis Web**). Analysts see read-only PgBouncer (`NOBYPASSRLS`) and DuckDB connections, while admins get full DBA access. Use the starter SQL recipes in `workspace/sql/` to export `L2` cohorts straight into `/exports/ml/` as Zstd Parquet (`01_gateway_bottlenecks_to_parquet.sql`) or run browser-native statutory reconciliation and quarantine audits (`03_reconcile_census_control_totals.sql` through `07_sfa_aid_reconciliation.sql`) with zero downloads to local laptops.

![Tabularis Web DBM Portal](screenshots/tabularis-dba.png)

### Browser Engineering Workbench (`https://localhost/ide/`)

Open `/ide/` (**VSCodium Web**) to author dbt models, SQLFluff-linted SQL, Python pipelines, `L2` ML notebooks, and live hot-reloadable EduAI prompt recipes (`/home/eduoss/workspace/ai_prompts/prompt_recipes.yaml` + `rag_eval_suite.yaml`), plus read-only access to `/home/eduoss/workspace/statutory_reporting` (`06-federal-reporting-accreditation-plan/`), while `L3`/`L4` warehouse files remain unmounted. Built-in SQL snippets (`.vscode/eduoss.code-snippets`) and VS Code tasks (`.vscode/tasks.json`) streamline daily dbt and validation runs.

![VSCodium dbt and ML Engineering Workbench](screenshots/vscodium-ide.png)

### Experiment Tracking & Fairness Audits (`https://localhost/mlflow/`)

When host Docker RAM is `>= 10 GiB` (auto-enabled via `--profile ml`), open `/mlflow/` to inspect calibrated `XGBoost` gateway DFW and student retention lifecycle runs, `TreeSHAP` feature attributions, Fairlearn Pell parity audits, EduAI YAML prompt A/B runs (`scripts/eval_cookbook_rag.py --decider-eval --live-llm --mlflow`), and registered models synced back into OpenMetadata.

![MLflow Experiment Tracking](screenshots/mlflow-tracking.png)

### Statutory Filing Vault, Dual-Control Restatement & Executive Deliverables

All Phase 6 statutory pipelines and Phase 7 executive deliverables stay version-controlled in the repository alongside the live stack:
- **Statutory Filing Vault & Dual-Control Restatement (`scripts/statutory_vault.py`, `06-federal-reporting-accreditation-plan/`):** Dagster `phase6_statutory_and_sem_exports` exports IPEDS DCS key-value uploads, CGS, CDS, State SLDS `.psv` files (`state_slds/state_slds_export.py`), NSC StudentTracker 3.0 `H1`/`D1`/`T1` files (`nsc/nsc_studenttracker_exchange.py`), 5-year SEM cohort-survival forecasts (`sem_forecast/sem_cohort_forecast.py`), and Accreditation Evidence-as-Code (`dbt_marts/render_accreditation_matrix.py`), publishing signed bundles with `ExportBundleManifest` (`manifest.json` + `MANIFEST.sha256`) and `#325` reconciliation proofs to MinIO `lakehouse-statutory-filings/{cycle}/{term}/` for `statutory-reader` download and `receipts/` archival. Post-freeze census restatements route through `P2_Urgent` Frappe Helpdesk email/ticket threads and are sealed by `validate_and_record_restatement` (`RbacPolicyStore` two-principal check -> hash-chained `data/audit/restatement_ledger.jsonl`).
- **Executive Strategy (`07-executive-strategy-and-tco/`):** [`3-Year-Modernization-Memo.md`](../07-executive-strategy-and-tco/3-Year-Modernization-Memo.md), [`5-Year-TCO-Model.md`](../07-executive-strategy-and-tco/5-Year-TCO-Model.md) (with `tco_calculator.py`), [`HECVAT-4-RFP-Rubric.md`](../07-executive-strategy-and-tco/HECVAT-4-RFP-Rubric.md), and [`Org-Chart-and-Central-IT-RACI.md`](../07-executive-strategy-and-tco/Org-Chart-and-Central-IT-RACI.md).

### Day-2 Verification & Stack Lifecycle

Run these standard checks from the repository root to verify health, security, backups, and code quality:

```bash
make doctor                  # Read-only preflight, RLS, TLS, and service health check
make verify                  # Live cross-service seams (MLflow, Dagster, Superset, OpenMetadata, RLS, Frappe)
make verify SUITE=diamond    # Full service-delivery contract suite
make security REDTEAM=1      # Hardening, IaC parity, dependency audit, and adversarial probes
make restore-drill           # Non-destructive encrypted backup restore verification
make lint                    # Ruff, Pyright, and SQLFluff
make test                    # Full pytest suite
```

Lifecycle commands when you are done:

```bash
make stop                    # Pause containers (preserves volumes and data)
make down                    # Remove containers and networks (preserves volumes and data)
make reset                   # Factory reset (wipes containers, volumes, DuckDB snapshots, and logs)
```
