---
brief: Apache Superset 3-tier BI certification ladder, Executive Command Center tab
  inventory, and Role-Level Security (RLS) rules.
owner: Institutional Research & BI Administration
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# Superset BI & Role-Level Security (RLS) Guide

Apache Superset ([`/superset/`](https://localhost/superset/dashboard/eduoss-executive-command-center/)) serves the **Institutionally Certified** tier of our 3-Tier BI Certification Ladder (`Sandbox` → `Department Verified` → `Institutionally Certified`).

## 1. Dashboard Architecture (`edu-oss Institutional Analytics (Certified)`)

| Tab | Primary Focus | Certified Datasets |
| :--- | :--- | :--- |
| **Tab 1 — Enrollment & Census** | Institutional Headcount, Instructional SCH, NTR KPIs & Control Totals | `sem_enrollment_kpis`, `mart_census_control_totals`, `mart_net_tuition_aid` |
| **Tab 2 — Retention & Equity Gaps** | FTFT Retention by College & Pell with `n < 10` Suppression | `mart_ipeds_retention` |
| **Tab 3 — Course Bottlenecks & DFW** | Gateway & Developmental DFW Rates by Subject & Course | `mart_course_bottlenecks` |
| **Tab 4 — Net Tuition & Aid** | Unfunded Discount vs. Endowed Aid Offset & Campus Gross Share | `mart_net_tuition_aid` |
| **Tab 5 — Admissions & 6-Yr Grad** | CDS Section C Funnel & IPEDS 150% 6-Year Graduation | `mart_cds_enrollment_admissions`, `mart_ipeds_fall_enrollment_gr` |

## 2. Provisioned Roles, Credentials & Automated RLS Rules

| Persona (Demo Password) | Superset Role | Superset Databases | `mart_ipeds_retention` | `mart_course_bottlenecks` | `mart_net_tuition_aid` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `admin` (`admin`) | `Admin` | `eduoss_duckdb_bi`, `eduoss_duckdb_analyst` | Unrestricted | Unrestricted | Allowed |
| `ir_analyst` (`analyst`) | `EduOSS_IR_Analyst` | `eduoss_duckdb_bi`, `eduoss_duckdb_analyst` (RO) | Unrestricted | Unrestricted | Allowed |
| `provost_user` (`provost`) | `EduOSS_Provost` | `eduoss_duckdb_bi` (`L1`/`L2` only) | Unrestricted | Unrestricted | Allowed |
| `dean_eng_user` (`deaneng`) | `EduOSS_Dean_ENG` | `eduoss_duckdb_bi` (`4` ENG datasets) | `entry_college_code = 'ENG'` | `college_code = 'ENG'` | **Hidden / Denied** |

> *Behind the scenes, each logical platform role (`Admin`, `IR Analyst`, `Provost`, `Dean (ENG)`) maps from one OIDC group; Superset prefixes its internal roles `EduOSS_*` solely to avoid modifying Superset's built-in `Alpha`/`Gamma` roles.*

## 3. IR Analyst Self-Service Unit-Record Datasets & Leadership Promotion Workflow

Authorized **`Admin`** and **`IR Analyst`** users have read-only SQL Lab and Virtual Dataset (`Save Dataset`) access to **`eduoss_duckdb_analyst`** (`data/analyst/university_lakehouse_analyst.duckdb:ro`), configured via declarative `AnalystAccessPolicy` (`scripts/provision_schema.py` / `EDUOSS_ANALYST_*` env vars). Plaintext SSN is unconditionally excluded; `L4_Restricted` tables (Title IV Financial Aid/SAI, charges/payments, holds, faculty salaries, advancement, IRB surveys) are excluded by default; working IR identifiers (`legal_first_name`, `legal_last_name`, `birth_date`, `university_id`, and salted `ssn_hash` join key) are governed by policy toggles.

1. **Choose the Right Schema Before Writing SQL:**
   - **`main_snapshots` (`v_student_term_milestones`, `snp_student_term_snapshots`):** Use for **frozen milestone** analyses (`snapshot_type IN ('census', 'midterm', 'eot')`) that must reconcile to IPEDS, State SLDS, Board briefings, or longitudinal cohort baselines.
   - **`main_silver` (`int_student_term_cohort`, `int_student_identity_resolved`, `stg_sis__students`, `stg_sis__enrollments`, `stg_crm__prospects_apps`, `stg_lms__activity`, etc.):** Use for **overnight `03:30 AM` ET operational** tracking (admissions funnel pacing, add/drop registration monitoring, LMS early alerts, advising rosters, post-EOT grade appeals).
   - **`eduoss_duckdb_bi` (`main_gold`, `main_semantic`):** Use for certified `L1_Public`/`L2_Internal` aggregates shared with executives (including `mart_ml_gateway_dfw_risk`).
2. **Build & Explore Privately in Superset SQL Lab:**
   - Run read-only `SELECT` SQL against `eduoss_duckdb_analyst` (`allow_dml=False`, `allow_ctas=False`, `allow_cvas=False`), then click **Save Dataset** to create a Virtual Dataset and explore charts/dashboards.
   - **Automatic Leadership Perimeter:** If an exploratory draft built on `eduoss_duckdb_analyst` is shared with `Provost` or `Dean (ENG)`, Superset automatically blocks query execution (`403 Forbidden`), preventing accidental release of un-suppressed (`n < 10`) unit records.
3. **Promote Certified Insights to Leadership:**
   - **Live Recurring Dashboards (Governed Path):** Promote validated SQL into a dbt Gold/Semantic model in **VSCodium** (`/ide/`) with `meta.sensitivity_level: L2_Internal`, `ferpa_suppress_value()` (`n < 10` masking), and college RLS columns → Dagster `bi_duckdb_snapshot` publishes it into **`eduoss_duckdb_bi`** and syncs OpenMetadata lineage → attach the Superset dashboard to `eduoss_duckdb_bi` with `Provost` / `Dean (ENG)` roles.
   - **One-Off Executive Briefings:** Aggregate with `GROUP BY` + `HAVING COUNT(*) >= 10` and export a static PNG/PDF summary.
