# EduOSS

[![dbt & Python CI](https://github.com/division-labs/edu-oss/actions/workflows/dbt_ci.yml/badge.svg)](https://github.com/division-labs/edu-oss/actions/workflows/dbt_ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg)](./pyproject.toml)

> **An Open-Source Playbook & Reference Implementation for Higher-Education Data Engineering, Dual-Server OLTP/OLAP, Cross-Silo Governance, Statutory Reporting, and Strategic Analytics** — companion to the [*edu-oss Playbook*](./edu-oss-playbook.pdf).

https://github.com/user-attachments/assets/6b53396b-909d-4af7-990b-5790c5a01d9c

Anyone preparing for a pre-census enrollment briefing recognizes a recurring higher-education paradox: Admissions, the Registrar, Financial Aid, and Institutional Research can each arrive at the same leadership table with different numbers despite running capable local operations. As Karl Weick (1976) observed, universities function as *"loosely coupled systems"* in which academic and administrative units preserve local responsiveness at the cost of tight institution-wide coordination. Building on that framework, Trinidad et al. (2024) show how data-capable campus offices become *"effective subunits in ineffective systems,"* tightly coupled to their own internal workflows while remaining loosely coupled to shared institutional definitions.

This repository bridges foundational database systems research with the practical realities of leading a campus data, BI, or Institutional Research organization (Fournier, 2017; DeGrandis, 2022). By pairing a low-cost open-source data stack (Docker/Colima, PostgreSQL 16 + PgBouncer, MinIO, DuckDB, dbt Core, Dagster OSS, OpenMetadata, Apache Superset, Frappe Helpdesk, and EduAI) with local AI-assisted engineering via Ollama (any local model; defaulting to `gemma4:26b`), lean campus teams can unify technical architecture and cross-unit governance without six-figure commercial SaaS lock-in.

---

## Core Architectural Thesis: Isolate Workloads, Automate Compliance & Elevate Campus Analytics

Traditional campus reporting shops frequently execute heavy IPEDS, accreditation, and BI queries directly against live Student Information System (SIS) replicas, degrading registration performance precisely when students and advisors need sub-second responsiveness while incurring steep vendor licensing fees.

This playbook establishes three foundational shifts so lean campus data and IR teams spend less time reconciling conflicting spreadsheets and more time advancing strategic enrollment and student-success analytics:

1. **Workload Isolation (Dual-Server OLTP / OLAP):** Separate row-oriented transactional registration writes (Server 1: PostgreSQL 16 + PgBouncer) from columnar analytical scans and immutable 10th-day census snapshots (Server 2: MinIO + Parquet / Apache Iceberg + DuckDB).
2. **Cross-Silo Coupling & Governance:** Address both technical and cultural coupling (*Weick, 1976; Trinidad et al., 2024*) through dbt Core Medallion modeling, OpenMetadata lineage, Domain Steward ownership, a governed Higher-Ed Business Glossary, and orthogonal 4-level `Sensitivity` (`L1`–`L4`) + 4-tier `FERPA` (`T1`–`T4`) classifications.
3. **Local AI-Assisted Open-Source Operations:** Use local AI coding and operations assistants (Ollama, supporting any local model and defaulting to `gemma4:26b`) to scaffold FERPA-safe synthetic datasets, dbt tests, connectors, and SOPs, and to power EduAI, a sensitivity-gated, role-scoped Text-to-SQL assistant confined strictly to certified Gold views.

---

## Quickstart & Deployment Pathways

`edu-oss` uses one unified Docker Compose stack ([`deploy/docker-compose.prod.yml`](./deploy/docker-compose.prod.yml)) across three lifecycle stages: `demo` (full synthetic university + embedded Dex OIDC), `sandbox` (real campus ERP shadow run), and `production` (campus IdP OIDC + encrypted backups):

### 1. Turnkey Demo (`EDUOSS_ENV=demo`, Full Synthetic Data)

Navigate to the folder where you want the repository placed (or create one first), clone `edu-oss`, and launch the Turnkey Portal (`https://localhost/`):

```bash
mkdir -p ~/projects && cd ~/projects   # Or any folder where you want the clone placed
git clone https://github.com/division-labs/edu-oss.git && cd edu-oss
make bootstrap                         # First-time only: creates .env & Python 3.12 .venv
make demo-up                           # Boots unified stack, seeds full synthetic data, and opens https://localhost/

# Spin everything down or refresh images when finished
make stop                              # Pause all stacks & host processes (preserves state for fast resume)
make down                              # Remove all containers & networks across stacks (keeps database/MinIO volumes)
make demo-pull                         # Force-pull latest GHCR & upstream images (ignores local tag cache)
make demo-reset                        # Remove demo volumes so the next `make demo-up` re-seeds fresh
```

*(Pull-first by default: `make demo-up` pulls missing multi-arch GHCR images automatically and falls back to local build only if unavailable; pass `PULL=1` to force-pull updated `:0.4.0` digests, `BUILD=1` to rebuild locally from source, and `V=1` / `VERBOSE=1` for raw streaming logs instead of the animated installer counter. Low-RAM / contributor pipeline check: run `make quickstart` for the ~60s Postgres + MinIO + `dlt` + `dbt` + `pytest` core loop without BI/ITSM containers. Direct localhost dev-port mode `make quickstart-full` and manual phase-by-phase setup remain documented in [`docs/QUICKSTART.md`](./docs/QUICKSTART.md).)*

### 2. Campus Dev / Migration Sandbox (`EDUOSS_ENV=sandbox`)

When ready to connect real campus ERP/API/SFTP sources (`Banner`, `Ethos`/`Colleague`, `PeopleSoft`, `Jenzabar`, `Canvas`, `Slate`, `NSC`) without losing governance/ITSM workflows:

```bash
make purge-synthetic    # Clean-wipe synthetic student/DuckDB/MinIO records & stamp .campus_initialized
make init-campus        # Progressive Tier 1-3 campus onboarding & seed crosswalk wizard
make bronze-contract-check && make dbt-build
make reconcile          # Run 2-4 week dbt-audit-helper parallel-run reconciliation vs. legacy ODS
```

### 3. Campus Production & Remote VM (`EDUOSS_ENV=production` / `cloud-init.yaml`)

Promote to live institutional production behind your campus IdP (Entra ID, Okta, Shibboleth), or provision an 8 vCPU / 32 GB Ubuntu 24.04 demo/pilot VM automatically with [`deploy/cloud-init.yaml`](./deploy/cloud-init.yaml) ([`docs/REMOTE-DEMO-VM.md`](./docs/REMOTE-DEMO-VM.md)):

```bash
make validate-env       # Rejects placeholder secrets and --profile demo-auth in production
make prod-up            # Start unified deploy/docker-compose.prod.yml behind campus OIDC
make doctor             # Read-only preflight: Docker, .env/OIDC, L1/L2 BI isolation, Bronze contract, RLS & backups
make restore-drill      # Non-destructive restore verification from MinIO lakehouse-backups
```

### Unified Portal Routes (`https://localhost/`) & Demo Personas

Sign in at `https://localhost/` (accept Caddy's local self-signed TLS certificate once in your browser; or use wildcard subdomains via [`deploy/Caddyfile.subdomains`](./deploy/Caddyfile.subdomains)) using the clickable Demo presets on the login screen (`provost_user@eduoss.local` / `provost`, `dean_eng_user@eduoss.local` / `deaneng`, `ir_analyst@eduoss.local` / `analyst`, `admin@eduoss.local` / `admin`):

| Portal Route | Console | Authorized Roles | Role in the Unified Stack |
| :--- | :--- | :--- | :--- |
| `/` | `edu-oss` Platform Portal | All roles | Role-scoped SSO landing page showing active vs. restricted tools and top-right Sign out |
| `/eduai/` | EduAI | All roles | Bounded FIFO local Ollama Text-to-SQL (`Provost`/`Admin`/`Analyst`: `L1`/`L2`; `Dean`: `ENG` RLS) |
| `/superset/` | Apache Superset | All roles | `edu-oss Institutional Analytics (Certified)` (`Admin`: Admin; `Analyst`: Alpha; `Provost`/`Dean`: RLS) |
| `/helpdesk` | Frappe Helpdesk | All roles | `Admin`/`Analyst`/`Provost`/`Dean`: 4-Tier SLA data request intake & Knowledge Base |
| `/app/hd-ticket/view/kanban/EduOSS%20Triage%20Board` | EduOSS Kanban | `Admin`, `Analyst` | Scrumban WIP limits, steward queues & escalation triage |
| `/governance/` | OpenMetadata | `Admin`, `Analyst`, `Provost` | Column lineage, Higher-Ed Business Glossary, Domain Stewards & `L1`–`L4` × `T1`–`T4` tags |
| `/cookbook/` | EduOSS Cookbook | All roles | Editable multi-tab SQL recipes, Medallion Data Catalog, Data Literacy & statutory SOPs |
| `/dagster/` | Dagster OSS | `Admin`, `Analyst` | Term-partitioned Medallion assets, `03:30 AM` overnight schedule, calendar & quarantine sensors |
| `/dba/` | Tabularis | `Admin` (Full), `Analyst` (Limited) | `--profile admin`: `Admin` gets full DBM (`Postgres Direct` + `PgBouncer` + `DuckDB`); `Analyst` gets `managed-only` IR read-only |
| `/ide/` | VSCodium | `Admin`, `Analyst` | Optional browser Code - OSS & Remote-SSH workbench (`--profile ide`) for dbt, SQLFluff, Ruff, Python & `L2` ML notebooks |
| `/mlflow/` | MLflow | `Admin`, `Analyst` | Auto-enabled when Docker VM RAM `>= 10 GiB` (`--profile ml`): experiment tracking & model registry (`XGBoost` + `TreeSHAP` + Pell fairness) |

> **Portal & Security Highlights (`v0.4.0`):** The `edu-oss` Platform Portal (`/`, single-screen Apple Bento layout + pinned **Where Are We Now?** calendar), **EduAI** (`/eduai/`), **EduOSS Kanban** (`/app/hd-ticket/view/kanban/EduOSS%20Triage%20Board`), and **EduOSS Cookbook** (`/cookbook/`, live WYSIWYG editor) share unified design tokens ([`scripts/brand_tokens.py`](./scripts/brand_tokens.py)). Caddy enforces strict role boundaries via `forward_auth` (`Admin` / `Analyst` / `Provost` / `Dean`), OpenMetadata (`/sso/openmetadata`) and Frappe (`/sso/frappe`, including Desk `/app/*`) auto-authenticate demo personas, Tabularis isolates `Admin` (`tabularis`) from `Analyst` (`tabularis-analyst`, `managed-only` IR read-only + DuckDB), VSCodium keeps `L3`/`L4` warehouse files strictly unmounted, and default passwords should be replaced in `.env` before exposing any host beyond `localhost` (`EDUOSS_ENV=production` rejects `--profile demo-auth` via `make validate-env`). See [`docs/CERTIFIED-PLATFORMS.md`](./docs/CERTIFIED-PLATFORMS.md) for verified host targets and [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) for direct-port localhost access.

### Stack & Host Specifications

- **Transactional & Object Storage:** PostgreSQL 16 + PgBouncer (`AUTH_QUERY` multi-user RBAC & curated `ir_analyst` schema), MinIO (S3-compatible Zstd Parquet, versioned `lakehouse-gold` & `lakehouse-backups`), DuckDB (Medallion lakehouse + `L1`/`L2`-filtered `university_lakehouse_bi.duckdb`), Redis
- **ELT, Orchestration & Governance:** `dlt`, dbt Core (Medallion staging, intermediate, quarantine, Gold/Semantic models, SCD2 snapshots & automated tests), Dagster OSS (asset orchestration, calendar/quarantine/failure sensors), OpenMetadata (`L1`–`L4` Sensitivity × `T1`–`T4` FERPA)
- **BI, Web SQL, ITSM & Local AI:** Apache Superset (certified multi-tab dashboards, RLS & `n < 10` suppression), **Tabularis Web** (role-isolated DBM SQL Notebooks & Visual `EXPLAIN` over PgBouncer & BI DuckDB), optional **VSCodium** (`--profile ide`), Frappe Ticket Desk & Kanban Board (4-tier SLAs, Scrumban WIP & PM Dashboard), **EduAI** via local Ollama (`gemma4:26b` default, model-agnostic; `sqlglot` AST + `L1`/`L2` `manifest.json` parity & bounded FIFO queue)
- **Security, DR & Statutory Standards:** IPEDS (`EF`/`EF1`/`GR`), ACTS, State SLDS, CDS (`B`/`C`), NSC StudentTracker 3.0, HECVAT 4, `pgaudit` + PostgreSQL RLS, Caddy + `oauth2-proxy` OIDC (`deploy/docker-compose.prod.yml`), GPG-encrypted `offen/docker-volume-backup`, and `make restore-drill`
- **Host / Workstation Targets:** macOS (Colima + Docker), Linux, Native Windows (`uv` + Python CLI + Docker Desktop) & Windows WSL 2; `4+ CPU`, `12 GiB+ RAM` for full Docker stack (`32 GiB` with local `gemma4:26b`; `make quickstart` runs without Ollama) — see [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) for all console walkthroughs

---

## Platform Architecture

Each layer of the stack enforces clear separation of concerns, keeping live registration traffic isolated on Server 1 while feeding versioned, tested, and governed analytical products on Server 2:

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'clusterBkg': '#f8fafc', 'clusterBorder': '#cbd5e1', 'lineColor': '#64748b', 'fontSize': '12px'}}}%%
flowchart TB
    classDef olap fill:#eff6ff,stroke:#93c5fd,stroke-width:1.2px,color:#0f172a
    classDef oltp fill:#ffffff,stroke:#cbd5e1,stroke-width:1.2px,color:#0f172a
    classDef gov fill:#f0fdf4,stroke:#86efac,stroke-width:1.2px,color:#0f172a
    classDef sec fill:#fefce8,stroke:#fde047,stroke-width:1.2px,color:#0f172a
    classDef ops fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.2px,color:#0f172a

    subgraph SRC["1 · Sources & Server 1 (OLTP Isolation)"]
        direction LR
        SIS["Campus ERPs & Postgres<br/>Banner · Ethos · PeopleSoft · EX<br/>PgBouncer RBAC & Optional ODS"]:::oltp ~~~ EXT["External Campus Feeds<br/>Canvas · Slate · Workday RaaS<br/>NSC ST3 · PowerFAIDS · CSV"]:::oltp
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
        CADDY["Zero-Trust Ingress & Portal<br/>Caddy + oauth2-proxy + Dex<br/>Portal (/) · VSCodium (/ide/)"]:::sec ~~~ ITSM["Frappe Helpdesk & Hub<br/>4-Tier SLAs, KB & Kanban<br/>make doctor · restore-drill"]:::ops ~~~ EXEC["Executive Strategy<br/>5-Yr TCO & HECVAT 4 Rubric<br/>8-FTE Org & Central IT RACI"]:::ops
    end

    SRC --> ING --> LAKE --> OUT --> OPS
```

---

## Enterprise vs. Open-Source + AI Force Multiplier Matrix

Every enterprise capability in a modern campus data shop has a mature, zero-license open-source counterpart, and local AI (`Ollama`) narrows the staffing gap for lean IR teams:

| Domain | Higher-Ed Enterprise Tools | Open-Source Stack in `edu-oss` | AI Force Multiplier |
| :--- | :--- | :--- | :--- |
| OLTP SIS & OLAP Lakehouse | Banner / PeopleSoft (Oracle/SQL Server) + Snowflake, Databricks, Fabric | PostgreSQL 16 + PgBouncer (OLTP / optional `postgres_ods`) + DuckDB / Apache Iceberg / MinIO (OLAP) | Generate synthetic FERPA-safe test data, RLS policies, and index tuning scripts |
| Ingestion & CDC | Fivetran, Informatica IICS, Ellucian Ethos, Workday RaaS | `dlt` (`sql_database`, `rest_api`, `filesystem` + Ethos EEDM), `ods_audit.change_history` triggers & Bronze contract gate | Scaffold REST/SFTP campus connectors (Canvas, Slate, NSC, Ethos) and schema-drift handlers |
| Transformation & Reconciliation | dbt Cloud, SQLMesh, Matillion, Cube Cloud | dbt Core (CLI), pure-SQL ERP adapters (`models/adapters/<erp>/`), `dbt-audit-helper` (`make reconcile`) & semantic contracts | Auto-generate dbt YAML documentation, adapter SQL, contracts, unit tests, and shadow checks |
| Orchestration | Astronomer (Airflow), Dagster+, Prefect Cloud | Dagster OSS (`dagster-webserver` + `dagster-daemon`, term partitions, calendar & quarantine sensors) | Draft asset definitions, partition backfills, compaction, and triage runbooks |
| Governance & Catalog | Collibra, Alation, Atlan, Informatica CDGC | OpenMetadata OSS (column lineage, Higher-Ed Glossary, `L1`–`L4` × `T1`–`T4` tags) & `compliance-audit` | Draft glossary definitions, suggest FERPA/PII tags, summarize lineage impacts |
| BI, Web SQL & Local AI | Tableau Server, Power BI Premium, Looker, DataGrip | Apache Superset + Redis, EduAI (Local Ollama + `sqlglot` AST), Tabularis Web (`/dba/`) | Generate semantic SQL metrics, small-cell suppression clauses, and governed Text-to-SQL |
| ITSM, KB & Agile PM | TeamDynamix, ServiceNow, Confluence, Jira | Frappe Helpdesk (`EduOSS Hub`, `EduOSS Triage Board`, `EduOSS PM Dashboard`), Zensical Data Cookbook (`/cookbook/`), GitHub Projects | Auto-classify incoming campus tickets, draft saved replies, convert dbt changes into SOPs |
| Zero-Trust Ingress, DR & Ops | Okta/Entra WAF, Veeam/Commvault, Datadog | Caddy + `oauth2-proxy` OIDC, `offen/docker-volume-backup` (GPG → MinIO), `make doctor` & `make restore-drill` | Generate OIDC/TLS hardening checks, compliance audit summaries, and cutover runbooks |

---

## Reference Repository & Release Roadmap

Maintained as a public GitHub repository under `division-labs` (leveraging GitHub Actions CI, multi-arch GHCR packaging, and GitHub Projects), `edu-oss` evolved from its `v0.1.0` seven-layer reference blueprint through `v0.2.0` (production Docker runtime, zero-trust ingress, campus ERP connectors), `v0.3.0` (Turnkey Platform Portal `/`, embedded Dex OIDC, dual Tabularis, VSCodium IDE, `cloud-init.yaml`), and `v0.4.0` (Editable Cookbook, 4-mode Integrated Planning Calendar + R2T4/NACUBO finance, OpenMetadata `1.5.10` showcase, declarative JSON provisioning, and `--profile ml` MLflow + `XGBoost`/`TreeSHAP`):

| Layer | Directory | Key Deliverables |
| :---: | :--- | :--- |
| 1 | [`01-oltp-olap-and-dba/`](./01-oltp-olap-and-dba/README.md) | Dual-server Compose + PgBouncer (`AUTH_QUERY`, `role_ir_analyst` `NOBYPASSRLS`), 3NF SIS DDL + CDC ledgers & optional `postgres_ods`, Faker loader, MinIO Parquet export, Tabularis Web, RLS pytest suite & `ADR-001` |
| 2 | [`02-elt-and-orchestration/`](./02-elt-and-orchestration/README.md) | `SOURCE_MODE` / `INGESTION_TIER` `dlt` router (Banner, Ethos/Colleague, PeopleSoft, Jenzabar, CSV, Canvas, Slate, NSC, PowerFAIDS), dbt `models/adapters/<erp>/`, `bronze_contract_gate.py`, unified `university_analytics` Medallion dbt + 4-mode Integrated Planning Calendar + `dbt-audit-helper` (`make reconcile`), Dagster OSS assets/sensors & CI |
| 3 | [`03-data-governance/`](./03-data-governance/README.md) | OpenMetadata `1.5.10` + persistent OpenSearch, Postgres + dbt + MLflow `mlModels` column lineage, `dim_column_governance`, Domain Stewards, Higher-Ed Business Glossary, `L1`–`L4` Sensitivity × `T1`–`T4` FERPA tags, `compliance_audit_report.py` & Governance Charter |
| 4 | [`04-bi-and-analytics/`](./04-bi-and-analytics/README.md) | Superset + Redis (`edu-oss Institutional Analytics (Certified)`), `L1`/`L2`-filtered `university_lakehouse_bi.duckdb`, EduAI (`/eduai/`, FIFO queue, `sqlglot` AST, dynamic `manifest.json` parity), `--profile ml` MLflow + `XGBoost` `QuantileDMatrix` + `TreeSHAP` + Pell fairness, `n < 10` suppression, WCAG AA & RLS tests |
| 5 | [`05-service-delivery-and-pm/`](./05-service-delivery-and-pm/README.md) | Frappe Ticket Desk (`/helpdesk`) 4-Tier SLAs, survey cooldown guards & campus KB, 5-tab Zensical Editable Data Cookbook (`/cookbook/`, collapsible recipe cards, inline `+` tab/page creation & shared Pop-Up Sheet Editor), `EduOSS Hub`, `EduOSS Triage Board` Kanban (`/app/hd-ticket/view/kanban/EduOSS%20Triage%20Board`), `EduOSS PM Dashboard` & Slate Roadmap |
| 6 | [`06-federal-reporting-accreditation-plan/`](./06-federal-reporting-accreditation-plan/README.md) | Full IPEDS survey suite (`IC`, `ADM`, `C`, `E12`, `EF`, `GR`/`GR200`/`OM`, `SFA`, `HR`, `F`, quarterly finance, DCS batch), ACTS, CGS/GRE, NSF SED, U.S. News, CUPA-HR, Delaware, SAM, FTE/ACT-SAT/Bursar NTR/R2T4/Faculty/Space/Housing/Advancement/NACE marts, State SLDS `.psv` + 10-rule edit check, CDS B–I, `export_reporting_packages.py` & 5-Yr SEM/STEEP |
| 7 | [`07-executive-strategy-and-tco/`](./07-executive-strategy-and-tco/README.md) | 3-Year Modernization Memo, 5-Year TCO Model (OSS+AI vs. SaaS), 15-Point HECVAT 4 RFP Rubric, 8-FTE Org Chart & Central IT RACI |

Supporting documentation, production deployment & operations tooling:
- [`Makefile`](./Makefile) & [`scripts/`](./scripts/) — Cross-platform CLI (`make demo-up`, `make quickstart`, `make quickstart-full`, `make start`, `make prod-up`, `make init-campus`, `make purge-synthetic`, `make doctor`, `make check-hardening`, `make bronze-contract-check`, `make dbt-build`, `make reconcile`, `make compliance-audit`, `make restore-drill`, `make live-e2e`, `make vscode-setup`, `make lint`, `make test`, `make pdf`, plus Windows-native [`scripts/eduoss_cli.py`](./scripts/eduoss_cli.py) and [`scripts/render_pdf.py`](./scripts/render_pdf.py)).
- [`deploy/`](./deploy/) & [`workspace/`](./workspace/) — Unified zero-trust runtime (`docker-compose.prod.yml`, `Caddyfile`, `Caddyfile.subdomains`, `oauth2-proxy`, `--profile demo-auth` Dex OIDC, `cloud-init.yaml`, `provision.*.json`, `Dockerfile`, `superset.Dockerfile`, `cookbook.Dockerfile`, `tabularis.Dockerfile`, `vscodium.Dockerfile`, `mlflow.Dockerfile`, scoped MinIO IAM, PgBouncer SCRAM/TLS, `offen/docker-volume-backup`) plus shared `L2`-isolated notebooks & models in `workspace/`.
- [`docs/REMOTE-DEMO-VM.md`](./docs/REMOTE-DEMO-VM.md) & [`docs/MIGRATION-V0.2.md`](./docs/MIGRATION-V0.2.md) — Turnkey remote Ubuntu VM demo/pilot box guide and campus stand-up & reconciliation runbook.
- [`pyproject.toml`](./pyproject.toml), [`uv.lock`](./uv.lock) & [`.sqlfluff`](./.sqlfluff) — Reproducible `uv` lockfile across phased Python extras (`phase1`, `phase2`, `phase5`, `phase6`, `ml`, `campus`, `dev`), Ruff/Pyright/pytest config, and SQLFluff linting targeting DuckDB + dbt Core.
- [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) & [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) — Cross-platform prerequisites, `make` / Python CLI reference, Tabularis/VSCodium setup, and end-to-end operator walkthrough.
- [`docs/edu-oss-playbook.html`](./docs/edu-oss-playbook.html) — Print-ready HTML/CSS source for the [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](./edu-oss-playbook.pdf) (renderable via `make pdf`).
- [`docs/ADR-TEMPLATE.md`](./docs/ADR-TEMPLATE.md), [`docs/Caddyfile.example`](./docs/Caddyfile.example), [`docs/REFERENCES.md`](./docs/REFERENCES.md), [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md), [`ROADMAP.md`](./ROADMAP.md), & [`CHANGELOG.md`](./CHANGELOG.md) — ADR template, reverse-proxy reference, canonical literature, third-party OSS notices, `v0.1.0`–`v0.4.0` roadmap, and release notes.

---

## Institutional Adoption & Operating Rhythm

Rather than prescribing a greenfield software build, the [*EduOSS Playbook*](./edu-oss-playbook.pdf) organizes production stand-up around a five-term integrated planning cycle (`Term 1 (Plan Signoff)` → `Term 2 (Tick: Pilot Review)` → `Term 2 (Tock: Stand-Up Signoff)` → `Term 3 (Tick: Parallel-Run Signoff)` → `Term 3 (Tock: Shadow Signoff)` → `Term 4 (Assessment Signoff)` → `Term 5 (Adjustment Plan)`), anchored in three core platform pillars:

- **Workload Isolation:** Separate row-oriented registration writes (Server 1) from columnar analytics and census snapshots (Server 2) so reporting never degrades ERP performance.
- **Cross-Silo Governance:** Align admissions, registrar, financial aid, and IR around shared glossary definitions, Domain Steward ownership, and enforced FERPA privacy boundaries.
- **Zero-License Operations:** Deliver certified BI, service-desk workflows, statutory filings, and metadata-only local AI via Ollama (defaulting to `gemma4:26b`) on portable open-source containers without commercial SaaS lock-in.

---

## Stakeholder Alignment & Adoption Walkthrough

Every campus room looks at a data platform through a different lens. Whether you are briefing academic leadership, Central IT, Finance, or your own IR staff, each phase of `division-labs/edu-oss` produces concrete artifacts tailored to the questions that matter most in that conversation:

| Campus Stakeholder Group | Primary Institutional Priority | Reference Artifacts & Evidence |
| :--- | :--- | :--- |
| Provost, Deans & Faculty | Trustworthy enrollment/equity metrics, accreditation readiness, strategic plan progress, predictable turnaround times | Phase 4 `edu-oss Institutional Analytics (Certified)` & EduAI (small-cell suppression & RLS), Phase 3 Business Glossary, Phase 6 Accreditation Evidence Matrix & Strategic Plan Scorecard |
| CIO & Central IT | ERP stability, cloud security, HECVAT 4 compliance, clear RACI boundaries without shadow IT | Phase 1 Dual-Server OLTP/OLAP benchmarks & RLS tests, Phase 3 OpenMetadata lineage, Phase 7 HECVAT 4 RFP Rubric & Central IT RACI |
| CFO & Enrollment VP | Multi-year budget predictability, SEM enrollment/tuition forecasting, avoiding SaaS lock-in, lean staffing ROI | Phase 6 SEM Cohort-Survival Forecast, Phase 7 5-Year TCO Model (low-cost OSS + local AI savings) & 3-Year Modernization Memo |
| IR & Technical Staff | Protection from chaotic ad-hoc requests, automated IPEDS/ACTS/State reporting workflows, modern tooling | Phase 2 dbt + Dagster CI pipeline, Phase 5 Frappe Helpdesk (`EduOSS Triage Board` WIP limits), Phase 6 IPEDS/ACTS & State SLDS edit-check pipelines, Master Reporting Calendar & Git-backed SOPs |

---

## Local Prerequisites & Manual Setup

For full macOS, Linux, and Windows WSL 2 instructions, troubleshooting, and `make` targets, see [`docs/QUICKSTART.md`](./docs/QUICKSTART.md). For the **Complete End-to-End Operator Walkthrough** across every tool, SQL view, dashboard, AI guardrail, ITSM board, and statutory export, see [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md), or explore any individual phase `README.md` (`01`–`07`) in the roadmap above.

- **Option A — One-Command Turnkey Demo:** Run `make bootstrap && make demo-up` (opens `https://localhost/` with embedded Dex OIDC + all consoles + Tabularis), and `make stop` or `make down` when finished. For a lightweight ~60s core-only pipeline run, use `make quickstart`.
- **Option B — Manual / Custom Setup:**
  1. **Container Runtime (macOS / Linux / Native Windows & WSL 2):** Install OSS **Colima + Docker CLI + Docker Compose** (macOS/Linux), or **Docker Desktop / Podman / Rancher Desktop** on Windows (use either Native PowerShell + `uv` + `python scripts/demo_stack.py up` or Ubuntu WSL 2 + `make`):
     ```bash
     # macOS (Homebrew)
     brew install colima docker docker-compose
     colima start --cpu 4 --memory 12   # 12 GiB supports OpenMetadata, Superset & MLflow cleanly
     ```
     ```powershell
     # Windows Native PowerShell (with Docker Desktop & uv installed)
     python scripts/eduoss_cli.py bootstrap
     .venv\Scripts\python.exe scripts/demo_stack.py up

     # Or Windows WSL 2 (PowerShell, once — then open Ubuntu WSL 2)
     wsl --install -d Ubuntu
     ```
  2. **Python 3.12 Tooling & `.env`:** Install [`uv`](https://docs.astral.sh/uv/), then run `make bootstrap` to copy [`.env.example`](./.env.example) → `.env` and install `[phase1,phase2,phase5,phase6,dev]` dependencies.
  3. **Local AI (Configured by Default; Optional for Core Pipeline):** EduAI (`/eduai/`) is enabled by default in `make demo-up` and preconfigured for local Ollama (`OLLAMA_MODEL` in `.env`, defaulting to `gemma4:26b`, a 26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows so it fits cleanly on 32 GB machines alongside Docker/Colima; remote CPU VMs default to `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL`). Install Ollama and run `ollama pull gemma4:26b` (or any other local Ollama model tag) to enable live Text-to-SQL; `make quickstart` runs the core data, dbt, and reporting pipeline without requiring Ollama.
  4. **Stage Promotion (`demo` → `sandbox` → `production`):** Purge synthetic records (`make purge-synthetic`), onboard campus ERP/API sources (`make init-campus`), run the 2–4 week `dbt-audit-helper` parallel run (`make reconcile`), and switch to campus OIDC (`make prod-up`; see [`docs/MIGRATION-V0.2.md`](./docs/MIGRATION-V0.2.md)).

---

## Upstream Open-Source Components & Attribution

`edu-oss` is released under the [Apache License 2.0](./LICENSE) (see [`NOTICE`](./NOTICE)) and orchestrates best-in-class open-source projects across its pre-built GHCR images and runtime Compose services. Full component inventories, copyleft source pointers, and modification notices are published in [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md) and embedded inside every `eduoss-*` container image at `/usr/share/licenses/edu-oss/`.

| Layer | Core Upstream Projects | Primary Licenses |
| :--- | :--- | :--- |
| OLTP, Storage & SQL | PostgreSQL 16, PgBouncer, MinIO, DuckDB, Apache Arrow (`pyarrow`), Tabularis + PostgreSQL/DuckDB plugins | PostgreSQL, ISC, Apache-2.0, MIT |
| ELT, Orchestration & Docs | Dagster OSS, dbt Core (`dbt-duckdb`), dlt, Zensical, NGINX Unprivileged | Apache-2.0, MIT, BSD-2-Clause |
| Governance & Catalog | OpenMetadata, OpenSearch, SQLFluff, Ruff | Apache-2.0, MIT |
| BI, ML & Workbench | Apache Superset, MLflow, XGBoost, SHAP, scikit-learn, VSCodium (`reh-web`) + Open-VSX Python/Jupyter/Ruff/SQLFluff/Jinja extensions | Apache-2.0, MIT, BSD-3-Clause |
| Service Desk, Ingress & Auth | Frappe Helpdesk, MariaDB, Redis, Dex IdP, `oauth2-proxy`, Caddy, Ollama, `docker-volume-backup` | AGPL-3.0, GPL-2.0, Apache-2.0, MIT, MPL-2.0 |

*(Note: `mariadb` and `ghcr.io/frappe/helpdesk` are referenced and pulled directly from their unmodified upstream registries rather than rebuilt or republished by `edu-oss`.)*
