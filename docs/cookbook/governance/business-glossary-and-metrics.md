---
brief: Executive Data Committee business glossary and named official metric variants
  synchronized with OpenMetadata and dbt.
owner: Executive Data Committee & IR Data Stewards
frappe_queue: ir-core-analytics
priority: High
review_cycle: annual
rag_eligible: true
---

# Business Glossary & Official Metric Variants

> **Governing Body:** Executive Data Committee (Provost, CFO, CIO, General Counsel)  
> **Stewardship Standard:** Canonical Domain Steward teams act as OpenMetadata owners; IR Data Stewards act as operational reviewers.  
> **Catalog Sync:** Verified continuously via `test_glossary_semantic_parity.py` and published to [OpenMetadata](https://localhost/governance/).  
> **Role Access Perimeter:** Certified `L1_Public` / `L2_Internal` aggregates are served via `eduoss_duckdb_bi` (Superset for `Admin`, `Provost`, `IR Analyst`, and `ENG`-RLS `Dean (ENG)`; plus metadata-only EduAI). Conformed `L1`–`L3` unit-record snapshots (`main_snapshots`) and overnight Silver tables (`main_silver`) are served read-only via `eduoss_duckdb_analyst` strictly to `Admin` and `IR Analyst` (plaintext SSN forbidden; `L4_Restricted` excluded by default).

!!! tip "Why Named Variants Matter"
    Different campus audiences legitimately need different grains of the same concept (for example, *Unduplicated Institutional Headcount* vs. *College Primary-Plan Headcount* vs. *Duplicated Multi-Major Headcount*). Rather than letting units invent silent spreadsheets, `edu-oss` names and governs every official variant.

## Quick Reference Matrix

| Term | Domain Owner | Snapshot | Sensitivity | FERPA | dbt Models |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [FTFT Cohort](#ftft_cohort) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`, `mart_acts_cohort_extract`, `mart_cds_enrollment_admissions` |
| [Fall-to-Fall Retention Rate](#fall_to_fall_retention) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_retention` |
| [6-Year Graduation Rate (150% Time)](#six_year_graduation_rate) | `IR_Director` | `eot` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr` |
| [Official Census Headcount](#official_census_headcount) | `University_Registrar` | `census` | `L1_Public` | `T2_Deidentified_Suppressed` | `mart_census_control_totals`, `sem_enrollment_kpis`, `mart_ipeds_ef_key_value_upload` |
| [Student Credit Hours (SCH)](#student_credit_hours) | `University_Registrar` | `census` | `L1_Public` | `T2_Deidentified_Suppressed` | `mart_course_bottlenecks`, `sem_enrollment_kpis` |
| [FTE Student](#fte_student) | `IR_Director` | `census` | `L1_Public` | `T2_Deidentified_Suppressed` | `mart_census_control_totals` |
| [Dual-Enrolled / High School Student](#dual_enrolled_student) | `University_Registrar` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_census_control_totals`, `mart_ipeds_fall_enrollment_gr` |
| [DFW Rate](#dfw_rate) | `Provost_Academic_Affairs` | `eot` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_course_bottlenecks`, `mart_ml_gateway_dfw_risk` |
| [Net Tuition Revenue (NTR)](#net_tuition_revenue) | `CFO_Budget` | `census` | `L2_Internal` | `T1_Non_FERPA` | `mart_net_tuition_aid`, `mart_ipeds_finance_summary` |
| [Institutional Discount Rate](#institutional_discount_rate) | `CFO_Budget` | `census` | `L2_Internal` | `T1_Non_FERPA` | `mart_net_tuition_aid` |
| [Pell / First-Gen Flag](#pell_first_gen_flag) | `Financial_Aid_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_retention`, `mart_census_control_totals` |
| [Equity Gap](#equity_gap) | `Provost_Academic_Affairs` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_retention` |
| [Small-Cell Suppression Threshold](#small_cell_suppression) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr` |
| [Academic, Aid & Fiscal Calendar Spine](#academic_fiscal_calendar) | `University_Registrar` | `census` | `L1_Public` | `T1_Non_FERPA` | `dim_academic_calendar`, `dim_institutional_calendar`, `fct_institutional_planning_events`, `sem_institutional_calendar`, `mart_ipeds_finance_quarterly` |
| [Data Refresh & Planned Downtime Calendar](#data_refresh_and_downtime_calendar) | `IR_Director` | `census` | `L1_Public` | `T1_Non_FERPA` | `fct_data_refresh_schedule`, `dim_data_refresh_calendar`, `sem_data_refresh_calendar` |
| [Admissions Funnel, Admit Rate & Yield Rate](#admissions_funnel_yield) | `University_Registrar` | `census` | `L1_Public` | `T2_Deidentified_Suppressed` | `mart_cds_enrollment_admissions` |
| [IPEDS Two-Question Race/Ethnicity Rollup](#ipeds_race_ethnicity_two_question) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_fall_enrollment_gr`, `mart_ipeds_ef_key_value_upload`, `mart_acts_cohort_extract` |
| [NCES ACTS 6-Year Admissions-to-Completion Cohort](#acts_six_year_cohort) | `IR_Director` | `eot` | `L4_Restricted` | `T4_FERPA_Record` | `mart_acts_cohort_extract` |
| [Dual-Track Survey Frame, IRB & Contact Cooldown](#survey_eligibility_cooldown) | `IR_Director` | `census` | `L4_Restricted` | `T4_FERPA_Record` | `fct_survey_frame`, `fct_survey_responses`, `fct_survey_calendar_conflicts` |
| [Two-Layer Term Snapshot & Dual-Control Restatement](#snapshot_restatement_policy) | `IR_Director` | `census` | `L1_Public` | `T2_Deidentified_Suppressed` | `mart_census_control_totals`, `sem_enrollment_kpis` |
| [Statutory & Budget FTE Methodologies (Parameterized)](#fte_methodologies_reconciled) | `IR_Director` | `census` | `L1_Public` | `T1_Non_FERPA` | `mart_fte_reconciliation`, `mart_cds_enrollment_admissions` |
| [Admissions Test Superscoring & 2018 ACT/SAT Concordance](#test_superscore_and_concordance) | `University_Registrar` | `census` | `L1_Public` | `T2_Deidentified_Suppressed` | `mart_cds_enrollment_admissions` |
| [Faculty Workload & IPEDS HR 9-Month Equated Salary](#faculty_workload_delaware) | `Provost_Academic_Affairs` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_faculty_workload`, `mart_ipeds_hr_summary` |
| [Classroom Space Utilization & Deferred Maintenance FCI](#classroom_space_utilization) | `CFO_Budget` | `census` | `L1_Public` | `T1_Non_FERPA` | `mart_space_utilization` |
| [Transfer Articulation Efficiency & Degree Applicability](#transfer_credit_mobility) | `University_Registrar` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_transfer_articulation` |
| [Administrative & Bursar Registration Hold Friction](#bursar_hold_persistence) | `Provost_Academic_Affairs` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_student_risk_holds` |
| [Campus Housing Occupancy & Live-On Retention Lift](#housing_auxiliary_retention) | `CFO_Budget` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_housing_auxiliary` |
| [CAE VSE Alumni Giving Participation & Hard-Credit Cash](#cae_vse_alumni_participation) | `CFO_Budget` | `eot` | `L1_Public` | `T1_Non_FERPA` | `mart_advancement_vse` |
| [NACE First-Destination Knowledge Rate & Career Outcomes](#nace_first_destination_outcomes) | `IR_Director` | `eot` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_career_outcomes` |
| [Comprehensive IPEDS Statutory Survey Suite & DCS Batch Upload](#ipeds_comprehensive_statutory_suite) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_ipeds_ic_institutional`, `mart_ipeds_adm_admissions`, `mart_ipeds_completions_c`, `mart_ipeds_e12_instructional`, `mart_ipeds_ef_comprehensive`, `mart_ipeds_gr_om_outcomes`, `mart_ipeds_sfa_financial_aid`, `mart_ipeds_dcs_key_value_upload` |
| [CGS/GRE Graduate Enrollment & Degrees Survey](#cgs_gre_graduate_enrollment_degrees) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_cgs_graduate_survey` |
| [NSF Survey of Earned Doctorates (SED)](#nsf_survey_earned_doctorates) | `IR_Director` | `eot` | `L4_Restricted` | `T4_FERPA_Record` | `mart_nsf_sed_doctoral_extract`, `mart_nsf_sed_summary` |
| [National Consortia & Benchmarking Extracts (CDS, U.S. News, CUPA-HR, Delaware, SAM)](#national_rankings_consortia_benchmarking) | `IR_Director` | `census` | `L2_Internal` | `T2_Deidentified_Suppressed` | `mart_usnews_ranking_extract`, `mart_cupahr_faculty_survey`, `mart_delaware_cost_study`, `mart_sam_outcomes`, `mart_cds_full_extract` |
| [Downstream Column Classification & QA High-Water-Mark](#column_governance_classification) | `CISO_Security` | `census` | `L1_Public` | `T1_Non_FERPA` | `dim_column_governance`, `sem_column_governance` |

## FTFT Cohort {#ftft_cohort}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** First-Time, Full-Time degree-seeking undergraduate students entering in Fall (or prior Summer) with admit_type_code = 'FTFT' and enrollment_load_code = 'FT'.
- **Certified Models:** `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`, `mart_acts_cohort_extract`, `mart_cds_enrollment_admissions`
- **Named Institutional Variants:**
  - **IPEDS Official FTFT Cohort:** `career_code = 'UG' AND cohort_admit_type_code = 'FTFT' AND enrollment_load_code = 'FT' AND counts_in_census = true`
  - **All Entering Undergraduates (FTFT + Transfer):** `career_code = 'UG' AND cohort_admit_type_code IN ('FTFT', 'TRNS') AND counts_in_census = true`

## Fall-to-Fall Retention Rate {#fall_to_fall_retention}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Percentage of Fall FTFT cohort enrolled at official census in the subsequent Fall term (major_term_seq + 2).
- **Formula:** `COUNT(DISTINCT retained_n) / COUNT(DISTINCT cohort_n)`
- **Certified Models:** `mart_ipeds_retention`

## 6-Year Graduation Rate (150% Time) {#six_year_graduation_rate}

- **Owner:** `IR_Director` · **Snapshot Rule:** `eot` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Percentage of Fall FTFT Bachelor's-seeking cohort completing an award within 6 academic years (completion.academic_year - cohort.academic_year <= 6).
- **Certified Models:** `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`

## Official Census Headcount {#official_census_headcount}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T2_Deidentified_Suppressed`
- **Definition:** Unduplicated count of distinct canonical_person_id enrolled at the career census milestone (counts_in_census = true).
- **Certified Models:** `mart_census_control_totals`, `sem_enrollment_kpis`, `mart_ipeds_ef_key_value_upload`
- **Named Institutional Variants:**
  - **headcount_by_student_campus:** `Unduplicated distinct canonical_person_id attributed to student_campus_code (sums to system headcount)`
  - **headcount_primary_plan:** `Unduplicated headcount attributed to stack_rn = 1 primary active plan`
  - **headcount_all_plans_duplicated:** `Duplicated plan-level enrollment count across all active MAJ/MIN/CERT stack rows`

## Student Credit Hours (SCH) {#student_credit_hours}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T2_Deidentified_Suppressed`
- **Definition:** Total credit_hours_billed for census-counted registrations, attributed to class_campus_code (sch_by_class_campus) for instructional workload.
- **Certified Models:** `mart_course_bottlenecks`, `sem_enrollment_kpis`

## FTE Student {#fte_student}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T2_Deidentified_Suppressed`
- **Definition:** Full-Time Equivalent student load: 1.0 per FT student + (PT credits / career FT threshold [12 UG, 9 GR]).
- **Certified Models:** `mart_census_control_totals`

## Dual-Enrolled / High School Student {#dual_enrolled_student}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Non-degree-seeking high school student concurrently enrolled in college coursework (career_code = 'ND' / student_type_code = 'DUAL_HS'); included in total headcount/SCH but excluded from degree-seeking FTFT cohorts.
- **Certified Models:** `mart_census_control_totals`, `mart_ipeds_fall_enrollment_gr`

## DFW Rate {#dfw_rate}

- **Owner:** `Provost_Academic_Affairs` · **Snapshot Rule:** `eot` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Share of primary-component census registrations resulting in D, F, WF, NP, or post-census withdrawal (W/WD) using effective_final_grade = COALESCE(amended_grade, final_grade).
- **Certified Models:** `mart_course_bottlenecks`, `mart_ml_gateway_dfw_risk`
- **Named Institutional Variants:**
  - **final_grade_eot:** `Frozen end-of-term grade captured in 'eot' snapshot`
  - **amended_grade:** `Post-EOT grade change with amended_grade_at, amended_grade_by, and amended_grade_reason_code (NULL unless amended)`

## Net Tuition Revenue (NTR) {#net_tuition_revenue}

- **Owner:** `CFO_Budget` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T1_Non_FERPA`
- **Definition:** Gross tuition and mandatory fees (ref_tuition_rates) minus unfunded institutional aid & waivers (gl_fund_type_code = 'UNRESTRICTED_OP'). Donor-funded RESTRICTED_ENDOW aid is tracked separately as an offset.
- **Certified Models:** `mart_net_tuition_aid`, `mart_ipeds_finance_summary`

## Institutional Discount Rate {#institutional_discount_rate}

- **Owner:** `CFO_Budget` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T1_Non_FERPA`
- **Definition:** Unfunded institutional aid & waivers (UNRESTRICTED_OP) divided by gross tuition & mandatory fees.
- **Certified Models:** `mart_net_tuition_aid`

## Pell / First-Gen Flag {#pell_first_gen_flag}

- **Owner:** `Financial_Aid_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Disaggregated equity indicators separating entering-cohort Pell eligibility (is_entry_pell_eligible) from term-level Pell status. Student-level Title IV records remain L4_Restricted (T4_FERPA_Record); small-cell-suppressed (n < 10) aggregate outputs sit at L2_Internal (T2_Deidentified_Suppressed).
- **Certified Models:** `mart_ipeds_retention`, `mart_census_control_totals`

## Equity Gap {#equity_gap}

- **Owner:** `Provost_Academic_Affairs` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Percentage-point difference in retention or graduation between Pell/First-Gen/URM cohorts and the overall or non-Pell peer group.
- **Certified Models:** `mart_ipeds_retention`

## Small-Cell Suppression Threshold {#small_cell_suppression}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Primary suppression for any disaggregated subgroup with 0 < n < 10 plus complementary (secondary) suppression on non-IR BI exports.
- **Certified Models:** `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`

## Academic, Aid & Fiscal Calendar Spine {#academic_fiscal_calendar}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T1_Non_FERPA`
- **Definition:** Gap-free (calendar_date, career_code) spine mapping term_code (YYYY1=Spring, YYYY2=Summer, YYYY3=Fall), Jul-Jun fiscal_year, federal aid_year, planning_cycle_code, and days_from_census.
- **Certified Models:** `dim_academic_calendar`, `dim_institutional_calendar`, `fct_institutional_planning_events`, `sem_institutional_calendar`, `mart_ipeds_finance_quarterly`

## Data Refresh & Planned Downtime Calendar {#data_refresh_and_downtime_calendar}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T1_Non_FERPA`
- **Definition:** Distinct daily refresh-cycle, SLA latency, blackout, and planned maintenance/quiesce schedule across all upstream connectors and Medallion assets, joinable with dim_institutional_calendar and fct_survey_calendar_conflicts.
- **Certified Models:** `fct_data_refresh_schedule`, `dim_data_refresh_calendar`, `sem_data_refresh_calendar`

## Admissions Funnel, Admit Rate & Yield Rate {#admissions_funnel_yield}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T2_Deidentified_Suppressed`
- **Definition:** Cumulative admissions lifecycle milestones (Prospect -> Apply -> Admit -> Confirm -> Registered -> Matriculate) measuring Admit Rate (admitted / applied), Yield Rate (matriculated / admitted), and Summer Melt (confirmed but not matriculated) for Common Data Set Sections B & C.
- **Certified Models:** `mart_cds_enrollment_admissions`

## IPEDS Two-Question Race/Ethnicity Rollup {#ipeds_race_ethnicity_two_question}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Federal NCES 1-9 race/ethnicity rollup derived in Silver staging from raw multi-select booleans (is_hispanic_latino, is_race_aian, is_race_asian, is_race_black, is_race_nhpi, is_race_white) and nonresident alien citizenship status.
- **Certified Models:** `mart_ipeds_fall_enrollment_gr`, `mart_ipeds_ef_key_value_upload`, `mart_acts_cohort_extract`

## NCES ACTS 6-Year Admissions-to-Completion Cohort {#acts_six_year_cohort}

- **Owner:** `IR_Director` · **Snapshot Rule:** `eot` · **Classification:** `L4_Restricted` · `T4_FERPA_Record`
- **Definition:** Student-level 6-year undergraduate cohort linking admissions test-score quintiles, HS GPA, SAI/income bands, aid awards, and 4-/6-year completion outcomes under 34 CFR § 99.31(a)(6) studies exception for the local NCES ACTS Aggregator Tool (never exposed to BI or AI).
- **Certified Models:** `mart_acts_cohort_extract`

## Dual-Track Survey Frame, IRB & Contact Cooldown {#survey_eligibility_cooldown}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L4_Restricted` · `T4_FERPA_Record`
- **Definition:** Human-subjects survey governance separating external statutory/consortia filings from campus/IRB surveys, enforcing has_ferpa_directory_opt_out exclusions, 30-day contact cooldowns, AAPOR disposition codes, and post-stratification weights (T4_FERPA_Record / L4_Restricted IRB RHI).
- **Certified Models:** `fct_survey_frame`, `fct_survey_responses`, `fct_survey_calendar_conflicts`

## Two-Layer Term Snapshot & Dual-Control Restatement {#snapshot_restatement_policy}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T2_Deidentified_Suppressed`
- **Definition:** Immutable point-in-time snapshot partitions keyed by (term_code, snapshot_type, snapshot_version). Routine post-EOT grade updates flow through amended_grade; snapshot_version increments only upon dual-control sign-off (Domain Steward + IR Director).
- **Certified Models:** `mart_census_control_totals`, `sem_enrollment_kpis`

## Statutory & Budget FTE Methodologies (Parameterized) {#fte_methodologies_reconciled}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T1_Non_FERPA`
- **Definition:** Parameterized FTE calculations via ref_fte_rules separating headcount-based IPEDS Fall EF (FT + PT*0.403543 UG / 0.361702 GR), CDS 1/3 PT rule (degree-seeking only, excluding ND), capped student budget FTE, term SCH FTE (SCH/15 UG, SCH/12 GR), and IPEDS 12-Month Instructional Activity (SCH/30 UG, SCH/24 GR), always excluding Audit (AU) credits.
- **Certified Models:** `mart_fte_reconciliation`, `mart_cds_enrollment_admissions`

## Admissions Test Superscoring & 2018 ACT/SAT Concordance {#test_superscore_and_concordance}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T2_Deidentified_Suppressed`
- **Definition:** Computes highest single-sitting vs. section-level superscored SAT (ERW+Math) and ACT (English, Math, Reading, optional Science under ACT Enhanced), bidirectional official 2018 ACT/College Board concordance, and strict CDS C9 test-optional filtering (is_considered_in_decision = true).
- **Certified Models:** `mart_cds_enrollment_admissions`

## Faculty Workload & IPEDS HR 9-Month Equated Salary {#faculty_workload_delaware}

- **Owner:** `Provost_Academic_Affairs` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Delaware Cost Study SCH per section workload FTE, tenured/TT vs. adjunct instructional shares, and IPEDS HR 9-month equated faculty salaries (suppressed n < 10; raw employee salaries remain L4_Restricted).
- **Certified Models:** `mart_faculty_workload`, `mart_ipeds_hr_summary`

## Classroom Space Utilization & Deferred Maintenance FCI {#classroom_space_utilization}

- **Owner:** `CFO_Budget` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T1_Non_FERPA`
- **Definition:** Cross-list deduplicated Weekly Room Hours (WRH vs. 40h baseline), Station Occupancy / Seat Fill %, prime-time density, general-purpose vs. lab classification, and Facility Condition Index (FCI).
- **Certified Models:** `mart_space_utilization`

## Transfer Articulation Efficiency & Degree Applicability {#transfer_credit_mobility}

- **Owner:** `University_Registrar` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Ratio of accepted credits to attempted credits (articulation efficiency) and degree-applied credits by sending institution CEEB and credit source (TRNS, AP, IB, CLEP, MIL).
- **Certified Models:** `mart_transfer_articulation`

## Administrative & Bursar Registration Hold Friction {#bursar_hold_persistence}

- **Owner:** `Provost_Academic_Affairs` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Persistence impact of registration-blocking bursar and academic standing holds across term transitions (n < 10 suppressed).
- **Certified Models:** `mart_student_risk_holds`

## Campus Housing Occupancy & Live-On Retention Lift {#housing_auxiliary_retention}

- **Owner:** `CFO_Budget` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Residence hall occupancy against operational beds (design beds minus offline maintenance beds), auxiliary net housing/meal revenues, and stratified on-campus vs. commuter persistence (n < 10 suppressed).
- **Certified Models:** `mart_housing_auxiliary`

## CAE VSE Alumni Giving Participation & Hard-Credit Cash {#cae_vse_alumni_participation}

- **Owner:** `CFO_Budget` · **Snapshot Rule:** `eot` · **Classification:** `L1_Public` · `T1_Non_FERPA`
- **Definition:** Living, degree-holding alumni donor participation rate and hard-credit cash received separated from new multi-year pledge commitments and soft-credit matches.
- **Certified Models:** `mart_advancement_vse`

## NACE First-Destination Knowledge Rate & Career Outcomes {#nace_first_destination_outcomes}

- **Owner:** `IR_Director` · **Snapshot Rule:** `eot` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** 6-month post-graduation Knowledge Rate, Career Outcomes Rate (excluding NOT_SEEKING), in-field placement, and n < 10 suppressed median full-time starting salary by CIP.
- **Certified Models:** `mart_career_outcomes`

## Comprehensive IPEDS Statutory Survey Suite & DCS Batch Upload {#ipeds_comprehensive_statutory_suite}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Full federal IPEDS reporting suite (IC, ADM, Completions, 12-Month E12, Fall Enrollment EF, GR/GR200/OM, SFA, HR, Finance) reconciled into unified pipe-delimited NCES Data Collection System (DCS) upload files.
- **Certified Models:** `mart_ipeds_ic_institutional`, `mart_ipeds_adm_admissions`, `mart_ipeds_completions_c`, `mart_ipeds_e12_instructional`, `mart_ipeds_ef_comprehensive`, `mart_ipeds_gr_om_outcomes`, `mart_ipeds_sfa_financial_aid`, `mart_ipeds_dcs_key_value_upload`

## CGS/GRE Graduate Enrollment & Degrees Survey {#cgs_gre_graduate_enrollment_degrees}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Council of Graduate Schools (CGS) annual survey disaggregating applications, admissions, first-time/total enrollment, and degrees by CGS broad field, Master's/Cert vs. Doctoral tier, FT/PT, citizenship, and race/sex.
- **Certified Models:** `mart_cgs_graduate_survey`

## NSF Survey of Earned Doctorates (SED) {#nsf_survey_earned_doctorates}

- **Owner:** `IR_Director` · **Snapshot Rule:** `eot` · **Classification:** `L4_Restricted` · `T4_FERPA_Record`
- **Definition:** Annual NSF/NCSES census of research doctorates (IPEDS award level 17) linking doctoral CIP field, primary fellowship/assistantship support, time-to-degree, and postgraduation plans; unit-record roster is L4_Restricted while aggregate summary is L2_Internal.
- **Certified Models:** `mart_nsf_sed_doctoral_extract`, `mart_nsf_sed_summary`

## National Consortia & Benchmarking Extracts (CDS, U.S. News, CUPA-HR, Delaware, SAM) {#national_rankings_consortia_benchmarking}

- **Owner:** `IR_Director` · **Snapshot Rule:** `census` · **Classification:** `L2_Internal` · `T2_Deidentified_Suppressed`
- **Definition:** Reconciled external reporting extracts for Common Data Set Sections B-I, U.S. News Statistical Survey, CUPA-HR faculty salary benchmarks, Delaware Cost Study instructional cost/SCH, and Student Achievement Measure (SAM) multi-institutional outcomes.
- **Certified Models:** `mart_usnews_ranking_extract`, `mart_cupahr_faculty_survey`, `mart_delaware_cost_study`, `mart_sam_outcomes`, `mart_cds_full_extract`

## Downstream Column Classification & QA High-Water-Mark {#column_governance_classification}

- **Owner:** `CISO_Security` · **Snapshot Rule:** `census` · **Classification:** `L1_Public` · `T1_Non_FERPA`
- **Definition:** OpenMetadata-governed downstream column classification reference table mapping every table_schema, table_name, and column_name to Sensitivity (L1-L4), FERPA (T1-T4), and PII/RHI/PHI/TitleIV flags so analysts compute MAX classification during QA.
- **Certified Models:** `dim_column_governance`, `sem_column_governance`
