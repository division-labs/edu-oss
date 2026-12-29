# Sample 12-Week Scrumban Roadmap: Onboarding an Upstream Campus Source

Use this vendor-neutral template when onboarding a read-only upstream campus source (SIS, CRM, LMS, Financial Aid, or HR) into EduOSS. Adapt story owners and handoff gates to your campus office structure.

- **Board Platform:** Frappe Helpdesk (`EduOSS Kanban`) and GitHub Projects (`division-labs/edu-oss`)
- **Methodology:** Scrumban (2-week planning cadences with continuous pull-based flow)
- **Kanban Columns:** `Open` -> `In Progress [WIP Limit: 2/analyst]` -> `On Hold` -> `QA` -> `Closed`

---

## Cross-Team Dependencies

| Dependency Team | Handoff Gate | Target Window |
| :--- | :--- | :--- |
| **IT Security (CISO)** | HECVAT 4 and GLBA Safeguards review, read-only service-account credential vaulting | Weeks 1-2 |
| **Source System Owner** | Read-only extract view or API specification, refresh schedule, and blackout windows | Weeks 2-4 |
| **Registrar & IR Stewards** | Crosswalk (`xw_program_plan`, `xw_academic_terms`) and identity resolution sign-off | Weeks 6-8 |

---

## 4 Epics & 16 Sample Stories

### Epic 1: Security, Contract Gate & Read-Only Ingestion (Weeks 1-3)
1. **ONB-101 (3 pts):** Complete HECVAT 4 / GLBA vendor security checklist and store read-only source credentials via secret references in `eduoss.provision.json`. *(Blocked by IT Security)*
2. **ONB-102 (5 pts):** Provision a read-only source view or API endpoint and validate schema parity with `make bronze-contract-check PROBE=1`.
3. **ONB-103 (5 pts):** Configure incremental `dlt` ingestion targeting `postgres_ods` by default (or explicit `INGESTION_TARGET=lakehouse` opt-out) with schema-drift alerts.
4. **ONB-104 (3 pts):** Register the Dagster overnight schedule respecting source blackout windows and verify `@run_failure_sensor` routing into Frappe Helpdesk.

### Epic 2: Silver Identity Resolution & Quarantine Governance (Weeks 4-6)
5. **ONB-201 (5 pts):** Map source person and term keys onto canonical `person_key`, `student_key`, and `term_code` in dbt Silver staging and conformed models.
6. **ONB-202 (3 pts):** Route unmapped program, fund, or calendar codes to `main_quarantine` views and verify webhook ticket creation on `EduOSS Kanban`.
7. **ONB-203 (3 pts):** Validate institutional crosswalks (`ref_*`, `xw_*`) and statutory field mappings (IPEDS demographics, residency, and academic level) with domain stewards.
8. **ONB-204 (2 pts):** Add dbt schema and singular tests (`not_null`, `unique`, `accepted_values`, and duplicate-key assertions) and verify `make dbt-build`.

### Epic 3: Gold Marts, Classification & Snapshot Publication (Weeks 7-9)
9. **ONB-301 (5 pts):** Build governed Gold and Semantic marts using role-qualified dimensions (`student_campus_code`, `class_campus_code`, `cohort_term_code`) and `macros/ferpa_suppression.sql`.
10. **ONB-302 (3 pts):** Tag every new model and column with operational `Sensitivity` (`L1`-`L4`) and statutory `FERPA` (`T1`-`T4`) classifications and sync to OpenMetadata.
11. **ONB-303 (3 pts):** Confirm read-only DuckDB snapshot separation (`university_lakehouse_bi.duckdb` strictly `L1`/`L2`, `university_lakehouse_analyst.duckdb` with `v_policy_redacted_columns`) and MinIO Gold Parquet export.
12. **ONB-304 (2 pts):** Document metric definitions, lineage notes, and recurring cycle checklists in the EduOSS Data Cookbook (`/cookbook/`).

### Epic 4: BI Publication, RBAC, Reconciliation & Cutover (Weeks 10-12)
13. **ONB-401 (5 pts):** Publish certified Superset charts with tab-scoped native filters and accessible summary tables over `eduoss_duckdb_bi`.
14. **ONB-402 (3 pts):** Configure composable roles, data domains, row-level scope (RLS), and Cookbook desk bindings in `/settings/` (`Access & People`) and verify persona isolation.
15. **ONB-403 (3 pts):** Run parallel shadow reconciliation (`make reconcile`) against legacy campus reports until statutory control totals match within agreed tolerance.
16. **ONB-404 (2 pts):** Retire ad-hoc manual CSV/SFTP extracts and publish the operational runbook in Frappe Helpdesk and the EduOSS Data Cookbook.

