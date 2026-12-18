select
    term_code,
    crn,
    person_id,
    instructional_role_code,
    is_primary_instructor,
    responsibility_pct,
    workload_fte
from {{ sis_source('sis_section_instructors') }}
