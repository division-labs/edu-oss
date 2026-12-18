select
    false as is_prime_time,
    cast(yr_cde || trm_cde as varchar) as term_code,
    cast(crs_cde as varchar) as crn,
    cast(coalesce(seq_num_2, 1) as smallint) as meeting_seq,
    cast(bldg_cde as varchar) as building_code,
    cast(bldg_cde || '-' || room_cde as varchar) as room_id,
    cast('TR' as varchar) as days_pattern,
    cast(try_cast(begin_tim as time) as time) as start_time,
    cast(try_cast(end_tim as time) as time) as end_time,
    cast(2.50 as numeric(4, 2)) as weekly_contact_hours
from {{ source('raw_jenzabar', 'section_schedules') }}
