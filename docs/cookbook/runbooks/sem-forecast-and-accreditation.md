---
brief: Five-year Strategic Enrollment Management cohort-survival forecast, Net Tuition
  Revenue scenarios, and accreditation evidence runbook.
owner: Director of Institutional Research & Provost Strategic Enrollment Management
  (SEM) Committee
frappe_queue: ir-core-analytics
priority: High
review_cycle: annual
---

# 5-Year SEM Cohort Forecast & Accreditation Evidence

> **Owner:** Director of Institutional Research & Provost Strategic Enrollment Management (SEM) Committee  
> **Cadence:** Annual Budget Cycle (SEM Forecast) · Continuous Evidence Refresh (Accreditation)  
> **Audience:** President, Provost, CFO, Vice President for Enrollment Management, Accreditation Liaison Officer

## 1. Cohort-Survival & Net Tuition Revenue Scenarios

`06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py` projects 5-year institutional headcount, FTFT retention, 6-year graduation, state Performance-Based Funding (PBF), and Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) across three planning scenarios written to `data/exports/sem_5yr_forecast.json`:

| Scenario | Enrollment & Retention Assumptions | Financial / Discount Lever | Executive Planning Use |
| :--- | :--- | :--- | :--- |
| `Baseline` | Trailing 3-year cohort survival, yield, and persistence rates | Current unfunded institutional discount trajectory | Multi-year CFO operating budget baseline |
| `Target` | Gateway DFW intervention lift + improved first-year retention | Balanced endowed aid offset & targeted merit optimization | Strategic Enrollment Management (SEM) plan goals |
| `Downside` | Demographic enrollment cliff stress test & lower transfer yield | Higher discount pressure on gross tuition revenue | Board reserve planning & contingency modeling |

## 2. Accreditation Evidence-as-Code (HLC / SACSCOC / Regional)

`06-federal-reporting-accreditation-plan/Accreditation-Evidence-Matrix.md` maps concrete regional peer-reviewer questions (`HLC`, `SACSCOC`, `MSCHE`, `NECHE`, `NWCCU`, `WSCUC`) directly to certified dbt Gold marts (`mart_ipeds_retention`, `mart_ipeds_gr_om_outcomes`, `mart_sam_outcomes`, `mart_transfer_articulation`, `mart_faculty_workload`, `mart_course_bottlenecks`, `mart_career_outcomes`, `mart_space_utilization`, `mart_net_tuition_aid`, `mart_ipeds_finance_summary`) while explicitly separating roadmap data-model gaps (Faculty Qualification Roster, Direct SLO Assessment & Loop-Closing, Institution-Set Achievement Floors / Licensure Pass Rates, Modality Parity, and Audited CFI) and qualitative governance evidence.

`06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py` treats accreditation assurance as continuously verified code rather than a last-minute spreadsheet scramble:

- **Live Lineage Proof:** Parses dbt's compiled `manifest.json` and latest `run_results.json` to link accredited Gold models in `Accreditation-Evidence-Matrix.md` directly to passing builds and automated schema tests.
- **Immutable Audit Trail:** Pair annual June accreditation snapshots with a signed `git` tag and Dagster `invocation_id` so visiting peer reviewers can trace every reported metric back to exact SQL and census freeze versions.

## 3. CLI Execution Recipes

```bash
./.venv/bin/python \
  06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py

./.venv/bin/python \
  06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py
```
