select
    cast(ssrmeet_term_code as varchar) as term_code,
    cast(ssrmeet_crn as varchar) as crn,
    cast(
        row_number() over (
            partition by ssrmeet_term_code, ssrmeet_crn
            order by ssrmeet_catagory
        ) as smallint
    ) as meeting_seq,
    cast(ssrmeet_bldg_code as varchar) as building_code,
    cast(ssrmeet_bldg_code || '-' || ssrmeet_room_code as varchar) as room_id,
    cast(
        coalesce(
            nullif(
                coalesce(ssrmeet_mon_day, '')
                || coalesce(ssrmeet_tue_day, '')
                || coalesce(ssrmeet_wed_day, '')
                || coalesce(ssrmeet_thu_day, '')
                || coalesce(ssrmeet_fri_day, ''),
                ''
            ),
            'TBA'
        ) as varchar
    ) as days_pattern,
    cast(try_cast(ssrmeet_begin_time as time) as time) as start_time,
    cast(try_cast(ssrmeet_end_time as time) as time) as end_time,
    cast(coalesce(ssrmeet_hrs_week, 2.50) as numeric(4, 2)) as weekly_contact_hours,
    (coalesce(ssrmeet_begin_time, '0000') between '1000' and '1400') as is_prime_time
from {{ source('raw_banner', 'ssrmeet') }}
