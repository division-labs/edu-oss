select
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(cohort_code as varchar) as cohort_code,
    cast(cohort_term_code as varchar) as cohort_term_code,
    cast(end_term_code as varchar) as end_term_code,
    coalesce(cast(is_active as boolean), true) as is_active
from {{ source('raw_csv', 'student_cohorts') }}
