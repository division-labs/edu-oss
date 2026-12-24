# SOP-01: IPEDS Fall Enrollment Annual Runbook

> **Owner:** Director of Institutional Research  
> **Cadence:** Annual (Census Freeze → NCES Spring Collection Upload)  
> **Authority:** NCES IPEDS Fall Enrollment & Graduation Rate Statutory Reporting

## Pre-Submission Checklist

- [ ] **1. Census Freeze Verification:** Confirm 10th-day term `census_date` and generic `is_frozen` / `frozen_at` status in Server 1 / `snp_student_term_snapshots` (`snapshot_type = 'census'`).
- [ ] **2. dbt Snapshot & Mart Run:** Trigger Dagster asset materialization for `snp_student_term_snapshots` (`snapshot_type = 'census'`) and `mart_ipeds_fall_enrollment_gr`; verify 0 test failures.
- [ ] **3. Registrar Cross-Check:** Reconcile FTFT, part-time/full-time, and degree-seeking headcounts against official Registrar freeze totals.
- [ ] **4. Small-Cell & Privacy Check:** Verify FERPA small-cell flags (`n < 10`) and IPEDS race/ethnicity / sex code completeness.
- [ ] **5. Vice Provost Sign-Off:** Obtain documented sign-off prior to NCES Data Collection System (DCS) upload.
- [ ] **6. NCES Upload & Archive:** Archive submitted flat files, DCS confirmation receipt, and git tag/commit hash.
