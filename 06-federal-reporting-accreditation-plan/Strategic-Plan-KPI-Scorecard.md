# 5-Year Strategic & Integrated Planning Scorecard, STEEP Scan & SEM Forecast

- **Companion Script:** `sem_forecast/sem_cohort_forecast.py`
- **Framework:** Strategic Planning Goals (President's Office & Board of Trustees KPIs — accreditation-linked and non-accreditation priorities) operationalized through Integrated Planning (*Plan → Resource → Do → Assess → Adjust*; Hinton, 2022; SCUP, 2024)
- **Stakeholders:** President's Office, Board of Trustees, Provost, CFO, VP for Enrollment Management
- **Status:** Complete (Phase 6)

---

## 1. Leading & Lagging Strategic Plan KPIs (Institutional, Statutory & Accreditation Goals)

| Strategic Pillar | KPI | Driver | Type | Baseline (Yr 0) | Year 5 Target | Data Source |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- |
| **Enrollment & Access** | Fall Total Census Headcount (System & Campus) | Presidential / Board | Lagging | `10,258` (Fall 2025) | `11,450` (+11.6%) | `snp_student_term_snapshots` (`'census'`) |
| **Enrollment & Access** | New FTFT & Transfer Incoming Class | Presidential / Board | Leading | `2,420` | `2,750` | `mart_cds_enrollment_admissions` |
| **Enrollment & Access** | Adult, Post-Bacc & Certificate (`PB`/`CERT`) Share | Demographic / Workforce | Leading | `11.4%` | `15.0%` | `sis_student_term_record_vw` |
| **Enrollment & Access** | Online / Hybrid Modality Enrollment Share | Market / Facilities | Leading | `18.2%` | `24.0%` | `sis_student_registrations_vw` |
| **Student Success** | Fall-to-Fall FTFT & Transfer Retention Rate | Accreditation & Board | Leading | `78.4%` | `83.5%` | `mart_ipeds_retention` |
| **Student Success** | Pell / First-Gen / URM Retention & Grad Equity Gap | Presidential & Accreditation | Leading | `-5.2 pp` | `≤ -1.5 pp` | `mart_ipeds_retention` |
| **Student Success** | 15/30/60/90 Credit Momentum & Gateway DFW Rate | State PBF & Academic | Leading | `21.8%` DFW | `≤ 15.0%` DFW | `int_student_term_cohort` / `mart_course_bottlenecks` |
| **Student Success** | 4- & 6-Year Graduation Rate (150% Time) | Accreditation & Statutory | Lagging | `62.0%` (6-Yr) | `68.5%` (6-Yr) | `mart_ipeds_fall_enrollment_gr` |
| **Student Success** | Excess-Credit-Hours at Graduation | State PBF & Affordability | Lagging | `11.4` excess SCH | `≤ 6.0` excess SCH | `sis_degree_completions_vw` + `sis_transfer_credits` |
| **Affordability & Aid** | Net Price for Pell & Middle-Income Students | Presidential / Board | Leading | `$11,200` | `≤ $10,500` | `mart_net_tuition_aid` |
| **Affordability & Aid** | Endowment-Funded Aid Share (`RESTRICTED_ENDOW`) | Campaign / Advancement | Leading | `9.8%` | `18.0%` | `sis_financial_aid_awards_vw` |
| **Affordability & Aid** | Median Graduate Borrower Debt & FVT Ratio | Federal FVT / Rankings | Lagging | `$21,400` (`6.2%`) | `≤ $18,500` (`≤ 5.0%`) | `sis_financial_aid_awards_vw` + `sis_degree_completions_vw` |
| **Fiscal Sustainability** | Institutional Discount Rate (`UNRESTRICTED_OP`) | Board & Bond / CFI | Leading | `31.5%` | `≤ 29.0%` | `mart_net_tuition_aid` |
| **Fiscal Sustainability** | Net Tuition Revenue (NTR) & NTR per FTE | Board & CFO | Lagging | `$126.4M` (`$12,320`) | `$154.2M` (`$13,467`) | `mart_net_tuition_aid` (`ref_tuition_rates`) |
| **Fiscal Sustainability** | Composite Financial Index (CFI) & Operating Margin | Bond Covenants / NACUBO | Lagging | `3.1` (`+2.4%`) | `≥ 3.8` (`+4.0%`) | CFO Finance Ledger + NTR |
| **Academic & Faculty** | Instructional Cost per SCH & Fill Rate (Program Review) | Provost / Delaware Study | Lagging | `$312 / SCH` (`76%`) | `$295 / SCH` (`≥ 82%`) | `sis_class_sections` + `sis_faculty_appointments` |
| **Academic & Faculty** | Full-Time / Tenure-Track Faculty Share & Ratio | Accreditation & CUPA-HR | Lagging | `64.0%` (`16:1`) | `68.0%` (`15:1`) | `sis_faculty_appointments` |
| **Workforce & Research** | First-Destination Placement & Grad Continuation | Presidential & State | Lagging | `84.5%` | `≥ 90.0%` | `sis_degree_completions_vw` + NACE/NSC |
| **Workforce & Research** | STEM / Healthcare Completions & Research/Grad Share | State PBF & Carnegie | Lagging | `34.2%` | `40.0%` | `xw_program_plan` (`is_stem_pbf_eligible`) |
| **Campus Climate** | NSSE Engagement & Campus Climate Belonging Index | Presidential & Accreditation | Leading | `71.0 / 100` | `≥ 78.0 / 100` | `fct_survey_frame` + `fct_survey_responses` |
| **State Accountability** | State PBF Outcome Funding | Statutory | Lagging | `$18.4M` | `$22.8M` (+23.9%) | `state_slds_export.py` |

---

## 2. STEEP Environmental Scan & Budget / Legislative Cycle Alignment

| Dimension | External / Internal Signal | Decision Window & Institutional Impact |
| :--- | :--- | :--- |
| **Social / Demographic** | Regional high-school graduate trends, first-gen/Pell mix shifts | Fall admissions & aid-packaging cycle |
| **Technological** | Local OSS/AI analytics adoption, LMS engagement signals | Annual Central IT & IR capacity planning |
| **Economic / Budget** | Operating budget timeline, tuition discounting sensitivity, state appropriations | CFO multi-year budget & fee setting |
| **Environmental / Campus** | Physical vs. online instructional modality mix | Academic & facilities capacity planning |
| **Political / Regulatory** | Shifting NCES IPEDS/ACTS rules, state SLDS/PBF formulas, legislative cycles, ADA Title II | Statutory compliance calendar & Board cycle |

---

## 3. Five-Year SEM Scenario Modeling (Baseline / Target / Downside)

Generated via `sem_forecast/sem_cohort_forecast.py` (`data/exports/sem_5yr_forecast.json`), anchoring on Fall 2025 census (`10,258` headcount), `mart_ipeds_retention`, and `mart_net_tuition_aid`:
- **Baseline:** `+0.5%/yr` headcount growth, `+0.3 pp/yr` retention improvement, `+2.5%/yr` tuition inflation, `+0.2 pp/yr` discount drift.
- **Target:** `+2.2%/yr` headcount growth (adult/online + transfer expansion), `+1.1 pp/yr` retention gain, `-0.3 pp/yr` unfunded discount compression via `RESTRICTED_ENDOW` aid growth.
- **Downside:** `-2.0%/yr` enrollment contraction, `-0.6 pp/yr` retention pressure, `+0.8 pp/yr` discount rate expansion — providing CFO contingency triggers ahead of the May Board budget vote.
