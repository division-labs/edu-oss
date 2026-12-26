# Accreditation Evidence Matrix

- **Target Accreditors:** Regional Institutional Accreditors (HLC, SACSCOC, MSCHE, NECHE, NWCCU, WSCUC)
- **Audience:** Accreditation Liaison Officer (ALO), Provost, CFO, Institutional Research, Assessment & Steering Committees
- **Status:** Active Reference Matrix (Phase 6 — Automated Evidence-as-Code + Explicit Gap Register)

---

## 1. Question-Driven Accreditation Evidence Matrix (Automated in `edu-oss`)

Peer review teams evaluate institutions against specific core-component questions rather than abstract category labels. Each row below pairs a representative accreditor question with regional standard anchors, verified dbt Gold marts, refresh cadence, and accountable stewards.

| Regional Anchor | Representative Accreditor Question | Verified Gold dbt Mart(s) & Artifacts | Dashboard / Delivery | Cadence | Domain Steward |
| :--- | :--- | :--- | :--- | :--- | :--- |
| HLC 1.C · SACSCOC 1.1, 4.2 · MSCHE I | Does enrollment, degree mix, and institutional profile align with the stated mission and constituencies served? | `mart_ipeds_ic_institutional`, `mart_census_control_totals`, `mart_fte_reconciliation`, `mart_cds_full_extract` | Exec Command Center (Tab 1) | Term Census | Executive Data Comm. / Registrar |
| HLC 2.A–2.B · SACSCOC 10.1, 13.6 · MSCHE II | Are public consumer disclosures (retention, graduation, net price, aid) accurate, reproducible, and FERPA/GLBA protected? | `mart_cds_full_extract`, `mart_ipeds_sfa_financial_aid`, `mart_ipeds_retention` (`n < 10` suppression), `make audit` | Exec Command Center (Tabs 1 & 2) | Term / Annual | IR Director / CISO |
| HLC 3.A–3.B · SACSCOC 9.1–9.2 · MSCHE III | Are academic programs rigorous, appropriately sequenced, and free of unaddressed curricular bottlenecks? | `mart_course_bottlenecks` (gateway & dev DFW), `mart_ipeds_completions_c`, `mart_ipeds_e12_instructional` | Exec Command Center (Tab 3) | Term / Nightly | Provost / Academic Affairs |
| HLC 3.C · SACSCOC 6.1, 6.2b–c · MSCHE III | Are faculty sufficient in number and deployed sustainably across ranks, tenure status, and instructional loads? | `mart_faculty_workload`, `mart_ipeds_hr_summary`, `mart_cupahr_faculty_survey`, `mart_delaware_cost_study` | Exec Command Center (Tab 3) | Term / Annual | Provost Office |
| HLC 3.D · SACSCOC 12.1, 12.4 · MSCHE IV | Do academic support, advising, and early-alert systems identify and intervene with at-risk students equitably? | `mart_student_risk_holds`, `fct_survey_frame`, `fct_survey_responses` (30-day cooldown & IRB governed) | Lakehouse / Early-Alert ML | Term / Nightly | Provost / Student Affairs |
| HLC 4.A · SACSCOC 8.2a · WSCUC 2.7 | How are academic programs reviewed cyclically for demand, completion velocity, instructional cost, and post-grad outcomes? | `mart_ipeds_completions_c`, `mart_course_bottlenecks`, `mart_delaware_cost_study`, `mart_career_outcomes`, `mart_cgs_graduate_survey` | Program Review / Tab 3 | Annual Cycle | Assessment Lead / Deans |
| HLC 4.C · SACSCOC 8.1 · NWCCU 1.C | What are Fall-to-Fall FTFT retention and 150%/200% graduation rates overall and disaggregated by Pell, race/ethnicity, and sex? | `mart_ipeds_retention`, `mart_ipeds_fall_enrollment_gr`, `mart_acts_cohort_extract`, `mart_ipeds_ef_comprehensive` | Exec Command Center (Tabs 2 & 5) | Term / Annual | IR Director |
| HLC 4.C · SACSCOC 8.1 · WSCUC 2.10 | How do part-time, transfer-in, and non-FTFT students persist, articulate credits without loss, and complete? | `mart_ipeds_gr_om_outcomes` (IPEDS OM & 200% GR), `mart_sam_outcomes` (SAM), `mart_transfer_articulation` | Exec Command Center (Tabs 2 & 5) | Annual | IR Director / Registrar |
| HLC 4.C · SACSCOC 8.1 · MSCHE V | What are post-graduation employment, graduate-school placement, and doctoral completion outcomes? | `mart_career_outcomes` (NACE FDS), `mart_nsf_sed_summary`, `mart_nsf_sed_doctoral_extract`, `mart_cgs_graduate_survey` | Statutory Exports / IR Briefs | Annual | IR Director / Career Services |
| HLC 5.A · SACSCOC 13.1–13.4 · MSCHE VI | Are net tuition, institutional discounting, restricted vs. unrestricted funds, auxiliary housing, and philanthropy financially sustainable? | `mart_net_tuition_aid` (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`), `mart_ipeds_finance_summary`, `mart_housing_auxiliary`, `mart_advancement_vse` | Exec Command Center (Tab 4) | Term / Annual | CFO / Budget |
| HLC 5.A–5.B · SACSCOC 13.7 · MSCHE VI | Are classrooms, labs, and physical facilities utilized effectively and aligned with deferred-maintenance planning? | `mart_space_utilization`, `mart_housing_auxiliary` | Space & Capital Briefs | Term / Annual | CFO / Facilities |
| HLC 5.C · SACSCOC 7.1–7.3 · MSCHE VI | Does integrated planning link 5-year enrollment/revenue forecasts directly to budget allocation and continuous improvement? | `sem_enrollment_kpis`, `sem_5yr_forecast.json` (`Baseline` / `Target` / `Downside`), `Strategic-Plan-KPI-Scorecard.md` | Exec Command Center (Tabs 1 & 4) | Annual | Executive Data Comm. / CFO |

---

## 2. Known Evidence Gaps & Institutional Artifacts Outside the Warehouse

A credible compliance certification distinguishes automated lakehouse metrics from data models still on the `v0.6.0` roadmap and qualitative governance artifacts that never belong in SQL alone.

| Regional Anchor | Accreditor Question Not Yet Fully Automated | Current Status | Planned Path / Required Institutional Evidence |
| :--- | :--- | :--- | :--- |
| HLC 3.C · SACSCOC 6.2a | How is every instructor's qualification verified per section (terminal degree, >= 18 graduate credit hours in discipline, or documented tested experience)? | Planned (`M0.6.3` `#287`) | Add Faculty Qualification Roster model (`highest_degree`, `in_discipline_grad_credits`, `tested_experience_approved`) paired with HR transcript verification files. |
| HLC 4.B · SACSCOC 8.2a–c | How do General Education, Program SLOs, and Co-Curricular assessment demonstrate direct learning attainment and documented "closing-the-loop" curricular changes? | Planned (`M0.6.3` `#287`) | Add Direct SLO Assessment Attainment & Loop-Closing Action Log mart alongside faculty assessment committee narratives and rubric samples. |
| HLC 4.C · SACSCOC 8.1 | What are the institution-set minimum floors of acceptability, aspirational goals, and external licensure/certification pass rates (NCLEX, Praxis, Bar, CPA, FE)? | Planned (`M0.6.3` `#287`) | Add `seed_achievement_thresholds.csv` (floors vs. goals) and Licensure Pass Rate mart alongside published public student-achievement disclosure pages. |
| HLC 3.A, 4.C · SACSCOC 10.6–10.7 | Are outcomes comparable across Online/Hybrid, Main Campus, and Branch locations, and do online courses satisfy 34 CFR § 600.2 credit-hour and Regular & Substantive Interaction (RSI) standards? | Planned (`M0.6.3` `#286`) | Add Modality & Location Parity Gold mart (`delivery_mode` × `campus_code` retention/DFW/grades) paired with instructional design RSI audits. |
| HLC 5.A–5.B · SACSCOC 13.1–13.3 | What are the institution's audited NACUBO Composite Financial Index (CFI) ratios and Federal Financial Responsibility Composite Score? | Planned (`M0.6.3` `#286`) | Add Audited Financial Health Ratio mart (Primary Reserve, Viability, RONA, Net Operating Revenues, Federal Composite Score) paired with audited financial statements. |
| HLC 2.A, 2.C · SACSCOC 4.1–4.3 | How are Board independence, conflict-of-interest disclosures, student complaint resolution, and governance charters documented? | Institutional Governance | Board bylaws/minutes, Faculty Senate records, signed FERPA/GLBA DUAs, and Frappe Helpdesk complaint-resolution audit trail (outside dbt SQL). |

<!-- EVIDENCE_AS_CODE_START -->
## Live Evidence-as-Code Provenance (`dbt` `manifest.json` + `run_results.json`)

> Auto-generated | Git Commit: `8002762` | dbt Invocation: `dc023a76-0706-452c-aba2-7494339ee887` | Built: `2026-12-19T07:43:28.716804Z`

| Gold Model | Accreditation / Statutory Standards | Domain Owner | FERPA Tier | Last Build Status |
| :--- | :--- | :--- | :--- | :--- |
| `dim_academic_calendar` | HLC_4B, IPEDS_EF | University_Registrar | T1_Non_FERPA | `unknown` |
| `fct_survey_frame` | HLC_4B | IR_Director | T4_FERPA_Record | `unknown` |
| `fct_survey_responses` | HLC_4B | IR_Director | T4_FERPA_Record | `unknown` |
| `mart_acts_cohort_extract` | NCES_ACTS, HLC_4C | IR_Director | T4_FERPA_Record | `unknown` |
| `mart_advancement_vse` | CAE_VSE | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_career_outcomes` | NACE_FDS, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_cds_enrollment_admissions` | CDS_B, CDS_C, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_cds_full_extract` | CDS_B, CDS_C, CDS_F, CDS_G, CDS_H, CDS_I, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_census_control_totals` | HLC_4B, IPEDS_EF | University_Registrar | T2_Deidentified_Suppressed | `unknown` |
| `mart_cgs_graduate_survey` | CGS_GRE, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_course_bottlenecks` | HLC_4B, ABET_SO1 | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_cupahr_faculty_survey` | CUPA_HR, HLC_3C | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_delaware_cost_study` | DELAWARE_STUDY, HLC_5A | Provost_Academic_Affairs | T1_Non_FERPA | `unknown` |
| `mart_faculty_workload` | HLC_3C, DELAWARE_COST | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_fte_reconciliation` | IPEDS_EF, IPEDS_E12, CDS_B | IR_Director | T1_Non_FERPA | `unknown` |
| `mart_housing_auxiliary` | CDS_F1, HLC_5A | CFO_Budget | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_adm_admissions` | IPEDS_ADM, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_completions_c` | IPEDS_C, HLC_4B | University_Registrar | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_dcs_key_value_upload` | IPEDS_IC, IPEDS_ADM, IPEDS_C, IPEDS_E12, IPEDS_EF, IPEDS_GR, IPEDS_OM, IPEDS_SFA, IPEDS_HR, IPEDS_F | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_e12_instructional` | IPEDS_E12, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_ef_comprehensive` | IPEDS_EF, HLC_4B | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_ef_key_value_upload` | IPEDS_EF, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_fall_enrollment_gr` | IPEDS_EF, IPEDS_GR, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_finance_summary` | IPEDS_F, HLC_5A | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_ipeds_gr_om_outcomes` | IPEDS_GR, IPEDS_GR200, IPEDS_OM, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_hr_summary` | IPEDS_HR, HLC_3C | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_ic_institutional` | IPEDS_IC, HLC_1C | IR_Director | T1_Non_FERPA | `unknown` |
| `mart_ipeds_retention` | HLC_4C, IPEDS_EF | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_ipeds_sfa_financial_aid` | IPEDS_SFA, HLC_5A | Financial_Aid_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_net_tuition_aid` | HLC_5A | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_nsf_sed_doctoral_extract` | NSF_SED, HLC_4C | IR_Director | T4_FERPA_Record | `unknown` |
| `mart_nsf_sed_summary` | NSF_SED, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_sam_outcomes` | SAM_OUTCOMES, HLC_4C | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `mart_space_utilization` | HLC_5B | CFO_Budget | T1_Non_FERPA | `unknown` |
| `mart_student_risk_holds` | HLC_4C | Provost_Academic_Affairs | T2_Deidentified_Suppressed | `unknown` |
| `mart_transfer_articulation` | HLC_4B | University_Registrar | T2_Deidentified_Suppressed | `unknown` |
| `mart_usnews_ranking_extract` | USNEWS_RANKING, CDS_C, CDS_I | IR_Director | T2_Deidentified_Suppressed | `unknown` |
| `sem_enrollment_kpis` | HLC_4B, IPEDS_EF | IR_Director | T2_Deidentified_Suppressed | `unknown` |
<!-- EVIDENCE_AS_CODE_END -->
