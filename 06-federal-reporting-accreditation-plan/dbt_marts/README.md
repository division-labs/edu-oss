# Phase 6 Federal & CDS dbt Marts (Unified Project Location)

To keep a single, unbroken dbt Core lineage graph and avoid duplicating staging or `snp_student_term_snapshots` / `snp_financial_aid_snapshots` snapshot logic, the Phase 6 dbt marts live inside the unified dbt project in [`02-elt-and-orchestration/university_analytics/`](../../02-elt-and-orchestration/university_analytics/):

- **Federal Marts (`models/marts/federal/`):**
  - `mart_ipeds_fall_enrollment_gr.sql` — IPEDS Fall Enrollment (EF) & 150% Graduation Rate (GR)
  - `mart_acts_cohort_extract.sql` — 6-year student-level ACTS Aggregator cohort extract
- **Consortia / CDS Marts (`models/marts/cds/`):**
  - `mart_cds_enrollment_admissions.sql` — Common Data Set Sections B & C
- **Shared FERPA Macros (`macros/`):**
  - `ferpa_suppression.sql` — Reusable primary (`n < 10`) and complementary (secondary) small-cell suppression

This directory tracks Phase 6 dbt validation checklists and exported verification summaries alongside [`../state_slds/`](../state_slds/) and [`../sem_forecast/`](../sem_forecast/).
