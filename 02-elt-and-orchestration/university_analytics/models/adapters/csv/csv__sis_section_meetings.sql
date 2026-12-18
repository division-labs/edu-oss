select
    cast(term_code as varchar) as term_code,
    cast(crn as varchar) as crn,
    cast(coalesce(meeting_seq, 1) as smallint) as meeting_seq,
    cast(building_code as varchar) as building_code,
    cast(room_id as varchar) as room_id,
    cast(days_pattern as varchar) as days_pattern,
    cast(start_time as time) as start_time,
    cast(end_time as time) as end_time,
    cast(coalesce(weekly_contact_hours, 2.50) as numeric(4, 2)) as weekly_contact_hours,
    coalesce(cast(is_prime_time as boolean), false) as is_prime_time
from {{ source('raw_csv', 'section_meetings') }}
