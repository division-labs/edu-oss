select
    hold_id,
    person_id,
    term_code,
    hold_type_code,
    hold_category,
    blocks_registration,
    blocks_transcript,
    amount_owed_usd,
    placed_at,
    released_at,
    release_reason_code,
    (released_at is null) as is_currently_active
from {{ sis_source('sis_student_holds') }}
