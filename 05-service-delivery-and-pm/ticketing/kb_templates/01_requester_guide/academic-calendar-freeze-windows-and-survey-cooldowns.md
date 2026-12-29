---
title: "Academic Calendar Freeze Windows, Peak Blackouts & Survey Cooldowns"
order: 3
visibility: "Customers"
---

Higher-education analytics runs on predictable institutional rhythms. Planning requests around statutory freeze dates and campus survey windows helps protect both data accuracy and student response rates.

## High-Volume Freeze and Statutory Windows

During the windows below, our team prioritizes pipeline stability, census reconciliation, and mandatory federal or state filings:

| Window | Typical Timing | Operational Impact |
| :--- | :--- | :--- |
| Add/Drop and 10th-Day Census Freeze | Weeks 1 to 3 of Fall and Spring terms | Daily operational figures shift rapidly. Certified `snapshot_version=1` tables publish immediately after census reconciliation. |
| IPEDS Fall, Winter, and Spring Filings | October, January to February, March to April | Federal submission lock and audit checks take top scheduling priority. |
| State SLDS and Financial Aid Reconciliation | End of each term and fiscal year close | Cross-office control totals with Registrar and Bursar/Financial Aid run under tight statutory clocks. |
| Commencement and Degree Conferral | May, August, and December | Official completion counts finalize after Registrar degree posting closes. |

> If your request lands during a peak window, we will share a transparent timeline right away and point you to the closest certified Superset view or prior-term benchmark so your planning does not stall.

## Internal Operations (IR/QA) vs. Human Subjects Research (IRB)

Under the **Common Rule (45 CFR Part 46)**, we maintain a clear boundary between routine institutional effectiveness work and generalizable human-subjects research:

- **Internal IR / Quality Assurance (`IR/QA`):** Program review, accreditation evidence, advising outreach, and operational dashboards used strictly inside the institution are handled through standard Domain Steward approval.
- **Human Subjects Research (`IRB`):** Studies intended for external publication, thesis or dissertation research, or generalizable knowledge require an active IRB approval or exemption number (`custom_irb_approval_number`) before we release a sample frame or dataset.

## 30-Day Campus Survey Cooldown Governance

To protect students from survey fatigue and preserve healthy response rates, campus-wide human-subjects surveys follow a **30-day contact cooldown** enforced through `fct_survey_frame`:

1. Submit your **Campus Human-Subjects Survey** ticket at least **10 business days** before your planned launch date, including your instrument code, IRB number, and target dates.
2. Our automated calendar guard checks for overlaps with recent campus surveys, finals weeks, and holiday breaks.
3. Students with a FERPA directory opt-out (`has_ferpa_directory_opt_out = true`) are excluded automatically before any invitation list is released.
4. Statutory external reporting (such as IPEDS or State SLDS) is exempt from the student contact cooldown because it does not contact students.

For details on census snapshot governance and formal restatements, see the [Snapshot & Restatement Guide]({{COOKBOOK_PUBLIC_URL}}/architecture/snapshot-and-restatement/) in the Data Cookbook.
