# EduOSS

[![dbt & Python CI](https://github.com/division-labs/edu-oss/actions/workflows/dbt_ci.yml/badge.svg)](https://github.com/division-labs/edu-oss/actions/workflows/dbt_ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg)](./pyproject.toml)

> **An Open-Source Playbook & Reference Implementation for Higher-Education Data Engineering, Dual-Server ODS/OLAP, Cross-Silo Governance, Statutory Reporting, and Strategic Analytics.** Companion to the [*edu-oss Playbook*](./edu-oss-playbook.pdf).

https://github.com/user-attachments/assets/de67bf6e-25e7-469f-b342-b5ff55b38ef7

Anyone preparing for a pre-census enrollment briefing recognizes a recurring higher-education paradox: Admissions, the Registrar, Financial Aid, and Institutional Research can each arrive at the same leadership table with different numbers despite running capable local operations. As Karl Weick (1976) observed, universities function as *"loosely coupled systems"* in which academic and administrative units preserve local responsiveness at the cost of tight institution-wide coordination. Building on that framework, Trinidad et al. (2024) show how data-capable campus offices become *"effective subunits in ineffective systems,"* tightly coupled to their own internal workflows while remaining loosely coupled to shared institutional definitions.

This repository bridges foundational database systems research with the practical realities of leading a campus data, BI, or Institutional Research organization (Fournier, 2017; DeGrandis, 2022). Designed as an open-source analytics, governance, and reporting layer downstream of your existing campus ERP/SIS (Banner, Colleague, PeopleSoft, Workday Student, or Jenzabar), it pairs a modern, industry-standard open-source stack (Docker/Colima, PostgreSQL 16 + PgBouncer, MinIO, DuckDB, dbt Core, Dagster OSS, OpenMetadata, Apache Superset, Frappe Helpdesk, and EduAI) with local AI-assisted engineering via Ollama (any local model, defaulting to `gemma4:26b`) so lean campus teams can unify technical architecture and cross-unit governance using current engineering and workflow practices without commercial SaaS lock-in.

`edu-oss` is a community project built by and for higher-education Institutional Research, analytics, data engineering, and campus IT professionals. We aim to maintain a general, adaptable framework and starter templates across common campus use cases, and we welcome practitioner feedback in [GitHub Discussions](https://github.com/division-labs/edu-oss/discussions), [issues](https://github.com/division-labs/edu-oss/issues), and [`CONTRIBUTING.md`](./CONTRIBUTING.md) so the shared foundation serves institutions well.

---

## Where EduOSS Fits

EduOSS gives every office the same numbers to work from, without replacing the ERP or paying for another reporting stack. It picks up where the ERP leaves off and works for one campus or a unified multi-campus system.

| Layer | What Campuses Often Run | With EduOSS | Typical Owner |
| :--- | :--- | :--- | :--- |
| Systems of record | Banner, Colleague, PeopleSoft, Workday Student, or Jenzabar, plus Canvas, Slate, and PowerFAIDS | No change (read-only access) | Central IT and functional offices |
| Reporting copy (ODS) | SQL Server or Oracle reporting database | PostgreSQL by default or other reporting database | Hosted by Central IT, managed by IR |
| Data warehouse | Snowflake, Databricks, or Fabric | DuckDB, MinIO, dbt, and Dagster | IR or data team |
| Reporting, governance, and service desk | Tableau or Power BI, Collibra, ServiceNow | Superset, OpenMetadata, Frappe Helpdesk, and optional local AI | IR with data stewards |
| Knowledge base and SOPs | Confluence, SharePoint, or static docs | Cookbook (w/ Pydantic-validated SOPs, governed glossary, live Projects/Kanban triggers, and local RAG) | IR and campus offices |

Campuses can start with one layer and keep the tools they already use, such as Power BI or ServiceNow. The [cutover runbook](./docs/CAMPUS-CUTOVER-RUNBOOK.md) covers common starting points, and the [5-Year TCO Model](./07-executive-strategy-and-tco/5-Year-TCO-Model.md) compares the costs.

---

## Core Architectural Thesis: Isolate Workloads, Automate Compliance & Elevate Campus Analytics

Many campuses either run heavy IPEDS, accreditation, and BI queries against the live Student Information System (SIS), which can slow registration when students and advisors need it most, or pay license fees for a separate reporting database.

This playbook establishes four foundational shifts so lean campus data and IR teams spend less time reconciling conflicting spreadsheets and more time advancing strategic enrollment and student-success analytics:

1. **Workload Isolation (Dual-Server ODS / OLAP):** Isolate live ERP workloads via a decoupled relational ODS mirror (Server 1: PostgreSQL 16 + PgBouncer) and columnar analytical scans with immutable 10th-day census snapshots (Server 2: MinIO + Parquet / Apache Iceberg + DuckDB).
2. **Cross-Silo Coupling & Governance:** Address both technical and cultural coupling (*Weick, 1976; Trinidad et al., 2024*) through dbt Core Medallion modeling, OpenMetadata lineage, Domain Steward ownership, a governed Higher-Ed Business Glossary, and orthogonal 4-level `Sensitivity` (`L1`–`L4`) + 4-tier `FERPA` (`T1`–`T4`) classifications.
3. **Local AI-Assisted Open-Source Operations:** Use local AI coding and operations assistants (Ollama, supporting any local model and defaulting to `gemma4:26b`) to scaffold FERPA-safe synthetic datasets, dbt tests, connectors, and SOPs, and to power EduAI, a sensitivity-gated, role-scoped Text-to-SQL assistant confined strictly to certified Gold views.
4. **Active, Typed Knowledge Base:** Instead of letting runbooks and definitions drift in a standalone wiki, EduOSS validates Cookbook metadata, SOP templates, and Helpdesk KB packs with Pydantic, compiles governed glossary definitions into BI, OpenMetadata, and SQL prompts, turns SOP checklists into live Projects Epics and Frappe/Kanban cycles, and indexes every page into a local SQLite FTS5 and Ollama hybrid RAG for cited answers with zero cloud dependencies.

---

## Quickstart

Launch the full synthetic university and Turnkey Portal (`https://localhost/`) on **macOS, Linux, or WSL 2**:

```bash
git clone https://github.com/division-labs/edu-oss.git
cd edu-oss
make bootstrap
make demo-up
```

On **Windows PowerShell** (no `make` required — identical command verbs via `scripts/eduoss_cli.py`):

```powershell
git clone https://github.com/division-labs/edu-oss.git
cd edu-oss
python scripts/eduoss_cli.py bootstrap
python scripts/eduoss_cli.py demo-up
```

`demo-up` pulls pre-built multi-arch GHCR images automatically, seeds synthetic campus data (pass `DEMO_SCALE=ci` or `--scale ci` for a fast ~1k-student seed), and opens `https://localhost/` with clickable Demo personas.

| Action | macOS / Linux / WSL 2 | Windows PowerShell (no `make`) |
| :--- | :--- | :--- |
| Bootstrap `.venv` & `.env` | `make bootstrap` | `python scripts/eduoss_cli.py bootstrap` |
| Launch Turnkey Portal (`https://localhost/`) | `make demo-up` | `python scripts/eduoss_cli.py demo-up` |
| Pull latest GHCR images | `make demo-pull` | `python scripts/eduoss_cli.py demo-pull` |
| Pause (keep data & volumes) | `make stop` | `python scripts/eduoss_cli.py stop` |
| Remove containers (keep volumes & `data/`) | `make down` | `python scripts/eduoss_cli.py down` |
| Factory reset (wipe containers, volumes & `data/`) | `make reset` | `python scripts/eduoss_cli.py reset` |
| Restore exact fresh `git clone` | `make distclean CONFIRM=1` | `python scripts/eduoss_cli.py distclean --confirm` |

<details>
<summary><strong>Promote to Campus Sandbox / Production &amp; Advanced Flags</strong></summary>

`edu-oss` uses one unified Docker Compose stack ([`deploy/docker-compose.prod.yml`](./deploy/docker-compose.prod.yml)) across `demo`, `sandbox`, and `production`:

**Campus Dev / Migration Sandbox (`EDUOSS_ENV=sandbox`)** — connect real campus ERP/API/SFTP sources (`Banner`, `Ethos`/`Colleague`, `PeopleSoft`, `Jenzabar`, `Canvas`, `Slate`, `NSC`):

```bash
make purge-synthetic
make init-campus
make bronze-contract-check
make dbt-build
make reconcile
```

**Campus Production & Remote VM (`EDUOSS_ENV=production` / [`deploy/cloud-init.yaml`](./deploy/cloud-init.yaml))** — run behind your campus IdP (Entra ID, Okta, Shibboleth) or provision an Ubuntu 24.04 pilot VM ([`docs/IT-PROVISIONING.md`](./docs/IT-PROVISIONING.md)):

```bash
make validate-env
make prod-up
make doctor
make restore-drill
```

**Optional flags & local dev override:** Pass `PULL=1` to force-pull updated digests, `BUILD=1` to rebuild locally from source, `DEV=1` to overlay `deploy/docker-compose.dev.yml` (`:ro` local seeding script mounts into the ephemeral `eduoss-bootstrap` container), or `V=1` for raw streaming logs. See [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) and [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./docs/CAMPUS-CUTOVER-RUNBOOK.md) for setup and campus cutover steps.

</details>

### Unified Portal Routes (`https://localhost/`) & Demo Personas

Sign in at `https://localhost/` (accept Caddy's local self-signed TLS certificate once in your browser; or use wildcard subdomains via [`deploy/Caddyfile.subdomains`](./deploy/Caddyfile.subdomains)) using the clickable Demo presets on the login screen (`provost_user@eduoss.local` / `provost`, `dean_eng_user@eduoss.local` / `deaneng`, `ir_analyst@eduoss.local` / `analyst`, `admin@eduoss.local` / `admin`):

| Portal Route | Console | Authorized Roles | Role in the Unified Stack |
| :--- | :--- | :--- | :--- |
| `/` | `edu-oss` Platform Portal | All roles | Role-scoped SSO landing page showing active vs. restricted tools and top-right Sign out |
| `/eduai/` | EduAI | All roles | Bounded FIFO local Ollama Text-to-SQL and Cookbook hybrid RAG (`Auto / Data / Cookbook`, `Provost`/`Admin`/`Analyst`: `L1`/`L2`, `Dean`: `ENG` RLS) |
| `/superset/` | Apache Superset | All roles | `edu-oss Institutional Analytics (Certified)` (`Admin`: Admin; `Analyst`: BI + RO `eduoss_duckdb_analyst`; `Provost`/`Dean`: BI RLS) |
| `/helpdesk/` | Frappe Helpdesk | All roles | 4-Tier SLA data request intake & Knowledge Base (`Admin`/`Analyst`: Agent Desk; `Provost`/`Dean`: Customer Portal) |
| `/kanban/` | EduOSS Kanban | `Admin`, `Analyst` | Scrumban WIP limits, steward queues, escalation triage & Cookbook SOP cycle runs |
| `/projects/` | Projects | `Admin`, `Analyst` | Internal IR/data team Epics, term-card Gantt timeline, SOP cycles, linked Frappe tickets, zero-blame Work Reports & pluggable effort scales (hidden from `Provost`/`Dean` by default, configurable in `/settings/`) |
| `/hub/` | EduOSS Hub | `Admin`, `Analyst` | Frappe analyst launchpad with live KPI cards, steward charts & cross-console shortcuts |
| `/governance/` | OpenMetadata | `Admin`, `Analyst`, `Provost` | Column lineage, Higher-Ed Business Glossary, Domain Stewards & `L1`–`L4` × `T1`–`T4` tags |
| `/cookbook/` | EduOSS Cookbook | All roles | Multi-user audited SQL recipes, self-hosted Mermaid diagrams, Business Glossary, Medallion Data Catalog & SOP cycle templates |
| `/dagster/` | Dagster OSS | `Admin`, `Analyst` | Term-partitioned Medallion assets, `03:30 AM` overnight schedule, calendar & quarantine sensors |
| `/dba/` | Tabularis | `Admin` (Full), `Analyst` (Limited) | `--profile admin`: `Admin` gets full DBM (`Postgres Direct` + `PgBouncer` + `DuckDB`), `Analyst` gets `managed-only` IR read-only and statutory reconciliation SQL recipes |
| `/ide/` | VSCodium | `Admin`, `Analyst` | Optional browser Code - OSS & Remote-SSH workbench (`--profile ide`) for dbt, SQLFluff, Ruff, Python, `L2` ML notebooks, live `ai_prompts/` YAML recipes & read-only `statutory_reporting/` |
| `/mlflow/` | MLflow | `Admin`, `Analyst` | Auto-enabled when Docker VM RAM `>= 10 GiB` (`--profile ml`): experiment tracking, model registry (`XGBoost` + `TreeSHAP` + Pell fairness) & EduAI prompt/RAG A/B runs |
| `/minio/` | MinIO Console | `Admin` | Admin-only S3 object storage console for versioned Bronze/Gold Parquet & WORM backups |

> **Portal & Security Highlights:** The `edu-oss` Platform Portal (`/`, single-screen card layout + pinned **Where Are We Now?** calendar + quiet `platform_status.json` freshness footer + symmetric lower-left **Projects** and lower-right **Settings** corner triggers), **Projects** (`/projects/`), **Platform Settings** (`/settings/`), **EduAI** (`/eduai/`), **EduOSS Kanban** (`/kanban/`), and **EduOSS Cookbook** (`/cookbook/`, live visual editor) share unified design tokens and paired scroll-stage controls ([`scripts/brand_tokens.py`](./scripts/brand_tokens.py)). Caddy enforces strict role boundaries via `forward_auth` (`Admin` / `Analyst` / `Provost` / `Dean`), OpenMetadata (`/sso/openmetadata`) and Frappe (`/sso/frappe`, including Desk `/app/*`) auto-authenticate demo personas, Tabularis isolates `Admin` (`tabularis`) from `Analyst` (`tabularis-analyst`, `managed-only` IR read-only + DuckDB), VSCodium keeps `L3`/`L4` warehouse files strictly unmounted, and default passwords should be replaced in `.env` before exposing any host beyond `localhost` (`EDUOSS_ENV=production` rejects `--profile demo-auth` via `make validate-env`). For remote `L3`/`L4` analyst access, pair campus VPN with MDM-encrypted endpoints or a locked-down institutional VDI enclave (declared via `security.egress_posture` in `provision.json`), since browser WebSocket and Blob downloads cannot be blocked at a reverse proxy alone. See [`docs/CERTIFIED-PLATFORMS.md`](./docs/CERTIFIED-PLATFORMS.md) for verified host targets and [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) for full setup and console credentials.

### Stack & Host Specifications

- **ODS & Object Storage:** PostgreSQL 16 + PgBouncer (`AUTH_QUERY` multi-user RBAC & curated `ir_analyst` schema), MinIO (S3-compatible Zstd Parquet, versioned `lakehouse-gold`, `lakehouse-statutory-filings` vault & `lakehouse-backups`), DuckDB (Medallion lakehouse + `L1`/`L2`-filtered `university_lakehouse_bi.duckdb` + policy-governed read-only `university_lakehouse_analyst.duckdb`), Redis
- **ELT, Orchestration & Governance:** `dlt`, dbt Core (Medallion staging, intermediate, quarantine, Gold/Semantic models, SCD2 snapshots & automated tests), Dagster OSS (asset orchestration, calendar/quarantine/intake-governance/failure sensors), OpenMetadata (`L1`–`L4` Sensitivity × `T1`–`T4` FERPA)
- **BI, Web SQL, ITSM & Local AI:** Apache Superset (certified multi-tab dashboards, RLS, `n < 10` suppression & Analyst SQL Lab over `eduoss_duckdb_analyst`), **Tabularis Web** (role-isolated DBM SQL Notebooks, Visual `EXPLAIN`, statutory reconciliation recipes & zero-download Parquet handoff), optional **VSCodium** (`--profile ide`), Frappe Ticket Desk & `EduOSS Kanban` (4-tier SLAs, Scrumban WIP & Cookbook SOP cycle runs), **Projects** (`/projects/`, Epics, Gantt timelines, SOP cycles, Work Reports & effort scales), **EduOSS Cookbook** (multi-user SQLite WAL edit locks/audit, atomic RAG sync, self-hosted Mermaid SVGs, reusable on-page search), **EduAI** via local Ollama (`gemma4:26b` default, one-shot System-1 `noul` routing, Cookbook SQLite FTS5 + EmbeddingGemma hybrid RAG, hot-reloadable `prompt_recipes.yaml`, `sqlglot` AST + `L1`/`L2` `manifest.json` parity & zero-PII `query_id` feedback)
- **Security, DR & Statutory Standards:** IPEDS (`EF`/`EF1`/`GR`), ACTS, State SLDS, CDS (`B`/`C`), NSC StudentTracker 3.0, MinIO `lakehouse-statutory-filings` (`ExportBundleManifest`, `#325` reconciliation proof, `statutory-reader` IAM, `receipts/` & Frappe-native dual-control restatement ledger), HECVAT 4, `pgaudit` + PostgreSQL RLS, Caddy + `oauth2-proxy` OIDC (`deploy/docker-compose.prod.yml`), GPG-encrypted `offen/docker-volume-backup`, and `make restore-drill`
- **Host / Workstation Targets:** macOS (Colima + Docker), Linux, Native Windows (`uv` + Python CLI + Docker Desktop) & Windows WSL 2, `4+ CPU`, `12 GiB+ RAM` for full Docker stack (`32 GiB` with local `gemma4:26b`, while core data & dbt pipelines run without Ollama). See [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) for all console walkthroughs.

---

## Platform Architecture

The diagram follows data from campus sources to governed reports. Server 1 holds the reporting copy, and Server 2 runs the analytics:

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'clusterBkg': '#f8fafc', 'clusterBorder': '#cbd5e1', 'lineColor': '#64748b', 'fontSize': '12px'}}}%%
flowchart TB
    classDef olap fill:#eff6ff,stroke:#93c5fd,stroke-width:1.2px,color:#0f172a
    classDef oltp fill:#ffffff,stroke:#cbd5e1,stroke-width:1.2px,color:#0f172a
    classDef gov fill:#f0fdf4,stroke:#86efac,stroke-width:1.2px,color:#0f172a
    classDef sec fill:#fefce8,stroke:#fde047,stroke-width:1.2px,color:#0f172a
    classDef ops fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.2px,color:#0f172a

    subgraph SRC["1 · Campus Sources & Server 1 (ODS)"]
        direction LR
        SIS["Campus ERPs & Postgres<br/>Banner · Ethos · PeopleSoft · EX<br/>PgBouncer RBAC & Postgres ODS"]:::oltp ~~~ EXT["External Campus Feeds<br/>Canvas · Slate · Workday RaaS<br/>NSC ST3 · PowerFAIDS · CSV"]:::oltp
    end

    subgraph ING["2 · Ingestion & Orchestration"]
        direction LR
        DLT["dlt Connector Router<br/>sql_database · rest_api · filesystem<br/>Blackout Pacing & Contract Gate"]:::olap ~~~ DAG["Dagster OSS<br/>Term Partitions · 03:30 AM Batch<br/>Calendar & Quarantine Sensors"]:::olap
    end

    subgraph LAKE["3 · Server 2: OLAP Lakehouse & dbt Core"]
        direction LR
        MINIO["MinIO Object Store<br/>Zstd Parquet / Iceberg<br/>Versioned Gold & Backups"]:::olap ~~~ DBT["DuckDB + dbt Core<br/>adapters/erp → Medallion<br/>dbt-audit-helper (reconcile)"]:::olap ~~~ SEM["Certified BI Perimeter<br/>L1/L2 DuckDB Snapshot<br/>Metric Views & n &lt; 10 Mask"]:::olap
    end

    subgraph OUT["4 · Governance, BI, Web SQL & Statutory Reporting"]
        direction LR
        OM["OpenMetadata OSS<br/>Column Lineage & Glossary<br/>L1–L4 × T1–T4 FERPA Tags"]:::gov ~~~ SUP["Superset, EduAI & SQL<br/>Certified BI & Ollama AI<br/>Tabularis · Cookbook"]:::gov ~~~ REP["Statutory & Planning<br/>IPEDS + DCS · ACTS · SLDS<br/>CDS B–I · CUPA-HR · SEM"]:::gov
    end

    subgraph OPS["5 · Zero-Trust Ingress, ITSM & Executive Governance"]
        direction LR
        CADDY["Zero-Trust Ingress & Portal<br/>Caddy + oauth2-proxy + Dex<br/>Portal (/) · VSCodium (/ide/)"]:::sec ~~~ ITSM["Frappe Helpdesk & Projects<br/>4-Tier SLAs, Kanban & Gantt<br/>make doctor · restore-drill"]:::ops ~~~ EXEC["Executive Strategy<br/>5-Yr TCO & HECVAT 4 Rubric<br/>6-FTE Org & Central IT RACI"]:::ops
    end

    SRC --> ING --> LAKE --> OUT --> OPS
```

---

## Enterprise vs. Open-Source + AI Force Multiplier Matrix

This table breaks the same layers down by tool, with the open-source counterpart for each and where local AI (`Ollama`) can help a lean IR team:

| Domain | Higher-Ed Enterprise Tools | Open-Source Stack in `edu-oss` | AI Force Multiplier |
| :--- | :--- | :--- | :--- |
| ODS Mirror & OLAP Lakehouse | SQL Server / Oracle Reporting ODS + Snowflake, Databricks, Fabric | PostgreSQL 16 + PgBouncer (IR ODS mirror) + DuckDB / Apache Iceberg / MinIO (OLAP) | Generate FERPA-safe synthetic datasets, RLS policies, and index tuning scripts |
| Ingestion & CDC | Fivetran, Informatica IICS, Ellucian Ethos, Workday RaaS | `dlt` (`sql_database`, `rest_api`, `filesystem` + Ethos EEDM), `ods_audit.change_history` triggers & Bronze contract gate | Scaffold REST/SFTP campus connectors (Canvas, Slate, NSC, Ethos) and schema-drift handlers |
| Transformation & Reconciliation | dbt Cloud, SQLMesh, Matillion, Cube Cloud | dbt Core (CLI), pure-SQL ERP adapters (`models/adapters/<erp>/`), `dbt-audit-helper` (`make reconcile`) & semantic contracts | Auto-generate dbt YAML documentation, adapter SQL, contracts, unit tests, and shadow checks |
| Orchestration | Astronomer (Airflow), Dagster+, Prefect Cloud | Dagster OSS (`dagster-webserver` + `dagster-daemon`, term partitions, calendar & quarantine sensors) | Draft asset definitions, partition backfills, compaction, and triage runbooks |
| Governance & Catalog | Collibra, Alation, Atlan, Informatica CDGC | OpenMetadata OSS (column lineage, Higher-Ed Glossary, `L1`–`L4` × `T1`–`T4` tags) & `compliance-audit` | Draft glossary definitions, suggest FERPA/PII tags, summarize lineage impacts |
| BI, Web SQL & Local AI | Tableau Server, Power BI Premium, Looker, DataGrip | Apache Superset + Redis, EduAI (Local Ollama + `sqlglot` AST), Tabularis Web | Generate semantic SQL metrics, small-cell suppression clauses, and governed Text-to-SQL |
| ITSM, KB & Agile PM | TeamDynamix, ServiceNow, Confluence, Jira | Frappe Helpdesk (`EduOSS Hub`, `EduOSS Kanban`), Projects (`/projects/` Epics, Gantt & Work Reports), Zensical Data Cookbook | Auto-classify incoming campus tickets, draft saved replies, convert dbt changes into SOPs |
| Zero-Trust Ingress, DR & Ops | Okta/Entra WAF, Veeam/Commvault, Datadog | Caddy + `oauth2-proxy` OIDC, `offen/docker-volume-backup` (GPG → MinIO), `make doctor` & `make restore-drill` | Generate OIDC/TLS hardening checks, compliance audit summaries, and cutover runbooks |

---

## Reference Repository & Release Roadmap

Maintained as a public GitHub repository under `division-labs` (leveraging GitHub Actions CI, multi-arch GHCR packaging, and GitHub Projects), `edu-oss` evolved from its `v0.1.0` seven-layer reference blueprint through `v0.2.0` (production Docker runtime, zero-trust ingress, campus ERP connectors), `v0.3.0` (Turnkey Platform Portal `/`, embedded Dex OIDC, dual Tabularis, VSCodium IDE, `cloud-init.yaml`), and `v0.4.0` (Editable Cookbook, 4-mode Integrated Planning Calendar + R2T4/NACUBO finance, OpenMetadata `1.5.10` showcase, declarative JSON provisioning, and `--profile ml` MLflow + `XGBoost`/`TreeSHAP`):

| Layer | Directory | Key Deliverables |
| :---: | :--- | :--- |
| 1 | [`01-oltp-olap-and-dba/`](./01-oltp-olap-and-dba/README.md) | Dual-server Compose + PgBouncer (`AUTH_QUERY`, `role_ir_analyst` `NOBYPASSRLS`), 3NF DDL + CDC ledgers & `postgres_ods`, Faker loader, MinIO Parquet export, Tabularis Web, RLS pytest suite & `ADR-001` |
| 2 | [`02-elt-and-orchestration/`](./02-elt-and-orchestration/README.md) | `SOURCE_MODE` / `INGESTION_TIER` `dlt` router (Banner, Ethos/Colleague, PeopleSoft, Jenzabar, CSV, Canvas, Slate, NSC, PowerFAIDS), dbt `models/adapters/<erp>/`, `bronze_contract_gate.py`, unified `university_analytics` Medallion dbt + 4-mode Integrated Planning Calendar + `dbt-audit-helper` (`make reconcile`), Dagster OSS assets/sensors & CI |
| 3 | [`03-data-governance/`](./03-data-governance/README.md) | OpenMetadata `1.5.10` + persistent OpenSearch, Postgres + dbt + MLflow `mlModels` column lineage, `dim_column_governance`, Domain Stewards, Higher-Ed Business Glossary, `L1`–`L4` Sensitivity × `T1`–`T4` FERPA tags, `compliance_audit_report.py` & Governance Charter |
| 4 | [`04-bi-and-analytics/`](./04-bi-and-analytics/README.md) | Superset + Redis (`edu-oss Institutional Analytics (Certified)`), `L1`/`L2`-filtered `university_lakehouse_bi.duckdb`, policy-governed read-only `university_lakehouse_analyst.duckdb` (`AnalystAccessPolicy`), EduAI (FIFO queue, one-shot System-1 `noul` routing, Cookbook hybrid FTS5 + EmbeddingGemma RAG, layered `prompt_recipes.yaml`, `sqlglot` AST & dynamic `manifest.json` parity), `--profile ml` MLflow + `XGBoost` `QuantileDMatrix` + `TreeSHAP` + Pell fairness + prompt A/B tracking, `n < 10` suppression, WCAG AA & RLS tests |
| 5 | [`05-service-delivery-and-pm/`](./05-service-delivery-and-pm/README.md) | Frappe Ticket Desk 4-Tier SLAs, survey cooldown sensors & campus KB, Zensical Editable Data Cookbook (SQLite WAL edit locks/audit/blame, atomic RAG indexing, self-hosted Mermaid SVGs, reusable on-page search, per-cycle SOP → Kanban ticket handoff & Visual/Split/Markdown Editor), `EduOSS Hub`, `EduOSS Kanban`, Projects (`/projects/` Epics, Gantt, SOP cycles, Work Reports & effort scales) & Slate Roadmap |
| 6 | [`06-federal-reporting-accreditation-plan/`](./06-federal-reporting-accreditation-plan/README.md) | Full IPEDS survey suite (`IC`, `ADM`, `C`, `E12`, `EF`, `GR`/`GR200`/`OM`, `SFA`, `HR`, `F`, quarterly finance, DCS batch), ACTS, CGS/GRE, NSF SED, U.S. News, CUPA-HR, Delaware, SAM, FTE/ACT-SAT/Bursar NTR/R2T4/Faculty/Space/Housing/Advancement/NACE marts, State SLDS `.psv` + 10-rule edit check, CDS B–I, `export_reporting_packages.py`, MinIO `lakehouse-statutory-filings` vault + dual-control restatement (`statutory_vault.py`) & 5-Yr SEM/STEEP |
| 7 | [`07-executive-strategy-and-tco/`](./07-executive-strategy-and-tco/README.md) | 3-Year Modernization Memo, 5-Year TCO Model (OSS+AI vs. SaaS & On-Prem ODS), 15-Point HECVAT 4 RFP Rubric, 6-FTE Org Chart & Central IT RACI |

Supporting documentation, production deployment & operations tooling:
- [`Makefile`](./Makefile) & [`scripts/`](./scripts/) — Cross-platform CLI (`make demo-up`, `make demo-up DEV=1`, `make demo-up HOST=...`, `make demo-pull`, `make prod-up`, `make stop`, `make down`, `make reset`, `make init-campus`, `make purge-synthetic`, `make doctor`, `make security`, `make bronze-contract-check`, `make dbt-build`, `make reconcile`, `make audit`, `make audit MODE=signoff`, `make audit MODE=access-review`, `make restore-drill`, `make verify`, `make verify SUITE=diamond`, `make verify-remote BASE_URL=...`, `make security REDTEAM=1`, `make vscode-setup`, `make lint`, `make test`, `make pdf`, plus Windows-native [`scripts/eduoss_cli.py`](./scripts/eduoss_cli.py) and [`scripts/render_pdf.py`](./scripts/render_pdf.py)).
- [`deploy/`](./deploy/) & [`workspace/`](./workspace/) — Unified zero-trust runtime (`docker-compose.prod.yml`, `docker-compose.dev.yml`, `Caddyfile`, `Caddyfile.subdomains`, `oauth2-proxy`, `--profile demo-auth` Dex OIDC, `cloud-init.yaml`, `provision.*.json`, `Dockerfile`, `bootstrap.Dockerfile`, `superset.Dockerfile`, `cookbook.Dockerfile`, `tabularis.Dockerfile`, `vscodium.Dockerfile`, `mlflow.Dockerfile`, scoped MinIO IAM, PgBouncer SCRAM/TLS, `offen/docker-volume-backup`) plus shared `L2`-isolated notebooks & models in `workspace/`.
- [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./docs/CAMPUS-CUTOVER-RUNBOOK.md), [`docs/IT-PROVISIONING.md`](./docs/IT-PROVISIONING.md), & [`docs/HUMAN-VALIDATION-RUNBOOK.md`](./docs/HUMAN-VALIDATION-RUNBOOK.md) — Campus stand-up & reconciliation runbook, remote demo VM & IT/IaC provisioning guide, and remote human QA runbook.
- [`pyproject.toml`](./pyproject.toml), [`uv.lock`](./uv.lock) & [`.sqlfluff`](./.sqlfluff) — Reproducible `uv` lockfile across phased Python extras (`phase1`, `phase2`, `phase5`, `phase6`, `ml`, `campus`, `remote-qa`, `dev`), Ruff/Pyright/pytest config, and SQLFluff linting targeting DuckDB + dbt Core.
- [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) & [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) — Cross-platform prerequisites, `make` / Python CLI reference, Tabularis/VSCodium setup, and end-to-end operator walkthrough.
- [`docs/edu-oss-playbook.html`](./docs/edu-oss-playbook.html) — Print-ready HTML/CSS source for the [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](./edu-oss-playbook.pdf) (renderable via `make pdf`).
- [`docs/ADR-TEMPLATE.md`](./docs/ADR-TEMPLATE.md), [`deploy/Caddyfile`](./deploy/Caddyfile), [`docs/CERTIFIED-PLATFORMS.md`](./docs/CERTIFIED-PLATFORMS.md), [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md), [`ROADMAP.md`](./ROADMAP.md), & [`CHANGELOG.md`](./CHANGELOG.md) — ADR template, zero-trust reverse-proxy config, platform/standards verification ledger, third-party OSS notices, roadmap, and release notes.

---

## Institutional Adoption & Operating Rhythm

Rather than prescribing a greenfield software build, the [*EduOSS Playbook*](./edu-oss-playbook.pdf) organizes production stand-up around a five-term integrated planning cycle (`Term 1 (Plan Signoff)` → `Term 2 (Tick: Pilot Review)` → `Term 2 (Tock: Stand-Up Signoff)` → `Term 3 (Tick: Parallel-Run Signoff)` → `Term 3 (Tock: Shadow Signoff)` → `Term 4 (Assessment Signoff)` → `Term 5 (Adjustment Plan)`). Each signoff gives campus leaders a clear point to review results before the next step.

---

## Stakeholder Alignment & Adoption Walkthrough

Every campus room looks at a data platform through a different lens. Whether you are briefing academic leadership, Central IT, Finance, or your own IR staff, each phase of `division-labs/edu-oss` produces concrete artifacts tailored to the questions that matter most in that conversation:

| Campus Stakeholder Group | Primary Institutional Priority | Reference Artifacts & Evidence |
| :--- | :--- | :--- |
| Provost, Deans & Faculty | Trustworthy enrollment/equity metrics, accreditation readiness, strategic plan progress, predictable turnaround times | Phase 4 `edu-oss Institutional Analytics (Certified)` for campus-wide viewing and EduAI for leadership and IR assists (small-cell suppression & RLS), Phase 3 Business Glossary, Phase 6 Accreditation Evidence Matrix & Strategic Plan Scorecard |
| CIO & Central IT | ERP stability, cloud security, HECVAT 4 compliance, clear RACI boundaries without shadow IT | Phase 1 Dual-Server OLTP/OLAP benchmarks & RLS tests, Phase 3 OpenMetadata lineage, Phase 7 HECVAT 4 RFP Rubric & Central IT RACI |
| CFO & Enrollment VP | Multi-year budget predictability, SEM enrollment/tuition forecasting, avoiding SaaS lock-in, lean staffing ROI | Phase 6 SEM Cohort-Survival Forecast, Phase 7 5-Year TCO Model (low-cost OSS + local AI savings) & 3-Year Modernization Memo |
| IR & Technical Staff | Protection from chaotic ad-hoc requests, automated IPEDS/ACTS/State reporting workflows, transferable modern data, governance, and workflow practices | Phase 2 dbt + Dagster CI pipeline, Phase 5 Frappe Helpdesk (`EduOSS Kanban` WIP limits), Phase 6 IPEDS/ACTS & State SLDS edit-check pipelines, Master Reporting Calendar & Git-backed SOPs |

---

## Local Prerequisites & Manual Setup

For full macOS, Linux, and Windows instructions, troubleshooting, and `make` targets, see [`docs/QUICKSTART.md`](./docs/QUICKSTART.md). For the **Complete End-to-End Operator Walkthrough** across every tool, SQL view, dashboard, AI guardrail, ITSM board, and statutory export, see [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md), or explore any individual phase `README.md` (`01`–`07`) in the roadmap above.

1. **Container Runtime (macOS / Linux / Native Windows & WSL 2):** Install OSS **Colima + Docker CLI + Docker Compose** (macOS/Linux), or **Docker Desktop / Podman / Rancher Desktop** on Windows:
   ```bash
   # macOS (Homebrew)
   brew install colima docker docker-compose
   colima start --cpu 4 --memory 12
   ```
   ```powershell
   # Windows WSL 2 (PowerShell, once — then open Ubuntu WSL 2)
   wsl --install -d Ubuntu
   ```
2. **Python 3.12 Tooling:** Install [`uv`](https://docs.astral.sh/uv/) so `make bootstrap` can copy [`.env.example`](./.env.example) → `.env` and sync the locked Python 3.12 `.venv`.
3. **Local AI (Optional for Core Pipeline):** EduAI (`/eduai/`) is enabled by default in `make demo-up` and preconfigured for local Ollama (`OLLAMA_MODEL` in `.env`, defaulting to `gemma4:26b`, a 26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows so it fits cleanly on 32 GB machines alongside Docker/Colima; remote CPU VMs default to `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL`). Install Ollama and run `ollama pull gemma4:26b` (or any other local Ollama model tag) to enable live Text-to-SQL; the core data, dbt, BI, governance, and reporting stack runs cleanly without requiring Ollama.

---

## Upstream Open-Source Components & Attribution

`edu-oss` is released under the [Apache License 2.0](./LICENSE) (see [`NOTICE`](./NOTICE)) and orchestrates best-in-class open-source projects across its pre-built GHCR images and runtime Compose services. Full component inventories, copyleft source pointers, and modification notices are published in [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md) and embedded inside every `eduoss-*` container image at `/usr/share/licenses/edu-oss/`.

| Layer | Core Upstream Projects | Primary Licenses |
| :--- | :--- | :--- |
| ODS, Storage & SQL | PostgreSQL 16, PgBouncer, MinIO, DuckDB, Apache Arrow (`pyarrow`), Tabularis + PostgreSQL/DuckDB plugins | PostgreSQL, ISC, Apache-2.0, MIT |
| ELT, Orchestration & Docs | Dagster OSS, dbt Core (`dbt-duckdb`), dlt, Zensical, NGINX Unprivileged | Apache-2.0, MIT, BSD-2-Clause |
| Governance & Catalog | OpenMetadata, OpenSearch, SQLFluff, Ruff | Apache-2.0, MIT |
| BI, ML & Workbench | Apache Superset, MLflow, XGBoost, SHAP, scikit-learn, VSCodium (`reh-web`) + Open-VSX Python/Jupyter/Ruff/SQLFluff/Jinja extensions | Apache-2.0, MIT, BSD-3-Clause |
| Service Desk, Ingress & Auth | Frappe Helpdesk, MariaDB, Redis, Dex IdP, `oauth2-proxy`, Caddy, Ollama, `docker-volume-backup` | AGPL-3.0, GPL-2.0, Apache-2.0, MIT, MPL-2.0 |

*(Note: `mariadb` and `ghcr.io/frappe/helpdesk` are referenced and pulled directly from their unmodified upstream registries rather than rebuilt or republished by `edu-oss`.)*
