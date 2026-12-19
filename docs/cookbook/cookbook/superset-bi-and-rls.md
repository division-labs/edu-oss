# Superset BI & Role-Level Security (RLS) Guide

Apache Superset ([`http://127.0.0.1:8088/superset/dashboard/eduoss-executive-command-center/`](http://127.0.0.1:8088/superset/dashboard/eduoss-executive-command-center/)) serves the **Institutionally Certified** tier of our 3-Tier BI Certification Ladder (`Sandbox` → `Department Verified` → `Institutionally Certified`).

## 1. Dashboard Architecture (`edu-oss Institutional Analytics (Certified)`)

| Tab | Primary Focus | Certified Datasets |
| :--- | :--- | :--- |
| **Tab 1 — Enrollment & Census** | Institutional Headcount, Instructional SCH, NTR KPIs & Control Totals | `sem_enrollment_kpis`, `mart_census_control_totals`, `mart_net_tuition_aid` |
| **Tab 2 — Retention & Equity Gaps** | FTFT Retention by College & Pell with `n < 10` Suppression | `mart_ipeds_retention` |
| **Tab 3 — Course Bottlenecks & DFW** | Gateway & Developmental DFW Rates by Subject & Course | `mart_course_bottlenecks` |
| **Tab 4 — Net Tuition & Aid** | Unfunded Discount vs. Endowed Aid Offset & Campus Gross Share | `mart_net_tuition_aid` |
| **Tab 5 — Admissions & 6-Yr Grad** | CDS Section C Funnel & IPEDS 150% 6-Year Graduation | `mart_cds_enrollment_admissions`, `mart_ipeds_fall_enrollment_gr` |

## 2. Provisioned Roles, Credentials & Automated RLS Rules

| Persona User | Password | Superset Role | `mart_ipeds_retention` | `mart_course_bottlenecks` | `mart_net_tuition_aid` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `admin` | `admin` | `Admin` | Unrestricted | Unrestricted | Allowed |
| `provost_user` | `provost` | `EduOSS_Provost` | Unrestricted | Unrestricted | Allowed |
| `dean_eng_user` | `deaneng` | `EduOSS_Dean_ENG` | `entry_college_code = 'ENG'` | `college_code = 'ENG'` | **Hidden / Denied** |
