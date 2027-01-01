---
brief: Two-layer census/EOT snapshot freezing architecture and dual-control post-freeze
  restatement policy.
owner: University Registrar & Director of Institutional Research
frappe_queue: ir-steward-registrar
priority: High
review_cycle: annual
rag_eligible: true
---

# Term Snapshot & Dual-Control Restatement Policy

## 1. Two-Layer Snapshot Architecture

Transactional SIS systems continually mutate as students add/drop classes, submit retroactive medical withdrawals, or receive post-semester grade changes. To guarantee reproducible federal (IPEDS), state (SLDS), and Board reporting, `edu-oss` enforces a **Two-Layer Snapshot Architecture**:

```mermaid
stateDiagram-v2
    [*] --> Live_SIS: Registration & Grading Open
    Live_SIS --> Census_Freeze: 10th Instructional Day (days_from_census = 0)
    Census_Freeze --> Official_Filing: snapshot_type='census', snapshot_version=1
    Live_SIS --> EOT_Freeze: End of Term Grading
    EOT_Freeze --> Amended_Grade: Post-EOT Grade Appeal (amended_grade populated)
    Official_Filing --> Restated_Filing: Material ETL Defect (Dual Control Steward + IR Director)
    Restated_Filing --> [*]: snapshot_version = 2 (is_restated = true)
```

1. **Layer 1 — SCD Type 2 Input Snapshots (`main_snapshots`):**
   - `snp_student_term_snapshots` and `snp_financial_aid_snapshots` preserve point-in-time historical rows (`dbt_valid_from`, `dbt_valid_to`) aligned to career milestones (`'census'`, `'midterm'`, `'eot'`).
   - Reference crosswalks (`ref_tuition_rates`, `seed_program_plan_crosswalk`, `ref_residency_codes`) are effective-dated (`effective_from_term`, `effective_to_term`).
2. **Layer 2 — Immutable Gold Filing Partitions (`main_gold` / `main_semantic`):**
   - Partitioned by `(term_code, snapshot_type, snapshot_version)` with `is_official_filing`, `git_commit_sha`, and `invocation_id`.
   - Certified BI dashboards and EduAI default strictly to `snapshot_type = 'census'`.

## 2. Routine Post-EOT Grade Amendments vs. Formal Restatements

| Scenario | Correct Mechanism | `snapshot_version` | Approval Required |
| :--- | :--- | :--- | :--- |
| Student receives a post-term grade appeal or `I` → `B` resolution | Populate `amended_grade`, `amended_grade_at`, `amended_grade_by`, `amended_grade_reason_code` (`'eot'` `final_grade` stays frozen) | Remains `1` | Registrar Academic Records workflow |
| Late retroactive drop after 10th-day census | Reflected in `'eot'` or live SIS, and **excluded** from frozen `'census'` partition | Remains `1` | None (see [FAQ: Census vs. Live Banner](../guides/faq-census-vs-live-data.md)) |
| Material upstream ETL defect discovered in an official statutory filing | Increment `snapshot_version` (`is_restated = true`, `restatement_reason`) | `1 → 2` | **Dual Control:** Email/ticket sign-off in `P2_Urgent` Frappe Helpdesk ticket by two distinct active principals holding `workflows.restatement_dual_approve`, sealed in `data/audit/restatement_ledger.jsonl` |

## 2.1 Frappe Helpdesk & RBAC Dual-Control Gate

Every post-freeze census restatement follows the lightweight campus approval workflow enforced in code before `snapshot_version` increments (`scripts/statutory_vault.py`):

1. Open a `P2_Urgent` ticket in **Frappe Helpdesk** (`/helpdesk/`, queue `ir-steward-registrar`) attaching the `#325` reconciliation delta and rationale.
2. Both approving stewards (for example, University Registrar and IR Director) confirm sign-off in the ticket/email thread.
3. `scripts/statutory_vault.py` (`validate_and_record_restatement` via Dagster/CLI or `POST /api/restatement/approve`) checks `RbacPolicyStore` to verify both principals are active (never paused or revoked) and hold `workflows.restatement_dual_approve`. Self-approval is rejected (`HTTP 400`), and valid approvals append a hash-chained record to `data/audit/restatement_ledger.jsonl`.

## 2.2 Choosing Between Frozen Snapshots, Overnight Silver, and Live PgBouncer

| Analytical Need | Recommended Database & Schema | Cadence & Mutability | Authorized Roles |
| :--- | :--- | :--- | :--- |
| **Statutory, Board & Historical Cohort Reporting** (IPEDS, SLDS, multi-year retention) | `eduoss_duckdb_analyst` → `main_snapshots.v_student_term_milestones` (unit records) or `eduoss_duckdb_bi` → `main_gold` / `main_semantic` (`snapshot_type = 'census'`) | Frozen at `census` / `midterm` / `eot` milestones, restated only under dual control | Unit records: `Admin`, `IR Analyst` · Aggregates: All roles (with Dean RLS) |
| **Day-to-Day Operational Analytics** (admissions funnel pacing, active add/drop, LMS early alerts, post-EOT grade appeals) | `eduoss_duckdb_analyst` → `main_silver.*` (`stg_sis__*`, `int_*`, `stg_crm__prospects_apps`, `stg_lms__activity`) | Refreshed nightly at `03:30 AM` ET (+ intra-day Add/Drop & Census deltas) | `Admin`, `IR Analyst` (read-only) |
| **Real-Time Same-Day SIS Lookup** (Registrar/Advising operational checks prior to overnight refresh) | **Tabularis** (`/dba/`) → `sis-pgbouncer` (`ir_analyst_user`, `role_ir_analyst`) | Live OLTP / ODS (`SELECT`-only, `NOBYPASSRLS`, `30s` timeout, `pgaudit` logged) | `Admin`, `IR Analyst` |

## 3. Audit SQL Recipes

=== "Verify Official Census Filing Status"

    ```sql
    SELECT
        term_code,
        snapshot_type,
        snapshot_version,
        is_official_filing,
        is_restated,
        SUM(unduplicated_headcount) AS institutional_headcount,
        SUM(total_attempted_credits) AS total_sch
    FROM main_gold.mart_census_control_totals
    WHERE term_code = '20253'
    GROUP BY 1, 2, 3, 4, 5
    ORDER BY snapshot_version DESC;
    ```

=== "Inspect Post-EOT Amended Grades (Full Lakehouse)"

    ```sql
    -- Run against full lakehouse DuckDB (university_lakehouse.duckdb)
    SELECT
        term_code,
        subject_code,
        course_number,
        final_grade AS frozen_eot_grade,
        amended_grade,
        COALESCE(amended_grade, final_grade) AS effective_final_grade,
        amended_grade_reason_code
    FROM main_silver.fct_student_course_registrations
    WHERE amended_grade IS NOT NULL
    ORDER BY amended_grade_at DESC
    LIMIT 25;
    ```
