select
    cast(hold_id as bigint) as hold_id,
    cast(person_id as bigint) as person_id,
    cast(term_code as varchar) as term_code,
    cast(hold_type_code as varchar) as hold_type_code,
    cast(hold_category as varchar) as hold_category,
    cast(amount_owed_usd as numeric(10, 2)) as amount_owed_usd,
    cast(placed_at as timestamp) as placed_at,
    cast(released_at as timestamp) as released_at,
    cast(release_reason_code as varchar) as release_reason_code,
    coalesce(cast(blocks_registration as boolean), true) as blocks_registration,
    coalesce(cast(blocks_transcript as boolean), false) as blocks_transcript
from {{ source('raw_csv', 'student_holds') }}
