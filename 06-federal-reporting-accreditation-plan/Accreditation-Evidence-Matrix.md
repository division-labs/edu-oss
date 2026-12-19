# Accreditation Evidence Matrix

- **Target Accreditor:** Regional (HLC / SACSCOC / MSCHE / NECHE / NWCCU / WSCUC)
- **Status:** Complete (Phase 6 — Automated Evidence-as-Code)

| # | Accreditation Standard / Criterion | Key Evidence Metric / SLO | Gold dbt Table | Superset Dashboard | Refresh Cadence | Domain Steward |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | Mission & Governance | Strategic KPI alignment & governance domain coverage | `mart_census_control_totals` | Exec Command Center (Tab 1) | Term Census | Executive Data Comm. |
| 2 | Integrity & Ethical Conduct (FERPA/Privacy) | Small-cell suppression (`n < 10`) & RLS isolation | `mart_ipeds_retention` | Exec Command Center (Tab 2) | Term Census | IR Director / CISO |
| 3 | Student Achievement — Retention | Fall-to-Fall FTFT retention rate | `mart_ipeds_retention` | Exec Command Center (Tab 2) | Term Census | IR Director |
| 4 | Student Achievement — Graduation (150% Time) | 6-year IPEDS GR & ACTS completion cohorts | `mart_ipeds_fall_enrollment_gr`, `mart_acts_cohort_extract` | Exec Command Center (Tab 2) | Annual | IR Director |
| 5 | Equity & Disaggregated Outcomes | Pell, First-Gen, and IPEDS race/ethnicity gaps | `mart_ipeds_retention`, `mart_acts_cohort_extract` | Exec Command Center (Tab 2) | Term Census | IR Director |
| 6 | Course Success & Gateway Bottlenecks | Gateway & developmental DFW rates & SCH | `mart_course_bottlenecks` | Exec Command Center (Tab 3) | Term / Nightly | Academic Affairs |
| 7 | Faculty Qualifications & Instructional Load | Instructional credentials, tenure/rank mix, Delaware cost/SCH | `sis_faculty_appointments` / `mart_course_bottlenecks` | Exec Command Center (Tab 3) | Term | Provost Office |
| 8 | Student Learning Outcomes (SLOs) & Program Review | CIP/SOC outcomes, fill rates, CDS Sections B & C | `mart_cds_enrollment_admissions` | Exec Command Center (Tab 1) | Annual | Assessment Lead |
| 9 | Financial Sustainability & Net Tuition | Net Tuition Revenue (`UNRESTRICTED_OP` vs `RESTRICTED_ENDOW`) | `mart_net_tuition_aid` | Exec Command Center (Tab 4) | Term / Annual | CFO / Budget |
| 10 | Institutional Effectiveness & Strategic Planning | 5-year SEM cohort-survival & STEEP KPI tracking | `sem_enrollment_kpis` / `sem_5yr_forecast.json` | Exec Command Center (Tab 1 & 4) | Annual | Executive Data Comm. |

<!-- EVIDENCE_AS_CODE_START -->
## Live Evidence-as-Code Provenance (`dbt` `manifest.json` + `run_results.json`)

> Auto-generated | Git Commit: `8002762` | dbt Invocation: `dc023a76-0706-452c-aba2-7494339ee887` | Built: `2026-12-19T07:43:28.716804Z`

| Gold Model | Accreditation / Statutory Standards | Domain Owner | FERPA Tier | Last Build Status |
| :--- | :--- | :--- | :--- | :--- |
| `dim_academic_calendar` | HLC_4B, IPEDS_EF | University_Registrar | T1_Non_FERPA | `unknown` |
| `fct_survey_frame` | HLC_4B | IR_Director | T4_FERPA_Record | `unknown` |
| `fct_survey_responses` | HLC_4B | IR_Director | T4_FERPA_Record | `unknown` |
| `mart_acts_cohort_extract` | NCES_ACTS, HLC_4C | IR_Director | T4_FERPA_Record | `unknown` |
| `mart_advancement_vse` | CAE_VSE | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_career_outcomes` | NACE_FDS, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_cds_enrollment_admissions` | CDS_B, CDS_C, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_cds_full_extract` | CDS_B, CDS_C, CDS_F, CDS_G, CDS_H, CDS_I, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_census_control_totals` | HLC_4B, IPEDS_EF | University_Registrar | T2_Deidentified_Suppressed | `unknown` |
| `mart_cgs_graduate_survey` | CGS_GRE, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_course_bottlenecks` | HLC_4B, ABET_SO1 | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_cupahr_faculty_survey` | CUPA_HR, HLC_3C | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_delaware_cost_study` | DELAWARE_STUDY, HLC_5A | Provost_Academic_Affairs | T1_Non_FERPA | `unknown` |
| `mart_faculty_workload` | HLC_3C, DELAWARE_COST | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_fte_reconciliation` | IPEDS_EF, IPEDS_E12, CDS_B | IR_Director | T1_Non_FERPA | `unknown` |
| `mart_housing_auxiliary` | CDS_F1, HLC_5A | CFO_Budget | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_adm_admissions` | IPEDS_ADM, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_completions_c` | IPEDS_C, HLC_4B | University_Registrar | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_dcs_key_value_upload` | IPEDS_IC, IPEDS_ADM, IPEDS_C, IPEDS_E12, IPEDS_EF, IPEDS_GR, IPEDS_OM, IPEDS_SFA, IPEDS_HR, IPEDS_F | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_e12_instructional` | IPEDS_E12, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_ef_comprehensive` | IPEDS_EF, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_ef_key_value_upload` | IPEDS_EF, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_fall_enrollment_gr` | IPEDS_EF, IPEDS_GR, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_finance_summary` | IPEDS_F, HLC_5A | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_ipeds_gr_om_outcomes` | IPEDS_GR, IPEDS_GR200, IPEDS_OM, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_hr_summary` | IPEDS_HR, HLC_3C | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_ic_institutional` | IPEDS_IC, HLC_1C | IR_Director | T1_Non_FERPA | `unknown` |
| `mart_ipeds_retention` | HLC_4C, IPEDS_EF | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_sfa_financial_aid` | IPEDS_SFA, HLC_5A | Financial_Aid_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_net_tuition_aid` | HLC_5A | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_nsf_sed_doctoral_extract` | NSF_SED, HLC_4C | IR_Director | T4_FERPA_Record | `unknown` |
| `mart_nsf_sed_summary` | NSF_SED, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_sam_outcomes` | SAM_OUTCOMES, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_space_utilization` | HLC_5B | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_student_risk_holds` | HLC_4C | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_transfer_articulation` | HLC_4B | University_Registrar | T2_Deidentified_Suppressed | `unknown` |
| `mart_usnews_ranking_extract` | USNEWS_RANKING, CDS_C, CDS_I | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `sem_enrollment_kpis` | HLC_4B, IPEDS_EF | IR_Director | T2_Deidentified_Suppressed | `unknown` |
<!-- EVIDENCE_AS_CODE_END -->
