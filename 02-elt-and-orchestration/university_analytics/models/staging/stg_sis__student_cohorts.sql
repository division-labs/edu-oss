select
    person_id,
    career_id,
    cohort_code,
    cohort_term_code,
    end_term_code,
    is_active
from {{ sis_source('sis_student_cohorts') }}
