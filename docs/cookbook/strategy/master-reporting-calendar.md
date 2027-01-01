---
brief: Master 12-month institutional statutory, consortia, survey, accreditation,
  and budget reporting schedule.
owner: Director of Institutional Research
frappe_queue: ir-core-analytics
priority: High
review_cycle: annual
rag_eligible: true
---

# Master 12-Month Institutional Reporting & Integrated Planning Calendar

> **Owner:** Director of Institutional Research  
> **Grounding:** Aligns statutory deadlines, institution-wide survey coordination, and budget/legislative decision points with integrated planning principles (*"Alignment Up, Down, and Sideways"* & *"Informed by Internal and External Factors"*; SCUP, 2024).  
> **Cadence:** Annual institutional planning & statutory reporting cycle

## 12-Month Statutory & Planning Schedule

| Month | Federal (IPEDS / ACTS) | State (SLDS / PBF) | Consortia & Compliance (CDS / NSC / CUPA-HR / NCAA) | Campus Surveys / IRB / Accreditation | Budget, Legislative & Board Decision Windows |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **January** | IPEDS Winter Collection opens (SFA, GR, GR200, OM) | Spring 10th-day Census prep & residency audit | NSC Spring EnrollmentVerify (1st submission) | Spring Campus Climate IRB cooldown check | State Legislative Session convenes; Governor's budget |
| **February** | IPEDS Winter Collection lock & VP sign-off | Spring SLDS unit-record export + 10-rule edit checks | Common Data Set (CDS) Sections B & C published | NSSE Spring cohort frame (`fct_survey_frame`) | CFO FY+1 Tuition & Discount Rate modeling |
| **March** | IPEDS Spring Collection opens (Finance, HR, Academic Libraries) | State PBF momentum & STEM/healthcare audit | CUPA-HR Faculty/Staff salary survey | NSSE / Campus Climate launch (30-day cooldown active) | Board Finance Committee preliminary budget review |
| **April** | IPEDS Spring Collection lock | Summer/Fall course CIP & modality crosswalk audit | NCAA APR/GSR data submission | NACE First-Destination survey (graduating seniors) | Legislative appropriations conference; Provost academic allocations |
| **May** | ACTS 6-year cohort dry-run & General Counsel privacy review | Spring EOT State SLDS file & degree completions | NSC DegreeVerify (Spring conferrals) | Academic Program Review (APR) & SLO evidence refresh | Board approval of FY+1 Operating Budget & Tuition Rates |
| **June** | Fiscal Year close (June 30) & SFA reconciliation | Fiscal-year split (`ref_academic_calendar` Summer) | Delaware Cost Study (cost/SCH by CIP) | Annual Accreditation Evidence Matrix snapshot (`git` tag) | FY+1 Budget effective July 1; STEEP scan update |
| **July** | NCES ACTS Aggregator Tool local validation | State PBF preliminary allocation review | Summer NSC EnrollmentVerify | Fall survey calendar freeze (prevent unit collisions) | Capital & IT infrastructure refresh window |
| **August** | IPEDS Fall Registration & Keyholder verification | Fall 10th-day Census readiness & `xw_program_plan` check | Slate CRM / Common App summer melt closeout | Fall IRB queue review for human-subjects surveys | Convocation & Board Fall Retreat (Strategic KPI baseline) |
| **September** | IPEDS Fall Collection opens (IC, Completions, 12-Month) | Fall 10th-day Census freeze (`snapshot_type = 'census'`) | NSC Fall EnrollmentVerify (census cohort) | Fall First-Year transition check (cooldown-gated) | Pre-census resource reallocation & section capacity |
| **October** | IPEDS Fall Collection lock; ACTS DCS upload window | Fall State SLDS `.psv` export + 10-rule edit checks | US News / External Institutional Survey (`Master-Reporting-Calendar`) | HLC / SACSCOC Annual Institutional Update | CFO Q1 NTR vs. `mart_net_tuition_aid` variance review |
| **November** | IPEDS Fall Enrollment (EF) & Key-Value (`EF1`) prep | State PBF mid-year retention & DFW bottleneck review | NSC StudentTracker 3.0 cohort submission | Faculty Workload & Credentials audit (`sis_faculty_appointments`) | Board Academic & Student Success Committee review |
| **December** | IPEDS EF lock & archival (`git_commit_sha` + `invocation_id`) | Fall EOT State SLDS file & Title IV SAP/R2T4 audit | CDS early-cycle reconciliation vs. IPEDS EF | NACE First-Destination 6-month closeout | Year-end Strategic KPI Scorecard & 5-yr SEM refresh |
