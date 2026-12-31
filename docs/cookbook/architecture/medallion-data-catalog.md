---
brief: Generated dbt Medallion data catalog and independent sensitivity/FERPA classification
  matrix synced to OpenMetadata.
owner: IR Data Governance & Analytics Engineering
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: per_release
---

# Medallion Data Catalog & Sensitivity Matrix

This catalog is generated directly from dbt `schema.yml` contracts and synchronized to **OpenMetadata** (`/governance/`). Only models marked **`L1_Public`** or **`L2_Internal`** are exported to the BI DuckDB snapshot (`university_lakehouse_bi.duckdb`) for **Apache Superset** and **EduAI**.

## Medallion Architecture Overview

```mermaid
flowchart LR
    S1["Server 1 OLTP<br/>PostgreSQL 16 + PgBouncer<br/>(L4_Restricted PII/Aid)"] -->|dlt CDC / Extract| BR["Bronze & Staging<br/>MinIO Parquet + DuckDB<br/>(L3/L4 Raw)"]
    BR --> SI["Silver Conformed & SCD2<br/>Snapshots + Crosswalks<br/>(L3_Confidential)"]
    SI -->|Unmapped Codes / Orphan Aid| QA["Quarantine Views<br/>main_quarantine.*<br/>(P2/P3 Frappe Alerts)"]
    SI --> GO["Gold Marts & Semantic<br/>L1_Public / L2_Internal<br/>(n < 10 Suppressed)"]
    SI -->|Student-Level ACTS & Survey Frame| GS["Gold Restricted<br/>L4_Restricted<br/>(Never Exported to BI)"]
    GO -->|BI DuckDB Snapshot| BI["Superset & EduAI"]
```

## Bronze Staging (Raw Sources)

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `stg_sis__students` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view cleaning sis_person_identity and deriving IPEDS Two-Question race_ethnicity_code. |
| `stg_sis__careers` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for student career lifecycles (UG, GR, PB, LAW, MED, ND). |
| `stg_sis__program_plan_stack` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for effective-dated (effdt, effseq) program, plan, and subplan stack rows. |
| `stg_sis__term_records` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for student term enrollment, attempted/earned credits, GPA, and census freeze flags. |
| `stg_sis__enrollments` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for class section registrations, grading basis, final/amended grades, and DFW flags. |
| `stg_sis__admissions` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for admissions funnel milestones and decision outcomes. |
| `stg_sis__completions` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for conferred degrees and certificates linked to stack_id. |
| `stg_sis__financial_aid` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `Financial_Aid_Director` | Silver staging view for GLBA/Title IV financial aid awards, SAI, and 14-char fund hierarchy. |
| `stg_crm__prospects_apps` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for Technolutions Slate / Common App prospect and application feeds. |
| `stg_lms__activity` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `Provost_Academic_Affairs` | Silver staging view for Canvas LMS course enrollments and submission engagement signals. |
| `stg_nsc__outcomes` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | Silver staging view for National Student Clearinghouse StudentTracker transfer/subsequent enrollment outcomes. |
| `stg_sis__faculty_appointments` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `Provost_Academic_Affairs` | Silver staging view for faculty HR appointments, contract lengths, joint departments, and 9-month equated salaries. |
| `stg_sis__section_instructors` | `L3_Confidential` | `T3_Directory_Info` | **Blocked** | `Provost_Academic_Affairs` | Silver staging view for section-level multi-instructor workload and responsibility splits. |
| `stg_sis__transfer_credits` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for articulated transfer, AP, IB, CLEP, and military credits. |
| `stg_sis__student_cohorts` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | Silver staging view for overlapping special-population student cohorts (First-Gen, TRIO, Honors, Athletics, Promise). |
| `stg_sis__student_holds` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `CFO_Budget` | Silver staging view for registration/transcript holds and bursar balances owed. |
| `stg_sis__advisor_assignments` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `Provost_Academic_Affairs` | Silver staging view for faculty advisor and success coach assignments. |
| `stg_sis__test_scores` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view preserving individual SAT/ACT/AP/placement test sittings and test-optional consideration flags. |
| `stg_sis__prior_education` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver staging view for high school and prior college GPA scales, class rank, and credentials. |
| `stg_sis__student_charges` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `CFO_Budget` | Silver staging view for student bursar billed tuition, differential fees, waivers, and R2T4 refunds. |
| `stg_sis__student_payments` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `CFO_Budget` | Silver staging view for student payments, third-party sponsors, and bad-debt write-offs. |
| `stg_finance__gl_transactions` | `L2_Internal` | `T1_Non_FERPA` | **Allowed** | `CFO_Budget` | Silver staging view for IPEDS Finance functional revenues, expenses, and scholarship allowances. |
| `stg_space__section_meetings` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `Provost_Academic_Affairs` | Silver staging view joining scheduled section meetings to building condition indices and room capacities. |
| `stg_housing__assignments` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `Provost_Academic_Affairs` | Silver staging view for student campus housing and dining meal plan assignments. |
| `stg_advancement__giving` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `CFO_Budget` | Silver staging view for constituent donor records and CAE VSE gift/pledge transactions. |
| `stg_outcomes__alumni` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | Silver staging view for NACE 6-month post-graduation career and graduate-school outcomes. |

??? info "Column Dictionary: `stg_finance__gl_transactions` (10 columns)"

    | Column | Description |
    | :--- | :--- |
    | `gl_tx_id` | Surrogate primary key for the GL summary transaction. |
    | `fiscal_year` | July-June institutional fiscal year integer. |
    | `term_code` | Optional academic term key if GL posting is term-tagged. |
    | `campus_code` | Campus code attributing the GL transaction. |
    | `fund_type_code` | GL fund restriction type (UNRESTRICTED_OP, RESTRICTED_ENDOW, FEDERAL_SPONSORED, STATE_APPROPRIATED, AUXILIARY). |
    | `ipeds_functional_class` | IPEDS Finance functional revenue or expense classification (including EXP_SCHOLARSHIP_ALLOWANCE). |
    | `natural_account_code` | Chart-of-accounts natural account code. |
    | `amount_usd` | Posted GL transaction amount in USD. |
    | `posted_date` | Accounting posting date. |
    | `is_revenue` | Derived boolean indicating REV_* IPEDS revenue classification. |

??? info "Column Dictionary: `stg_space__section_meetings` (25 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `crn` | Course Reference Number of the scheduled section. |
    | `meeting_seq` | Sequence number disambiguating multiple weekly meeting patterns for one section. |
    | `building_code` | Campus building identifier. |
    | `campus_code` | Campus code where the building is located. |
    | `building_name` | Official campus building name. |
    | `year_built` | Original construction year of the building. |
    | `asf_gross_sqft` | Total gross assignable square footage of the building. |
    | `asf_instructional_sqft` | Instructional assignable square footage of the building. |
    | `deferred_maintenance_usd` | Estimated deferred maintenance backlog in USD. |
    | `facility_condition_index` | Building Facility Condition Index (deferred maintenance / replacement value). |
    | `room_id` | Unique building-room identifier. |
    | `room_number` | Room number within building_code. |
    | `room_type_code` | Room space classification (LECTURE, SEMINAR, LAB, AUDITORIUM, STUDIO). |
    | `seat_capacity` | Station/seat capacity of the room. |
    | `asf_sqft` | Assignable square footage of the room. |
    | `has_hybrid_av` | Boolean flag indicating room is equipped for synchronous hybrid/lecture-capture. |
    | `is_general_purpose_classroom` | Boolean flag distinguishing centrally schedulable classrooms from dedicated labs. |
    | `days_pattern` | Weekly meeting day pattern (e.g., MWF, TR, MW). |
    | `start_time` | Scheduled meeting start time. |
    | `end_time` | Scheduled meeting end time. |
    | `weekly_contact_hours` | Scheduled weekly contact hours for this meeting pattern. |
    | `is_prime_time` | Boolean flag indicating peak prime-time scheduling (10:00-14:00). |
    | `combined_section_id` | Cross-listed combined section group key (used to deduplicate room occupancy). |
    | `is_combined_primary` | Boolean flag identifying the primary CRN within combined_section_id. |

## Silver Intermediate & Conformed

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `int_student_identity_resolved` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver entity resolution linking Slate/Common App IDs and duplicate person_id records to canonical_person_id. |
| `int_program_plan_stack_ranked` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Silver effective-dated (effdt, effseq) program-plan stack ranked per career_id and joined to CIP/award crosswalks. |
| `int_cohort_entry` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | Silver immutable entering cohort attribution separating entry college, admit type, and entry Pell eligibility from te... |
| `int_student_term_cohort` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | Silver term-level student enrollment, 15/30/60/90 credit momentum, and Title IV SAP 67%-pace/2.0-GPA flags. |
| `int_student_test_superscores` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Computes highest single sitting, section-level SAT/ACT superscores, official 2018 ACT/SAT concordance, and CDS C9 tes... |
| `int_student_fte_metrics` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | Computes parameterized student FTE variants (IPEDS EF, CDS 1/3, Budget capped, Term SCH, IPEDS E12 annual) from seed_... |

## Quarantine Exception Views

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `quarantine_unmapped_programs` | `L3_Confidential` | `T4_FERPA_Record` | **Blocked** | `University_Registrar` | Student-level Silver exception queue capturing unmapped (program_code, plan_code, subplan_code) stacks for Frappe Hel... |
| `quarantine_orphan_aid` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `Financial_Aid_Director` | Student-level GLBA/Title IV exception queue capturing disbursed financial aid records with zero matching enrolled ter... |

## Gold Marts — Institutional Research

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `dim_academic_calendar` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `University_Registrar` |  |
| `mart_census_control_totals` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `University_Registrar` |  |
| `mart_ipeds_retention` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` |  |
| `mart_course_bottlenecks` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Provost_Academic_Affairs` |  |
| `mart_net_tuition_aid` | `L2_Internal` | `T1_Non_FERPA` | **Allowed** | `CFO_Budget` |  |
| `fct_survey_frame` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `IR_Director` |  |
| `fct_survey_responses` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `IR_Director` |  |
| `mart_fte_reconciliation` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | Reconciles Headcount, IPEDS Fall FTE, CDS 1/3 FTE, Budget Capped FTE, Term SCH FTE, and IPEDS E12 annual FTE side-by-... |
| `mart_faculty_workload` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Provost_Academic_Affairs` | Delaware Cost Study instructional workload mart (SCH/FTE, tenured/TT vs adjunct share, and DFW rates by dept, with n ... |
| `mart_transfer_articulation` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `University_Registrar` | Transfer credit mobility mart tracking attempted vs accepted credits and degree applicability by feeder CEEB (n < 10 ... |
| `mart_student_risk_holds` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Provost_Academic_Affairs` | Student persistence impact of registration-blocking bursar and academic holds (n < 10 suppressed). |
| `mart_space_utilization` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `CFO_Budget` | Cross-list deduplicated classroom utilization (Weekly Room Hours, seat fill %, prime-time density) and deferred maint... |
| `mart_housing_auxiliary` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `CFO_Budget` | Residence hall operational occupancy, auxiliary housing/meal revenue, and stratified on-campus vs commuter persistenc... |
| `mart_advancement_vse` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `CFO_Budget` | CAE Voluntary Support of Education (VSE) alumni participation rate, hard-credit cash giving, and new pledge commitments. |
| `mart_career_outcomes` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | NACE First-Destination 6-month knowledge rate, career outcomes rate, in-field placement, and n < 10 suppressed median... |
| `dim_column_governance` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `CISO_Security` | Downstream column-level governance & classification reference table synchronized from OpenMetadata and dbt contracts ... |
| `fct_institutional_planning_events` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | Expanded rule-driven institutional planning event ledger covering academic milestones, floating/fixed campus breaks, ... |
| `dim_institutional_calendar` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `University_Registrar` | Integrated institutional planning calendar spine joinable by calendar_date, term_code, calendar_quarter, fiscal_quart... |
| `fct_survey_calendar_conflicts` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Survey administration & 30-day cooldown conflict matrix linking fct_survey_frame and fct_survey_responses aggregates ... |
| `mart_ml_gateway_dfw_risk` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Provost_Academic_Affairs` | L2-de-identified XGBoost QuantileDMatrix + Platt-calibrated high-DFW bottleneck risk scores, TreeSHAP feature drivers... |
| `fct_data_refresh_schedule` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | Authoritative Data Refresh & Planned Downtime schedule covering upstream campus feeds, Medallion ELT, BI snapshots, O... |
| `dim_data_refresh_calendar` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | Distinct daily Data Refresh & Planned Downtime calendar joinable with dim_institutional_calendar and fct_survey_calen... |

??? info "Column Dictionary: `dim_academic_calendar` (35 columns)"

    | Column | Description |
    | :--- | :--- |
    | `calendar_date` | Calendar date (YYYY-MM-DD) forming the gap-free daily spine with career_code. |
    | `career_code` | Academic career level (UG=Undergraduate, GR=Graduate, ND=Non-Degree/Dual Enrolled). |
    | `term_code` | Authoritative 5-character academic term key (YYYY1=Spring, YYYY2=Summer, YYYY3=Fall). |
    | `term_season_code` | Single-digit season suffix of term_code ('1'=Spring, '2'=Summer, '3'=Fall, '4'=Winter). |
    | `term_season_name` | Semantic academic term season (FALL, WINTER, SPRING, SUMMER) supporting semester, quarter, and trimester systems. |
    | `calendar_system` | Institutional academic calendar system (SEMESTER, QUARTER, TRIMESTER) matching seed_fte_rules. |
    | `academic_year` | Four-digit academic year integer (e.g., 2025 spanning Summer/Fall/Spring per xw_term_year). |
    | `academic_year_label` | Human-readable academic year label (e.g., '2025-26'). |
    | `aid_year` | Federal Title IV aid year start integer (e.g., 2025 for 2025-26 FAFSA cycle). |
    | `aid_year_label` | Human-readable federal aid year label (e.g., '2025-26'). |
    | `term_seq` | Monotonic chronological integer ordering all terms (Spring/Summer/Fall). |
    | `major_term_seq` | Monotonic integer indexing major Fall/Spring terms only (Fall N -> Fall N+1 is +2). |
    | `calendar_year` | Four-digit Gregorian calendar year integer. |
    | `calendar_quarter` | Gregorian calendar quarter integer (1=Jan-Mar, 2=Apr-Jun, 3=Jul-Sep, 4=Oct-Dec). |
    | `calendar_quarter_label` | Human-readable calendar quarter label (e.g., '2026-Q4'). |
    | `fiscal_year` | July-June institutional fiscal year integer (e.g., 2026 for Jul 2025 - Jun 2026). |
    | `fiscal_year_label` | Human-readable fiscal year label (e.g., 'FY26'). |
    | `fiscal_quarter` | Institutional fiscal quarter integer (1..4 anchored to var('fiscal_year_start_month', 7)). |
    | `fiscal_quarter_label` | Human-readable fiscal quarter label (e.g., 'FY26-Q1'). |
    | `planning_cycle_code` | Multi-year institutional strategic planning / budget cycle identifier (e.g., 'IP-FY26'). |
    | `term_day_number` | 1-based day index within the academic term from term_start_date. |
    | `term_total_days` | Total calendar days in the academic term from start_date through end_date. |
    | `term_pct_elapsed` | Percentage of term duration elapsed (0.00..100.00) used for Title IV R2T4 earned-aid calculations. |
    | `days_from_census` | Signed integer days relative to career_census_date (0 = census day; negative = pre-census). |
    | `term_phase_code` | Operational calendar phase for calendar_date (PRE_TERM, ADD_DROP, IN_TERM, BREAK). |
    | `is_add_drop_window` | True through the term add/drop deadline. |
    | `is_census_day` | Boolean flag identifying official 10th-day career census dates in dim_academic_calendar. |
    | `is_midterm_day` | Boolean flag identifying official career midterm milestone dates in dim_academic_calendar. |
    | `is_r2t4_60pct_day` | True on the Federal Title IV 60% payment-period milestone (34 CFR § 668.22 full earned-aid cliff). |
    | `is_eot_day` | Boolean flag identifying official career end-of-term (EOT) milestone dates in dim_academic_calendar. |
    | `is_summer_fy_crossover` | True for Summer terms spanning two institutional fiscal years across June 30 / July 1. |
    | `is_leap_year` | Boolean flag identifying Gregorian leap years (divisible by 4, excluding centuries unless divisible by 400). |
    | `is_weekend` | Boolean flag identifying Saturday or Sunday (ISO weekday 6 or 7). |
    | `is_holiday_or_break` | Boolean flag identifying official campus holiday closures and instructional breaks. |
    | `is_instructional_day` | Boolean flag identifying active instructional weekdays excluding campus holidays and breaks. |

??? info "Column Dictionary: `mart_census_control_totals` (10 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key (YYYY1=Spring, YYYY2=Summer, YYYY3=Fall). |
    | `snapshot_type` | Immutable term snapshot milestone ('census', 'midterm', or 'eot'). |
    | `snapshot_version` | Integer version of the snapshot (1 = initial official freeze; >1 = dual-control restatement). |
    | `is_official_filing` | Boolean flag designating the authoritative snapshot_version used for external statutory filings. |
    | `is_restated` | Boolean flag indicating snapshot_version > 1 following dual-control restatement approval. |
    | `invocation_id` | Unique dbt run invocation UUID linking materialized rows to target/run_results.json provenance. |
    | `student_campus_code` | Student home/degree-granting campus code (drives headcount_by_student_campus). |
    | `unduplicated_headcount` | Unduplicated count of distinct canonical_person_id in the census control cell. |
    | `total_attempted_credits` | Sum of attempted credits across census-enrolled student term records. |
    | `pell_career_records` | Census control count of Pell-eligible student career records. |

??? info "Column Dictionary: `mart_ipeds_retention` (8 columns)"

    | Column | Description |
    | :--- | :--- |
    | `cohort_term_code` | Initial entry term code for the longitudinal tracking cohort (e.g., '20243'). |
    | `cohort_academic_year` | Four-digit academic year integer of initial FTFT cohort entry. |
    | `entry_college_code` | Academic college of initial cohort entry (drives dean-level retention RLS). |
    | `is_entry_pell_eligible` | Cohort-entry federal Pell Grant eligibility indicator (immutable cohort attribute for retention equity). |
    | `cohort_n_suppressed` | FERPA n < 10 suppressed cohort headcount (NULL when suppressed or complementarily masked). |
    | `retained_n_suppressed` | FERPA n < 10 suppressed count of FTFT cohort students retained in subsequent Fall. |
    | `suppression_status` | FERPA small-cell masking status ('VISIBLE', 'PRIMARY_SUPPRESSED', or 'COMPLEMENTARY_SUPPRESSED'). |
    | `retention_rate_pct` | Fall-to-Fall FTFT retention percentage: (retained_n / cohort_n) * 100; NULL when suppressed. |

??? info "Column Dictionary: `mart_course_bottlenecks` (13 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key (YYYY1=Spring, YYYY2=Summer, YYYY3=Fall). |
    | `class_campus_code` | Campus delivering instruction for the class section (drives sch_by_class_campus). |
    | `college_code` | Academic college/school identifier (e.g., ENG, ARTS, BUS); drives dean-level RLS. |
    | `dept_code` | Academic department identifier within college_code. |
    | `subject_code` | Academic course subject prefix (e.g., 'CSCI', 'MATH', 'ENGL'). |
    | `course_number` | Catalog course number (e.g., '1100', '1410'). |
    | `course_title` | Official course title in the catalog. |
    | `is_gateway_course` | Boolean flag identifying high-enrollment foundational gateway courses monitored for DFW bottlenecks. |
    | `is_developmental` | Boolean flag identifying developmental/remedial coursework (monitored for DFW equity gaps). |
    | `enrollment_n` | Primary-component census registration count for the course/section group. |
    | `sch_by_class_campus` | Student Credit Hours (SCH) attributed to class_campus_code (instructional delivery workload). |
    | `dfw_n` | Count of primary-component census registrations ending in D, F, WF, NP, or W. |
    | `dfw_rate_pct` | Percentage of course enrollments ending in D, F, WF, NP, or W: (dfw_n / enrollment_n) * 100. |

??? info "Column Dictionary: `mart_net_tuition_aid` (13 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer (e.g., 2025 spanning Summer/Fall/Spring per xw_term_year). |
    | `student_campus_code` | Student home/degree-granting campus code (drives headcount_by_student_campus). |
    | `billed_students` | Distinct student count billed tuition and fees in the academic year/campus cell. |
    | `gross_tuition_fees` | Calculated gross tuition and mandatory fees before institutional discounts or aid. |
    | `unfunded_institutional_discount` | Institutional aid and tuition waivers funded from UNRESTRICTED_OP operating budgets (reduces gross tuition to NTR). |
    | `endowed_aid_offset` | Donor-funded RESTRICTED_ENDOW scholarship offset tracked separately from unfunded tuition discount. |
    | `net_tuition_revenue` | Gross tuition/fees minus unfunded institutional aid & waivers (UNRESTRICTED_OP); excludes donor-funded endowed offsets. |
    | `bursar_billed_gross_tuition_fees` | Actual gross tuition and fee charges billed in the bursar student ledger. |
    | `bursar_waivers_discounts` | Combined bursar tuition waivers and unfunded institutional aid discounts. |
    | `bursar_r2t4_refunds` | Prorated post-withdrawal tuition refunds credited to student accounts. |
    | `bursar_net_tuition_revenue` | Actual bursar tuition/fees net of institutional waivers, R2T4 refunds, and unfunded institutional aid. |
    | `institutional_discount_rate_pct` | Institutional tuition waivers and unfunded aid divided by gross billed tuition and fees. |
    | `bursar_bad_debt_writeoff` | Uncollectible student receivable amounts written off in the bursar ledger. |

??? info "Column Dictionary: `mart_fte_reconciliation` (13 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer. |
    | `term_code` | Authoritative 5-character academic term key. |
    | `career_code` | Academic career level (UG, GR, PB, LAW, MED, ND). |
    | `student_campus_code` | Student home/degree-granting campus code. |
    | `unduplicated_headcount` | Unduplicated census headcount of distinct canonical_person_id. |
    | `ft_career_records` | Count of full-time student career records at census. |
    | `pt_career_records` | Count of part-time student career records at census. |
    | `total_fte_eligible_credits` | Attempted credits excluding Audit (AU) hours. |
    | `fte_ipeds_ef` | IPEDS Fall Enrollment headcount-factor FTE. |
    | `fte_cds_onethird` | CDS 1/3 part-time rule FTE excluding ND students. |
    | `fte_budget_capped` | Institutional student budget FTE (FT capped at 1.0). |
    | `fte_term_sch_equiv` | Uncapped term SCH FTE (credits / 15 UG or / 12 GR). |
    | `fte_ipeds_e12_annual_contrib` | Per-term contribution to IPEDS 12-Month Instructional Activity FTE. |

??? info "Column Dictionary: `mart_faculty_workload` (11 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `college_code` | Academic college delivering instruction. |
    | `dept_code` | Academic department delivering instruction. |
    | `total_section_workload_fte` | Sum of assigned section instructional workload FTE. |
    | `total_attributed_sch` | Total Student Credit Hours attributed across instructors by responsibility_pct. |
    | `avg_section_dfw_rate_pct` | Mean DFW percentage across sections taught by faculty in the department. |
    | `faculty_n_suppressed` | FERPA/HR n < 10 suppressed headcount of teaching faculty. |
    | `suppression_status` | Small-cell masking status ('VISIBLE' or 'PRIMARY_SUPPRESSED'). |
    | `sch_per_workload_fte` | Delaware Cost Study SCH delivered per workload FTE. |
    | `pct_tenured_or_tt` | Percentage of department faculty holding tenured or tenure-track appointments (NULL when suppressed). |
    | `pct_adjunct` | Percentage of department faculty holding adjunct appointments (NULL when suppressed). |

??? info "Column Dictionary: `mart_transfer_articulation` (10 columns)"

    | Column | Description |
    | :--- | :--- |
    | `applied_term_code` | Term code in which transfer credits were posted. |
    | `credit_source_type_code` | Transfer credit source (TRNS, AP, IB, CLEP, MIL, PLAR). |
    | `source_institution_ceeb` | CEEB/OPEID code of the sending institution or agency. |
    | `student_n_suppressed` | FERPA n < 10 suppressed student headcount in the transfer cell. |
    | `suppression_status` | Small-cell masking status. |
    | `total_credits_attempted` | Total external credits presented for articulation. |
    | `total_credits_accepted` | Total credits accepted by the institution. |
    | `credits_applied_to_degree` | Accepted credits applied toward degree requirements. |
    | `articulation_efficiency_pct` | Percentage of attempted transfer credits accepted. |
    | `degree_applicability_pct` | Percentage of accepted transfer credits applied to degree. |

??? info "Column Dictionary: `mart_student_risk_holds` (11 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `college_code` | Academic college of the student. |
    | `hold_type_code` | Registration-blocking hold type (FIN_BURSAR, ACAD_PROB, NONE). |
    | `hold_category` | Functional hold category (FINANCIAL, ACADEMIC, NONE). |
    | `is_pell_eligible` | Term-level Pell Grant eligibility indicator. |
    | `avg_hold_balance_owed_usd` | Mean past-due bursar balance owed across students with financial holds. |
    | `avg_term_gpa` | Mean term GPA for students in the hold segment. |
    | `student_n_suppressed` | FERPA n < 10 suppressed student headcount. |
    | `persisted_n_suppressed` | FERPA n < 10 suppressed count persisting to next major term. |
    | `suppression_status` | Small-cell masking status. |
    | `next_term_persistence_pct` | Persistence percentage into the subsequent major term (NULL when suppressed). |

??? info "Column Dictionary: `mart_space_utilization` (19 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `campus_code` | Campus code where the facility sits. |
    | `building_code` | Campus facility building identifier. |
    | `building_name` | Official campus building name. |
    | `room_id` | Unique building-room identifier. |
    | `room_type_code` | Classroom space classification (LECTURE, SEMINAR, LAB, AUDITORIUM, STUDIO). |
    | `seat_capacity` | Room station/seat capacity. |
    | `asf_sqft` | Room assignable square footage. |
    | `is_general_purpose_classroom` | Boolean distinguishing centrally schedulable classrooms from dedicated labs. |
    | `facility_condition_index` | Building Facility Condition Index. |
    | `deferred_maintenance_usd` | Estimated building deferred maintenance backlog in USD. |
    | `scheduled_section_slots` | Cross-list deduplicated count of scheduled meeting slots in the room. |
    | `weekly_room_hours` | Cross-list deduplicated weekly scheduled instructional hours. |
    | `room_utilization_pct_40h` | Weekly room hours as a percentage of a standard 40-hour instructional week. |
    | `instructional_days_in_term` | Count of active instructional weekdays in the term from dim_institutional_calendar. |
    | `break_days_in_term` | Count of weekday campus break or holiday closures during the term. |
    | `calendar_adjusted_utilization_pct` | Weekly 40h room utilization weighted by active instructional weekday share. |
    | `prime_time_share_pct` | Percentage of weekly room hours scheduled during peak prime-time hours (10:00-14:00). |
    | `seat_fill_rate_pct` | Mean enrolled-to-capacity ratio across scheduled slots. |

??? info "Column Dictionary: `mart_housing_auxiliary` (14 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `student_campus_code` | Student home/degree-granting campus code. |
    | `hall_code` | Residence hall identifier (or COMMUTER). |
    | `hall_tier` | Residence hall facility tier (TRADITIONAL, SUITE, APARTMENT, COMMUTER). |
    | `operational_bed_capacity` | Design beds minus offline maintenance beds. |
    | `is_on_campus_resident` | Boolean flag indicating active census-day campus housing residency. |
    | `is_pell_eligible` | Term-level Pell Grant eligibility indicator. |
    | `net_housing_revenue_usd` | Net billed campus housing revenue after prorated move-out credits. |
    | `net_meal_revenue_usd` | Billed campus dining meal plan revenue. |
    | `student_n_suppressed` | FERPA n < 10 suppressed student headcount. |
    | `persisted_n_suppressed` | FERPA n < 10 suppressed count persisting to next major term. |
    | `suppression_status` | Small-cell masking status. |
    | `occupancy_pct` | Residence hall occupancy percentage against operational beds. |
    | `next_term_persistence_pct` | Next-term persistence percentage (NULL when suppressed). |

??? info "Column Dictionary: `mart_advancement_vse` (9 columns)"

    | Column | Description |
    | :--- | :--- |
    | `fiscal_year` | July-June institutional fiscal year integer. |
    | `primary_college_code` | Primary academic college affiliation of the donor. |
    | `fund_restriction_type` | Gift restriction classification (UNRESTRICTED, RESTRICTED_ENDOW, RESTRICTED_CURRENT). |
    | `vse_alumni_solicitable_base` | Living, degree-holding alumni denominator for VSE participation rate. |
    | `vse_alumni_donors` | Distinct living, degree-holding alumni making hard-credit gifts in the fiscal year. |
    | `hard_credit_cash_usd` | Hard-credit cash received excluding soft-credit matches and unpaid pledges. |
    | `q4_fiscal_close_cash_usd` | Hard-credit cash received during Fiscal Q4 (year-end giving window via dim_institutional_calendar). |
    | `new_pledge_commitments_usd` | New multi-year pledge commitments recorded separately from cash received. |
    | `alumni_participation_rate_pct` | CAE VSE alumni donor participation percentage. |

??? info "Column Dictionary: `mart_career_outcomes` (11 columns)"

    | Column | Description |
    | :--- | :--- |
    | `award_term_code` | Degree conferral term code. |
    | `college_code` | Academic college awarding the degree. |
    | `plan_code` | Academic major/plan code. |
    | `cip_code_6` | 6-digit NCES CIP code. |
    | `graduates_n_suppressed` | FERPA n < 10 suppressed graduating cohort headcount. |
    | `known_outcomes_n_suppressed` | FERPA n < 10 suppressed count of graduates with verified outcomes. |
    | `suppression_status` | Small-cell masking status. |
    | `knowledge_rate_pct` | NACE knowledge rate percentage (known outcomes / graduates). |
    | `career_outcomes_rate_pct` | NACE career outcomes rate excluding graduates not seeking employment. |
    | `in_field_employment_pct` | Percentage of employed graduates working in their academic field. |
    | `median_starting_salary_usd_suppressed` | Median full-time starting salary in USD, suppressed when salary_n < 10. |

??? info "Column Dictionary: `dim_column_governance` (17 columns)"

    | Column | Description |
    | :--- | :--- |
    | `table_schema` | Target database or dbt schema name. |
    | `table_name` | Target table, view, or dbt model name. |
    | `column_name` | Normalized lowercase column name. |
    | `sensitivity_level` | Operational Sensitivity classification (L1_Public .. L4_Restricted). |
    | `sensitivity_rank` | Numeric operational sensitivity rank (1..4) for MAX() rollups. |
    | `ferpa_tier` | Statutory 34 CFR Part 99 FERPA tier (T1_Non_FERPA .. T4_FERPA_Record). |
    | `ferpa_rank` | Numeric FERPA rank (1..4) for MAX() rollups. |
    | `is_pii` | Boolean PII flag. |
    | `is_rhi` | Boolean Restricted Health Information (RHI) flag. |
    | `is_phi` | Boolean HIPAA Protected Health Information (PHI) flag. |
    | `is_ferpa_record` | Boolean non-directory FERPA record flag. |
    | `is_title_iv` | Boolean Title IV / FAFSA financial aid flag. |
    | `glossary_terms` | Pipe-delimited Business Glossary term FQNs. |
    | `domain_owner` | Canonical Domain Steward team owning the model. |
    | `description` | Curated column definition. |
    | `source_authority` | Provenance source (openmetadata_api or governance_catalog). |
    | `synced_at_utc` | UTC synchronization timestamp. |

??? info "Column Dictionary: `fct_institutional_planning_events` (26 columns)"

    | Column | Description |
    | :--- | :--- |
    | `event_instance_id` | Unique identifier for each realized planning event instance. |
    | `event_id` | Canonical planning event rule identifier. |
    | `event_category` | Planning event track (ACADEMIC, BREAK_CLOSURE, BUDGET_BOARD, STRATEGY_ACCRED, STATUTORY_FILING, SURVEY_IRB). |
    | `event_name` | Human-readable milestone or planning window title. |
    | `event_owner` | Canonical Domain Steward team responsible for the milestone. |
    | `instrument_code` | Associated survey instrument code when event_category = 'SURVEY_IRB' (NULL otherwise). |
    | `calendar_system` | Institutional academic calendar system (SEMESTER, QUARTER, TRIMESTER). |
    | `campus_code` | Applicable campus scope ('*' for all campuses or specific campus_code). |
    | `career_code` | Applicable academic career ('*' for all careers or UG/GR/etc.). |
    | `rule_type` | Scheduling rule engine mode (ANNUAL_MONTH_DAY, NTH_WEEKDAY, TERM_RELATIVE, FIXED_DATE, TERM_MILESTONE). |
    | `planning_horizon_code` | Planning cadence classification (ANNUAL, MULTI_YEAR_STRATEGIC, STATUTORY, ACADEMIC). |
    | `start_date` | Resolved inclusive start date (YYYY-MM-DD). |
    | `end_date` | Resolved inclusive end date (YYYY-MM-DD). |
    | `cooldown_days` | Post-window contact cooldown days (30 for campus human-subjects surveys). |
    | `cooldown_end_date` | Inclusive end date of post-survey contact cooldown blackout window (NULL when cooldown_days = 0). |
    | `term_code` | Anchored or overlapping academic term_code when within SIS term bounds. |
    | `calendar_year` | Four-digit Gregorian calendar year of start_date. |
    | `calendar_quarter` | Gregorian calendar quarter (1..4) of start_date. |
    | `calendar_quarter_label` | Human-readable calendar quarter label (e.g., '2026-Q4'). |
    | `fiscal_year` | July-June institutional fiscal year integer of start_date (e.g., 2026 for FY26). |
    | `fiscal_year_label` | Human-readable fiscal year label (e.g., 'FY26'). |
    | `fiscal_quarter` | Institutional fiscal quarter (1..4) of start_date. |
    | `fiscal_quarter_label` | Human-readable fiscal quarter label (e.g., 'FY26-Q1'). |
    | `accreditation_ref` | Linked accreditation criterion or statutory authority code. |
    | `notes` | Operational planning guidance for the milestone. |
    | `planning_cycle_code` | Institutional planning cycle identifier (e.g., 'IP-FY26'). |

??? info "Column Dictionary: `dim_institutional_calendar` (52 columns)"

    | Column | Description |
    | :--- | :--- |
    | `calendar_date` | Gap-free daily calendar date covering historical terms and future planning_horizon_years. |
    | `career_code` | Academic career level (UG, GR, etc., or 'ALL' for future planning horizon dates). |
    | `term_code` | Authoritative 5-character academic term key (NULL on future un-termed horizon dates). |
    | `term_season_code` | Single-digit season suffix of term_code. |
    | `term_season_name` | Semantic academic term season (FALL, WINTER, SPRING, SUMMER). |
    | `calendar_system` | Institutional academic calendar system (SEMESTER, QUARTER, TRIMESTER). |
    | `academic_year` | Four-digit academic year integer. |
    | `academic_year_label` | Human-readable academic year label. |
    | `aid_year` | Federal Title IV aid year integer. |
    | `aid_year_label` | Human-readable Title IV aid year label. |
    | `term_seq` | Monotonic term sequence integer. |
    | `major_term_seq` | Monotonic major term sequence integer. |
    | `calendar_year` | Four-digit Gregorian calendar year integer. |
    | `calendar_quarter` | Gregorian calendar quarter (1..4). |
    | `calendar_quarter_label` | Human-readable calendar quarter label (e.g., '2026-Q4'). |
    | `fiscal_year` | Institutional fiscal year integer (ending-year NACUBO/IPEDS convention, e.g., 2026 for FY26). |
    | `fiscal_year_label` | Human-readable fiscal year label (e.g., 'FY26'). |
    | `fiscal_quarter` | Institutional fiscal quarter integer (1..4). |
    | `fiscal_quarter_label` | Human-readable fiscal quarter label (e.g., 'FY26-Q1'). |
    | `planning_cycle_code` | Institutional strategic planning and budget cycle code (e.g., 'IP-FY26'). |
    | `term_day_number` | 1-based day index within term_code. |
    | `term_total_days` | Total calendar days in the academic term. |
    | `term_pct_elapsed` | Percentage of term duration elapsed (0.00..100.00). |
    | `days_from_census` | Signed days relative to census_date. |
    | `term_phase_code` | Calendar phase (PRE_TERM, ADD_DROP, IN_TERM, BREAK, or PLANNED_HORIZON). |
    | `is_add_drop_window` | True through the term add/drop deadline. |
    | `tuition_refund_tier` | Bursar tuition refund schedule tier derived dynamically from FIN_TUITION_REFUND_* seed rules (e.g., '100_PCT', '50_PCT', '0_PCT'). |
    | `is_census_day` | Boolean flag identifying official census freeze dates. |
    | `is_midterm_day` | Boolean flag identifying official midterm dates. |
    | `is_withdrawal_deadline` | True on the seed-configured course withdrawal deadline (ACAD_WITHDRAWAL_WINDOW end_date). |
    | `is_r2t4_60pct_day` | True on the Federal Title IV 60% earned-aid milestone (34 CFR § 668.22). |
    | `is_eot_day` | Boolean flag identifying official end-of-term freeze dates. |
    | `is_summer_fy_crossover` | True for Summer terms spanning two institutional fiscal years. |
    | `is_leap_year` | Boolean flag identifying Gregorian leap years. |
    | `is_weekend` | Boolean flag identifying Saturday/Sunday. |
    | `is_campus_break_or_closure` | Boolean flag identifying campus holiday closures or breaks. |
    | `is_instructional_day` | Boolean flag identifying active instructional weekdays. |
    | `has_academic_milestone` | True when an academic start/add-drop/census/midterm/EOT milestone falls on calendar_date. |
    | `academic_milestone_names` | Pipe-delimited overlapping academic milestones on calendar_date. |
    | `break_closure_names` | Pipe-delimited overlapping campus breaks or closures on calendar_date. |
    | `has_budget_board_event` | True when a budget planning session or Board approval window overlaps calendar_date. |
    | `budget_board_events` | Pipe-delimited overlapping budget & Board events. |
    | `has_strategy_accred_event` | True when a strategic plan cycle or accreditation checkpoint overlaps calendar_date. |
    | `strategy_accred_events` | Pipe-delimited overlapping strategic & accreditation checkpoints. |
    | `has_statutory_filing_window` | True when an IPEDS, State SLDS, or CDS statutory filing window overlaps calendar_date. |
    | `statutory_filing_windows` | Pipe-delimited overlapping statutory filing windows. |
    | `has_survey_admin_window` | True when a campus IRB survey administration window is active on calendar_date. |
    | `survey_admin_instruments` | Pipe-delimited active survey instrument codes on calendar_date. |
    | `has_survey_cooldown_window` | True when a 30-day post-survey contact cooldown blackout is active on calendar_date. |
    | `survey_cooldown_instruments` | Pipe-delimited survey instrument codes currently in 30-day contact cooldown. |
    | `active_planning_event_count` | Count of distinct active planning events overlapping calendar_date. |
    | `active_planning_events_summary` | Formatted summary of all active overlapping events across all planning tracks. |

??? info "Column Dictionary: `fct_survey_calendar_conflicts` (24 columns)"

    | Column | Description |
    | :--- | :--- |
    | `event_instance_id` | Unique survey administration event instance key. |
    | `event_id` | Survey event rule identifier. |
    | `event_name` | Human-readable survey administration window title. |
    | `instrument_code` | Survey instrument identifier joining to fct_survey_frame and fct_survey_responses. |
    | `campus_code` | Target campus scope. |
    | `career_code` | Target academic career scope. |
    | `term_code` | Academic term code. |
    | `start_date` | Survey administration start date. |
    | `end_date` | Survey administration end date. |
    | `cooldown_days` | Configured contact cooldown days (30). |
    | `cooldown_end_date` | Post-survey 30-day contact cooldown expiration date. |
    | `calendar_quarter_label` | Calendar quarter label of survey launch. |
    | `fiscal_year_label` | Fiscal year label of survey launch. |
    | `fiscal_quarter_label` | Fiscal quarter label of survey launch. |
    | `planning_cycle_code` | Institutional planning cycle code. |
    | `total_frame_n` | Total student records in fct_survey_frame for (term_code, instrument_code). |
    | `eligible_sample_n` | Eligible non-opt-out student records in fct_survey_frame. |
    | `respondent_n` | Total respondents in fct_survey_responses. |
    | `complete_n` | Complete (COMPLETE_1100) respondents in fct_survey_responses. |
    | `conflict_count` | Count of overlapping survey cooldown collisions, campus breaks, or census/EOT blackouts. |
    | `has_survey_cooldown_collision` | True if this survey window or its 30-day cooldown overlaps another campus IRB survey. |
    | `has_break_overlap` | True if this survey window overlaps a campus break or holiday closure. |
    | `has_academic_blackout_overlap` | True if this survey window overlaps a census or EOT freeze date. |
    | `conflict_details` | Pipe-delimited summary of detected calendar/cooldown conflicts. |

??? info "Column Dictionary: `mart_ml_gateway_dfw_risk` (17 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `class_campus_code` | Campus delivering instruction for the class section. |
    | `college_code` | Academic college/school identifier (drives dean-level RLS). |
    | `dept_code` | Academic department identifier within college_code. |
    | `subject_code` | Academic course subject prefix. |
    | `course_number` | Catalog course number. |
    | `course_title` | Official course title in the catalog. |
    | `is_gateway_course` | Boolean flag identifying foundational gateway courses. |
    | `is_developmental` | Boolean flag identifying developmental/remedial coursework. |
    | `enrollment_n` | Primary-component census registration count. |
    | `dfw_rate_pct` | Observed percentage of course enrollments ending in D, F, WF, NP, or W. |
    | `predicted_high_dfw_prob` | Calibrated probability (0.0..1.0) that course DFW rate reaches or exceeds 20.0%. |
    | `risk_tier` | Categorized bottleneck risk tier (HIGH >= 0.65, MODERATE >= 0.35, LOW < 0.35). |
    | `top_shap_drivers` | JSON map of top-3 TreeSHAP feature attributions driving predicted_high_dfw_prob. |
    | `model_version` | MLflow/XGBoost run identifier (or sql_baseline_v0 before Dagster scoring). |
    | `demographic_parity_diff` | Absolute positive-prediction rate gap between high-Pell-share and low-Pell-share college cohorts. |
    | `scored_at_utc` | UTC timestamp when the ML model scored the row. |

??? info "Column Dictionary: `fct_data_refresh_schedule` (22 columns)"

    | Column | Description |
    | :--- | :--- |
    | `data_element_id` | Canonical data element or maintenance window identifier. |
    | `window_kind` | Window type ('DATA_REFRESH' or 'PLANNED_SHUTDOWN'). |
    | `data_domain` | OpenMetadata data domain. |
    | `source_system` | Upstream source or operational service. |
    | `target_schema` | Target DuckDB/lakehouse schema. |
    | `target_asset_name` | Target dbt model or Dagster asset name. |
    | `medallion_layer` | Medallion or operational layer. |
    | `sensitivity_level` | Highest sensitivity level processed by the element. |
    | `owner_steward` | Owning Domain Steward team. |
    | `visible_roles` | Comma-separated Portal/console visibility scope. |
    | `dagster_job_name` | Associated Dagster job, sensor, or ops command. |
    | `refresh_cadence` | Execution cadence (DAILY, DAILY_WINDOWED, MONTHLY, QUARTERLY, TERM_CENSUS, TERM_EOT, MAINTENANCE). |
    | `day_of_month_or_rule` | Calendar activation rule. |
    | `scheduled_time_local` | Local scheduled start time (HH:MM). |
    | `expected_ready_time_local` | Expected completion/ready time (HH:MM). |
    | `expected_downtime_minutes` | Expected quiesce/downtime duration in minutes (0 for online refreshes). |
    | `timezone_name` | Authoritative IANA timezone (EDUOSS_TIMEZONE). |
    | `sla_max_latency_hours` | Maximum acceptable freshness latency in hours. |
    | `peak_blackout_windows` | ERP peak blackout ranges deferred during daytime runs. |
    | `holiday_deferral_policy` | Campus break/closure handling policy. |
    | `is_planned_shutdown` | True when window_kind = 'PLANNED_SHUTDOWN'. |
    | `notes` | Operational guidance. |

??? info "Column Dictionary: `dim_data_refresh_calendar` (43 columns)"

    | Column | Description |
    | :--- | :--- |
    | `calendar_date` | Calendar date (YYYY-MM-DD). |
    | `term_code` | Authoritative academic term key (NULL on future un-termed horizon dates). |
    | `term_season_name` | Semantic academic term season. |
    | `calendar_year` | Four-digit Gregorian calendar year. |
    | `calendar_quarter` | Gregorian calendar quarter (1..4). |
    | `calendar_quarter_label` | Calendar quarter label (YYYY-QN). |
    | `fiscal_year` | Institutional fiscal year integer. |
    | `fiscal_year_label` | Institutional fiscal year label. |
    | `fiscal_quarter` | Institutional fiscal quarter (1..4). |
    | `fiscal_quarter_label` | Institutional fiscal quarter label. |
    | `planning_cycle_code` | Institutional planning cycle identifier. |
    | `data_element_id` | Canonical data element or planned shutdown identifier. |
    | `window_kind` | Window type ('DATA_REFRESH' or 'PLANNED_SHUTDOWN'). |
    | `data_domain` | OpenMetadata data domain. |
    | `source_system` | Upstream source or operational service. |
    | `target_schema` | Target DuckDB/lakehouse schema. |
    | `target_asset_name` | Target dbt model or Dagster asset name. |
    | `medallion_layer` | Medallion or operational layer. |
    | `sensitivity_level` | Highest sensitivity level processed by the element. |
    | `owner_steward` | Owning Domain Steward team. |
    | `visible_roles` | Visibility scope for ops/analytics views. |
    | `dagster_job_name` | Associated Dagster job, sensor, or ops command. |
    | `refresh_cadence` | Execution cadence. |
    | `scheduled_time_local` | Local scheduled start time (HH:MM). |
    | `expected_ready_time_local` | Expected ready time (HH:MM). |
    | `expected_downtime_minutes` | Expected downtime duration in minutes. |
    | `timezone_name` | Authoritative IANA timezone (EDUOSS_TIMEZONE). |
    | `sla_max_latency_hours` | Maximum acceptable freshness latency in hours. |
    | `peak_blackout_windows` | ERP peak blackout ranges. |
    | `holiday_deferral_policy` | Campus break handling policy. |
    | `is_campus_break_or_closure` | True on campus breaks or holiday closures. |
    | `is_add_drop_window` | True during term add/drop window. |
    | `days_from_census` | Signed days relative to term census_date. |
    | `is_census_day` | True on term census date. |
    | `is_eot_day` | True on term end-of-term date. |
    | `has_statutory_filing_window` | True when a statutory filing window overlaps calendar_date. |
    | `statutory_filing_windows` | Overlapping statutory filing window names. |
    | `has_survey_admin_window` | True when an IRB survey administration window is active. |
    | `survey_admin_instruments` | Active IRB survey instruments. |
    | `survey_conflict_count` | Survey calendar/cooldown conflict count for the term. |
    | `is_scheduled_refresh_day` | True when the data element is scheduled to refresh on calendar_date. |
    | `is_planned_shutdown_day` | True when a planned shutdown/quiesce window applies on calendar_date. |
    | `refresh_window_status` | Resolved daily status (PLANNED_SHUTDOWN, CENSUS_PRIORITY_LOCK, EOT_LOCK, BREAK_DEFERRED, SURVEY_WINDOW_ACTIVE, SCHEDULED, OFF_CYCLE). |

## Gold Marts — Federal & State Statutory

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `mart_ipeds_fall_enrollment_gr` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` |  |
| `mart_acts_cohort_extract` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `IR_Director` |  |
| `mart_ipeds_ef_key_value_upload` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` |  |
| `mart_ipeds_hr_summary` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Provost_Academic_Affairs` | IPEDS Human Resources faculty summary by rank, tenure, contract category, and n < 10 suppressed 9-month equated salary. |
| `mart_ipeds_finance_summary` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `CFO_Budget` | IPEDS Finance functional revenues, expenses, and scholarship allowances by fiscal year, campus, and fund type. |
| `mart_ipeds_finance_quarterly` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `CFO_Budget` | Fiscal-quarter and term-phase pacing of IPEDS Finance GL transactions joined against dim_institutional_calendar. |
| `mart_ipeds_ic_institutional` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | IPEDS Institutional Characteristics (IC) published tuition, mandatory fees, and room/board pricing by academic year. |
| `mart_ipeds_adm_admissions` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | IPEDS Admissions (ADM) FTFT applicants, admits, enrolled yield, and 25th/50th/75th percentile SAT/ACT test scores. |
| `mart_ipeds_completions_c` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `University_Registrar` | IPEDS Completions (C) awards conferred by 6-digit CIP, IPEDS award level, first/second major, race/ethnicity, and sex. |
| `mart_ipeds_e12_instructional` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | IPEDS 12-Month Enrollment (E12) unduplicated annual headcount, total SCH, and 12-month instructional activity FTE (/3... |
| `mart_ipeds_ef_comprehensive` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Comprehensive IPEDS Fall Enrollment (EF) Part A, B, C, and G covering degree/non-degree, level, FT/PT, age band, resi... |
| `mart_ipeds_gr_om_outcomes` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | IPEDS Graduation Rates (GR at 100%/150%/200%) and Outcome Measures (OM) 4/6/8-year cohorts across FTFT, PTFT, and Non... |
| `mart_ipeds_sfa_financial_aid` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Financial_Aid_Director` | IPEDS Student Financial Aid (SFA) Group 1/Group 2 grant/loan recipients, average awards, and Title IV net price by SA... |
| `mart_ipeds_dcs_key_value_upload` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Unified NCES IPEDS Data Collection System (DCS) pipe-delimited key-value batch upload records across all IPEDS surveys. |
| `mart_cgs_graduate_survey` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Council of Graduate Schools (CGS / GRE) Survey of Graduate Enrollment and Degrees by CGS broad field, degree tier, FT... |
| `mart_nsf_sed_doctoral_extract` | `L4_Restricted` | `T4_FERPA_Record` | **Blocked** | `IR_Director` | NSF / NCSES Survey of Earned Doctorates (SED) protected unit-record institutional roster (L4_Restricted; blocked from... |
| `mart_nsf_sed_summary` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | De-identified aggregate summary of NSF Survey of Earned Doctorates (SED) research doctorates, support sources, and ti... |
| `mart_usnews_ranking_extract` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | U.S. News & World Report Best Colleges Statistical Survey extract: class-size brackets, faculty ratios, selectivity, ... |
| `mart_cupahr_faculty_survey` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `Provost_Academic_Affairs` | CUPA-HR Faculty in Higher Education Salary & Benchmark Survey by college, department, rank, and tenure (n < 10 suppre... |
| `mart_delaware_cost_study` | `L2_Internal` | `T1_Non_FERPA` | **Allowed** | `Provost_Academic_Affairs` | Delaware Cost Study departmental instructional productivity (SCH per FTE) and direct instructional faculty cost per SCH. |
| `mart_sam_outcomes` | `L2_Internal` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Student Achievement Measure (SAM) 6-year multi-institutional graduation and continued-enrollment outcomes combining S... |

??? info "Column Dictionary: `mart_ipeds_fall_enrollment_gr` (11 columns)"

    | Column | Description |
    | :--- | :--- |
    | `cohort_term_code` | Initial entry term code for the longitudinal tracking cohort (e.g., '20243'). |
    | `ipeds_race_ethnicity_code` | Derived NCES 1-9 race/ethnicity code from Two-Question rollup + citizenship_code. |
    | `sex_code` | IPEDS binary sex reporting code ('M' or 'F'). |
    | `cohort_academic_year` | Four-digit academic year integer of initial FTFT cohort entry. |
    | `full_time_part_time` | IPEDS full-time vs. part-time attendance status ('FT' or 'PT'). |
    | `is_entry_pell_eligible` | Cohort-entry federal Pell Grant eligibility indicator (immutable cohort attribute for retention equity). |
    | `cohort_n_suppressed` | FERPA n < 10 suppressed cohort headcount (NULL when suppressed or complementarily masked). |
    | `grad_150_n_suppressed` | FERPA n < 10 suppressed count of cohort students graduating within 150% time (6 years). |
    | `suppression_status` | FERPA small-cell masking status ('VISIBLE', 'PRIMARY_SUPPRESSED', or 'COMPLEMENTARY_SUPPRESSED'). |
    | `grad_rate_150_pct` | IPEDS 150%-time (6-year) graduation rate percentage; NULL when suppressed. |
    | `invocation_id` | Unique dbt run invocation UUID linking materialized rows to target/run_results.json provenance. |

??? info "Column Dictionary: `mart_ipeds_ef_key_value_upload` (9 columns)"

    | Column | Description |
    | :--- | :--- |
    | `unitid` | Federal NCES IPEDS 6-digit Unit ID. |
    | `survsect` | NCES IPEDS Data Collection System (DCS) survey section code (e.g., 'EF1'). |
    | `ipeds_var_name` | Official NCES IPEDS Data Collection System (DCS) upload variable name. |
    | `kv_record` | Pipe-delimited NCES IPEDS Data Collection System (DCS) fixed upload string. |
    | `part` | NCES IPEDS survey section/part code (e.g., 'A', 'B'). |
    | `term_code` | Authoritative 5-character academic term key (YYYY1=Spring, YYYY2=Summer, YYYY3=Fall). |
    | `line_code` | NCES IPEDS survey form line number (e.g., '01', '08', '15'). |
    | `var_value` | Formatted numeric or categorical value in IPEDS DCS key-value upload. |
    | `invocation_id` | Unique dbt run invocation UUID linking materialized rows to target/run_results.json provenance. |

??? info "Column Dictionary: `mart_ipeds_hr_summary` (10 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key. |
    | `primary_college_code` | Home academic college code. |
    | `ipeds_hr_category` | IPEDS HR primary occupational category (INSTRUCTION, RESEARCH, PUBLIC_SERVICE). |
    | `rank_code` | Faculty academic rank (PROF, ASSOC, ASST, INST). |
    | `tenure_status_code` | Faculty tenure status (TEN, TT, NTT). |
    | `is_adjunct` | Boolean indicator for contingent/adjunct appointment. |
    | `appointed_fte` | Sum of faculty appointment FTE allocations. |
    | `faculty_n_suppressed` | FERPA/HR n < 10 suppressed faculty headcount. |
    | `suppression_status` | Small-cell masking status. |
    | `avg_salary_9mo_equated_suppressed` | Mean IPEDS 9-month equated salary in USD, suppressed when faculty_n < 10. |

??? info "Column Dictionary: `mart_ipeds_finance_summary` (6 columns)"

    | Column | Description |
    | :--- | :--- |
    | `fiscal_year` | July-June institutional fiscal year integer. |
    | `campus_code` | Campus code attributing the GL balance. |
    | `fund_type_code` | GL fund restriction type (UNRESTRICTED_OP, RESTRICTED_ENDOW, FEDERAL_SPONSORED, STATE_APPROPRIATED, AUXILIARY). |
    | `ipeds_functional_class` | IPEDS Finance functional revenue or expense classification. |
    | `is_revenue` | Boolean flag distinguishing revenue lines from functional expense lines. |
    | `total_amount_usd` | Aggregated IPEDS Finance GL dollar amount. |

??? info "Column Dictionary: `mart_ipeds_finance_quarterly` (13 columns)"

    | Column | Description |
    | :--- | :--- |
    | `fiscal_year` | Institutional fiscal year integer. |
    | `fiscal_year_label` | Human-readable fiscal year label (e.g., 'FY26'). |
    | `fiscal_quarter` | Institutional fiscal quarter integer (1..4). |
    | `fiscal_quarter_label` | Human-readable fiscal quarter label (e.g., 'FY26-Q1'). |
    | `calendar_quarter_label` | Human-readable calendar quarter label. |
    | `planning_cycle_code` | Institutional planning cycle code. |
    | `term_code` | Associated academic term code. |
    | `term_phase_code` | Calendar phase when GL entry posted. |
    | `campus_code` | Campus code attributing the GL balance. |
    | `fund_type_code` | GL fund restriction type. |
    | `ipeds_functional_class` | IPEDS Finance functional revenue or expense classification. |
    | `is_revenue` | Boolean flag distinguishing revenue lines from expense lines. |
    | `total_amount_usd` | Aggregated quarterly GL dollar amount. |

??? info "Column Dictionary: `mart_ipeds_ic_institutional` (13 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer. |
    | `unitid` | Federal NCES IPEDS 6-digit Unit ID. |
    | `campus_n` | Count of active institutional campuses. |
    | `online_campus_n` | Count of active online-only campus entities. |
    | `ug_in_state_tuition_annual_usd` | Published annual undergraduate in-state tuition rate (two major terms). |
    | `ug_mandatory_fees_annual_usd` | Published annual undergraduate mandatory fees (two major terms). |
    | `ug_out_state_tuition_annual_usd` | Published annual undergraduate out-of-state tuition rate (two major terms). |
    | `gr_in_state_tuition_annual_usd` | Published annual graduate in-state tuition rate (two major terms). |
    | `gr_out_state_tuition_annual_usd` | Published annual graduate out-of-state tuition rate (two major terms). |
    | `published_room_annual_usd` | Published annual on-campus residence hall room charge (two major terms). |
    | `published_board_annual_usd` | Published annual standard campus meal plan board charge. |
    | `published_room_and_board_annual_usd` | Published annual on-campus standard room and meal plan charge. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_adm_admissions` (14 columns)"

    | Column | Description |
    | :--- | :--- |
    | `admit_term_code` | Admissions entry term code (YYYY1/2/3). |
    | `sex_code` | IPEDS binary sex code ('M' or 'F'). |
    | `applicants_n` | Count of FTFT undergraduate applicants. |
    | `admitted_n` | Count of FTFT undergraduate admitted applicants. |
    | `enrolled_n` | Count of FTFT undergraduate matriculated students. |
    | `sat_submitted_n` | Count of enrolled FTFT students submitting SAT scores considered in admission. |
    | `act_submitted_n` | Count of enrolled FTFT students submitting ACT scores considered in admission. |
    | `sat_total_25th` | 25th percentile SAT superscore total. |
    | `sat_total_50th` | 50th percentile SAT superscore total. |
    | `sat_total_75th` | 75th percentile SAT superscore total. |
    | `act_composite_25th` | 25th percentile ACT single-sitting composite score. |
    | `act_composite_50th` | 50th percentile ACT single-sitting composite score. |
    | `act_composite_75th` | 75th percentile ACT single-sitting composite score. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_completions_c` (10 columns)"

    | Column | Description |
    | :--- | :--- |
    | `award_year` | July-June academic year of degree conferral. |
    | `cip_code_6` | Six-digit NCES CIP code. |
    | `ipeds_award_level_code` | IPEDS award level code ('5'=Bachelor's, '7'=Master's, '17'=Doctor's Research/Scholarship, '18'=Doctor's Professional Practice). |
    | `ipeds_major_num` | IPEDS major sequence (1=Primary award, 2=Second major). |
    | `ipeds_race_ethnicity_code` | Derived NCES 1-9 race/ethnicity code. |
    | `sex_code` | IPEDS binary sex code. |
    | `is_distance_ed_program` | Boolean indicator that degree was conferred via an online/distance campus. |
    | `awards_n_suppressed` | FERPA n < 10 suppressed count of degrees/certificates conferred. |
    | `suppression_status` | Small-cell masking status. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_e12_instructional` (10 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer. |
    | `ipeds_student_level` | IPEDS E12 level grouping ('UG' or 'GR'). |
    | `full_time_part_time` | IPEDS full-time vs. part-time attendance status ('FT' or 'PT'). |
    | `ipeds_race_ethnicity_code` | Derived NCES 1-9 race/ethnicity code. |
    | `sex_code` | IPEDS binary sex code. |
    | `level_total_annual_credit_hours` | Total annual FTE-eligible Student Credit Hours (excluding Audit) at the student level. |
    | `level_ipeds_e12_fte` | IPEDS 12-Month Instructional Activity FTE (annual credit hours / 30 UG or / 24 GR). |
    | `headcount_12mo_suppressed` | FERPA n < 10 suppressed 12-month unduplicated student headcount. |
    | `suppression_status` | Small-cell masking status. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_ef_comprehensive` (8 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Fall census term code (YYYY3). |
    | `ef_part` | IPEDS Fall Enrollment section code (PART_A_RACE_SEX, PART_B_AGE, PART_C_RESIDENCE, PART_G_DISTANCE_ED). |
    | `ef_segment` | IPEDS EF enrollment segment (UG_DEGREE_SEEKING, UG_NON_DEGREE, UG_FIRST_TIME, GR). |
    | `full_time_part_time` | Full-time or part-time enrollment status ('FT' or 'PT'). |
    | `demographic_slice` | Segment-specific demographic key (race/sex, age band, residence state, or distance education status). |
    | `headcount_n_suppressed` | FERPA n < 10 suppressed Fall census headcount. |
    | `suppression_status` | Small-cell masking status. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_gr_om_outcomes` (16 columns)"

    | Column | Description |
    | :--- | :--- |
    | `cohort_term_code` | Initial Fall cohort entry term code. |
    | `cohort_academic_year` | Four-digit academic year of cohort entry. |
    | `om_cohort_group` | IPEDS Outcome Measures cohort group (FT_FIRST_TIME, PT_FIRST_TIME, NON_FIRST_TIME). |
    | `is_entry_pell_eligible` | Cohort-entry Pell Grant recipient status. |
    | `cohort_n_suppressed` | FERPA n < 10 suppressed entering cohort count. |
    | `awarded_4yr_100_n_suppressed` | FERPA n < 10 suppressed 4-year (100% time) completions. |
    | `awarded_6yr_150_n_suppressed` | FERPA n < 10 suppressed 6-year (150% time) completions. |
    | `awarded_8yr_200_n_suppressed` | FERPA n < 10 suppressed 8-year (200% time) completions. |
    | `still_enrolled_inst_n_suppressed` | FERPA n < 10 suppressed count of non-completers still enrolled at this institution. |
    | `external_award_n_suppressed` | FERPA n < 10 suppressed count of non-completers earning an award at a subsequent institution via NSC. |
    | `external_transfer_n_suppressed` | FERPA n < 10 suppressed count of non-completers transferring to a subsequent institution via NSC. |
    | `suppression_status` | Small-cell masking status. |
    | `grad_rate_100_pct` | 4-year (100% normal time) graduation rate percentage; NULL when suppressed. |
    | `grad_rate_150_pct` | 6-year (150% normal time) graduation rate percentage; NULL when suppressed. |
    | `grad_rate_200_pct` | 8-year (200% normal time) graduation rate percentage; NULL when suppressed. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_sfa_financial_aid` (12 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer. |
    | `sfa_cohort_group` | IPEDS SFA cohort group ('GROUP_2_FTFT' vs 'GROUP_1_ALL_UG'). |
    | `sfa_income_sai_band` | SFA family income / SAI tier ('INCOME_0_30K_SAI_LE_0', 'INCOME_30_48K', 'INCOME_48_75K', 'INCOME_75_110K', 'INCOME_GT_110K', 'NO_FAFSA'). |
    | `student_n_suppressed` | FERPA n < 10 suppressed student headcount in the SFA cell. |
    | `grant_recipients_n_suppressed` | FERPA n < 10 suppressed count of students receiving any grant/scholarship aid. |
    | `pell_recipients_n_suppressed` | FERPA n < 10 suppressed count of Pell Grant recipients. |
    | `loan_recipients_n_suppressed` | FERPA n < 10 suppressed count of federal student loan recipients. |
    | `suppression_status` | Small-cell masking status. |
    | `avg_grant_aid_usd_suppressed` | Mean total grant/scholarship aid per recipient (NULL when suppressed). |
    | `avg_pell_aid_usd_suppressed` | Mean Pell Grant award per recipient (NULL when suppressed). |
    | `avg_net_price_title_iv_usd_suppressed` | Mean Title IV net price (COA minus total grant aid; NULL when suppressed). |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_ipeds_dcs_key_value_upload` (9 columns)"

    | Column | Description |
    | :--- | :--- |
    | `unitid` | Federal NCES IPEDS 6-digit Unit ID. |
    | `survsect` | NCES IPEDS DCS survey section code (IC, ADM, C, E12, EF1, HR, F1A). |
    | `part` | NCES IPEDS survey section/part code. |
    | `reporting_period` | Reporting term or academic/fiscal year string for the IPEDS survey cell. |
    | `line_code` | NCES IPEDS survey form line or cell identifier. |
    | `ipeds_var_name` | Official NCES IPEDS DCS upload variable name. |
    | `var_value` | Formatted numeric or categorical value in IPEDS DCS key-value upload. |
    | `kv_record` | Pipe-delimited NCES IPEDS Data Collection System (DCS) fixed upload string. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_cgs_graduate_survey` (14 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Fall reporting term code (YYYY3). |
    | `cgs_broad_field_code` | CGS broad field classification (ENG_MATH_CS, BIO_LIFE_SCI, SOCIAL_BEHAV, HEALTH_SCI, BUSINESS, EDUCATION, ARTS_HUMANITIES). |
    | `cgs_degree_tier` | CGS degree tier ('DOCTORAL' vs 'MASTERS_CERT'). |
    | `enrollment_load_code` | Full-time or part-time enrollment status ('FT' or 'PT'). |
    | `citizenship_group` | Citizenship reporting group ('INTL_NRA' vs 'US_PR'). |
    | `ipeds_race_ethnicity_code` | Derived NCES 1-9 race/ethnicity code. |
    | `sex_code` | IPEDS binary sex code. |
    | `apps_n_suppressed` | FERPA n < 10 suppressed graduate applications count. |
    | `admits_n_suppressed` | FERPA n < 10 suppressed graduate admissions offers count. |
    | `first_time_enrolled_n_suppressed` | FERPA n < 10 suppressed first-time graduate enrollment count. |
    | `total_enrolled_n_suppressed` | FERPA n < 10 suppressed total graduate enrollment count. |
    | `degrees_conferred_n_suppressed` | FERPA n < 10 suppressed graduate degrees conferred count. |
    | `suppression_status` | Small-cell masking status. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_nsf_sed_summary` (11 columns)"

    | Column | Description |
    | :--- | :--- |
    | `award_academic_year` | Academic year of doctoral degree conferral. |
    | `cip_code_6` | Six-digit NCES CIP code. |
    | `primary_field_title` | Doctoral primary field title. |
    | `primary_support_source` | Primary doctoral funding source. |
    | `citizenship_group` | Citizenship reporting group ('INTL_NRA' vs 'US_PR'). |
    | `median_time_to_degree_years` | Mean/median elapsed years from doctoral entry to degree conferral. |
    | `doctorates_n_suppressed` | FERPA n < 10 suppressed research doctorate count. |
    | `definite_commitment_n_suppressed` | FERPA n < 10 suppressed count with definite postgraduation commitment. |
    | `suppression_status` | Small-cell masking status. |
    | `definite_commitment_pct` | Share of doctorates with definite postgraduation commitments (NULL when suppressed). |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_usnews_ranking_extract` (23 columns)"

    | Column | Description |
    | :--- | :--- |
    | `reporting_term_code` | Fall reporting term code (YYYY3). |
    | `total_ug_headcount` | CDS Section B total undergraduate degree-seeking headcount. |
    | `cds_ug_fte_onethird` | CDS Section B undergraduate FTE using the 1/3 part-time rule. |
    | `admit_rate_pct` | CDS C1 admissions selectivity rate percentage. |
    | `yield_rate_pct` | CDS C1 admissions yield rate percentage. |
    | `cds_sat_25th` | 25th percentile SAT superscore. |
    | `cds_sat_75th` | 75th percentile SAT superscore. |
    | `cds_act_25th` | 25th percentile ACT composite score. |
    | `cds_act_75th` | 75th percentile ACT composite score. |
    | `total_lecture_sections` | Count of cross-list deduplicated primary lecture sections. |
    | `class_size_under_20_pct` | Share of lecture sections enrolling fewer than 20 students. |
    | `class_size_20_to_29_pct` | Share of lecture sections enrolling 20 to 29 students. |
    | `class_size_30_to_39_pct` | Share of lecture sections enrolling 30 to 39 students. |
    | `class_size_40_to_49_pct` | Share of lecture sections enrolling 40 to 49 students. |
    | `class_size_50_to_99_pct` | Share of lecture sections enrolling 50 to 99 students. |
    | `class_size_100_plus_pct` | Share of lecture sections enrolling 100 or more students. |
    | `pct_faculty_full_time` | Percentage of instructional faculty holding full-time appointments. |
    | `pct_faculty_terminal_degree` | Percentage of instructional faculty holding a terminal degree. |
    | `pct_ftft_top_10_pct_hs` | Share of entering FTFT students ranked in the top 10% of their high school class. |
    | `pct_ftft_top_25_pct_hs` | Share of entering FTFT students ranked in the top 25% of their high school class. |
    | `alumni_giving_rate_avg_pct` | Two-year trailing average alumni donor participation rate percentage. |
    | `student_faculty_ratio_cds` | CDS Section I-2 student-to-faculty FTE ratio. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_cupahr_faculty_survey` (12 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer. |
    | `primary_college_code` | Home academic college code. |
    | `primary_dept_code` | Home academic department code. |
    | `rank_code` | Faculty academic rank (PROF, ASSOC, ASST, INST). |
    | `tenure_status_code` | Faculty tenure status (TEN, TT, NTT). |
    | `is_adjunct` | Boolean indicator for adjunct/contingent appointment. |
    | `appointed_fte` | Sum of faculty HR appointment FTE allocations. |
    | `faculty_n_suppressed` | FERPA/HR n < 10 suppressed faculty headcount. |
    | `suppression_status` | Small-cell masking status. |
    | `mean_salary_9mo_equated_suppressed` | Mean 9-month equated faculty salary in USD (NULL when suppressed). |
    | `median_salary_9mo_equated_suppressed` | Median 9-month equated faculty salary in USD (NULL when suppressed). |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_delaware_cost_study` (11 columns)"

    | Column | Description |
    | :--- | :--- |
    | `academic_year` | Four-digit academic year integer. |
    | `college_code` | Academic college code. |
    | `dept_code` | Academic department code. |
    | `cip_code_4` | Four-digit CIP discipline prefix. |
    | `course_level_code` | Course level grouping (LD, UD, GR). |
    | `sch_delivered` | Total primary-component census Student Credit Hours delivered. |
    | `faculty_fte` | Departmental instructional faculty FTE. |
    | `direct_faculty_salary_usd` | Direct annual instructional faculty salary expense in USD. |
    | `sch_per_faculty_fte` | Student Credit Hours delivered per instructional faculty FTE. |
    | `direct_instructional_cost_per_sch` | Direct instructional faculty salary cost per Student Credit Hour delivered. |
    | `invocation_id` | Unique dbt run invocation UUID. |

??? info "Column Dictionary: `mart_sam_outcomes` (12 columns)"

    | Column | Description |
    | :--- | :--- |
    | `cohort_term_code` | Initial cohort entry term code. |
    | `cohort_academic_year` | Four-digit academic year of cohort entry. |
    | `cohort_admit_type_code` | Cohort entry admit type ('FTFT' or 'TRNS'). |
    | `cohort_n_suppressed` | FERPA n < 10 suppressed cohort headcount. |
    | `graduated_this_inst_n_suppressed` | FERPA n < 10 suppressed count graduating from this institution within 6 years. |
    | `graduated_elsewhere_n_suppressed` | FERPA n < 10 suppressed count transferring and graduating at another institution via NSC. |
    | `still_enrolled_any_inst_n_suppressed` | FERPA n < 10 suppressed count still enrolled at this or another institution. |
    | `suppression_status` | Small-cell masking status. |
    | `graduated_this_institution_pct` | Percentage of cohort graduating from this institution (NULL when suppressed). |
    | `graduated_elsewhere_pct` | Percentage of cohort graduating from a subsequent institution (NULL when suppressed). |
    | `still_enrolled_this_or_other_pct` | Percentage of cohort still enrolled at any institution (NULL when suppressed). |
    | `invocation_id` | Unique dbt run invocation UUID. |

## Gold Marts — Common Data Set (CDS)

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `mart_cds_enrollment_admissions` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` |  |
| `mart_cds_full_extract` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Unified Common Data Set (CDS) extract covering Sections B (Enrollment), C (Admissions & Scores), F (Housing), G (Expe... |

??? info "Column Dictionary: `mart_cds_enrollment_admissions` (25 columns)"

    | Column | Description |
    | :--- | :--- |
    | `reporting_term_code` | Reporting Fall term code (YYYY3) for Common Data Set Sections B & C. |
    | `total_ug_headcount` | CDS Section B total undergraduate degree-seeking headcount. |
    | `full_time_ug_headcount` | CDS Section B count of full-time degree-seeking undergraduates. |
    | `part_time_ug_headcount` | CDS Section B count of part-time degree-seeking undergraduates. |
    | `cds_c1_applicants` | Common Data Set Section C1 count of complete first-time, degree-seeking applicants. |
    | `cds_c1_admitted` | Common Data Set Section C1 count of first-time, degree-seeking applicants offered admission. |
    | `cds_c1_enrolled` | Common Data Set Section C1 count of admitted applicants who matriculated. |
    | `summer_melt_count` | Confirmed FTFT applicants who did not matriculate by census. |
    | `summer_melt_rate_pct` | Percentage of confirmed FTFT applicants who melted before census. |
    | `term_census_date` | Official UG 10th-day census date from dim_institutional_calendar. |
    | `mean_admit_to_census_days` | Mean elapsed days from admission offer to official census date. |
    | `admit_rate_pct` | CDS Section C admissions selectivity percentage: (cds_c1_admitted / cds_c1_applicants) * 100. |
    | `yield_rate_pct` | CDS Section C admissions yield percentage: (cds_c1_enrolled / cds_c1_admitted) * 100. |
    | `invocation_id` | Unique dbt run invocation UUID linking materialized rows to target/run_results.json provenance. |
    | `cds_ug_fte_onethird` | CDS Section B undergraduate FTE using the standard 1/3 part-time rule. |
    | `cds_sat_25th` | CDS Section C9 25th percentile SAT superscore across applicants with scores considered in decision. |
    | `cds_sat_50th` | CDS Section C9 50th percentile SAT superscore across applicants with scores considered in decision. |
    | `cds_sat_75th` | CDS Section C9 75th percentile SAT superscore across applicants with scores considered in decision. |
    | `cds_act_25th` | CDS Section C9 25th percentile ACT single-sitting composite across applicants with scores considered. |
    | `cds_act_50th` | CDS Section C9 50th percentile ACT single-sitting composite across applicants with scores considered. |
    | `cds_act_75th` | CDS Section C9 75th percentile ACT single-sitting composite across applicants with scores considered. |
    | `cds_pct_submitting_sat` | CDS Section C9 share of enrolled FTFT students whose SAT scores were considered. |
    | `cds_pct_submitting_act` | CDS Section C9 share of enrolled FTFT students whose ACT scores were considered. |
    | `cds_pct_ftft_living_on_campus` | CDS Section F1 share of degree-seeking FTFT undergraduates living in campus housing. |
    | `cds_pct_ug_living_on_campus` | CDS Section F1 share of all degree-seeking undergraduates living in campus housing. |

??? info "Column Dictionary: `mart_cds_full_extract` (31 columns)"

    | Column | Description |
    | :--- | :--- |
    | `reporting_term_code` | Reporting Fall term code (YYYY3). |
    | `academic_year` | Four-digit academic year integer. |
    | `cds_b1_ug_headcount` | CDS B1 total undergraduate degree-seeking headcount. |
    | `cds_b1_ug_ft_headcount` | CDS B1 full-time undergraduate headcount. |
    | `cds_b1_ug_pt_headcount` | CDS B1 part-time undergraduate headcount. |
    | `cds_b1_ug_fte` | CDS B1 undergraduate FTE using the 1/3 part-time rule. |
    | `cds_c1_applicants` | CDS C1 first-time degree-seeking applicants. |
    | `cds_c1_admitted` | CDS C1 first-time degree-seeking admitted applicants. |
    | `cds_c1_enrolled` | CDS C1 first-time degree-seeking enrolled freshmen. |
    | `cds_c1_admit_rate_pct` | CDS C1 selectivity rate percentage. |
    | `cds_c1_yield_rate_pct` | CDS C1 enrollment yield percentage. |
    | `cds_c9_sat_25th` | CDS C9 25th percentile SAT superscore. |
    | `cds_c9_sat_75th` | CDS C9 75th percentile SAT superscore. |
    | `cds_c9_act_25th` | CDS C9 25th percentile ACT composite. |
    | `cds_c9_act_75th` | CDS C9 75th percentile ACT composite. |
    | `cds_f1_pct_ftft_housed` | CDS F1 share of FTFT students living on campus. |
    | `cds_f1_pct_ug_housed` | CDS F1 share of all degree-seeking undergraduates living on campus. |
    | `cds_g1_in_state_tuition` | CDS G1 published annual in-state undergraduate tuition. |
    | `cds_g1_out_state_tuition` | CDS G1 published annual out-of-state undergraduate tuition. |
    | `cds_g1_required_fees` | CDS G1 published annual undergraduate mandatory fees. |
    | `cds_g1_room_and_board` | CDS G1 published annual room and board charge. |
    | `cds_h1_institutional_aid_usd` | CDS H1 total institutional scholarship and grant aid. |
    | `cds_h2_avg_discount_rate_pct` | CDS H2 average institutional discount rate percentage. |
    | `cds_i1_pct_faculty_full_time` | CDS I1 percentage of instructional faculty who are full-time. |
    | `cds_i1_pct_faculty_terminal_degree` | CDS I1 percentage of instructional faculty holding terminal degrees. |
    | `cds_i2_student_faculty_ratio` | CDS I2 student-to-faculty FTE ratio. |
    | `cds_i3_class_size_under_20_pct` | CDS I3 percentage of lecture sections with under 20 students. |
    | `cds_i3_class_size_20_to_29_pct` | CDS I3 percentage of lecture sections with 20 to 29 students. |
    | `cds_i3_class_size_50_to_99_pct` | CDS I3 percentage of lecture sections with 50 to 99 students. |
    | `cds_i3_class_size_100_plus_pct` | CDS I3 percentage of lecture sections with 100 or more students. |
    | `invocation_id` | Unique dbt run invocation UUID. |

## Semantic Layer (Certified BI & EduAI)

| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `sem_enrollment_kpis` | `L1_Public` | `T2_Deidentified_Suppressed` | **Allowed** | `IR_Director` | Certified semantic view enforcing snapshot_type = 'census' and separating headcount_by_student_campus from sch_by_cla... |
| `sem_column_governance` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `CISO_Security` | Certified semantic view exposing column sensitivity, FERPA tiers, and PII/RHI/PHI/TitleIV flags for analyst QA high-w... |
| `sem_institutional_calendar` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | Certified semantic view exposing the integrated institutional planning calendar ('UG' term dates + 'ALL' future plann... |
| `sem_data_refresh_calendar` | `L1_Public` | `T1_Non_FERPA` | **Allowed** | `IR_Director` | Certified semantic view exposing the Data Refresh & Planned Downtime Calendar joined with dim_institutional_calendar ... |

??? info "Column Dictionary: `sem_enrollment_kpis` (7 columns)"

    | Column | Description |
    | :--- | :--- |
    | `term_code` | Authoritative 5-character academic term key (YYYY1=Spring, YYYY2=Summer, YYYY3=Fall). |
    | `snapshot_type` | Immutable term snapshot milestone ('census', 'midterm', or 'eot'). |
    | `student_campus_code` | Student home/degree-granting campus code (drives headcount_by_student_campus). |
    | `snapshot_version` | Integer version of the snapshot (1 = initial official freeze; >1 = dual-control restatement). |
    | `is_official_filing` | Boolean flag designating the authoritative snapshot_version used for external statutory filings. |
    | `headcount_by_student_campus` | Unduplicated student headcount attributed to student_campus_code (sums cleanly across campuses). |
    | `sch_by_class_campus` | Student Credit Hours (SCH) attributed to class_campus_code (instructional delivery workload). |

??? info "Column Dictionary: `sem_column_governance` (14 columns)"

    | Column | Description |
    | :--- | :--- |
    | `table_schema` | Target database or dbt schema name. |
    | `table_name` | Target table, view, or dbt model name. |
    | `column_name` | Normalized lowercase column name. |
    | `sensitivity_level` | Operational Sensitivity classification (L1_Public .. L4_Restricted). |
    | `sensitivity_rank` | Numeric operational sensitivity rank (1..4) for MAX() rollups. |
    | `ferpa_tier` | Statutory 34 CFR Part 99 FERPA tier (T1_Non_FERPA .. T4_FERPA_Record). |
    | `ferpa_rank` | Numeric FERPA rank (1..4) for MAX() rollups. |
    | `is_pii` | Boolean PII flag. |
    | `is_rhi` | Boolean Restricted Health Information (RHI) flag. |
    | `is_phi` | Boolean HIPAA Protected Health Information (PHI) flag. |
    | `is_ferpa_record` | Boolean non-directory FERPA record flag. |
    | `is_title_iv` | Boolean Title IV / FAFSA financial aid flag. |
    | `domain_owner` | Canonical Domain Steward team owning the model. |
    | `synced_at_utc` | UTC synchronization timestamp. |

??? info "Column Dictionary: `sem_institutional_calendar` (49 columns)"

    | Column | Description |
    | :--- | :--- |
    | `calendar_date` | Calendar date (YYYY-MM-DD). |
    | `career_code` | Academic career ('UG' for term-anchored dates, 'ALL' for future planning horizon dates). |
    | `term_code` | Authoritative academic term key (NULL on future un-termed horizon dates). |
    | `term_season_name` | Semantic academic term season (FALL, WINTER, SPRING, SUMMER). |
    | `calendar_system` | Institutional academic calendar system (SEMESTER, QUARTER, TRIMESTER). |
    | `academic_year` | Four-digit academic year integer. |
    | `academic_year_label` | Human-readable academic year label. |
    | `aid_year` | Federal Title IV aid year integer. |
    | `aid_year_label` | Human-readable Title IV aid year label. |
    | `calendar_year` | Four-digit Gregorian calendar year. |
    | `calendar_quarter` | Gregorian calendar quarter (1..4). |
    | `calendar_quarter_label` | Human-readable calendar quarter label. |
    | `fiscal_year` | Institutional fiscal year integer. |
    | `fiscal_year_label` | Human-readable fiscal year label. |
    | `fiscal_quarter` | Institutional fiscal quarter (1..4). |
    | `fiscal_quarter_label` | Human-readable fiscal quarter label. |
    | `planning_cycle_code` | Institutional planning cycle code. |
    | `term_phase_code` | Operational calendar phase. |
    | `term_pct_elapsed` | Percentage of term duration elapsed (0.00..100.00). |
    | `days_from_census` | Signed days relative to census_date. |
    | `is_add_drop_window` | True through the term add/drop deadline. |
    | `tuition_refund_tier` | Bursar tuition refund schedule tier derived dynamically from FIN_TUITION_REFUND_* seed rules. |
    | `is_census_day` | Boolean census milestone indicator. |
    | `is_midterm_day` | Boolean midterm milestone indicator. |
    | `is_withdrawal_deadline` | True on the seed-configured course withdrawal deadline (ACAD_WITHDRAWAL_WINDOW end_date). |
    | `is_r2t4_60pct_day` | True on the Federal Title IV 60% earned-aid milestone (34 CFR § 668.22). |
    | `is_eot_day` | Boolean EOT milestone indicator. |
    | `is_summer_fy_crossover` | True for Summer terms spanning two institutional fiscal years. |
    | `is_leap_year` | Boolean Gregorian leap-year indicator. |
    | `is_weekend` | Boolean weekend indicator. |
    | `is_campus_break_or_closure` | Boolean campus break or closure indicator. |
    | `is_instructional_day` | Boolean active instructional day indicator. |
    | `has_academic_milestone` | True when an academic milestone overlaps calendar_date. |
    | `academic_milestone_names` | Overlapping academic milestone names. |
    | `break_closure_names` | Overlapping campus break/closure names. |
    | `has_budget_board_event` | True when a budget or Board event overlaps calendar_date. |
    | `budget_board_events` | Overlapping budget & Board event names. |
    | `has_strategy_accred_event` | True when a strategic or accreditation checkpoint overlaps calendar_date. |
    | `strategy_accred_events` | Overlapping strategic & accreditation checkpoint names. |
    | `has_statutory_filing_window` | True when a statutory filing window overlaps calendar_date. |
    | `statutory_filing_windows` | Overlapping statutory filing window names. |
    | `has_survey_admin_window` | True when an IRB survey administration window is active. |
    | `survey_admin_instruments` | Active survey instrument codes. |
    | `has_survey_cooldown_window` | True when a 30-day survey cooldown blackout is active. |
    | `survey_cooldown_instruments` | Survey instrument codes in 30-day cooldown. |
    | `active_planning_event_count` | Count of distinct active planning events. |
    | `active_planning_events_summary` | Human-readable summary of all active overlapping planning events. |
    | `is_today` | True when calendar_date equals CURRENT_DATE. |
    | `is_current_calendar_quarter` | True when calendar_date falls in CURRENT_DATE's calendar quarter. |

??? info "Column Dictionary: `sem_data_refresh_calendar` (45 columns)"

    | Column | Description |
    | :--- | :--- |
    | `calendar_date` | Calendar date (YYYY-MM-DD). |
    | `term_code` | Authoritative academic term key. |
    | `term_season_name` | Semantic academic term season. |
    | `calendar_year` | Four-digit Gregorian calendar year. |
    | `calendar_quarter` | Gregorian calendar quarter (1..4). |
    | `calendar_quarter_label` | Calendar quarter label. |
    | `fiscal_year` | Institutional fiscal year integer. |
    | `fiscal_year_label` | Institutional fiscal year label. |
    | `fiscal_quarter` | Institutional fiscal quarter (1..4). |
    | `fiscal_quarter_label` | Institutional fiscal quarter label. |
    | `planning_cycle_code` | Institutional planning cycle code. |
    | `data_element_id` | Canonical data element or planned shutdown identifier. |
    | `window_kind` | Window type ('DATA_REFRESH' or 'PLANNED_SHUTDOWN'). |
    | `data_domain` | OpenMetadata data domain. |
    | `source_system` | Upstream source or operational service. |
    | `target_schema` | Target DuckDB/lakehouse schema. |
    | `target_asset_name` | Target dbt model or Dagster asset name. |
    | `medallion_layer` | Medallion or operational layer. |
    | `sensitivity_level` | Highest sensitivity level processed by the element. |
    | `owner_steward` | Owning Domain Steward team. |
    | `visible_roles` | Visibility scope for ops/analytics views. |
    | `dagster_job_name` | Associated Dagster job, sensor, or ops command. |
    | `refresh_cadence` | Execution cadence. |
    | `scheduled_time_local` | Local scheduled start time (HH:MM). |
    | `expected_ready_time_local` | Expected ready time (HH:MM). |
    | `expected_downtime_minutes` | Expected downtime duration in minutes. |
    | `timezone_name` | Authoritative IANA timezone (EDUOSS_TIMEZONE). |
    | `sla_max_latency_hours` | Maximum acceptable freshness latency in hours. |
    | `peak_blackout_windows` | ERP peak blackout ranges. |
    | `holiday_deferral_policy` | Campus break handling policy. |
    | `is_campus_break_or_closure` | True on campus breaks or holiday closures. |
    | `is_add_drop_window` | True during term add/drop window. |
    | `days_from_census` | Signed days relative to term census_date. |
    | `is_census_day` | True on term census date. |
    | `is_eot_day` | True on term end-of-term date. |
    | `has_statutory_filing_window` | True when a statutory filing window overlaps calendar_date. |
    | `statutory_filing_windows` | Overlapping statutory filing window names. |
    | `has_survey_admin_window` | True when an IRB survey administration window is active. |
    | `survey_admin_instruments` | Active IRB survey instruments. |
    | `survey_conflict_count` | Survey calendar/cooldown conflict count for the term. |
    | `is_scheduled_refresh_day` | True when the data element is scheduled to refresh on calendar_date. |
    | `is_planned_shutdown_day` | True when a planned shutdown/quiesce window applies on calendar_date. |
    | `refresh_window_status` | Resolved daily refresh/shutdown status. |
    | `is_today` | True when calendar_date equals CURRENT_DATE. |
    | `is_current_calendar_quarter` | True when calendar_date falls in CURRENT_DATE's calendar quarter. |
