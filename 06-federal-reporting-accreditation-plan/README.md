# Phase 6: Institutional Reporting, Accreditation & Integrated Planning

- **Tick-Tock Cadence:** Term 3 (`Tick` — Parallel-Run Signoff) → Term 5 (`Adjust` — Filings & Planning Baselines)
- **Architectural & Operational Rationale:** Unlike corporate BI teams, Institutional Research and campus analytics groups carry direct statutory and financial accountability — covering IPEDS, the two-stage ACTS workflow, term-by-term State SLDS flat files, Common Data Set submissions, accreditation evidence, and multi-year forecasting. At the same time, the President's Office and Board of Trustees track overarching **Strategic Plan** goals (spanning enrollment, affordability, equity, workforce outcomes, and fiscal sustainability — whether accreditation-driven or not). Pairing **Strategic Planning** KPIs with **Integrated Planning** (Hinton, 2022; SCUP, 2024) as the operational connective tissue aligns data silos, campus-wide survey calendars, internal budget cycles, legislative calendars, and external STEEP environmental scanning into a cyclical "Plan → Resource → Do → Assess → Adjust" rhythm.

---

## Core Higher-Ed Reporting & Integrated Planning Competencies

- **Federal Reporting (IPEDS & ACTS):** Fall/Winter/Spring IPEDS collections plus the two-stage Admissions and Consumer Transparency Supplement (ACTS) workflow (6-year student-level admissions/enrollment/aid/completion cohorts, local NCES ACTS Aggregator Tool validation, DCS upload, General Counsel privacy review).
- **State & System Reporting (SLDS & Performance-Based Funding):** Term-by-term student, course, and faculty unit-record flat files, 6-digit CIP & residency crosswalks, pre-submission edit checks, and PBF modeling (STEM/healthcare completions, Pell/first-gen bonuses, excess credit penalties, 30/60/90 momentum milestones, UI wage linkages).
- **NSC & Consortia / Benchmarking:** Monthly NSC EnrollmentVerify/DegreeVerify, NSC StudentTracker, automated Common Data Set (CDS), CUPA-HR, Delaware Cost Study, and NCAA APR/GSR.
- **Dual-Track Survey Governance, Program Review & Legal Compliance:** Governing **(a) External Institutional Surveys** (annual CDS, rankings, consortia questionnaires — tracked on `Master-Reporting-Calendar.md` with Domain Steward/Provost sign-off and canonical `snapshot_version` provenance so external filings never contradict IPEDS) and **(b) Campus / Human-Subjects Surveys** (NSSE, climate, NACE First-Destination, faculty/staff surveys — governed via `ref_survey_instruments`, `fct_survey_frame` [`stratum_code`, `exclusion_reason_code`, contact-cooldown windows, IRB check], and `fct_survey_responses` [`wave_seq`, `aapor_disposition_code`, `design_weight`, `poststrat_weight`]), alongside Academic Program Review (fill rates, net margin per SCH, CIP → SOC Financial Value Transparency / FVT readiness) and FOIA / Sunshine Laws / external DUAs.
- **Accreditation & Integrated Planning (SEM + Budget Alignment):** Maintaining an always-current Accreditation Evidence Repository (HLC, SACSCOC, MSCHE, ABET, AACSB, CCNE) and operationalizing integrated planning practices (SCUP, 2024): aligning internal operational insights (*up, down, and sideways*), institutional budget/Board/legislative decision windows, and external **STEEP** environmental scanning (including shifting federal/state mandates) with 5-year cohort-survival enrollment and Net Tuition Revenue modeling.

---

## Directory Layout

```text
06-federal-reporting-accreditation-plan/
├── README.md                              # This guide & deliverable checklist
├── Master-Reporting-Calendar.md           # 12-Month Federal/State/Consortia/Board calendar
├── Accreditation-Evidence-Matrix.md       # Question-driven regional accreditation matrix -> Gold tables & gap register
├── Strategic-Plan-KPI-Scorecard.md        # 5-Year KPI scorecard (Baseline / Target / Stretch)
├── dbt_marts/
│   ├── README.md                          # Links to unified university_analytics marts (federal/ & cds/)
│   └── render_accreditation_matrix.py     # Evidence-as-Code renderer from dbt manifest & run_results
├── exports/
│   └── export_reporting_packages.py       # IPEDS DCS batch upload + CGS, U.S. News, SED, CDS, CUPA-HR, Delaware, SAM
├── nsc/
│   └── nsc_studenttracker_exchange.py     # NSC StudentTracker 3.0 H1/D1/T1 exchange & return audit
├── state_slds/
│   └── state_slds_export.py               # Pipe-delimited flat file + 10-rule edit checks
└── sem_forecast/
    └── sem_cohort_forecast.py             # 5-year cohort-survival & NTR projection script
```

---

## Deliverables Checklist

- [x] **Automated IPEDS, ACTS & National Reporting dbt Marts (in unified `02-elt-and-orchestration/university_analytics/models/marts/federal/`, tracked via [`dbt_marts/README.md`](./dbt_marts/README.md)):**
  - **Complete IPEDS Statutory Suite & DCS Batch Upload:** `mart_ipeds_ic_institutional.sql` (IC), `mart_ipeds_adm_admissions.sql` (ADM), `mart_ipeds_completions_c.sql` (C), `mart_ipeds_e12_instructional.sql` (12-Month E12), `mart_ipeds_ef_comprehensive.sql` (Fall EF Parts A–G), `mart_ipeds_fall_enrollment_gr.sql` & `mart_ipeds_gr_om_outcomes.sql` (GR/GR200/OM), `mart_ipeds_sfa_financial_aid.sql` (SFA), `mart_ipeds_hr_summary.sql` (HR), `mart_ipeds_finance_summary.sql` (Finance), and `mart_ipeds_ef_key_value_upload.sql` / `mart_ipeds_dcs_key_value_upload.sql` (`UNITID|SURVSECT=...|PART=...|PERIOD=...|LINE=...|VAR=...|VAL=...`).
  - **National Surveys & Consortia Marts (`exports/export_reporting_packages.py`):** `mart_cgs_graduate_survey.sql` (CGS/GRE Graduate Enrollment & Degrees), `mart_nsf_sed_doctoral_extract.sql` (`L4_Restricted` unit-record SED roster, gated behind `--include-restricted-sed`) + `mart_nsf_sed_summary.sql`, `mart_usnews_ranking_extract.sql` (U.S. News Statistical Survey), `mart_cupahr_faculty_survey.sql` (CUPA-HR), `mart_delaware_cost_study.sql` (Delaware Study), `mart_sam_outcomes.sql` (Student Achievement Measure), and `mart_acts_cohort_extract.sql` (6-year NCES ACTS cohort).
  - Automated dbt federal QC tests: zero invalid IPEDS race/ethnicity codes, 100% cohort reconciliation against Registrar census totals, primary (`n < 10`) + complementary small-cell flagging via `macros/ferpa_suppression.sql`, and automated MinIO Statutory Filing Vault archival (`scripts/statutory_vault.py` -> `lakehouse-statutory-filings/{cycle}/{term}/`) stamping `ExportBundleManifest` (`manifest.json` + `MANIFEST.sha256`), `#325` reconciliation proofs, `git_commit_sha`, `dbt` `invocation_id`, `snapshot_version`, `receipts/` confirmation uploads, and two-principal dual-control restatement sign-off (`data/audit/restatement_ledger.jsonl`). Tabularis starter recipes `workspace/sql/03_reconcile_census_control_totals.sql` through `07_sfa_aid_reconciliation.sql` provide browser-native cell drilldowns and quarantine inspection.
- [x] **State Unit-Record Export & 10-Rule Edit-Check Pipeline (`state_slds/state_slds_export.py`):** Transforms Gold/Silver census marts into a strict pipe-delimited state SLDS flat file (`data/exports/state_slds_20253.psv`, 6-digit CIP crosswalks & state residency flags) and runs a 10-rule pre-submission validation suite (`SLDS-01`–`SLDS-10`) outputting a structured JSON edit-check receipt (`state_slds_20253_edit_checks.json`).
- [x] **Automated Common Data Set Complete Extract (`models/marts/cds/mart_cds_enrollment_admissions.sql` & `mart_cds_full_extract.sql`):** Generates Sections B, C, F, G, H, and I directly from certified snapshots and exports `cds_complete_sections.json`.
- [x] **Master 12-Month Institutional Reporting & Integrated Planning Calendar (`Master-Reporting-Calendar.md`):** Maps recurring annual deadlines across Federal (IPEDS/ACTS), State (SLDS/PBF), Consortia (CDS, NSC, CUPA-HR, NCAA), institution-wide Survey/IRB windows (preventing cross-unit survey collisions), Accreditation, Board of Trustees, and **institutional budget / legislative decision windows** — anchored to `ref_academic_calendar` (`fiscal_year`, `aid_year`, `planning_cycle_code`, `days_from_census`) so summer-term fiscal splits and pre-census resource reallocation align across academic and finance teams.
- [x] **Accreditation Evidence Matrix ("Evidence-as-Code" — `Accreditation-Evidence-Matrix.md`):** Tags Gold dbt models and tests with `meta: {accreditation_standards, ip_goal}` and `dbt_marts/render_accreditation_matrix.py` auto-renders the live Evidence-as-Code section in `Accreditation-Evidence-Matrix.md` from `manifest.json` + `run_results.json` (linking each standard to live Gold tables, last passing `dbt test` status, `git_commit_sha`, and Domain Stewards).
- [x] **5-Year Strategic & Integrated Planning Scorecard, STEEP Scan & SEM Forecast (`sem_forecast/sem_cohort_forecast.py` + `Strategic-Plan-KPI-Scorecard.md`):** Tracks President's Office and Board of Trustees Strategic Plan KPIs (both accreditation-driven and broader institutional goals such as affordability, donor-funded aid share, and workforce placement) alongside 5-year headcount, retention, 6-year graduation, state PBF impacts, and Net Tuition Revenue (`ref_tuition_rates` gross tuition/fees minus `UNRESTRICTED_OP` unfunded institutional aid/waivers, distinguishing `RESTRICTED_ENDOW` gift-funded aid, plus net-price yield elasticity) under `Baseline`, `Target`, and `Downside` scenarios (`data/exports/sem_5yr_forecast.json`), operationalized through Integrated Planning (*Plan → Resource → Do → Assess → Adjust*) and STEEP environmental scanning (SCUP, 2024).

---

## Compliance Specifications & Stakeholder Alignment

- **Specifications & Frameworks:** NCES (2026) *IPEDS Manuals & ACTS Technical Specifications*; State SLDS Data Dictionaries (THECB/BOG/NYSED); Common Data Set; Regional Accreditation Standards; AIR (2016); SCUP (2024) *Hallmarks of Integrated Planning* & *Integrated Planning Glossary*; Hinton (2022) *A Practical Guide to Strategic Planning in Higher Education* (SCUP).
- **Stakeholder Value:**
  - **Provost, Deans & Faculty:** Continuous Accreditation Evidence Matrix & Strategic Plan KPI Scorecard.
  - **CFO & Enrollment VP:** 5-Year SEM Cohort-Survival & Net Tuition Revenue Forecast.
  - **IR & Technical Staff:** Automated IPEDS/ACTS & State SLDS 10-rule edit-check pipelines + Master Reporting Calendar.
