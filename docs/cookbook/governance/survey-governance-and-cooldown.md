# Survey Governance: IRB & 30-Day Contact Cooldown

`edu-oss` separates **Statutory / External Institutional Surveys** from **Campus Human-Subjects Surveys** inside both Frappe Helpdesk (`intake_schemas.yaml`) and DuckDB (`fct_survey_frame`).

## Dual-Track Governance Matrix

| Track | Examples | IRB Required? | 30-Day Cooldown? | FERPA Opt-Out Handling |
| :--- | :--- | :--- | :--- | :--- |
| **External Institutional Survey** | IPEDS, CDS, US News, State Higher-Ed Commission | Exempt (Official Operations) | Exempt | Statutory educational-interest rules apply |
| **Campus Human-Subjects Survey** | NSSE, Belonging Survey, Faculty/Dean Climate Survey | **Mandatory (`IRB-YYYY-NNNN`)** | **Mandatory (≥ 30 days since last contact)** | `has_ferpa_directory_opt_out = true` **strictly excluded** |

!!! danger "L4_Restricted Boundary"
    `main_gold.fct_survey_frame` and `main_gold.fct_survey_responses` carry **`L4_Restricted`** sensitivity and are **excluded** from `university_lakehouse_bi.duckdb`, Apache Superset, and EduAI. Only authorized IR Survey Administrators extract approved samples directly from the lakehouse.
