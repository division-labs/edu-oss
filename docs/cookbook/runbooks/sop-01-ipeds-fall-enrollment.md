---
brief: Annual IPEDS Fall Enrollment, Retention, and Graduation Rates filing runbook
  covering census freeze verification, unsuppressed NCES DCS uploads, and dual-control
  restatements.
owner: Director of Institutional Research
frappe_queue: ir-steward-registrar
priority: High
review_cycle: annual
sop_id: SOP-01
---

# SOP-01: IPEDS Fall Enrollment Annual Runbook

> **Owner:** Director of Institutional Research  
> **Cadence:** Annual (Census Freeze → NCES Spring Collection Upload)  
> **Authority:** NCES IPEDS Fall Enrollment (EF), Graduation Rates (GR/GR200), and Outcome Measures

## 1. Pre-Submission Checklist

- [ ] **1. Census Freeze Verification:** Confirm 10th-day term `census_date` and generic `is_frozen` / `frozen_at` status in Server 1 / `snp_student_term_snapshots` (`snapshot_type = 'census'`).
- [ ] **2. dbt Snapshot & Mart Run:** Trigger Dagster asset materialization for `snp_student_term_snapshots` (`snapshot_type = 'census'`), `mart_ipeds_ef_key_value_upload`, and `mart_ipeds_fall_enrollment_gr`; verify 0 test failures.
- [ ] **3. Registrar Cross-Check:** Reconcile FTFT, part-time/full-time, and degree-seeking headcounts against official Registrar freeze totals (`mart_census_control_totals`).
- [ ] **4. Statutory vs. Public Privacy Check:** Confirm **unsuppressed** exact counts in `mart_ipeds_ef_key_value_upload` for the mandatory NCES DCS upload (under 34 CFR § 99.31(a)(3) and HEA Title IV, federal IPEDS filings must **not** apply `n < 10` suppression) alongside IPEDS Two-Question race/ethnicity and sex code completeness, while verifying that campus BI and public dissemination marts (`mart_ipeds_fall_enrollment_gr`) enforce `n < 10` FERPA small-cell masking.
- [ ] **5. Vice Provost Sign-Off:** Obtain documented sign-off prior to NCES Data Collection System (DCS) upload.
- [ ] **6. NCES Upload & Archive:** Archive submitted flat files, DCS confirmation receipt, `invocation_id`, and git tag/commit hash.

## 2. Key Models, Exporters & Filing Schedule

| IPEDS Component | Source Model / Artifact | Required Snapshot Filter | Sign-Off Owner |
| :--- | :--- | :--- | :--- |
| **Fall Enrollment (EF / EF1 Upload)** | `mart_ipeds_ef_key_value_upload` (unsuppressed NCES DCS), `mart_census_control_totals` | `snapshot_type = 'census'`, `snapshot_version = 1` | University Registrar + IR Director |
| **Retention (FTFT Cohort — BI/Public)** | `mart_ipeds_retention` (`n < 10` masked for BI/public) | `snapshot_type = 'census'`, `is_ftft_cohort = true` | IR Director + Provost |
| **150% Graduation (GR / GR200 — BI/Public)** | `mart_ipeds_fall_enrollment_gr` (`n < 10` masked for BI/public) | `snapshot_type = 'census'` (entry) + EOT conferrals | IR Director + Vice Provost |
| **Finance & Student Financial Aid** | `mart_ipeds_finance_summary`, `mart_net_tuition_aid` | Fiscal Year (`Jul–Jun`) reconciled to CFO ledger | CFO Budget + Financial Aid Director |

## 3. Reconciliation & Dual-Control Restatement Protocol

- **Zero-Variance Control Totals:** Sum exact unsuppressed headcount across `mart_ipeds_ef_key_value_upload` and confirm exact parity (`variance = 0`) against `mart_census_control_totals` before uploading NCES DCS key-value files (never apply `n < 10` small-cell suppression to mandatory federal NCES submissions; reserve `n < 10` masking strictly for public fact books, Superset dashboards, and EduAI).
- **Quarantine Verification:** Confirm zero unresolved rows in `main_quarantine.quarantine_unmapped_programs` for the filing term so every degree-seeking student maps to a valid 6-digit CIP code.
- **Post-Freeze Restatement:** If a verified upstream mapping or SIS defect is discovered after lock, do **not** overwrite `snapshot_version = 1`. Execute a dual-control restatement (`snapshot_version = 2`, `is_restated = true`) with documented Registrar and IR Director approval in Frappe Helpdesk (see [Snapshots & Restatements](../architecture/snapshot-and-restatement.md)).
