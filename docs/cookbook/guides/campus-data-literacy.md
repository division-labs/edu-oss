---
brief: One-page campus data literacy guide covering dashboard certification badges,
  overnight refresh timing, and small-cell rules.
owner: Institutional Research & Data Governance
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: annual
rag_eligible: true
---

# Campus Data Literacy Guide (1-Page Reference)

> **Audience:** Deans, Department Chairs, Advisors, Faculty, and Campus Analysts  
> **Owner:** Institutional Research & Data Governance  
> **Scope:** Dashboard certification tiers, overnight refresh timing, and small-cell rules

## 1. Dashboard Certification Badges

- **Sandbox:** Exploratory department workbook; not validated for external or executive decisions.
- **Department Verified:** Reviewed by a local unit analyst for operational workflows.
- **Institutionally Certified:** Sourced exclusively from Gold IR Marts, reconciled with the Business Glossary, and approved by Data Stewards.

## 2. Refresh Schedules, Source Batch Windows & 10th-Day Census Freezes

- **Empirical Source Batch Windows & Overnight Cadence:** **Dagster (`eduoss_daily_elt_job`)** runs at **`03:30 AM` local time (`30 3 * * *`)** — after upstream batch posting settles — so Superset dashboards and OpenMetadata are refreshed before **06:00 AM**:
  - **SIS OLTP (Banner / PeopleSoft / Postgres):** `01:00 – 03:00 AM` nightly batch & replica settle → Nightly `03:30 AM`.
  - **PowerFAIDS & Federal COD / ISIR:** `11:00 PM – 02:30 AM` SAIG/COD exchange & auto-packaging → Nightly `03:30 AM`.
  - **Technolutions Slate CRM:** `02:00 AM` overnight query/SFTP export → Nightly `03:30 AM`.
  - **Canvas LMS (Data Services / REST API):** ~4-hr incremental freshness; off-peak REST `02:30 – 03:30 AM` → Nightly `03:30 AM`.
  - **NSC StudentTracker 3.0:** Monthly / post-milestone cohort submission → Monthly 1st at `05:00 AM` + Census/EOT.
- **Automated Failure Alerting:** If any pipeline step fails, Dagster's `@run_failure_sensor` (`elt_failure_alert_sensor`) writes a structured JSONL alert to `logs/dagster_failure_alerts.jsonl` and posts to `ALERT_WEBHOOK_URL` (Slack/Teams/Frappe Helpdesk).
- **Official Term Snapshots & Retention Views:** Frozen at key term milestones (`snp_student_term_snapshots` with `snapshot_type = 'census'`, `'midterm'`, or `'eot'`) so retroactive drops or late major changes never alter official historical baselines.
- **Role-Based Scoping (Superset RLS):** `Provost` (`provost_user`) views all colleges; `Dean (ENG)` (`dean_eng_user`) is locked via Row-Level Security to Engineering (`entry_college_code = 'ENG'` / `college_code = 'ENG'`).

## 3. Reading Equity Gaps, Denominators & Dual-Axis Privacy Controls

- **Cohort Size (`n`) & Equity Gaps:** Always read percentages alongside their underlying cohort count (`n`) — small departments experience wider year-to-year swings from normal variation. Equity gaps compare disaggregated cohort outcomes (e.g., Pell-eligible, First-Generation) against overall institutional benchmarks.
- **FERPA Small-Cell Suppression (`n < 10` & Complementary Suppression):** Cells representing 1–9 distinct students display distinctly as `Suppressed (n < 10)` rather than `0` or blank. Where only a single subgroup in a row or column falls below 10, a secondary cell is also suppressed so the hidden count cannot be back-calculated from the total.
- **Operational Sensitivity vs. Statutory FERPA Status:** Superset (campus-wide BI viewing) and **EduAI** (scoped to institutional leadership and IR/data office staff) are strictly confined to **`L1_Public`** and **`L2_Internal`** Gold/Semantic datasets. Individual-level **`L3_Confidential`** Silver/OLTP records and **`L4_Restricted`** datasets (SSNs, Title IV/GLBA awards, `mart_acts_cohort_extract`, and IRB survey frames `fct_survey_frame` / `fct_survey_responses`) never enter BI self-service or EduAI. Any student directory record (`T3_Directory_Info`) with `has_ferpa_directory_opt_out = true` automatically reverts to `T4_FERPA_Record` and escalates Sensitivity to `L3_Confidential`. Conversely, institutional finance datasets (`mart_net_tuition_aid`) carry `L2_Internal` sensitivity even though they are `T1_Non_FERPA`.

## 4. Accessibility & Summary Table Fallbacks

- Certified dashboards target **ADA Title II / WCAG 2.1 AA** standards with colorblind-safe palettes and direct labels; where dense analytical visuals cannot fully meet every guideline natively, each view includes an adjacent accessible summary table or CSV export.
