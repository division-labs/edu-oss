# Phase 6 Federal & CDS dbt Marts (Unified Project Location)

To keep a single, unbroken dbt Core lineage graph and avoid duplicating staging or `snp_student_term_snapshots` / `snp_financial_aid_snapshots` snapshot logic, the Phase 6 dbt marts live inside the unified dbt project in [`02-elt-and-orchestration/university_analytics/`](../../02-elt-and-orchestration/university_analytics/):

- **Federal & Statutory Marts (`models/marts/federal/`):**
  - **IPEDS Suite:** `mart_ipeds_ic_institutional.sql` (IC), `mart_ipeds_adm_admissions.sql` (ADM), `mart_ipeds_completions_c.sql` (C), `mart_ipeds_e12_instructional.sql` (E12), `mart_ipeds_ef_comprehensive.sql` & `mart_ipeds_fall_enrollment_gr.sql` (EF/GR), `mart_ipeds_gr_om_outcomes.sql` (GR/GR200/OM), `mart_ipeds_sfa_financial_aid.sql` (SFA), `mart_ipeds_hr_summary.sql` (HR), `mart_ipeds_finance_summary.sql` (Finance), and `mart_ipeds_ef_key_value_upload.sql` / `mart_ipeds_dcs_key_value_upload.sql` (NCES DCS batch upload).
  - **ACTS & National Platforms:** `mart_acts_cohort_extract.sql` (6-year ACTS cohort), `mart_cgs_graduate_survey.sql` (CGS/GRE), `mart_nsf_sed_doctoral_extract.sql` (`L4_Restricted`) + `mart_nsf_sed_summary.sql` (NSF SED), `mart_usnews_ranking_extract.sql` (U.S. News), `mart_cupahr_faculty_survey.sql` (CUPA-HR), `mart_delaware_cost_study.sql` (Delaware Cost Study), and `mart_sam_outcomes.sql` (SAM).
- **Consortia / CDS Marts (`models/marts/cds/`):**
  - `mart_cds_enrollment_admissions.sql` & `mart_cds_full_extract.sql` — Common Data Set Sections B, C, F, G, H, and I
- **Shared FERPA Macros (`macros/`):**
  - `ferpa_suppression.sql` — Reusable primary (`n < 10`) and complementary (secondary) small-cell suppression

This directory tracks Phase 6 dbt validation checklists and exported verification summaries alongside [`../state_slds/`](../state_slds/) and [`../sem_forecast/`](../sem_forecast/).
