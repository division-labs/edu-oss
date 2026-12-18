# 12-Week Scrumban Roadmap: Slate Admissions CRM to Cloud Lakehouse Migration

- **Board Platform:** Frappe Helpdesk (`edu-oss Triage Board`) / GitHub Projects (`division-labs/edu-oss`)
- **Methodology:** Scrumban (2-week planning cadences + continuous pull-based flow)
- **Kanban Columns:** `Intake Triage` → `Steward Approval` → `Ready` → `In Progress [WIP Limit: 2/analyst]` → `Peer QA Review` → `Delivered`

---

## Cross-Team Dependencies

| Dependency Team | Handoff Gate | Target Week |
| :--- | :--- | :--- |
| **IT Security (CISO)** | HECVAT 4 & GLBA Safeguards review; SFTP/API service-account key rotation | Weeks 1–2 |
| **Admissions Operations** | Slate Query Web Service field mapping (`slate_application_id`, `common_app_id`, upstream race/ethnicity) | Weeks 2–4 |
| **Registrar & IR Stewards** | `xw_program_plan` + `sis_admissions_funnel` identity resolution sign-off | Weeks 6–8 |

---

## 4 Epics & 16 User Stories

### Epic 1: Security, HECVAT 4 & Bronze Ingestion (Weeks 1–3)
1. **SLATE-101 (3 pts):** Complete HECVAT 4 / GLBA vendor security checklist & service-account credential vaulting in `.env` / Vault. *(Blocked by IT Security)*
2. **SLATE-102 (5 pts):** Provision read-only Slate Query Web Service endpoint (`GET /manage/query/run`) & register in OpenMetadata `API` catalog.
3. **SLATE-103 (5 pts):** Build incremental `dlt` Bronze extractor (`raw_external.slate_applicants_raw`) with schema-evolution alerts.
4. **SLATE-104 (3 pts):** Add Dagster `03:30 AM` overnight schedule dependency & `@run_failure_sensor` Frappe Helpdesk routing.

### Epic 2: Silver Identity Resolution & Quarantine Governance (Weeks 4–6)
5. **SLATE-201 (5 pts):** Implement deterministic + probabilistic person matching (`slate_person_id` ↔ `sis_persons.person_id`) in dbt Silver.
6. **SLATE-202 (3 pts):** Route unmapped Slate academic interest codes to `quarantine_unmapped_programs` + `UNMAPPED_PROGRAM_CODE` webhook.
7. **SLATE-203 (3 pts):** Validate upstream race/ethnicity (`IPEDS_RACE_ETHNICITY`) and first-gen indicator parity against Common App 2023+ rules.
8. **SLATE-204 (2 pts):** Add dbt singular tests (`assert_slate_no_duplicate_apps.sql`, `not_null`, `accepted_values`).

### Epic 3: Gold Admissions Funnel Marts & Summer Melt Analytics (Weeks 7–9)
9. **SLATE-301 (5 pts):** Build `mart_admissions_yield_funnel` (Inquiry → Applicant → Admit → Deposit → Census Enrolled) in dbt Gold.
10. **SLATE-302 (3 pts):** Compute **Summer Melt Rate** (`Deposited_Not_Enrolled_at_Census / Deposited`) disaggregated by `student_campus_code` & Pell/First-Gen.
11. **SLATE-303 (3 pts):** Register `mart_admissions_yield_funnel` in OpenMetadata with glossary terms, FERPA tags, and dbt Data Quality test results.
12. **SLATE-304 (2 pts):** Export `mart_admissions_yield_funnel.parquet` to MinIO `lakehouse-gold` + refresh `university_lakehouse_bi.duckdb`.

### Epic 4: Superset Executive Views, UAT & Decommission Legacy SFTP (Weeks 10–12)
13. **SLATE-401 (5 pts):** Build Superset *Admissions Yield & Summer Melt* tab with Okabe-Ito palette, direct labels, and accessible summary table.
14. **SLATE-402 (3 pts):** Configure `EduOSS_Admissions_VP` Superset RBAC role & verify `provost_user` vs. `dean_eng_user` RLS isolation.
15. **SLATE-403 (3 pts):** Conduct 2-week parallel reconciliation UAT with Admissions Ops (variance ≤ 0.1% against legacy Slate exports).
16. **SLATE-404 (2 pts):** Decommission legacy manual CSV/SFTP exports and publish runbook in Frappe Helpdesk Knowledge Base.
