---
brief: Institutional dual-axis sensitivity (L1-L4) and FERPA (T1-T4) Data Governance
  Charter and stewardship policy.
owner: Director of Institutional Research / Executive Director of Data & Analytics
frappe_queue: ir-core-analytics
priority: High
review_cycle: annual
---

# Cross-Silo Data Governance Charter & FERPA Policy

> **Document Owner:** Director of Institutional Research / Executive Director of Data & Analytics  
> **Executive Sponsors:** Provost, CFO, CIO, General Counsel  
> **Scope:** Institutional dual-axis sensitivity (`L1`–`L4`) and FERPA (`T1`–`T4`) governance standard

## 1. Purpose & Institutional Mandate

This charter establishes unified institutional metric definitions, orthogonal sensitivity (`L1`–`L4`) and statutory FERPA (`T1`–`T4`) controls, and enforceable data stewardship across loosely coupled university units (Registrar, Bursar, Financial Aid, Admissions, Academic Deans, Institutional Research, and Central IT).

- **Single Source of Truth:** Eliminates conflicting spreadsheet definitions by binding every certified dashboard, SQL recipe, and statutory filing to a single governed dbt semantic model and OpenMetadata Business Glossary entry.
- **Privacy by Architecture:** Enforces minimum-necessary access and FERPA small-cell masking (`n < 10`) in code and database permissions rather than relying on manual analyst disclaimers.
- **Auditability & Accountability:** Assigns named Domain Owners (`owners`) and IR Data Stewards (`reviewers`) to every dataset, crosswalk, and restatement decision.

## 2. Governance Structure, Ownership & Decision Rights

Grounded in higher-education data stewardship standards (UT Austin IRUSP, Penn State AD95, EDUCAUSE 2023) and OpenMetadata's native ownership model (`owners` + `reviewers`):

- **Executive Data Committee:** Provost, CFO, CIO, General Counsel (approves institutional data governance policy, cross-unit metric standards, and external data sharing).
- **Data Owners (OpenMetadata `owners` — Accountable Domain Steward Teams):** Six authoritative functional teams own data domains, schemas, tables, glossary terms, queries, dashboards, and external APIs in OpenMetadata:
  - `University_Registrar` (`Student_Records`, `dim_academic_calendar`, `mart_census_control_totals`, `quarantine_unmapped_programs`)
  - `Financial_Aid_Director` (`Financial_Aid`, Title IV awards/events, `quarantine_orphan_aid`)
  - `Provost_Academic_Affairs` (`Curriculum_and_Classes`, `mart_course_bottlenecks`, Canvas LMS)
  - `CFO_Budget` (`ref_tuition_rates`, `mart_net_tuition_aid`, `Executive_NTR_and_Budgets`)
  - `IR_Director` (`Institutional_Reporting`, `IPEDS_Census_and_Retention`, `sem_enrollment_kpis`, statutory/IRB marts)
  - `CISO_Security` (FERPA/GLBA compliance controls, PostgreSQL/Superset RBAC/RLS policy)
- **Operational Data Stewards / Reviewers (OpenMetadata `reviewers`):** `ir_analyst` (`DataSteward` role) reviews Business Glossary definitions, CI parity gates, and dbt Data Quality checks alongside functional Domain Owners.
- **Technical Custodians (Central IT & Analytics Engineering):** Implement and monitor owner-defined encryption, PostgreSQL RLS, `pgaudit`, OpenMetadata tag propagation, and Caddy OIDC reverse-proxy perimeter controls (see `07-executive-strategy-and-tco/Org-Chart-and-Central-IT-RACI.md`).

## 3. Disputed Metric Escalation Path

When two campus units report conflicting totals or challenge a canonical definition, disputes follow a time-boxed three-stage governance resolution path:

1. **Domain Steward Review (≤ 2 Business Days):** Open a Frappe Helpdesk governance ticket referencing the exact OpenMetadata Business Glossary term, dbt model, and `term_code` / `snapshot_type` filter. The owning Domain Steward and IR Reviewer verify whether a documented Named Variant already covers the use case.
2. **Cross-Silo Working Group Reconciliation (≤ 5 Business Days):** If the conflict spans multiple functional domains (e.g., Registrar census rules vs. CFO Net Tuition discounting), affected stewards convene to reconcile SQL logic, crosswalk mappings, or glossary disambiguation language.
3. **Executive Data Committee Binding Determination:** Unresolved policy or statutory methodology conflicts escalate to the Provost, CFO, CIO, and General Counsel for a binding institutional standard, recorded via Git PR and synchronized to OpenMetadata.

## 4. Dual-Axis Classification: Operational Data Sensitivity vs. Statutory FERPA Status

Consistent with **U.S. Department of Education SPPO / NCES PTAC (2012, 2015)**, **NIST IR 8496 (IPD)**, **UC BFB IS-3 (P1–P4)**, **Penn State AD95**, and **UT Austin IRUSP Standard 9**, `edu-oss` separates **operational sensitivity** (`L1`–`L4`, which governs encryption, RBAC/RLS isolation, and BI/AI eligibility) from **statutory FERPA disclosure pathways** (`T1`–`T4` under 34 CFR Part 99) using two orthogonal, non-overlapping OpenMetadata classifications (`Sensitivity` and `FERPA`):

### 4.1 Axis 1 — Mutually Exclusive 4-Level `Sensitivity` Classification (Security & BI/AI Controls)

| Level | OpenMetadata `Sensitivity` Tag | Scope & Covered Higher-Ed Assets | BI Self-Service & Local AI (`EduAI`) Controls |
| :---: | :--- | :--- | :--- |
| **Level 4** | `L4_Restricted` | High-risk statutory PII/PHI/RHI & financial-aid secrets: SSNs/hashes, GLBA/Title IV financial aid & SAI (`sis_financial_aid_*`, `quarantine_orphan_aid`, `snp_financial_aid_snapshots`), HIPAA PHI, and IRB human-subjects RHI / student-level statutory extracts (`mart_acts_cohort_extract`, `fct_survey_frame`, `fct_survey_responses`) | **Strictly blocked** from BI self-service and EduAI; isolated via `REVOKE ALL` / `role_finaid_analyst` and schema segregation |
| **Level 3** | `L3_Confidential` | Individual-level non-public operational & student records without Level 4 secrets (`sis_student_*`, `raw_external.*`, all Silver `main_silver*` / `snp_student_term_snapshots` / `quarantine_unmapped_programs`), plus any directory record with `has_ferpa_directory_opt_out = true` | Legitimate educational interest / role auth required: read-only access for `Admin` & `IR Analyst` via `eduoss_duckdb_analyst` (`main_snapshots` + `main_silver`, governed by `AnalystAccessPolicy`; plaintext SSN forbidden) and Tabularis PgBouncer (`NOBYPASSRLS`); **strictly blocked** from `university_lakehouse_bi.duckdb`, `Provost`, `Dean (ENG)`, and `EduAI` |
| **Level 2** | `L2_Internal` | Campus-internal aggregated or departmental operational datasets, including internal financial/budget strategy (`mart_net_tuition_aid`), faculty HR (`sis_faculty_appointments`), and `n < 10`-suppressed Gold marts (`mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`, `mart_course_bottlenecks`) | Campus auth + Superset RLS (`provost_user` vs. `dean_eng_user`); EduAI receives **metadata-only** schema + `:memory:` DuckDB RLS |
| **Level 1** | `L1_Public` | Approved public institutional aggregates (`sem_enrollment_kpis`, `mart_census_control_totals`, `mart_cds_enrollment_admissions`, `mart_ipeds_ef_key_value_upload`), public calendars (`dim_academic_calendar`), and reference schedules (`ref_*`/`xw_*`) | Open internally & eligible for public/external reporting; EduAI metadata-only (`snapshot_type = 'census'`) |

### 4.2 Axis 2 — Orthogonal 4-Tier `FERPA` Regulatory Tag (34 CFR Part 99 Status, Ordered `T1` → `T4`)

> **Literature Note:** Federal FERPA statute/guidance (**34 CFR Part 99**; **NCES PTAC 2012 & 2015**) defines legal privacy statuses rather than numbered security tiers. In `edu-oss`, `T1`–`T4` provide an ascending ordinal OpenMetadata sorting prefix over those four statutory categories — completely independent of the `L1`–`L4` operational `Sensitivity` scale.

| Tier | OpenMetadata `FERPA` Tag | Legal Basis & Regulatory Scope | Mandatory Statutory Controls |
| :---: | :--- | :--- | :--- |
| **Tier 4** | `T4_FERPA_Record` | **34 CFR § 99.3, § 99.30 & § 99.31:** Protected non-directory student education records (SSNs, Title IV aid/SAI, grades, registrations, admissions, IRB/ACTS cohorts, Silver layers, `quarantine_*`) | Signed consent (§ 99.30) or § 99.31 exception (Legitimate Educational Interest, Financial Aid, Studies); PostgreSQL RLS (`sql/rls_policies.sql`), quarterly `pg_roles`/`pgaudit` review, blocked from BI & EduAI |
| **Tier 3** | `T3_Directory_Info` | **34 CFR § 99.37:** Student directory-eligible attributes (`university_id`, `legal_first_name`, `legal_last_name`, `preferred_name`, enrollment status) **only** while `has_ferpa_directory_opt_out = false` (tagged at column level on `sis_person_identity` & `stg_sis__students`) | Verify `has_ferpa_directory_opt_out = false` before any individual release; opt-out **immediately** reverts the record to `T4_FERPA_Record` and escalates Sensitivity to `L3_Confidential` |
| **Tier 2** | `T2_Deidentified_Suppressed` | **34 CFR § 99.31(b)(1) (PTAC 2012):** Aggregated student outcomes stripped of PII and requiring primary (`n < 10`) + complementary small-cell suppression to prevent indirect subgroup re-identification | Enforced via `macros/ferpa_suppression.sql`; permitted in BI & metadata-only EduAI when paired with `L1_Public` or `L2_Internal` Sensitivity |
| **Tier 1** | `T1_Non_FERPA` | **Outside 34 CFR Part 99:** Non-student institutional reference, calendar, curriculum, faculty HR, and aggregated finance/budget records (`dim_academic_calendar`, `mart_net_tuition_aid`, `ref_*`, `xw_*`) | Governed solely by operational `Sensitivity` (`L1_Public` or `L2_Internal`) and institutional finance/HR RBAC |

### 4.3 Why Both Axes Are Required Together

- **Why FERPA ≠ Sensitivity:** Operational security risk and statutory privacy rules are two independent, side-by-side tag axes (not a cross-multiplied matrix). For example, `mart_net_tuition_aid` carries **`L2_Internal` · `T1_Non_FERPA`** (sensitive internal discount/budget strategy, yet zero student records), whereas `mart_ipeds_retention` carries **`L2_Internal` · `T2_Deidentified_Suppressed`** (same BI security tier, yet subject to 34 CFR § 99.31(b)(1) `n < 10` suppression). Meanwhile, `mart_census_control_totals` carries **`L1_Public` · `T2_Deidentified_Suppressed`**, `sis_financial_aid_awards` carries **`L4_Restricted` · `T4_FERPA_Record`**, `sis_student_registrations` carries **`L3_Confidential` · `T4_FERPA_Record`**, and a directory row (`T3_Directory_Info`) elevates to `T4_FERPA_Record` + `L3_Confidential` whenever `has_ferpa_directory_opt_out = true`.
- **How `edu-oss` Enforces Both:** Every dbt `schema.yml` declares both `meta.ferpa_tier` (`T1`–`T4`) and `meta.sensitivity_level` (`L1`–`L4`); `load_openmetadata_governance.py` enforces single-tag exclusivity per axis in Python (setting `mutuallyExclusive: false` on OpenMetadata 1.5.10 classifications to avoid `TestCaseRepository` column-level `testCaseResult` rejections) and applies both tags to every Postgres table, `raw_external` table, dbt model/snapshot, and glossary term (plus column-level `T3_Directory_Info` on directory-eligible columns); `bi_duckdb_snapshot` and `eduai_engine.py` enforce hard perimeter filtering so only `L1_Public` and `L2_Internal` Gold/Semantic tables cross into BI and local AI.

## 5. Snapshot Restatement & Change-Control Policy

- **Immutable Milestone Snapshots (`'census'`, `'midterm'`, `'eot'`):** Routine post-EOT grade changes flow through `amended_grade` / `amended_grade_by` without modifying `'eot'` snapshots.
- **Dual-Control Restatement Approval:** Incrementing `snapshot_version` (`is_restated = true`, `restatement_reason`) on an official statutory filing requires two-person sign-off (Domain Steward + IR Director) recorded via Git PR.

## 6. AI & LLM Data-Access Guardrails

- Zero transmission of `L3_Confidential` or `L4_Restricted` (`T4_FERPA_Record` / opted-out `T3_Directory_Info`) student-level records to any LLM.
- Local AI via Ollama (model-agnostic; defaulting to `gemma4:26b`) Text-to-SQL receives **metadata-only context** strictly from `L1_Public` and `L2_Internal` Gold/Semantic tables (`models/semantic/` & aggregated `models/marts/`) with enforced `snapshot_type = 'census'`, `:memory:` role-scoped RLS, and post-execution `n < 10` suppression.
- Mandatory human Data Steward audit and Glossary-to-Semantic-Layer CI parity checks for all AI-drafted schema descriptions, tags, and SQL metrics.
