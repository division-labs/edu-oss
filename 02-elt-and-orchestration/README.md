# Phase 2: CDC / ELT Ingestion, Analytics Engineering (dbt) & Orchestration

- **Tick-Tock Cadence:** Term 2 (`Tock` — Stand-Up Signoff) → Term 3 (`Tick` — Parallel-Run Signoff)
- **Phase Milestone:** `phase-2-elt-dbt-dagster`
- **Architectural & Operational Rationale:** Many campus reporting workflows still rely on fragile overnight stored procedures or manual CSV extracts that silently break whenever an upstream system adds a field or changes a code. Replacing them with version-controlled, tested, term-partitioned pipelines — and using local AI assistants via Ollama (model-agnostic; defaulting to `gemma4:26b`) to draft boilerplate schema tests, SQL linting rules, and REST normalizers — lets a small IR team ship with confidence and focus on interpretation rather than pipeline firefighting.

---

## Core Technical Competencies & Medallion Architecture

- **CDC vs. Incremental API Ingestion:** Logical replication (Debezium) or watermark-based incremental loads (`dlt`) to replicate OLTP SIS changes into the OLAP Bronze layer without impacting registration, alongside semi-structured JSON ingestion from SaaS platforms (Canvas LMS, Slate Admissions CRM).
- **Analytics Engineering & Census Snapshots (dbt Core):** Strict three-layer Medallion SQL architecture (**Bronze → Silver → Gold**), `dbt snapshot` (SCD Type 2) for immutable 10th-day census freezes, and automated data quality gates in GitHub Actions CI/CD.
- **Asset-Based Orchestration:** Dagster Software-Defined Assets partitioned by `term_code`, enabling one-click historical backfills and automated SLA breach alerts.

### Downstream ERP Boundary, Optional Postgres ODS Mirror & R2 Translation (`M0.2.3`)

`edu-oss` sits strictly **downstream** of campus Systems of Record (Server 1 ERPs are never replaced; our local PostgreSQL 16 + `load_synthetic_sis.py` is only a $0 simulator for `SOURCE_MODE=synthetic`). In production (`SOURCE_MODE=campus`), `dlt` lands an institution's upstream vendor tables/API feeds verbatim into `raw_<erp>.*` (either directly to DuckDB/MinIO via `INGESTION_TARGET=lakehouse`, or into an IR-scoped PostgreSQL ODS mirror via `INGESTION_TARGET=postgres_ods` for vendor-outage read continuity and RLS), and **dbt SQL Anti-Corruption adapter views** (`models/adapters/<erp>/`) translate them into the extensible baseline `raw_sis` / `raw_external` staging interface (`models/staging/sources.yml`).

**PostgreSQL ODS Cadence, Source Protection & Change Tracking (`init_postgres_ods.sql`):**
- **Source Protection:** Target a read-only ERP standby replica using sequential pacing (`CAMPUS_SQL_WORKERS=1`, `CAMPUS_SQL_CHUNK_SIZE=10000`) on an overnight batch (`01:00–03:30 AM` before Dagster's `03:30 AM` ELT schedule), with optional Add-Drop/Census-week Tier-1 intra-day deltas automatically skipped during `EDUOSS_PEAK_BLACKOUT_WINDOWS`.
- **Change Tracking:** Keep `raw_<erp>.*` as a single-row-per-key `merge` mirror so dbt ERP adapters stay fanout-free, record pre-census inserts/updates/deletes inside `ods_audit.change_history` via PostgreSQL triggers (zero source ERP load), run weekly PK-only soft-delete reconciliation, and propagate only new `_dlt_load_id` batches into Server 2 DuckDB (`sync_postgres_ods_to_duckdb`).
- **IT vs. IR Purview:** `central_it_dba` owns host, TLS, backups, `pgaudit`, and ERP replica connectivity; `role_ir_ods_owner` owns `raw_<erp>`, `ods_audit`, `ods_conformed`, `dlt` watermarks, and DuckDB promotion; `role_ods_reader` reads strictly `ods_conformed` via PgBouncer + RLS.

| Upstream Campus System | API Coverage? | Standard `dlt` Protocol & Translation Path | No-Seed Production Tier |
| :--- | :--- | :--- | :--- |
| **Ellucian Banner & Colleague** | Yes via **Ellucian Ethos EEDM** *(API-only parity; slower than `oracledb` for 1M+ bulk history)* | `dlt` `rest_api` (**`ethos.py`** — one EEDM adapter covers both ERPs) or `dlt` `sql_database` (`oracledb` / `pymssql`) → `models/adapters/{ethos,banner}/` | **Tier 1** (Core) → **Tier 2/3** |
| **Oracle PeopleSoft Campus Solutions** | Transactional REST only *(not bulk)* | `dlt` `sql_database` (`oracledb` / `pymssql` on `PS_*` with native `EFFDT`/`EFFSEQ`) or PS Query CSV → `models/adapters/peoplesoft/` | **Tier 1** → **Tier 2/3** |
| **Jenzabar One / EX** | Limited REST | `dlt` `sql_database` (`pymssql` on SQL Server) or CSV → `models/adapters/jenzabar/` | **Tier 1** → **Tier 2/3** |
| **Workday Student & Populi** | **Yes — API-only** | `dlt` `rest_api` (RaaS JSON/CSV) / `filesystem` → `models/adapters/csv/` | **Tier 1** → **Tier 2/3** |
| **Canvas LMS & Technolutions Slate** | **Yes — 100% API** | `dlt` `rest_api` (Canvas v1 / DAP Query API; Slate Query Web Service) → `raw_external.*` | **Tier 3** |
| **NSC StudentTracker 3.0 & PowerFAIDS/COD** | Batch SFTP / SQL *(no bulk REST)* | `dlt` `filesystem` (SFTP/MinIO) or `sql_database` (`pymssql`) → `raw_external.*` / `sis_financial_aid_awards` | **Tier 3** |

- **Progressive No-Seed Onboarding (`INGESTION_TIER=1|2|3`):**
  - **Tier 1 (Minimum Viable Core):** Calendars (`ref_terms`, `ref_term_calendar`, `ref_campuses`, `xw_term_year`), institutional code-set crosswalks (`seeds/*.csv` including `seed_fte_rules` & `seed_act_sat_concordance`), and core student/enrollment entities (`sis_person_identity`, `sis_student_career`, `sis_student_term_record`, `sis_student_program_plan_stack`, `sis_course_catalog`, `sis_class_sections`, `sis_student_registrations`) — unlocks Census Headcount/SCH, Parameterized FTE Reconciliation, Superset Tab 1, State SLDS, and IPEDS EF.
  - **Tier 2 (Success, Completions & Faculty):** `sis_degree_completions`, `sis_transfer_credits`, `sis_faculty_appointments`, `sis_section_instructors`, `sis_student_cohorts`, `sis_student_holds`, `sis_advisor_assignments` — unlocks Retention/Grad Rates, Transfer Articulation, Faculty Workload/IPEDS HR, and Hold Persistence Risk.
  - **Tier 3 (NTR/Bursar, Pre-College Testing, Space, Housing, LMS & Outcomes):** `ref_aid_fund_codes`, `sis_financial_aid_awards`, `sis_admissions_applications`, `sis_student_test_scores`, `sis_student_prior_education`, `sis_student_charges`, `sis_student_payments`, `gl_finance_transactions`, `ref_buildings`/`ref_rooms`/`sis_section_meetings`, `ref_residence_halls`/`sis_housing_assignments`/`sis_meal_plan_assignments`, `adv_constituents`/`adv_gifts_pledges`/`adv_alumni_outcomes`, plus `raw_external.*` (`crm_prospects_apps`, `canvas_*`, `nsc_student_tracker`) — unlocks Bursar-reconciled NTR, CDS C9/F1, IPEDS Finance, Classroom Space Utilization, Housing Auxiliary, CAE VSE, and NACE Career Outcomes.

#### ERP Version & Sandbox Validation Status

| Connector / Adapter | Target ERP Versions | Validation Basis |
| :--- | :--- | :--- |
| **Ellucian Ethos EEDM** (`ethos.py`, `models/adapters/ethos/`) | **Banner 9.x / Colleague 2.x–3.x** (EEDM `v1`–`v17`) | Endpoint paths, versioned `Accept` headers, and `@JsonProperty` fields verified from `ellucian-developer/integration-sdk-java-objects`; executed end-to-end against mocked HTTP payloads → `dlt` → DuckDB → `dbt run`. Not yet run against a live licensed campus Ethos tenant. |
| **Ellucian Banner SQL** (`sql_sis.py`, `models/adapters/banner/`) | **Banner 8.x / 9.x** (Oracle) | Core Student/AR/Space columns (`SPRIDEN`, `SGBSTDN`, `SFRSTCR`, `TBBDETC`/`TBRACCD`, `SSRMEET_MON_DAY..FRI_DAY`, `SLBRDEF_TERM_CODE_EFF`) verified against public university Banner schemas (`HigherEd_Automation`, `plymouth-webapp`, `ipa-web`) and tested in SQLite → `dlt` → DuckDB → `dbt run`; remaining Tier 2–3 extensions verified via `sqlfluff` + `dbt parse` pending live Oracle Banner 9 testing. |
| **Oracle PeopleSoft CS** (`sql_sis.py`, `models/adapters/peoplesoft/`) | **Campus Solutions 9.0 / 9.2** (Oracle) | Core `PS_*` and `PS_ITEM_TYPE_TBL`/`PS_ITEM_SF`/`PS_PAYMENT_TBL`/`PS_CLASS_MTG_PAT`/`PS_FACILITY_TBL` aligned with Oracle CS PeopleBooks and executed end-to-end in SQLite → `dlt` → DuckDB → `dbt run` through staging (`test_sql_sis_connectors.py`); awaiting live CS 9.2 DB validation. |
| **Jenzabar One / EX** (`sql_sis.py`, `models/adapters/jenzabar/`) | **Jenzabar EX 7.x / One** (SQL Server) | Core `NAME_MASTER`, `BIOGRAPH_MASTER`, `ETHNIC_RACE_REPORT`, `STUD_TERM_SUM_DIV`, `STUDENT_CRS_HIST`, `ROOM_MASTER`, and `SECTION_SCHEDULES` executed end-to-end in SQLite → `dlt` → DuckDB → `dbt run` through staging (`test_sql_sis_connectors.py`); awaiting live SQL Server Jenzabar validation. |
| **Canvas LMS, Technolutions Slate, NSC ST3, Workday/Populi CSV** | **Canvas REST v1**, **Slate Query**, **NSC ST3** | Tested against recorded JSON/CSV fixtures and mocked `sftp://` `SFTPCredentials` (`test_external_connectors.py`) matching published API/file schemas; awaiting live campus credentials. |

### Medallion Layer Mechanics, Schemas & Security Boundaries

| Medallion Layer | DuckDB Schemas & MinIO Buckets | Materialization & Key Logic | Sensitivity & Access Boundary |
| :--- | :--- | :--- | :--- |
| **Bronze (Raw Immutable Landing)** | DuckDB `raw_sis.*`, `raw_external.*`; MinIO `lakehouse-bronze/sis/` (`Zstd` Parquet partitioned by `term_code`) | `dlt` extractors (`dlt_sis_bronze.py`, `dlt_external_sources.py`) and `export_and_benchmark.py`; preserves exact upstream schema, CDC ledgers, and multi-select booleans with zero silent row drops | `L3_Confidential` / `L4_Restricted` (`T4_FERPA_Record`); **never** exposed to BI or EduAI |
| **Silver (Staging, Conformed, Snapshots & Quarantine)** | DuckDB `main_silver_staging` (`view`), `main_silver` (`table`), `main_snapshots` (`SCD2`), `main_quarantine` (`table`); MinIO `lakehouse-silver` (reserved interchange bucket) | `staging/` cleans types & derives Two-Question race; `intermediate/` resolves 2% duplicate identities (`canonical_person_id`), ranks `effdt`/`effseq` stacks, separates entry cohort from term grain, and computes 15/30/60/90 momentum + SAP; `snapshots/` freezes SCD2 inputs; `quarantine/` captures unmapped CIPs & orphan aid | `L3_Confidential` / `L4_Restricted` (`T4_FERPA_Record`, student-level grain); triggers Frappe Helpdesk triage (`frappe_quarantine_triage_sensor`), **blocked** from BI & EduAI |
| **Gold & Semantic (Certified Analytical & Statutory Marts)** | DuckDB `main_gold` (`table`), `main_semantic` (`view`); MinIO `lakehouse-gold/marts/` (S3 versioning enabled); BI export `data/university_lakehouse_bi.duckdb` (`v1.4.0`) | `marts/{ir,federal,cds}/` + `semantic/` enforce contracts, `snapshot_type = 'census'`, `headcount_by_student_campus` vs. `sch_by_class_campus`, and `n < 10` suppression (`macros/ferpa_suppression.sql`) | `L1_Public` & `L2_Internal` (`T1_Non_FERPA` / `T2_Deidentified_Suppressed`) flow into Superset RLS & EduAI `:memory:` RLS; student-level statutory/IRB marts (`mart_acts_cohort_extract`, `fct_survey_frame`, `fct_survey_responses`) remain `L4_Restricted` (`T4_FERPA_Record`) and are **blocked** from BI & EduAI |

---

## Directory Layout

```text
02-elt-and-orchestration/
├── README.md                                  # This guide & deliverable checklist
├── ingestion/
│   ├── connectors/
│   │   ├── router.py                          # SOURCE_MODE / SOURCE_ERP / INGESTION_TARGET / TIER + schema_contract router
│   │   ├── ethos.py                           # Shared Ellucian Ethos EEDM REST connector (Banner & Colleague)
│   │   ├── sql_sis.py                         # Incremental dlt sql_database connectors (Banner/PS/Jenzabar)
│   │   ├── rest_external.py                   # Declarative dlt rest_api (Canvas, Slate, Workday RaaS/CSV)
│   │   └── filesystem_external.py             # Declarative dlt filesystem (NSC ST3, PowerFAIDS/COD, SFTP/MinIO)
│   ├── bronze_contract_gate.py                # Pre-dbt Bronze schema contract gate (table/column/tier assertions)
│   ├── dlt_sis_bronze.py                      # Incremental/CDC Postgres SIS Bronze extractor
│   ├── dlt_external_sources.py                # Slate/Common App, Canvas LMS & NSC StudentTracker extractors
│   └── ai_workflow_notes.md                   # Notes on AI-assisted JSON normalizer & test scaffolding
├── university_analytics/                      # Unified dbt Core project (Phases 2 & 6) targeting Server 2 (DuckDB/Iceberg)
│   ├── dbt_project.yml
│   ├── packages.yml                           # dbt-labs/audit_helper for parallel-run shadow reconciliation
│   ├── analyses/                              # Shadow reconciliation SQL (census, retention, NTR)
│   ├── macros/
│   │   ├── ferpa_suppression.sql              # Shared primary (n < 10) & secondary suppression macro
│   │   ├── reconcile_shadow_run.sql           # compare_census_totals & compare_all_shadow_marts ops
│   │   └── sis_source.sql                     # Dynamic raw_sis vs. models/adapters/<erp>/ router
│   ├── models/
│   │   ├── adapters/                          # Pure-SQL ERP adapters ({banner,ethos,peoplesoft,jenzabar,csv}/)
│   │   ├── staging/                           # 1-to-1 staging views (SIS, Finance/Bursar, Space, Housing, CRM, LMS, NSC, Outcomes)
│   │   ├── intermediate/                      # Identity resolution, program-plan stack, cohort entry, term cohort, test superscoring & FTE metrics
│   │   ├── quarantine/                        # quarantine_unmapped_programs, quarantine_orphan_aid
│   │   ├── marts/
│   │   │   ├── ir/                            # Retention, bottlenecks, NTR, FTE recon, faculty workload, space, housing, holds, VSE, outcomes
│   │   │   ├── federal/                       # Phase 6 IPEDS EF/GR, HR, Finance, EF1 DCS upload & ACTS marts
│   │   │   └── cds/                           # Phase 6 Common Data Set B, C (C9 test percentiles) & F1 mart
│   │   └── semantic/                          # sem_enrollment_kpis governed semantic view
│   ├── snapshots/
│   │   ├── snp_student_term_snapshots.sql     # Term snapshots (snapshot_type = 'census' | 'midterm' | 'eot')
│   │   └── snp_financial_aid_snapshots.sql    # Aid snapshots driven by reporting & IP business needs
│   ├── seeds/                                 # Statutory, tuition, FTE rule, ACT/SAT concordance & crosswalk CSVs
│   └── tests/                                 # Singular SQL reconciliation & quality gates
└── orchestration/
    ├── definitions.py                         # Dagster assets, schedules & Frappe/failure sensors
    └── metadata_drift_profiler.py             # Dynamic Iglewicz & Hoaglin MAD anomaly profiler
```

---

## Deliverables Checklist

- [x] **Upstream `dlt` / CDC Ingestion Pipelines (`ingestion/`):**
  - Incremental + CDC event extractor (`dlt_sis_bronze.py`) reading Server 1 PostgreSQL SIS tables & CDC ledgers into DuckDB Bronze (`raw_sis.*`).
  - API-aligned mock extractors (`dlt_external_sources.py`) for **Slate / Common App** (upstream source of Two-Question race/ethnicity & applicant demographics), **Canvas LMS REST API v1** (enrollments & submissions), and **NSC StudentTracker 3.0** (`raw_external.*`).
  - Document local **Ollama** (model-agnostic; defaulting to `gemma4:26b`) AI-assisted scaffolding of the nested JSON normalizer and unit tests in `ingestion/ai_workflow_notes.md`.
- [x] **Unified dbt Core Project & Semantic Layer (`university_analytics/`):** (Shared across Phases 2 and 6 to maintain one unbroken lineage graph; verified via `make dbt-build` with `PASS=64 WARN=0 ERROR=0`.)
  - `models/staging/`: 1-to-1 views cleaning column names, casting types, deriving `ipeds_race_ethnicity_code` from raw multi-select race/ethnicity booleans (`is_hispanic_latino`, `is_race_*`) while preserving raw indicators, and staging SIS career/program–plan stack, campus, and CRM/LMS/NSC feeds (`stg_sis__students.sql`, `stg_sis__careers.sql`, `stg_sis__program_plan_stack.sql`, `stg_sis__enrollments.sql`, `stg_crm__prospects_apps.sql`, `stg_lms__activity.sql`, `stg_nsc__outcomes.sql`).
  - `models/intermediate/int_student_identity_resolved.sql`: Links external Slate/Common App IDs to `person_id` and deterministically maps the injected 2% duplicate identities to a `canonical_person_id` rather than silently dropping rows in staging.
  - `models/intermediate/int_program_plan_stack_ranked.sql`: Resolves the long, effective-dated (`effdt`, `effseq`) program–plan stack per `career_id` at each snapshot cut (`'census'`, `'midterm'`, `'eot'`), joining effective-dated `seed_program_plan_crosswalk.csv` (mapping local `program_code`/`plan_code`/`subplan_code`/`campus_code` to 6-digit CIP, IPEDS award level, state program, HEGIS, accreditation, and primary SOC).
  - `snapshots/snp_student_term_snapshots.sql` & `snp_financial_aid_snapshots.sql`: Implements a **Two-Layer Snapshot & Restatement Architecture** — Layer 1 freezes point-in-time source inputs using SCD Type 2 effective dates (`dbt_valid_from`, `dbt_valid_to`) and effective-dated `ref_*`/`xw_*` tables (`effective_from_term`, `effective_to_term`); Layer 2 materializes immutable Gold snapshot partitions keyed by `(term_code, snapshot_type, snapshot_version)` (`'census'`, `'midterm'`, `'eot'`, and aid reporting cycles) with `is_official_filing`, `git_commit_sha`, and `invocation_id`. Routine post-EOT grade changes are captured via `amended_grade` (`NULL` until populated) without altering `'eot'` snapshots; `snapshot_version` increments **only** for formal institutional restatements (`is_restated`, `restatement_reason`).
  - `models/intermediate/int_cohort_entry.sql`, `int_student_term_cohort.sql` & `quarantine_*`: Strictly separates immutable **entering cohort attribution** (`cohort_term_code`, `entry_college_code`, `is_entry_pell_eligible`) from **term-level facts** (career-scoped current program/plan, 15/30/60/90 credit momentum, zero-credit lab deduplication, Title IV SAP 67%-pace / 2.0-GPA midterm early-warning flags, embedded-credential completion detection, and grading edge cases: `W` vs. `WF`, `I`, `P/NP` / `S/U`, course repeats/grade forgiveness, and dual-enrolled high schoolers), while routing unmapped program/plan/CIP/residency codes or orphan aid into a first-class `quarantine_*` schema instead of silently dropping rows.
  - `models/marts/ir/`, `models/marts/federal/`, `models/marts/cds/` & `models/semantic/`: Materializes Gold tables (`dim_academic_calendar` gap-free `(calendar_date, career_code)` date spine, `fct_survey_frame` + `fct_survey_responses`, `mart_ipeds_retention.sql`, `mart_course_bottlenecks.sql`, `mart_net_tuition_aid.sql`, `mart_census_control_totals.sql`, full IPEDS statutory & DCS upload marts, `mart_cgs_graduate_survey.sql`, `mart_nsf_sed_*`, `mart_usnews_ranking_extract.sql`, `mart_cupahr_faculty_survey.sql`, `mart_delaware_cost_study.sql`, `mart_sam_outcomes.sql`, and `mart_cds_*`) with **dbt model contracts (`contract: {enforced: true}`)** and a governed semantic layer (`main_semantic` SQL views) requiring `snapshot_type` (defaulting to `'census'`) and explicitly separating `headcount_by_student_campus` vs. `sch_by_class_campus` and `headcount_primary_plan` vs. `headcount_all_plans_duplicated`.
  - `macros/ferpa_suppression.sql`: Reusable macro implementing primary (`n < 10`) and complementary (secondary) small-cell suppression.
- [x] **Automated Data Quality & Reconciliation Gates:**
  - YAML schema tests (`unique`, `not_null`, `relationships`, `accepted_values`) + enforced Gold model contracts + `meta:` FERPA tags.
  - Singular SQL tests:
    - `assert_credit_load_reasonable.sql` (flags students enrolled in >24 credit hours)
    - `assert_no_orphan_aid.sql` (flags disbursed financial aid for students with zero active enrollments)
    - `assert_no_aid_fanout.sql` (guards `aid_year` → `term_code` joins against duplicating student aid awards)
    - `assert_100pct_program_plan_crosswalk_coverage.sql` (ensures every active `(program_code, plan_code, subplan_code)` resolves to `seed_program_plan_crosswalk.csv`)
    - `assert_completion_matches_stack_status.sql` (verifies `sis_degree_completions.stack_id` links to a `COMP` stack row and distinguishes double-major `ipeds_major_num` vs. dual-degree awards)
    - `assert_census_control_reconciliation.sql` (zero-variance gate using DuckDB `postgres_scanner` to verify OLTP-to-Gold parity)
    - `assert_census_headcount_variance.sql` (warns if term-over-term headcount shifts >15%)
- [x] **Dagster OSS, Cross-Stack Sensors & `division-labs` GitHub Actions CI:**
  - Wrap `dlt` ingestion and dbt models as Dagster Software-Defined Assets partitioned by `term_code`, with calendar-driven snapshot sensors querying `ref_academic_calendar` (`is_census_day`, `midterm_date`, `end_date` per `career_code`) so `'census'`, `'midterm'`, and `'eot'` snapshots and Integrated Planning review gates fire on each career's actual milestone dates rather than static cron schedules. Include a daily schedule, Iceberg compaction/snapshot-expiration job, a **Frappe Helpdesk** sensor auto-opening `P2`/`P3` Data Steward tickets on `quarantine_*` / quality-gate failures (including Title IV R2T4 / unofficial-withdrawal exposure checks), and a **Superset Redis cache-warming** asset triggered only after reconciliation passes.
  - Add `.github/workflows/dbt_ci.yml` running `sqlfluff` linting (via root `.sqlfluff`) and `dbt build` on every Pull Request using the fast `--scale ci` fixture (`seed=42`).

---

## Reference Guides & Stakeholder Alignment

- **Technical Guides:** dbt Learn (*dbt Fundamentals*, *Refactoring SQL for Modularity*), Dagster University (*Dagster Essentials*, *Dagster + dbt*), `dlthub.com/docs`.
- **Stakeholder Value (IR & Technical Staff):** Replaces brittle ad-hoc scripts with CI-tested pipelines, term-partitioned backfills, and immutable census snapshots.
