# Phase 1: Dual-Server OLTP / OLAP Architecture, Columnar Storage & DBA

- **Timeline:** Weeks 1–5
- **Phase Milestone:** `phase-1-oltp-olap`
- **Architectural & Operational Rationale:** Running multi-year retention or IPEDS scans directly against a live ERP replica during add/drop week creates lock contention right when students and advisors need sub-second responsiveness. Separating transactional registration writes (OLTP) on Server 1 from columnar Parquet/Iceberg scans and immutable census snapshots (OLAP) on Server 2 gives analysts fast aggregations while database-layer RBAC and Row-Level Security keep student financial and academic records strictly isolated.

---

## Core Technical & Architectural Competencies

- **Row-Oriented OLTP vs. Columnar OLAP:** Row-oriented B-Tree storage excels at high-concurrency point inserts/updates (registration, grade posting), while columnar storage (Parquet, Apache Iceberg) yields 5–10x compression and orders-of-magnitude faster aggregations for multi-year retention and DFW analysis.
- **Snapshot & Time-Travel Architecture:** Immutable point-in-time Term Census Snapshots (10th-day enrollment freeze) using Iceberg snapshots or SCD Type 2 tables so retroactive withdrawals or major changes never corrupt historical IPEDS or state funding reports.
- **Enterprise DBA & Security Controls:** RBAC, PostgreSQL Row-Level Security (RLS), dynamic data masking for SSNs/financial aid, `wal_level=logical` + append-only event capture for non-intrusive CDC, PgBouncer connection pooling, declarative `term_code` partitioning, `pg_stat_statements` observability, and FinOps guardrails.

---

## Simulated Institution Profile (Real-World Sizing Anchor)

All synthetic volumes across Phases 1–7 anchor to a realistic **~18,000 Fall headcount regional/R2 public university** (6 colleges, 45 academic departments, 85 undergraduate/graduate majors, ~3,800–4,200 new students/year across 16 academic terms / 8 years = **120,593 historical person records, 12,000 course sections, and 603,181 registration rows**).

---

## Directory Layout

```text
01-oltp-olap-and-dba/
├── README.md                          # This guide & deliverable checklist
├── docker-compose.yml                 # Server 1 (Postgres 16 + PgBouncer) + Server 2 (MinIO)
├── ADR-001-Dual-Server-Lakehouse.md   # 2-page ADR + FinOps & operational checklist
├── benchmarks.md                      # Workload A (OLTP) & Workload B (OLAP) results
├── sql/
│   ├── init_sis_oltp.sql              # Wide 3NF SIS DDL + CDC ledgers + crosswalks + partitioning
│   └── rls_policies.sql               # RBAC roles & college-level RLS policies
├── scripts/
│   ├── load_synthetic_sis.py          # Faker + psycopg2 COPY bulk loader (--scale ci / full)
│   └── export_and_benchmark.py        # Term-partitioned Parquet export to MinIO + benchmarks
└── tests/
    └── test_rls_isolation.py          # pytest suite proving zero cross-college leakage
```

---

## Deliverables Checklist

- [x] **Dual-Server Docker Stack (`docker-compose.yml`):** Server 1 (`postgres:16-alpine` with `wal_level=logical`, `pg_stat_statements`, registration-burst autovacuum tuning, auto-loading `sql/init_sis_oltp.sql`, and **PgBouncer** transaction pooling on `:6432`) and Server 2 (`cgr.dev/chainguard/minio:latest` S3 object store on `:9000`/`:9001` with `lakehouse-bronze`/`silver`/`gold` buckets initialized via `make minio-init`) on a shared Docker bridge network using `--profile phase1`.
- [x] **Wide 3NF Transactional SIS Schema, Audit Ledger & Crosswalks (`sql/init_sis_oltp.sql`):** Implemented the core ERP tables (including a multi-campus **career-anchored program–plan stack** and **course-catalog vs. class-section** split), **domain extension/ledger tables** (admissions, completions, faculty, transfer credits, registration/application/aid event ledgers), and seeded reference (`ref_*`) and crosswalk (`xw_*`) tables (`ref_terms`, `ref_term_calendar`, `ref_academic_calendar_vw` daily spine, `ref_campuses`, `ref_tuition_rates`, `xw_program_plan`, `ref_ipeds_race_ethnicity`, `ref_residency_codes`, `ref_reg_status_codes`, `ref_enrollment_status_codes`, `ref_aid_fund_codes`) matching the dbt seed CSVs in `02-elt-and-orchestration/university_analytics/seeds/`. Every mutable table carries automatic PostgreSQL + upstream provenance columns (`created_at`, `created_by`, `updated_at`, `updated_by` via `set_audit_columns()` using `NOW()` and `SESSION_USER`, plus `source_system_code` and `source_user_id` so service-account ETL writes from PowerFAIDS, Slate, Common App, or HR never mask the originating actor) alongside `pgaudit` and `wal_level=logical`. *(Note: These column lists represent a baseline reference schema, and institutional business needs will necessitate additional attributes. String codes — such as `course_number`, `fund_code`, and `program_code`/`plan_code` — use extensible alphanumeric logic for human grouping and auditability, while SQL/dbt always resolves statutory categories via `ref_*`/`xw_*` tables.)*
  1. `sis_person_identity` (32 cols; PK: `person_id`; captures raw Two-Question federal race/ethnicity booleans — `is_hispanic_latino`, `is_race_aian`, `is_race_asian`, `is_race_black`, `is_race_nhpi`, `is_race_white` — rather than a pre-collapsed IPEDS integer, alongside `university_id`, `ssn_hash`, `legal_first_name`, `legal_last_name`, `preferred_name`, `birth_date`, `sex_code`, `citizenship_code`, `visa_type`, `is_first_gen`, `veteran_status_code`, `has_ferpa_directory_opt_out`, `high_school_ceeb`, `hs_gpa`, `sat_composite`, `act_composite`, `merged_into_person_id`, `merged_at`, `merged_by`, plus provenance columns; `ipeds_race_ethnicity_code` is derived in `sis_student_term_record_vw` and dbt Silver, while `admit_term_code`/`admit_type_code` live on `sis_student_career`).
  2. `sis_student_career` (17 cols; PK: `career_id`, UNIQUE `(person_id, career_code, career_seq)`; separates `UG`, `GR`, `PB` [post-bacc], `LAW`, `MED`, `ND` lifecycles with `student_campus_code`, `admit_term_code`, `admit_type_code`, `career_status_code` [`ACTV`, `COMP`, `DISC`, `WDRL`, `LOA`], `completed_term_code`, `cum_gpa`, `cum_earned_credits`, and provenance columns — supporting dual-career students and returning graduates).
  3. `sis_student_term_record` (28 cols; Composite PK: `(person_id, career_id, term_code)`; tracks `student_campus_code` [for unduplicated campus headcount], `student_type_code` [`FTFT`, `TRNS`, `CONT`, `READM`, `DUAL`, `VSTG`], `enrollment_status_code` [`ENRL`, `WDRL`, `CANC`, `LOA`, `DEFR`], `term_withdrawn_at`, `term_withdrawn_by`, `term_withdrawal_reason_code`, `last_attendance_date` [supporting Title IV R2T4 & unofficial withdrawals], `residency_code`, `academic_standing_code`, `enrollment_load_code`, `attempted_credits`, `earned_credits`, `term_gpa`, `cum_gpa`, `is_pell_eligible`, `advisor_id`, generic freeze columns `is_frozen`/`frozen_at`/`frozen_by`, plus provenance columns).
  4. `sis_student_program_plan_stack` (25 cols; PK: `stack_id`, UNIQUE `(person_id, career_id, term_code, program_seq, plan_seq, effdt, effseq)`; long, term-based, effective-dated program–plan stack per career tracking `program_code`, `plan_code`, `subplan_code`, `program_campus_code`, `program_status_code` [`ACTV`, `COMP`, `DISC`, `WDRL`, `LOA`], `action_code`, `action_reason_code`, `is_primary_for_career`, generic freeze columns, and provenance columns; `college_code`, `dept_code`, `degree_code`, and `plan_type_code` are derived from `xw_program_plan` in `sis_student_term_record_vw`).
  5. `sis_course_catalog` (25 cols; PK: `course_id`, UNIQUE `(subject_code, course_number, effective_from_term)`; effective-dated curriculum definition with no campus column; tracks `course_title`, `college_code`, `dept_code`, `course_level_code` [`DEV`, `UG`, `GR`, `PROF`], `cip_code_6`, `credit_hours_min`/`max`, `course_status_code` [`ACTV`, `TOUT` Teach-Out, `INAC`, `EOL` End-of-Life], `is_gateway_course`, `is_gen_ed`, `gen_ed_domain_code`, `is_developmental`, `is_repeatable_for_credit`, plus provenance columns — alphanumeric `course_number` encodes level bands such as `0090`–`0999` developmental, `1000`–`4999` UG, `5000`+ GR).
  6. `sis_class_sections` (27 cols; Composite PK: `(term_code, crn)`; FKs to `sis_course_catalog(course_id)`, `ref_campuses`, and `sis_faculty_appointments(instructor_id, term_code)`; tracks `section_number`, `class_campus_code`, `instructional_method_code`, `component_code` [`LEC`, `LAB`, `REC`, `SEM`, `CLIN`, `INDP`], `is_primary_component`, `session_code` [`FULL`, `8W1`, `8W2`, `INTER`] + session dates, `combined_section_id`, `is_combined_primary`, `class_status_code` [`OPEN`, `CLOS`, `CANC`, `HOLD`], `cancelled_at`, `cancelled_by`, `cancel_reason_code`, `max_enrollment`, `waitlist_capacity`, `instructor_id`, plus provenance columns; `actual_enrollment` is derived in views/OLAP).
  7. `sis_student_registrations` (30 cols; Composite PK: `(person_id, career_id, term_code, crn)`; declaratively partitioned by `term_code` with FK to `sis_student_term_record` and `sis_class_sections`; `career_id` attributes cross-career courses; tracks `reg_status_code`, `reg_status_date`, `credit_hours_billed`, `grade_mode_code`, `midterm_grade`, `final_grade`, `grade_date`, `amended_grade`/`amended_grade_at`/`amended_grade_by`/`amended_grade_reason_code` [`NULL` until a post-EOT grade change occurs, keeping `eot` snapshots immutable], `repeat_status_code`, `enrolled_at`, `dropped_at`, `withdrawn_at`, `last_attendance_date`, generic freeze columns [Registrar Census Lock], plus provenance columns; `effective_final_grade`, `is_grade_amended`, `is_pass_fail`, and `is_dfw` are derived in `sis_student_registrations_vw`/dbt).
  8. `sis_financial_aid_awards` (30 cols; Composite PK: `(person_id, aid_year, fund_code)`; `fund_code` references `ref_aid_fund_codes` using fixed-width 14-char positional strings [`FEDG-PELL-0001`, `STAG-NEED-0001`, `INST-MRIT-0001`, `INST-ENDW-0001`, `FEDL-SUBS-0001`, `WAIV-GRAD-0001`] paired with decoupled hierarchy & GL tags (`parent_fund_group_code`, `gl_fund_type_code` [`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`], `cost_center_code`, `funding_pool_code`) in `sis_financial_aid_awards_vw` rather than duplicating fund attributes; tracks `sai_index`, `cost_of_attendance`, `offered_amount`, `accepted_amount`, `disbursed_amount`, `cancelled_amount`, `offer_date`, `offered_at`/`offered_by`, `accepted_at`/`accepted_by`, `disbursement_date`, `disbursed_at`/`disbursed_by`, `cancelled_at`/`cancelled_by`, `aid_status_code`, `aid_adjustment_reason_code`, generic freeze columns, plus full provenance columns, with `CHECK (accepted_amount <= offered_amount AND disbursed_amount <= accepted_amount)`).
  9. `sis_admissions_applications` (31 cols; Composite PK: `(person_id, admit_term_code, app_seq)`; FKs to `sis_person_identity`, `ref_terms`, and `ref_campuses`; uses **wide cumulative milestone booleans + timestamps** for **`Prospect → Apply → Admit → Confirm → Registered → Matriculate`**: `admit_type_code`, `intended_campus_code`, `intended_career_code`, `intended_program_code`, `intended_plan_code`, `decision_code`, `is_prospect`/`prospected_at`, `is_applied`/`applied_at`, `is_complete`/`completed_at`, `is_admitted`/`admitted_at`, `is_confirmed`/`confirmed_at`, `is_registered`/`registered_at`, `is_matriculated`/`matriculated_at`, `test_score_quintile`, `hs_gpa`, plus provenance columns — melt is derived in `sis_admissions_applications_vw` and dbt; raw Slate/Common App recruitment feeds land in Phase 2 Bronze).
  10. `sis_degree_completions` (19 cols; Composite PK: `(person_id, career_id, award_term_code, degree_seq)`; FKs to `sis_person_identity`, `sis_student_career`, `sis_student_program_plan_stack(stack_id)`, `ref_terms`, and `ref_campuses`; tracks `stack_id`, `award_campus_code`, `program_code`, `plan_code`, `subplan_code`, `ipeds_major_num` [`1`/`2`], `conferral_date`, `honors_code`, `is_primary_award`, plus provenance columns; `degree_code`, `cip_code_6`, and `ipeds_award_level_code` are derived via effective-dated `xw_program_plan` in `sis_degree_completions_vw`, while `stack_id` aligns `COMP` stack status with double-major vs. dual-degree attribution).
  11. `sis_faculty_appointments` (16 cols; Composite PK: `(person_id, term_code)`; FKs to `sis_person_identity`, `ref_terms`, and `ref_campuses`; tracks `appointment_campus_code`, `primary_dept_code`, `primary_college_code`, `rank_code` [e.g., `PROF`, `ASST`], `tenure_status_code` [e.g., `TEN`, `NTT`], `highest_degree_code`, `fte_allocation`, `salary_band`, plus provenance columns — linking `sis_class_sections` to Accreditation Standard 7, CUPA-HR, and Delaware Cost Study per-SCH ratios).
  12. `sis_transfer_credits` (18 cols; PK: `transfer_credit_id`; FKs to `sis_person_identity`, `sis_student_career`, `ref_terms`, and `sis_course_catalog`; tracks `credit_source_type_code` [`TRNS`, `AP`, `IB`, `CLEP`, `MIL`, `PLAR`], `source_institution_ceeb`, `credits_attempted`, `credits_accepted`, and `is_applied_to_degree`, separating transfer/prior-learning credits from institutional earned credits).
  13. `sis_registration_events`, `sis_application_events`, and `sis_financial_aid_events` (append-only CDC & Title IV audit ledgers declaratively partitioned by `RANGE (event_ts)` for clean archival to MinIO Iceberg, capturing `source_system_code`, `actor_user_id`, `db_user`, `event_ts`, and pre/post state deltas alongside PostgreSQL `wal_level=logical`).

### Reference-Joined Views (`sql/init_sis_oltp.sql`)

To support zero-gap querying without denormalizing the 3NF tables, `sql/init_sis_oltp.sql` defines standard `*_vw` views joining every core SIS table to `ref_*` and `xw_*` tables:
- `sis_student_term_record_vw` (joins `sis_student_term_record`, `sis_student_career`, `sis_student_program_plan_stack`, `sis_person_identity`, `ref_campuses`, `ref_terms`, `ref_term_calendar`, `ref_enrollment_status_codes`, `ref_ipeds_race_ethnicity`, `xw_program_plan`, and `ref_residency_codes`)
- `sis_student_registrations_vw` (joins `sis_student_registrations`, `sis_student_career`, `sis_class_sections`, `sis_course_catalog`, `sis_faculty_appointments`, `ref_reg_status_codes`, `ref_terms`, and `ref_term_calendar`)
- `sis_degree_completions_vw` (joins `sis_degree_completions`, `sis_student_career`, `sis_student_program_plan_stack`, `ref_campuses`, `xw_program_plan`, and `ref_terms`)
- `sis_financial_aid_awards_vw` (joins `sis_financial_aid_awards`, `sis_person_identity`, and `ref_aid_fund_codes`)
- `sis_admissions_applications_vw` (joins `sis_admissions_applications`, `sis_person_identity`, `ref_campuses`, `ref_terms`, `ref_term_calendar`, and `xw_program_plan`)
- `sis_transfer_credits_vw` (joins `sis_transfer_credits`, `sis_person_identity`, `sis_student_career`, `ref_terms`, and `sis_course_catalog`)

*(Operational boundary: `*_vw` views reflect live mutable OLTP state; statutory and executive reporting must query snapshot-pinned Gold marts in Phase 2/6. Dean RLS in `sql/rls_policies.sql` filters via `sis_student_term_record_vw` / `sis_student_registrations_vw` or `EXISTS` against `xw_program_plan` / `sis_course_catalog`.)*

| Reference / Crosswalk | Sample Internal / SIS Codes | Mapped Statutory & Analytical Attributes |
| :--- | :--- | :--- |
| `ref_term_calendar` / `ref_academic_calendar_vw` | `(term_code, career_code)` / `(calendar_date, career_code)` | Career-specific dates (`UG` vs. `LAW`/`MED`) + gap-free daily spine with `days_from_census` & `term_phase_code` |
| `ref_campuses` | `campus_code` (generic multi-campus) | `campus_name`, `institution_code`, `ipeds_unitid`, `opeid`, `state_campus_code`, main/online flags |
| `xw_program_plan` | `BS-ENG` / `CSCI`, `PB-CERT` / `DATA-PB` | 6-digit CIP (`11.0701`, `30.7001`), IPEDS award level, state program, HEGIS, accreditation, SOC, `offering_status_code` (`ACTV`/`TOUT`/`INAC`/`EOL`) |
| `ref_ipeds_race_ethnicity` | `1`–`9` (NCES standard codes) | IPEDS category label, URM flag, statutory reporting order |
| `ref_residency_codes` | `IN`, `OUT`, `REC`, `INT`, `MIL`, `UNK` | State SLDS 1-char flag (`R`/`N`/`E`/`F`/`M`/`U`), tuition rate tier, PBF eligibility |
| `ref_reg_status_codes` | `RE`, `RW`, `DD`, `WD`, `WF`, `AU` | Enrolled, census-freeze, course withdrawal, and audit (non-credit) flags |
| `ref_enrollment_status_codes` | `ENRL`, `WDRL`, `CANC`, `LOA`, `DEFR` | Term-level enrolled, census-inclusion, and institutional withdrawal flags |
| `ref_aid_fund_codes` | `FEDG-PELL-0001`, `INST-MRIT-0001`, `INST-ENDW-0001` | Fixed-width 14-char positional codes + hierarchy (`parent_fund_group_code`, `gl_fund_type_code`, `cost_center_code`, `funding_pool_code`) |
| `ref_tuition_rates` | `(UG, IN, *, 20183)` | Effective-dated per-credit, flat full-time floor & mandatory fees for Net Tuition Revenue (NTR) |
- [x] **Deterministic Enterprise-Scale Synthetic Data & Event-Timeline Injection (`scripts/load_synthetic_sis.py`):** Python `Faker` + `psycopg2` `COPY` loader with deterministic `seed=42`, supporting `--scale full` (**120,593 persons** including Common App surge, **12,000 class sections**, **603,181 registration rows** across **16 academic terms / 8 years**) and `--scale ci` (~1,000 base students / 10 terms for fast PR CI). Models **Age–Period–Cohort (APC)** and historical regime shifts across 2018–2026 (Pre-COVID, COVID online/test-optional/`PF`/HEERF shock, Post-COVID Common App volume surge with low-intent yield compression, COVID HS `hs_gpa` inflation vs. developmental placement, FAFSA Simplification negative-SAI Pell expansion, and multi-step `ref_tuition_rates`), plus higher-ed edge cases:
  - 2% duplicate student identities (for Silver identity-resolution testing)
  - 6% mid-year major changes
  - Retroactive post-census withdrawals (`withdrawn_at > census_date`)
  - Missing residency codes, audit/non-credit `grade_mode_code`, zero-credit paired labs, and FTFT vs. transfer/dual-enrollment `admit_type_code` values
- [x] **Columnar Storage, Iceberg Hygiene & Workload Benchmarks (`scripts/export_and_benchmark.py` + `benchmarks.md`):** Exported term-partitioned Zstd Parquet files to MinIO `lakehouse-bronze` sorted by `(term_code, college_code)`, documented Iceberg compaction/snapshot-expiration rules, and recorded `EXPLAIN (ANALYZE, BUFFERS)` + PgBouncer latency benchmarks (30.8x speedup on 8-year DFW aggregation; 0 analytical lock blocks on Server 1).
- [x] **RBAC & Row-Level Security (`sql/rls_policies.sql`, `sql/analyst_rbac_roles.sql` & `tests/test_rls_isolation.py`):** Create roles `role_ir_admin`, `role_ir_analyst` (`NOBYPASSRLS`), `role_dean_engineering`, and `role_finaid_analyst`. Enable `security_invoker = true` on `*_vw` views, restrict `role_dean_engineering` to `college_code = 'ENG'` across stack, term-record, class-section, and registration tables, and revoke all privileges on `sis_financial_aid_*`; verified zero cross-college leakage via `pytest` (`make test`).
- [x] **Executive Synthesis (`ADR-001-Dual-Server-Lakehouse.md`):** Accepted ADR comparing the AI-assisted OSS Dual-Server Lakehouse vs. on-prem Banner ODS vs. managed Snowflake, backed by measured benchmarks and FinOps readiness controls.

---

## Reference Foundations & Stakeholder Alignment

- **Foundational Literature:** Stonebraker et al. (2005) *C-Store*; Armbrust et al. (2021) *Lakehouse*; Dageville et al. (2016) *The Snowflake Elastic Data Warehouse*.
- **Stakeholder Value (CIO & Central IT):** Demonstrates ERP isolation, `wal_level=logical` non-intrusive CDC readiness, PostgreSQL RLS enforcement, and FinOps cost governance.
