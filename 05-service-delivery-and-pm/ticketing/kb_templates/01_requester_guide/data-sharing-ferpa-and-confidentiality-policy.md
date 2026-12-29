---
title: "Higher-Ed Data Sharing, FERPA & Confidentiality Policy for Tickets"
order: 2
visibility: "Customers"
---

Our office stewards institutional records under the **AIR Statement of Ethical Principles**, **FERPA (34 CFR Part 99)**, the **GLBA Safeguards Rule (16 CFR Part 314)**, and the **FUTURE Act (IRC § 6103(l)(13))**. These guidelines explain how we keep students and staff protected while making sure you get the data you need.

## Core Privacy Principles for Ticketed Requests

| Requirement | Legal / Ethical Basis | How It Applies to Your Ticket |
| :--- | :--- | :--- |
| Legitimate Educational Interest | FERPA `34 CFR § 99.31(a)(1)` | Individual student records are shared only with school officials whose institutional role requires those specific fields. |
| Studies Exception | FERPA `34 CFR § 99.31(a)(6)` | External or cross-institutional studies require a signed written agreement defining scope, retention, and destruction dates. |
| Directory Information Opt-Out | FERPA `34 CFR § 99.37` | Students with a confidentiality hold (`has_ferpa_directory_opt_out = true`) are excluded from public or survey contact lists automatically. |
| Small-Cell Suppression (`n < 10`) | AACRAO & U.S. Dept. of Ed. PTAC | Counts of 1 to 9 students (plus complementary cells that would allow subtraction) are masked in dashboards and aggregate exports. |
| Financial Aid & Tax Data (FTI / SAI) | GLBA `16 CFR Part 314` & `IRC § 6103(l)(13)` | Student-level Title IV, FAFSA, SAI, and Federal Tax Information records cannot be emailed or redisclosed ad hoc. |

## Keeping Sensitive Data Out of Email and Ticket Threads

Email and helpdesk ticket threads are designed for coordination rather than storing student-level records.

- **Please avoid pasting or attaching SSNs, student IDs with grades or aid details, FAFSA/FTI files, or unencrypted rosters** inside a ticket reply.
- **If an attachment is uploaded by mistake, let us know right away.** It happens easily on busy days. Our team will promptly remove the file from the ticket thread and arrange an approved transfer channel so your work continues without interruption.

## Approved Delivery Channels

| Classification | Examples | Approved Delivery Path |
| :--- | :--- | :--- |
| `L1_Public` & `L2_Internal` Aggregates | Certified census headcount, retention rates, `n >= 10` breakdowns | Superset dashboards, EduAI, Data Cookbook, or ticket link |
| `L3_Confidential` Unit Records | Authorized advising rosters or course-level lists with steward sign-off | Approved institutional secure file transfer or role-scoped database view |
| `L4_Restricted` Records | Financial aid / FTI / SAI, SSN, health, or Title IV R2T4 lists | Restricted steward workflow (`role_finaid_analyst`) with encrypted handoff |

For full technical definitions of `L1` to `L4` Sensitivity and `T1` to `T4` FERPA classifications, see the [Data Classification & FERPA Guide]({{COOKBOOK_PUBLIC_URL}}/governance/data-classification-and-ferpa/) in the Data Cookbook.
