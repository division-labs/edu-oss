# `edu-oss`

[![dbt & Python CI](https://github.com/division-labs/edu-oss/actions/workflows/dbt_ci.yml/badge.svg)](https://github.com/division-labs/edu-oss/actions/workflows/dbt_ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg)](./pyproject.toml)

> **An Open-Source Playbook & Reference Implementation for Higher-Education Data Engineering, Dual-Server OLTP/OLAP, Cross-Silo Governance, Statutory Reporting, and Strategic Analytics** — companion to the [*EduOSS Playbook*](./edu-oss-playbook.pdf).

https://github.com/user-attachments/assets/51f4220a-0db0-400d-89c8-dcc7def8374b

Anyone preparing for a pre-census enrollment briefing recognizes a recurring higher-education paradox: Admissions, the Registrar, Financial Aid, and Institutional Research can each arrive at the same leadership table with different numbers despite running capable local operations. As Karl Weick (1976) observed, universities function as *"loosely coupled systems"* in which academic and administrative units preserve local responsiveness at the cost of tight institution-wide coordination. Building on that framework, Trinidad et al. (2024) show how data-capable campus offices become *"effective subunits in ineffective systems"* — tightly coupled to their own internal workflows while remaining loosely coupled to shared institutional definitions.

This repository bridges foundational database systems research with the practical realities of leading a campus data, BI, or Institutional Research organization (Fournier, 2017; DeGrandis, 2022). By pairing a **low-cost open-source data stack** (Docker/Colima, PostgreSQL 16 + PgBouncer, MinIO, DuckDB, dbt Core, Dagster OSS, OpenMetadata, Apache Superset, Frappe Helpdesk, and **EduAI**) with **local AI-assisted engineering** via **Ollama** (any local model; defaulting to `gemma4:26b`), lean campus teams can unify technical architecture and cross-unit governance without six-figure commercial SaaS lock-in.

---

## Core Architectural Thesis: Isolate Workloads, Automate Compliance & Elevate Campus Analytics

Traditional campus reporting shops frequently execute heavy IPEDS, accreditation, and BI queries directly against live Student Information System (SIS) replicas — degrading registration performance precisely when students and advisors need sub-second responsiveness, while incurring steep vendor licensing fees.

This playbook establishes three foundational shifts so lean campus data and IR teams spend less time reconciling conflicting spreadsheets and more time advancing strategic enrollment and student-success analytics:

1. **Workload Isolation (Dual-Server OLTP / OLAP):** Separate row-oriented transactional registration writes (Server 1: PostgreSQL 16 + PgBouncer) from columnar analytical scans and immutable 10th-day census snapshots (Server 2: MinIO + Parquet / Apache Iceberg + DuckDB).
2. **Cross-Silo Coupling & Governance:** Address both technical and cultural coupling (*Weick, 1976; Trinidad et al., 2024*) through dbt Core Medallion modeling, OpenMetadata lineage, Domain Steward ownership, a governed Higher-Ed Business Glossary, and orthogonal 4-level `Sensitivity` (`L1`–`L4`) + 4-tier `FERPA` (`T1`–`T4`) classifications.
3. **Local AI-Assisted Open-Source Operations:** Use local AI coding and operations assistants (`Ollama`, supporting any local model and defaulting to `gemma4:26b`) to scaffold FERPA-safe synthetic datasets, dbt tests, connectors, and SOPs — and power **EduAI**, a sensitivity-gated, role-scoped Text-to-SQL assistant confined strictly to certified Gold views.

---

## Quickstart, Daily Lifecycle & Live Consoles

Stand up the stack for the first time with `make quickstart` (core) or `make quickstart-full` (all 7 phases), then pause and resume daily in seconds without re-seeding (see [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) and [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md)):

```bash
# First-time setup (creates .env/.venv, seeds data, runs dlt + dbt + tests)
make bootstrap
make quickstart-full    # Or `make quickstart` for core Postgres + MinIO + dbt only

# Daily workflow (preserves Postgres, MinIO, OpenMetadata, Superset, Frappe & DuckDB state)
make stop               # End of day: stop Dagster/EduAI & pause all containers
make start              # Next day: fast-resume everything without re-seeding (`make start-core` for Phase 1)
make down               # Tear down containers/networks while keeping all data volumes
make reset              # Factory reset: delete all volumes, DuckDB files, exports & logs
```

| Console | URL | Default Local Credentials (Admin & Demo Personas) | Role in the Stack |
| :--- | :--- | :--- | :--- |
| **Apache Superset** | `http://127.0.0.1:8088` | `admin` / `admin` · Personas: `provost_user` / `provost`, `dean_eng_user` / `deaneng`, `dean_arts_user` / `deanarts` | `edu-oss Institutional Analytics (Certified)` — multi-tab dashboards, RLS & `n < 10` suppression |
| **EduAI** | `http://127.0.0.1:8502` | Server-enforced RBAC (`IR_AI_ROLE=provost_user` / `X-Eduoss-Role`) | Local Ollama Text-to-SQL assistant gated by 4-level Sensitivity & RBAC/RLS |
| **WhoDB** | `http://127.0.0.1:8085` | DuckDB (`university_lakehouse_bi.duckdb`) · Postgres RBAC (`ir_admin_user` / `test_ir_pw`) | Browser analyst SQL workbench (`/sql/` in prod) over `L1`/`L2` BI DuckDB & PgBouncer RBAC |
| **Tabularis Web** | `https://127.0.0.1:8978` | Configured in `.env` (PostgreSQL `sis_admin` / `change_me_local_oltp`) | Browser DBM/DBA workbench (`/dba/` `--profile dba` in prod) with SQL Notebooks, Visual `EXPLAIN` & DDL |
| **Frappe Helpdesk** | `http://127.0.0.1:8089/helpdesk` | `Administrator` / `admin` · Agent: `ir_analyst@eduoss.local` / `eduoss_demo_2026` · Requesters: `provost_user@eduoss.local`, `dean_*` / `eduoss_demo_2026` | 4-Tier SLA intake, `edu-oss Hub`, `edu-oss Triage Board` Kanban & `edu-oss PM Dashboard` |
| **Zensical Cookbook** | `http://127.0.0.1:3080` | Static Git-backed IR & Analyst docs (no login required) | IR/Analyst SQL Cookbook, Medallion Data Catalog, Business Glossary & statutory SOPs |
| **Dagster OSS** | `http://127.0.0.1:3000` | Local UI (no login in dev) | Term-partitioned Medallion assets, `03:30 AM` overnight schedule, quarantine & failure sensors |
| **OpenMetadata** | `http://127.0.0.1:8585` | `admin@open-metadata.org` / `admin` (also seeded: `ir_analyst`, `provost_user`, `dean_eng_user`, `dean_arts_user`) | End-to-end lineage, Higher-Ed Business Glossary, Domain Stewards & dbt Data Quality tests |
| **MinIO Console** | `http://127.0.0.1:9001` | `minioadmin` / `change_me_local_minio` | Versioned Bronze/Silver/Gold & backup Parquet buckets (`lakehouse-gold`, `lakehouse-backups`) |

> **Local Dev Credentials Only:** Replace all default passwords in `.env` and place `deploy/Caddyfile` + `oauth2-proxy` (`docs/Caddyfile.example`) in front of services before exposing any port beyond `localhost`.

### Stack & Host Specifications

- **Transactional & Object Storage:** PostgreSQL 16 + PgBouncer (`AUTH_QUERY` multi-user RBAC & curated `ir_analyst` schema), MinIO (S3-compatible Zstd Parquet, versioned `lakehouse-gold` & `lakehouse-backups`), DuckDB (Medallion lakehouse + `L1`/`L2`-filtered `university_lakehouse_bi.duckdb`), Redis
- **ELT, Orchestration & Governance:** `dlt`, dbt Core (Medallion staging, intermediate, quarantine, Gold/Semantic models, SCD2 snapshots & automated tests), Dagster OSS (asset orchestration, calendar/quarantine/failure sensors), OpenMetadata (`L1`–`L4` Sensitivity × `T1`–`T4` FERPA)
- **BI, Web SQL, ITSM & Local AI:** Apache Superset (certified multi-tab dashboards, RLS & `n < 10` suppression), **WhoDB** (analyst web SQL), **Tabularis Web** (DBM SQL Notebooks & Visual `EXPLAIN`), optional `code-server` (`--profile ide`), Frappe Helpdesk (4-tier SLAs, Kanban & PM Dashboard), **EduAI** via local Ollama (`gemma4:26b` default, model-agnostic; `sqlglot` AST + `L1`/`L2` `manifest.json` parity & bounded FIFO queue)
- **Security, DR & Statutory Standards:** IPEDS (`EF`/`EF1`/`GR`), ACTS, State SLDS, CDS (`B`/`C`), NSC StudentTracker 3.0, HECVAT 4, `pgaudit` + PostgreSQL RLS, Caddy + `oauth2-proxy` OIDC (`deploy/docker-compose.prod.yml`), GPG-encrypted `offen/docker-volume-backup`, and `make restore-drill`
- **Host / Workstation Targets:** macOS (Colima + Docker), Linux, Windows WSL 2 (Docker Desktop / Rancher / Podman); `4+ CPU`, `12 GiB+ RAM` for full Docker stack (`32 GiB` with local `gemma4:26b`; `make quickstart` runs without Ollama) — see [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) for all console walkthroughs

---

## Platform Architecture

Each layer of the stack is designed around strict separation of concerns — keeping live registration traffic isolated on Server 1 while feeding versioned, tested, and governed analytical products on Server 2:

```mermaid
flowchart TB
    classDef olap fill:#eff6ff,stroke:#1d4ed8,stroke-width:1.5px,color:#0f172a
    classDef oltp fill:#f8fafc,stroke:#475569,stroke-width:1.5px,color:#0f172a
    classDef gov fill:#f0fdf4,stroke:#15803d,stroke-width:1.5px,color:#0f172a
    classDef ops fill:#f8fafc,stroke:#64748b,stroke-width:1.2px,color:#0f172a

    subgraph SRC["1 · Sources & Server 1 (OLTP Isolation)"]
        direction LR
        SIS["PostgreSQL 16 + PgBouncer<br/>Wide 3NF SIS + CDC Ledger<br/>RBAC, RLS & term_code Partitions"]:::oltp ~~~ EXT["External Feeds<br/>Slate / Common App, Canvas LMS<br/>& NSC StudentTracker"]:::oltp
    end

    subgraph ING["2 · Ingestion & Orchestration"]
        direction LR
        CDC["dlt / Debezium CDC<br/>Incremental + Event Capture"]:::olap ~~~ DAG["Dagster OSS<br/>Term-Partitioned Assets & Compaction"]:::olap
    end

    subgraph LAKE["3 · Server 2: OLAP Lakehouse & Semantic Layer"]
        direction LR
        MINIO["MinIO Object Store<br/>Parquet / Apache Iceberg"]:::olap ~~~ DBT["DuckDB + dbt Core<br/>Staging → Cohort → Snapshots → Gold"]:::olap ~~~ SEM["Semantic Layer<br/>MetricFlow / Governed Views + Contracts"]:::olap
    end

    subgraph OUT["4 · Governance, Analytics & Institutional Reporting"]
        direction LR
        OM["OpenMetadata<br/>Lineage, Glossary & 4-Level Sensitivity"]:::gov ~~~ SUP["Apache Superset + Redis & EduAI<br/>Certified BI, RLS, WCAG Target & Local AI"]:::gov ~~~ REP["Statutory & Integrated Planning<br/>IPEDS, ACTS, SLDS, CDS & SEM"]:::gov
    end

    subgraph OPS["5 · Service Delivery & Executive Strategy"]
        direction LR
        ITSM["Frappe Helpdesk & edu-oss Hub<br/>4-Tier SLA Triage, KB & Kanban PM"]:::ops ~~~ EXEC["Executive Governance<br/>5-Yr TCO, HECVAT 4 & RACI"]:::ops
    end

    SRC --> ING --> LAKE --> OUT --> OPS
```

---

## Enterprise vs. Open-Source + AI Force Multiplier Matrix

Every enterprise capability in a modern campus data shop has a mature, zero-license open-source counterpart — and local AI (`Ollama`) narrows the staffing gap for lean IR teams:

| Domain | Higher-Ed Enterprise Tools | Open-Source Lab Stand-In | AI Force Multiplier |
| :--- | :--- | :--- | :--- |
| **OLTP SIS & OLAP Lakehouse** | Banner / PeopleSoft (Oracle/SQL Server) + Snowflake, Databricks, Fabric | PostgreSQL 16 + PgBouncer (OLTP) + DuckDB / Apache Iceberg / MinIO (OLAP) | Generate synthetic FERPA-safe test data, RLS policies, and index tuning scripts |
| **Ingestion & CDC** | Fivetran, Informatica IICS, Ellucian Ethos, Workday RaaS | `dlt` (data load tool), Debezium, Airbyte OSS | Scaffold REST API connectors (Canvas, Slate, NSC) and schema-drift handlers |
| **Transformation & Modeling** | dbt Cloud, SQLMesh, Matillion, Cube Cloud | dbt Core (CLI), MetricFlow / Cube OSS, SQLMesh | Auto-generate dbt YAML documentation, contracts, unit tests, and SQL refactoring |
| **Orchestration** | Astronomer (Airflow), Dagster+, Prefect Cloud | Dagster OSS, Apache Airflow (Docker) | Draft asset definitions, partition backfills, compaction, and triage runbooks |
| **Governance & Catalog** | Collibra, Alation, Atlan, Informatica CDGC | OpenMetadata, DataHub | Draft glossary definitions, suggest FERPA/PII tags, summarize lineage impacts |
| **BI & Analytics** | Tableau Server, Power BI Premium, Looker | Apache Superset + Redis, **EduAI** (Local Ollama) | Generate semantic SQL metrics, small-cell suppression clauses, and governed Text-to-SQL |
| **ITSM & Ticketing** | TeamDynamix, ServiceNow, Jira Service Management | Frappe Helpdesk (`edu-oss Hub`, `edu-oss Triage Board`) | Auto-classify incoming campus tickets, draft saved replies, flag FERPA risks |
| **Knowledge Base & PM** | Confluence, SharePoint, Jira Software, Smartsheet | Zensical Data Cookbook + Frappe Helpdesk KB, `edu-oss PM Dashboard`, GitHub Projects | Convert SQL/dbt changes into updated IPEDS SOPs and summarize sprint bottlenecks |

---

## Reference Repository & Release Roadmap

Maintained as a public GitHub repository under `division-labs` (leveraging GitHub Actions CI and GitHub Projects), `edu-oss` organizes the architecture into seven progressive phase milestones (`phase-1-oltp-olap` through `phase-7-executive-capstone`, consolidated at release `v0.1.0`) — providing campus technology leaders and IR teams with an auditable "University in a Box" reference implementation:

| Phase | Weeks | Phase Milestone | Directory | Key Deliverables |
| :---: | :---: | :--- | :--- | :--- |
| **1** | 1–5 | `phase-1-oltp-olap` | [`01-oltp-olap-and-dba/`](./01-oltp-olap-and-dba/README.md) | Dual-server Compose + PgBouncer, 3NF SIS DDL + CDC ledgers, deterministic Faker loader, MinIO Parquet export, benchmarks, RLS pytest suite & `ADR-001` |
| **2** | 6–10 | `phase-2-elt-dbt-dagster` | [`02-elt-and-orchestration/`](./02-elt-and-orchestration/README.md) | `dlt` extractors (SIS, Slate, Canvas, NSC), unified `university_analytics` dbt Core + semantic views & tests, Dagster OSS assets/sensors & CI |
| **3** | 11–15 | `phase-3-governance-openmetadata` | [`03-data-governance/`](./03-data-governance/README.md) | OpenMetadata Compose, Postgres + dbt lineage, Domain Stewards, Higher-Ed Business Glossary, 4-level `Sensitivity` + FERPA tags & Governance Charter |
| **4** | 16–18 | `phase-4-bi-superset` | [`04-bi-and-analytics/`](./04-bi-and-analytics/README.md) | Superset + Redis (`edu-oss Institutional Analytics (Certified)`), **EduAI** (`:8502`), `n < 10` suppression, WCAG AA & RLS tests |
| **5** | 19–22 | `phase-5-itsm-and-pm` | [`05-service-delivery-and-pm/`](./05-service-delivery-and-pm/README.md) | Frappe Helpdesk (`:8089`) 4-Tier SLAs & campus KB, **Zensical** (`:3080`) IR Data Cookbook, `edu-oss Hub`, `edu-oss Triage Board` Kanban, `edu-oss PM Dashboard` & Slate Roadmap |
| **6** | 23–26 | `phase-6-reporting-and-sem` | [`06-federal-reporting-accreditation-plan/`](./06-federal-reporting-accreditation-plan/README.md) | IPEDS (`EF1`) & ACTS marts, State SLDS `.psv` + 10-rule edit check, CDS B/C mart, Master Calendar, Accreditation Matrix & 5-Yr SEM/STEEP Scorecard |
| **7** | 27–28 | `phase-7-executive-capstone` | [`07-executive-strategy-and-tco/`](./07-executive-strategy-and-tco/README.md) | 3-Year Modernization Memo, 5-Year TCO Model (OSS+AI vs. SaaS), 15-Point HECVAT 4 RFP Rubric, 8-FTE Org Chart & Central IT RACI |

Supporting documentation & root configuration:
- [`Makefile`](./Makefile) & [`scripts/quickstart.sh`](./scripts/quickstart.sh) — One-command starter CLI (`make quickstart`, `make quickstart-full`, `make start`, `make prod-up`, `make restore-drill`, `make vscode-setup`, `make dbt-build`, `make lint`, `make test`, `make pdf`).
- [`pyproject.toml`](./pyproject.toml) & [`.sqlfluff`](./.sqlfluff) — Phased open-source Python dependencies (`phase1`, `phase2`, `phase6`, `dev`), Ruff/pytest config, and SQLFluff linting targeting DuckDB + dbt Core.
- [`docs/QUICKSTART.md`](./docs/QUICKSTART.md) & [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) — Cross-platform prerequisites, `make` CLI reference, and exhaustive end-to-end operator walkthrough with live screenshots.
- [`docs/edu-oss-playbook.html`](./docs/edu-oss-playbook.html) — Print-ready HTML/CSS source for the [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](./edu-oss-playbook.pdf) (renderable via headless Chromium/Edge `--print-to-pdf`).
- [`docs/ADR-TEMPLATE.md`](./docs/ADR-TEMPLATE.md), [`docs/Caddyfile.example`](./docs/Caddyfile.example), [`docs/REFERENCES.md`](./docs/REFERENCES.md), [`ROADMAP.md`](./ROADMAP.md), & [`CHANGELOG.md`](./CHANGELOG.md) — ADR template, zero-trust reverse-proxy config, canonical literature, `v0.2.0` migration roadmap, and `v0.1.0` release notes.

---

## Phased Delivery Rhythm (7-Phase Reference Rollout)

- **Architecture & Policy Alignment:** Start each phase with foundational database systems papers, higher-education organizational and integrated planning research (Weick, 1976; Trinidad et al., 2024; Hinton, 2022; SCUP, 2024), and EDUCAUSE/NCES standards so technical choices align with institutional reality.
- **Platform Engineering & Verification:** Stand up and stress-test the low-cost OSS stack locally via Docker/Colima Compose profiles. Use local AI via Ollama (any local model; e.g., `gemma4:26b` by default) to accelerate tests, synthetic data, and documentation under engineering review.
- **Institutional Governance & Synthesis:** Capture decisions in concise Architecture Decision Records (ADRs), Standard Operating Procedures (SOPs), and executive briefs that translate engineering progress into clear value for a Provost, CIO, or CFO.

---

## Stakeholder Alignment & Adoption Walkthrough

Every campus room looks at a data platform through a different lens. Whether you are briefing academic leadership, Central IT, Finance, or your own IR staff, each phase of `division-labs/edu-oss` produces concrete artifacts tailored to the questions that matter most in that conversation:

| Campus Stakeholder Group | Primary Institutional Priority | Reference Artifacts & Evidence |
| :--- | :--- | :--- |
| **Provost, Deans & Faculty** | Trustworthy enrollment/equity metrics, accreditation readiness, strategic plan progress, predictable turnaround times | Phase 4 `edu-oss Institutional Analytics (Certified)` & **EduAI** (small-cell suppression & RLS), Phase 3 Business Glossary, Phase 6 Accreditation Evidence Matrix & Strategic Plan Scorecard |
| **CIO & Central IT** | ERP stability, cloud security, HECVAT 4 compliance, clear RACI boundaries without shadow IT | Phase 1 Dual-Server OLTP/OLAP benchmarks & RLS tests, Phase 3 OpenMetadata lineage, Phase 7 HECVAT 4 RFP Rubric & Central IT RACI |
| **CFO & Enrollment VP** | Multi-year budget predictability, SEM enrollment/tuition forecasting, avoiding SaaS lock-in, lean staffing ROI | Phase 6 SEM Cohort-Survival Forecast, Phase 7 5-Year TCO Model (low-cost OSS + local AI savings) & 3-Year Modernization Memo |
| **IR & Technical Staff** | Protection from chaotic ad-hoc requests, automated IPEDS/ACTS/State reporting workflows, modern tooling | Phase 2 dbt + Dagster CI pipeline, Phase 5 Frappe Helpdesk (`edu-oss Triage Board` WIP limits), Phase 6 IPEDS/ACTS & State SLDS edit-check pipelines, Master Reporting Calendar & Git-backed SOPs |

---

## Local Prerequisites & Manual Setup

For full macOS, Linux, and Windows WSL 2 instructions, troubleshooting, and `make` targets, see [`docs/QUICKSTART.md`](./docs/QUICKSTART.md). For the **Complete End-to-End Operator Walkthrough** across every tool, SQL view, dashboard, AI guardrail, ITSM board, and statutory export, see [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) — or dive into any individual phase `README.md` (`01`–`07`) in the roadmap above.

- **Option A — One-Command Quickstart:** Run `make bootstrap && make quickstart` (or `make quickstart-full` for all consoles + `make smoke-test` to verify).
- **Option B — Manual Phase-by-Phase Setup:**
  1. **Container Runtime (macOS / Linux / Windows WSL 2):** Install OSS **Colima + Docker CLI + Docker Compose** (macOS/Linux), or **Docker Desktop / Podman / Rancher Desktop** with the **WSL 2** backend on Windows (run all `make` commands inside your Ubuntu WSL 2 shell):
     ```bash
     # macOS (Homebrew)
     brew install colima docker docker-compose
     colima start --cpu 4 --memory 12   # 12 GiB supports OpenMetadata & Superset cleanly
     ```
     ```powershell
     # Windows (PowerShell, once — then open Ubuntu WSL 2)
     wsl --install -d Ubuntu
     ```
  2. **Python 3.12 Tooling & `.env`:** Install [`uv`](https://docs.astral.sh/uv/), then run `make bootstrap` to copy [`.env.example`](./.env.example) → `.env` and install `[phase1,phase2,phase6,dev]` dependencies.
  3. **Local AI (Configured by Default; Optional for Core Pipeline):** **EduAI** (`:8502`) is launched by default in `make quickstart-full` and preconfigured for local **Ollama** (`OLLAMA_MODEL` in `.env`, defaulting to `gemma4:26b`, a 26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows so it fits cleanly on 32 GB machines alongside Docker/Colima). Install Ollama and run `ollama pull gemma4:26b` (or `gemma4:26b-mlx`, `gemma4:26b-a4b-it-qat`, or any other local Ollama model tag) to enable live Text-to-SQL; `make quickstart` runs the full data, dbt, and reporting pipeline without requiring Ollama.
  4. **Start Phase 1 Dual-Server Stack:** Run `make phase1-up && make minio-init`, then follow [`docs/WALKTHROUGH.md`](./docs/WALKTHROUGH.md) or [`01-oltp-olap-and-dba/README.md`](./01-oltp-olap-and-dba/README.md).
  5. **Container Profiles (RAM Hygiene):** Run only the active phase's Docker Compose profile on the shared bridge network rather than keeping all seven phases active simultaneously unless you have 16+ GiB allocated.
