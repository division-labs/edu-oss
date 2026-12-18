select
    person_id,
    career_id,
    award_term_code,
    survey_window_months,
    outcome_status_code,
    is_in_field_employment,
    employer_industry_naics,
    annual_starting_salary_usd,
    continuing_ed_institution,
    knowledge_rate_source
from {{ sis_source('adv_alumni_outcomes') }}
