---
brief: Survey intake gating, IRB protocol enforcement, 30-day student contact cooldown,
  and L4_Restricted sample isolation.
owner: Director of Institutional Research & Institutional Review Board (IRB) Liaison
frappe_queue: ir-survey-irb
priority: Medium
review_cycle: annual
rag_eligible: true
---

# Survey Governance: IRB & 30-Day Contact Cooldown

> **Owner:** Director of Institutional Research & Institutional Review Board (IRB) Liaison  
> **Authority:** 45 CFR 46 (Common Rule) & 34 CFR § 99 (FERPA Directory Opt-Outs)  
> **Scope:** Survey intake gating, 30-day student contact cooldown, and `L4_Restricted` sample isolation

## Dual-Track Governance Matrix

`edu-oss` separates **Statutory / External Institutional Surveys** from **Campus Human-Subjects Surveys** inside both Frappe Helpdesk (`intake_schemas.yaml`) and DuckDB (`fct_survey_frame`).

| Track | Examples | IRB Required? | 30-Day Cooldown? | FERPA Opt-Out Handling |
| :--- | :--- | :--- | :--- | :--- |
| **External Institutional Survey** | IPEDS, CDS, US News, State Higher-Ed Commission | Exempt (Official Operations) | Exempt | Statutory educational-interest rules apply |
| **Campus Human-Subjects Survey** | NSSE, Belonging Survey, Faculty/Dean Climate Survey | **Mandatory (`IRB-YYYY-NNNN`)** | **Mandatory (≥ 30 days since last contact)** | `has_ferpa_directory_opt_out = true` **strictly excluded** |

## Automated Frappe Intake & Calendar Cooldown Guard

Every **Campus Human-Subjects Survey** submitted through **Frappe Helpdesk** (`/helpdesk/`) captures four structured governance fields on `HD Ticket`:

- **Request Category (`custom_request_category`):** Distinguishes `Campus Human-Subjects Survey` from standard data requests.
- **IRB Protocol ID (`custom_irb_protocol_id`):** Required format `IRB-YYYY-NNNN` before any student contact frame can be pulled.
- **Target Population (`custom_target_population`):** Identifies student segment (e.g., `ALL_UG`, `FTFT_COHORT`, `GRADUATING_SENIORS`) for overlap detection.
- **Proposed Launch Window (`custom_survey_window_start` / `custom_survey_window_end`):** Evaluated automatically by Dagster's `frappe_intake_governance_sensor` (`survey_calendar_guard.py`) against `fct_survey_calendar_conflicts` and the institutional planning calendar (`sem_institutional_calendar`).

If the requested window overlaps an active institutional survey (such as NSSE or Campus Climate) or violates the **30-day student contact cooldown**, the sensor posts a conflict notice directly on the Frappe ticket with the next eligible launch date before an analyst ever extracts a sample.

## FERPA Directory Opt-Out & L4_Restricted Sampling Perimeter

!!! danger "L4_Restricted Boundary"
    `main_gold.fct_survey_frame` and `main_gold.fct_survey_responses` carry **`L4_Restricted`** sensitivity and are **excluded** from `university_lakehouse_bi.duckdb`, `university_lakehouse_analyst.duckdb`, Apache Superset, and EduAI. Only authorized IR Survey Administrators extract approved samples directly from the lakehouse.

- **Directory Opt-Out Enforcement:** Students with `has_ferpa_directory_opt_out = true` are automatically filtered out of non-statutory campus survey frames.
- **Cooldown Audit Ledger:** Every dispatched survey invitation writes a contact timestamp into the survey frame ledger so subsequent requests respect the rolling 30-day fatigue threshold across all campus offices.
- **De-Identified Reporting:** Aggregate survey results promoted to leadership dashboards must strip student identifiers and enforce `n < 10` primary and complementary small-cell masking before publication.
