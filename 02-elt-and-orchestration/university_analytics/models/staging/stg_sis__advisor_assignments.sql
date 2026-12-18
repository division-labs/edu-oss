select
    person_id,
    career_id,
    term_code,
    advisor_id,
    advisor_role_code,
    effective_from_date,
    effective_to_date,
    is_primary
from {{ sis_source('sis_advisor_assignments') }}
