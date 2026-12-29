# Sample Scrumban Roadmap: Onboarding an Upstream Campus Source

Use this vendor-neutral template when onboarding a read-only upstream campus source (SIS, CRM, LMS, Financial Aid, or HR) into EduOSS. Adjust effort bands, handoff buffers, and assigned FTE to match your office's real capacity so forecasts stay honest.

- **Board Platform:** Frappe Helpdesk (`EduOSS Kanban`) and GitHub Projects (`division-labs/edu-oss`)
- **Methodology:** Scrumban (2-week planning cadences with continuous pull-based flow)
- **Kanban Columns:** `Open` -> `In Progress [WIP Limit: 2/analyst]` -> `On Hold` -> `QA` -> `Closed`
- **Work Category & Reference Capacity:** `strategic_project` (~65-90 active work days plus cross-office review time, scaling directly with assigned office FTE and `dim_institutional_calendar` peak windows, typically 1-2 academic terms at `0.5-1.0 FTE`)
- **Work Effort Bands (Configurable Work Days, Scope Only):** `XS` (1 day), `S` (2-3 days), `M` (5-7 days), `L` (10-15 days) describe work complexity for calendar forecasting rather than individual velocity

---

## Cross-Team Dependencies

| Dependency Team | Handoff Gate | Typical Coordination Buffer | Phase |
| :--- | :--- | :--- | :--- |
| **IT Security (CISO)** | HECVAT 4 and GLBA Safeguards review, read-only service-account credential vaulting | Cross-Office (+10-15 business days) | Epic 1 |
| **Source System Owner** | Read-only extract view or API specification, refresh schedule, and blackout windows | Cross-Office (+10 business days) | Epic 1 |
| **Registrar & IR Stewards** | Crosswalk (`xw_program_plan`, `xw_academic_terms`) and identity resolution sign-off | Cross-Office (+10 business days) | Epic 2 |

---

## 4 Epics & 16 Sample Stories

### Epic 1: Security, Contract Gate & Read-Only Ingestion (~15-20 work days + security/source review)
1. **ONB-101 [S · 2-3d]:** Complete HECVAT 4 / GLBA vendor security checklist and store read-only source credentials via secret references in `eduoss.provision.json`. *(Depends on IT Security)*
2. **ONB-102 [M · 5-7d]:** Provision a read-only source view or API endpoint and validate schema parity with `make bronze-contract-check PROBE=1`.
3. **ONB-103 [M · 5-7d]:** Configure incremental `dlt` ingestion targeting `postgres_ods` by default (or explicit `INGESTION_TARGET=lakehouse` opt-out) with schema-drift alerts.
4. **ONB-104 [S · 2-3d]:** Register the Dagster overnight schedule respecting source blackout windows and verify `@run_failure_sensor` routing into Frappe Helpdesk.

### Epic 2: Silver Identity Resolution & Quarantine Governance (~20-28 work days + steward sign-off)
5. **ONB-201 [L · 10-15d]:** Map source person and term keys onto canonical `person_key`, `student_key`, and `term_code` in dbt Silver staging and conformed models.
6. **ONB-202 [S · 2-3d]:** Route unmapped program, fund, or calendar codes to `main_quarantine` views and verify webhook ticket creation on `EduOSS Kanban`.
7. **ONB-203 [M · 5-7d]:** Validate institutional crosswalks (`ref_*`, `xw_*`) and statutory field mappings (IPEDS demographics, residency, and academic level) with domain stewards.
8. **ONB-204 [S · 2-3d]:** Add dbt schema and singular tests (`not_null`, `unique`, `accepted_values`, and duplicate-key assertions) and verify `make dbt-build`.

### Epic 3: Gold Marts, Classification & Snapshot Publication (~14-19 work days)
9. **ONB-301 [M · 5-7d]:** Build governed Gold and Semantic marts using role-qualified dimensions (`student_campus_code`, `class_campus_code`, `cohort_term_code`) and `macros/ferpa_suppression.sql`.
10. **ONB-302 [S · 2-3d]:** Tag every new model and column with operational `Sensitivity` (`L1`-`L4`) and statutory `FERPA` (`T1`-`T4`) classifications and sync to OpenMetadata.
11. **ONB-303 [S · 2-3d]:** Confirm read-only DuckDB snapshot separation (`university_lakehouse_bi.duckdb` strictly `L1`/`L2`, `university_lakehouse_analyst.duckdb` with `v_policy_redacted_columns`) and MinIO Gold Parquet export.
12. **ONB-304 [M · 5-7d]:** Document metric definitions, lineage notes, and recurring cycle checklists in the EduOSS Data Cookbook (`/cookbook/`).

### Epic 4: BI Publication, RBAC, Reconciliation & Cutover (~16-23 work days)
13. **ONB-401 [M · 5-7d]:** Publish certified Superset charts with tab-scoped native filters and accessible summary tables over `eduoss_duckdb_bi`.
14. **ONB-402 [S · 2-3d]:** Configure composable roles, data domains, row-level scope (RLS), and Cookbook desk bindings in `/settings/` (`Access & People`) and verify persona isolation.
15. **ONB-403 [M · 5-7d]:** Run parallel shadow reconciliation (`make reconcile`) against legacy campus reports until statutory control totals match within agreed tolerance.
16. **ONB-404 [S · 2-3d]:** Retire ad-hoc manual CSV/SFTP extracts and publish the operational runbook in Frappe Helpdesk and the EduOSS Data Cookbook.

