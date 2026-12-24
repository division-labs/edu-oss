# SOP-01: IPEDS Fall Enrollment Annual Runbook

> **Owner:** Director of Institutional Research  
> **Cadence:** Annual (Census Freeze → NCES Spring Collection Upload)  
> **Authority:** NCES IPEDS Fall Enrollment (EF), Graduation Rates (GR/GR200), and Outcome Measures

## 1. Pre-Submission Checklist

- [ ] **1. Census Freeze Verification:** Confirm 10th-day term `census_date` and generic `is_frozen` / `frozen_at` status in Server 1 / `snp_student_term_snapshots` (`snapshot_type = 'census'`).
- [ ] **2. dbt Snapshot & Mart Run:** Trigger Dagster asset materialization for `snp_student_term_snapshots` (`snapshot_type = 'census'`) and `mart_ipeds_fall_enrollment_gr`; verify 0 test failures.
- [ ] **3. Registrar Cross-Check:** Reconcile FTFT, part-time/full-time, and degree-seeking headcounts against official Registrar freeze totals (`mart_census_control_totals`).
- [ ] **4. Small-Cell & Privacy Check:** Verify FERPA small-cell flags (`n < 10`) and IPEDS Two-Question race/ethnicity and sex code completeness.
- [ ] **5. Vice Provost Sign-Off:** Obtain documented sign-off prior to NCES Data Collection System (DCS) upload.
- [ ] **6. NCES Upload & Archive:** Archive submitted flat files, DCS confirmation receipt, `invocation_id`, and git tag/commit hash.

## 2. Key Models, Exporters & Filing Schedule

| IPEDS Component | Source Model / Artifact | Required Snapshot Filter | Sign-Off Owner |
| :--- | :--- | :--- | :--- |
| **Fall Enrollment (EF / EF1)** | `mart_ipeds_fall_enrollment_gr`, `mart_census_control_totals` | `snapshot_type = 'census'`, `snapshot_version = 1` | University Registrar + IR Director |
| **Retention (FTFT Cohort)** | `mart_ipeds_retention` | `snapshot_type = 'census'`, `is_ftft_cohort = true` | IR Director + Provost |
| **150% Graduation (GR / GR200)** | `mart_ipeds_fall_enrollment_gr` | `snapshot_type = 'census'` (entry) + EOT conferrals | IR Director + Vice Provost |
| **Finance & Student Financial Aid** | `mart_ipeds_finance_summary`, `mart_net_tuition_aid` | Fiscal Year (`Jul–Jun`) reconciled to CFO ledger | CFO Budget + Financial Aid Director |

## 3. Reconciliation & Dual-Control Restatement Protocol

- **Zero-Variance Control Totals:** Sum unduplicated headcount across `mart_ipeds_fall_enrollment_gr` and confirm exact parity (`variance = 0`) against `mart_census_control_totals` before generating NCES DCS key-value upload files.
- **Quarantine Verification:** Confirm zero unresolved rows in `main_quarantine.quarantine_unmapped_programs` for the filing term so every degree-seeking student maps to a valid 6-digit CIP code.
- **Post-Freeze Restatement:** If a verified upstream mapping or SIS defect is discovered after lock, do **not** overwrite `snapshot_version = 1`. Execute a dual-control restatement (`snapshot_version = 2`, `is_restated = true`) with documented Registrar and IR Director approval in Frappe Helpdesk (see [Snapshots & Restatements](../architecture/snapshot-and-restatement.md)).
