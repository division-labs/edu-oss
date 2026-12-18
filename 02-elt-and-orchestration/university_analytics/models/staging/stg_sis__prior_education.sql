select
    prior_ed_id,
    person_id,
    institution_ceeb,
    institution_name,
    institution_type_code,
    institution_state_code,
    graduation_date,
    prior_gpa,
    gpa_scale,
    is_weighted_gpa,
    normalized_gpa_4pt,
    class_rank,
    class_size,
    degree_earned_code
from {{ sis_source('sis_student_prior_education') }}
