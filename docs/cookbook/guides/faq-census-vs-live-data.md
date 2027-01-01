---
brief: Campus FAQ explaining differences between live transactional SIS screens, overnight
  lakehouse refreshes, and frozen census snapshots.
owner: Institutional Research & University Registrar
frappe_queue: ir-steward-registrar
priority: Medium
review_cycle: annual
rag_eligible: true
---

# FAQ: Why Doesn't This Dashboard Match Banner / Live SIS Today?

> **Audience:** Campus Leadership, Deans, Advisors, Budget Officers, and Faculty  
> **Owner:** Institutional Research & University Registrar  
> **Scope:** Census freezes, overnight batch refreshes, metric variants, FERPA suppression, and escalation

## Quick Comparison: Live SIS vs. Overnight Refresh vs. Census Freeze

Certified IR dashboards intentionally use **point-in-time Census Snapshots** or **overnight lakehouse refreshes** rather than querying live transactional registration tables during the business day.

| Data View | Refresh Timing | Where You See It | Best Used For |
| :--- | :--- | :--- | :--- |
| **Live SIS (Banner / PeopleSoft)** | Real-time (seconds) | Operational SIS screens | Registering students, holds, same-hour advising |
| **Overnight Operational (`main_silver`)** | Nightly `03:30 AM` ET | Analyst SQL Lab, add/drop pacing | Daily funnel tracking, early alerts, advising rosters |
| **Certified Census (`snapshot_type = 'census'`)** | Frozen 10th instructional day | Superset Executive Dashboards, EduAI | Official headcount, IPEDS, State SLDS, Board trends |
| **End-of-Term Freeze (`snapshot_type = 'eot'`)** | Frozen after final grade posting | Course DFW, Completions, SAP | Final course outcomes, degrees conferred, longitudinal cohorts |

## Why does my Banner / SIS screen show a different headcount today?

Official enrollment, retention, and statutory numbers freeze on the **10th instructional day** (`days_from_census = 0` in `dim_academic_calendar`, recorded with `snapshot_type = 'census'`).

- **Drops, late adds, and major changes after census** update live SIS immediately, but they **never rewrite the frozen census cohort**. That stability ensures Provost briefings, IPEDS submissions, and multi-year trend charts reconcile to the exact same denominator all year.
- If you need same-day registration movement during Add/Drop week, check the operational SIS screen or ask an IR Analyst to query the overnight `main_silver` operational views.

## When do dashboards refresh after overnight Banner, Slate, and Canvas batches?

**Dagster (`eduoss_daily_elt_job`)** runs nightly at **`03:30 AM` local time**—intentionally scheduled *after* upstream source systems finish posting nightly batches:

- **SIS OLTP (Banner / PeopleSoft):** `01:00 – 03:00 AM` nightly posting & standby settle
- **PowerFAIDS / Federal COD & ISIR:** `11:00 PM – 02:30 AM` exchange & packaging
- **Technolutions Slate CRM:** `02:00 AM` overnight query export
- **Canvas LMS:** ~4-hour incremental freshness, off-peak REST sync `02:30 – 03:30 AM`

Changes entered into Banner at `10:00 AM` will appear in overnight operational views after the next `03:30 AM` run (before `06:00 AM`). See [Refresh Calendar SQL](../cookbook/data-refresh-calendar-sql.md) for live SLA windows and planned maintenance quiesces.

## Why do two campus reports disagree on headcount, SCH, or campus totals?

Two numbers can both be mathematically correct while measuring different official variants:

1. **Named Metric Variants:** Confirm whether you are comparing *IPEDS Official Census Headcount* (degree-seeking / credit-bearing census rules), *State Funding Headcount*, or *Daily Operational Headcount*. Every official variant is disambiguated in the [Business Glossary](../governance/business-glossary-and-metrics.md).
2. **Student Campus vs. Class Campus Attribution:** In `main_semantic.sem_enrollment_kpis`, `headcount_by_student_campus` attributes each student to their **home campus** (`student_campus_code`) so campus headcounts sum to unduplicated institutional headcount, whereas `sch_by_class_campus` attributes Student Credit Hours to the **campus delivering the course section** (`class_campus_code`). A main-campus student taking an online course adds headcount to `CAMP_01` and SCH to `CAMP_ONL`.
3. **Lab / Zero-Credit Component Filtering:** Gateway DFW analytics (`mart_course_bottlenecks`) filter strictly to primary instructional components so zero-credit recitation or lab sections are never double-counted.

## Why do some subgroups show "Suppressed (n < 10)" or blank cells?

To comply with **FERPA (34 CFR § 99.31)** and institutional privacy policy, certified public and cross-campus views (`mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`, and EduAI responses) enforce automated small-cell suppression:

- **Primary Suppression:** Any subgroup cell with `1 <= n < 10` students is masked as `Suppressed (n < 10)` (`suppression_status = 'SUPPRESSED_PRIMARY'`).
- **Complementary Suppression:** When only one small subgroup is masked inside a row or column total, the next-smallest subgroup is also masked (`SUPPRESSED_COMPLEMENTARY`) so the hidden count cannot be back-calculated by subtraction.
- Authorized **IR Analysts** needing un-suppressed unit records for legitimate educational interest or statutory filings work inside read-only `eduoss_duckdb_analyst` under `L3_Confidential` stewardship rules.

## Why can't I see Financial Aid, Net Tuition, or another college's data?

Access is governed by **Role-Level Security (RLS)** and two independent tag axes, **Sensitivity (`L1`–`L4`)** and **FERPA (`T1`–`T4`)**:

- **College Deans (`EduOSS_Dean_*`):** Automatically scoped to their assigned college (`college_code = 'ENG'`, etc.) across certified `L1`/`L2` views and excluded from institutional finance/tuition tables (`mart_net_tuition_aid`).
- **Executive Leadership (`Provost`):** Accesses all certified `L1_Public` and `L2_Internal` aggregates across colleges (including Net Tuition Revenue), with student-level `L3`/`L4` tables isolated.
- **Title IV Financial Aid & Regulated PII (`L4_Restricted`):** Excluded from BI and EduAI by default to uphold GLBA Safeguards and FERPA minimum-necessary access. See [Sensitivity & FERPA Policy](../governance/data-classification-and-ferpa.md).

## What if a grade appeal, late drop, or ETL defect changes a frozen term?

`edu-oss` separates routine post-term academic updates from formal census restatements so audit provenance stays intact:

- **Post-EOT Grade Appeals:** Final frozen EOT grades remain immutable (`final_grade`), while approved appeals populate `amended_grade` (`effective_final_grade = COALESCE(amended_grade, final_grade)`), updating DFW bottleneck views without erasing the historical EOT record.
- **Material Data Defect (Dual-Control Restatement):** If a verified upstream mapping or SIS defect materially distorts a frozen filing, the **University Registrar** and **IR Director** execute a dual-control restatement publishing `snapshot_version = 2` (`is_restated = true`) while preserving `snapshot_version = 1` for audit comparison. See [Snapshots & Restatements](../architecture/snapshot-and-restatement.md).

## Still see a discrepancy? How to escalate for verification

Before submitting a ticket, confirm three quick items on the dashboard:

1. Check the **Dashboard Certification Badge** (`Institutionally Certified` vs. `Department Verified` vs. `Sandbox`).
2. Confirm the active **`term_code`**, **`snapshot_type`** (`census` vs. `eot`), and **campus / college filter** match the report you are comparing against.
3. Verify the metric definition in the [Business Glossary](../governance/business-glossary-and-metrics.md).

If numbers still diverge, click **Submit for verification** in **EduAI** (`/eduai/`) or open a ticket in **Frappe Helpdesk** (`/helpdesk/`) with the dashboard tab name, active filters, and the comparison source—our IR Steward team will trace lineage and reconcile it.
