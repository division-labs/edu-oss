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
