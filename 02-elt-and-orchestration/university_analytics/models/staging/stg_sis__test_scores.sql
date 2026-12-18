select
    test_score_id,
    person_id,
    test_type_code,
    test_scale_version,
    test_date,
    composite_score,
    subscore_erw,
    subscore_english,
    subscore_math,
    subscore_reading,
    subscore_science,
    is_official,
    is_considered_in_decision,
    is_superscore_eligible
from {{ sis_source('sis_student_test_scores') }}
