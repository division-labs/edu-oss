# 3-Year Institutional Data & Analytics Modernization Memo

- **To:** President, Provost, Chief Financial Officer, Chief Information Officer
- **From:** Director of Institutional Research / Executive Director of Data & Analytics
- **Status:** Reference Proposal Template (Phase 7 — Assign Campus Owners, Funding Gates & Target Dates Before Adoption)

---

## 1. Executive Summary

Legacy institutional reporting suffers from two chronic bottlenecks: direct queries against transactional Student Information System (SIS) replicas during registration/census windows and unstandardized departmental spreadsheets that produce conflicting headcounts. The **edu-oss** modernization program replaces this fragile pattern with an isolated, dual-server open-source lakehouse (`PostgreSQL 16 + PgBouncer` OLTP on Server 1; `MinIO + DuckDB + dbt Core` OLAP on Server 2), delivering a verified **30.8x analytical query speedup** and **15.9x Zstd Parquet compression** at near-zero software licensing cost.

## 2. Three-Year Phased Roadmap

- **Year 1 — Foundation & Workload Isolation:** Dual-server OLTP/OLAP, automated dbt census snapshots (`snapshot_type = 'census'`, `snapshot_version`), Dagster `03:30 AM` overnight orchestration + `@run_failure_sensor` alerting, governed OpenMetadata Business Glossary, and PostgreSQL/Superset FERPA RLS (`provost_user` vs. `dean_eng_user`).
- **Year 2 — Self-Service BI & Compliance Automation:** 5-tab Certified `edu-oss Institutional Analytics (Certified)` dashboard in Apache Superset (Okabe-Ito WCAG 2.1 AA) + local **EduAI** assistant, Frappe Helpdesk 4-Tier SLA intake & Knowledge Base deflection, and automated IPEDS EF/GR (including DCS key-value upload), NCES ACTS, State SLDS 10-rule edit checks, and Common Data Set B/C pipelines.
- **Year 3 — Strategic Analytics & AI Enablement:** 5-year SEM cohort-survival & Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) modeling, continuous Evidence-as-Code Accreditation Repository, and metadata-only local AI (Ollama) Text-to-SQL strictly over certified Gold/Semantic views.

## 3. Risks, Dependencies & Executive Decisions Requested

1. **Snapshot Restatement Dual-Control Policy:** Approve mandatory `P2` dual-control sign-off (IR Director + Registrar/CFO) for any `snapshot_version > 1` restatement after 10th-day census freeze.
2. **Central IT Infrastructure Allocation:** Provision two isolated Linux VMs (or Kubernetes/Docker hosts) inside the campus VPC (`4 vCPU / 12–16 GiB RAM` for OLAP/BI/Governance) and campus IdP (SAML 2.0/OIDC) integration.
3. **HECVAT 4 & GLBA Procurement Gate:** Adopt the 15-point HECVAT 4 rubric as mandatory for all future SaaS/CRM integrations (e.g., Slate CRM migration).


---

# 5-Year Total Cost of Ownership (TCO): AI-Assisted OSS vs. Enterprise SaaS

- **Status:** Reference Template (Phase 7 Baseline — Customize with Institution Vendor Quotes, Implementation Estimates & Dates)

---

## 1. Illustrative Cost Assumptions (Regional/R2 Baseline)

- **Fully Loaded FTE Cost:** `$125,000 / year` (salary + ~32% benefits; `1.5 FTE` dedicated platform/analytics engineering support for OSS vs. `1.0 FTE` vendor-managed admin for SaaS)
- **Institution Profile:** ~18,000 Fall headcount regional/R2 public university (6 colleges, 45 departments, 85 majors; 120,000+ historical person records across 8 years)
- **Compute / Compose-Profile Sizing:** Dual-server on-prem/VPC VMs (`$12,000 / year` for `8 vCPU / 32 GiB RAM` total across `--profile core`, `--profile bi`, `--profile itsm`)
- **Scope Note:** Replace enterprise SaaS list-price ranges and internal FTE rates with institution-specific procurement quotes and DR/migration budgets prior to Board submission (see `ROADMAP.md` `M2.4` / `M2.5`).

## 2. Five-Year Stack Comparison

| Cost Category | Enterprise SaaS Stack (5-Yr) | Low-Cost AI-Assisted OSS Stack (5-Yr) | Delta / Savings |
| :--- | :---: | :---: | :---: |
| Cloud Data Warehouse / Lakehouse Compute & Storage | `$325,000` (Snowflake/Databricks) | `$60,000` (On-Prem/VPC VMs + MinIO/DuckDB) | **`-$265,000`** |
| Ingestion / CDC Connectors | `$180,000` (Fivetran) | `$0` (OSS `dlt` / Debezium) | **`-$180,000`** |
| Transformation & Orchestration | `$240,000` (dbt Cloud + Astronomer) | `$0` (OSS dbt Core + Dagster) | **`-$240,000`** |
| Data Catalog & Governance | `$450,000` (Collibra / Alation) | `$0` (OSS OpenMetadata + OpenSearch) | **`-$450,000`** |
| BI & Visualization Licensing | `$350,000` (Tableau / Power BI) | `$0` (OSS Apache Superset + Redis) | **`-$350,000`** |
| ITSM / Knowledge Base / PM | `$210,000` (ServiceNow / Jira) | `$0` (OSS Frappe Helpdesk / Zensical / GitHub) | **`-$210,000`** |
| AI Coding & Ops Assistants | `$45,000` (Enterprise AI seats) | `$5,000` (Local Ollama; e.g., `gemma4:26b`) | **`-$40,000`** |
| Implementation & Internal FTE Support | `$680,000` (`1.0 FTE` + `$55k` SI) | `$937,500` (`1.5 FTE` internal @ `$125k/yr`) | `+$257,500` |
| **5-Year Total Cost of Ownership** | **`$2,480,000`** | **`$1,002,500`** | **`-$1,477,500 (59.6% Savings)`** |

## 3. Sensitivity & Lock-In Analysis

- **Open-Table Exit Portability:** All Gold marts and historical snapshots live in open **Zstd Parquet / DuckDB** inside S3-compatible MinIO (`lakehouse-gold`). Migrating to Snowflake, BigQuery, or Databricks in Year 4 requires zero proprietary extraction fees.
- **Staffing Leverage:** Automated IPEDS/ACTS/SLDS pipelines (`make dbt-build` + `state_slds_export.py`), Evidence-as-Code (`render_accreditation_matrix.py`), and Frappe Helpdesk KB deflection reclaim an estimated **1.2 FTE/year** (`~$150,000/yr`) of manual compliance reconciliation capacity.
