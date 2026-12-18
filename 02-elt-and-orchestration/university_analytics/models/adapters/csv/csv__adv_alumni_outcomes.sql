select
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(award_term_code as varchar) as award_term_code,
    cast(coalesce(survey_window_months, 6) as smallint) as survey_window_months,
    cast(outcome_status_code as varchar) as outcome_status_code,
    cast(is_in_field_employment as boolean) as is_in_field_employment,
    cast(employer_industry_naics as varchar) as employer_industry_naics,
    cast(annual_starting_salary_usd as numeric(10, 2)) as annual_starting_salary_usd,
    cast(continuing_ed_institution as varchar) as continuing_ed_institution,
    cast(coalesce(knowledge_rate_source, 'SURVEY') as varchar) as knowledge_rate_source
from {{ source('raw_csv', 'adv_alumni_outcomes') }}
