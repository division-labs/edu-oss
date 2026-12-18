select
    transfer_credit_id,
    person_id,
    career_id,
    applied_term_code,
    credit_source_type_code,
    source_institution_ceeb,
    source_course_code,
    equivalent_course_id,
    credits_attempted,
    credits_accepted,
    transfer_grade,
    is_applied_to_degree
from {{ sis_source('sis_transfer_credits') }}
