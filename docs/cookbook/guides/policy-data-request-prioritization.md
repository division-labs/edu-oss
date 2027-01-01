---
brief: Four-tier Frappe Helpdesk data request prioritization policy, turnaround SLAs,
  steward sign-off rules, and WIP limits.
owner: Director of Institutional Research
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: annual
rag_eligible: true
---

# Policy: Campus Data Request Prioritization & Turnaround SLAs

> **Audience:** Faculty, Deans, Administrative Units, Grant Principal Investigators  
> **Owner:** Director of Institutional Research  
> **Scope:** 4-tier Frappe Helpdesk intake triage SLAs, steward sign-off, and WIP limits

## 1. Self-Service First (Certified Dashboards & EduAI)

Before submitting an ad-hoc request in **Frappe Helpdesk** (`/helpdesk/`), check three self-service resources first:

1. **Apache Superset (`/superset/`):** Institutionally Certified dashboards covering Enrollment, Retention, Gateway DFW, Net Tuition, Admissions, and Graduation.
2. **EduAI (`/eduai/`):** Plain-English querying over certified `L1_Public` / `L2_Internal` semantic views with one-click **Submit for verification** escalation.
3. **[FAQ: Census vs. Live Banner](faq-census-vs-live-data.md) & [Business Glossary](../governance/business-glossary-and-metrics.md):** Confirms official census freeze dates, metric variants, and campus attribution rules.

## 2. Four-Tier SLA & Prioritization Matrix

To protect statutory federal/state filings and registration stability, every intake ticket is triaged across four priority tiers with strict analyst Work-In-Progress (WIP) limits:

| Priority Tier | Initial Response | Target Delivery | Qualifying Request Scope | Queue / Approval Gate |
| :--- | :--- | :--- | :--- | :--- |
| **`P1_Critical`** | ≤ 2 business hours | Same day – 24 hrs | Production ELT outage, statutory filing blocker, Board/President emergency | `ir-core-analytics` (IR Director) |
| **`P2_Urgent`** | ≤ 4 business hours | 1 – 3 business days | Census variance, Title IV/SAP alert, Provost/CFO decision deadline | Domain Steward + IR Lead |
| **`P3_Standard`** | ≤ 1 business day | 5 – 10 business days | Ad-hoc departmental analyses, program review packs, grant baseline data | Assigned IR Analyst |
| **`P4_Strategic`** | ≤ 2 business days | Scheduled sprint | New Superset dashboard tabs, longitudinal studies, multi-unit integrations | Quarterly IR Roadmap |

## 3. Mandatory Intake Requirements & FERPA Approval

Incomplete tickets return to `Pending Requester` until all four items are provided:

- **Business Question & Decision Context:** What decision will this dataset inform, and who is the intended audience?
- **Release Scope:** Internal operational use, cross-campus sharing, or external/public publication (triggers `n < 10` FERPA small-cell masking).
- **Data Steward Approval:** Any request involving `L3_Confidential` or `L4_Restricted` student-level records (`T4_FERPA_Record`) requires documented sign-off from the owning Domain Steward (`University_Registrar`, `Financial_Aid_Director`, or `Provost_Academic_Affairs`) and verification of legitimate educational interest under 34 CFR § 99.31.
- **Survey / Human-Subjects Fields:** Requests to survey students or staff must supply an IRB protocol ID (`IRB-YYYY-NNNN`), target population, and proposed launch window for 30-day contact cooldown screening (see [Survey Governance](../governance/survey-governance-and-cooldown.md)).

## 4. Routing Queues & WIP Governance

- **`ir-core-analytics`:** Certified marts, executive dashboards, cross-unit metrics, and `P1` pipeline incidents.
- **`ir-steward-registrar`:** Program/plan crosswalks, census freeze reconciliations, residency, and directory opt-out reviews.
- **`ir-steward-finaid`:** Fund-code classifications, Title IV/R2T4/SAP exceptions, and tuition discounting questions.
- **`ir-survey-irb`:** Campus human-subjects survey calendar de-confliction, IRB verification, and sample frame extraction.
- **WIP Cap:** Analysts cap active `P3_Standard` tickets at **2–3 concurrent items** so urgent statutory deadlines and data quality triage never stall.
