-- EEDM does not standardize post-graduation career surveys; campuses ingest NACE outcomes via CSV
select
    cast(null as bigint) as person_id,
    cast(null as bigint) as career_id,
    cast(null as varchar) as award_term_code,
    cast(6 as smallint) as survey_window_months,
    cast(null as varchar) as outcome_status_code,
    cast(null as boolean) as is_in_field_employment,
    cast(null as varchar) as employer_industry_naics,
    cast(null as numeric(10, 2)) as annual_starting_salary_usd,
    cast(null as varchar) as continuing_ed_institution,
    cast('SURVEY' as varchar) as knowledge_rate_source
from {{ source('raw_ethos', 'student_academic_credentials') }}
where 1 = 0
