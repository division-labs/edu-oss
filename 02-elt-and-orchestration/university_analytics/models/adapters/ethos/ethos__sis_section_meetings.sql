select
    false as is_prime_time,
    cast(coalesce(ap.code, json_extract_string(sec.academic_period, '$.id')) as varchar)
        as term_code,
    cast(coalesce(sec.code, sec.number, sec.id) as varchar) as crn,
    cast(1 as smallint) as meeting_seq,
    cast(b.code as varchar) as building_code,
    cast(coalesce(b.code, '') || '-' || coalesce(rm.number, rm.id) as varchar) as room_id,
    cast('TR' as varchar) as days_pattern,
    cast(
        try_cast(json_extract_string(ie.recurrence, '$.timePeriod.startOn') as time) as time
    ) as start_time,
    cast(
        try_cast(json_extract_string(ie.recurrence, '$.timePeriod.endOn') as time) as time
    ) as end_time,
    cast(coalesce(ie.work_load, 2.50) as numeric(4, 2)) as weekly_contact_hours
from {{ source('raw_ethos', 'instructional_events') }} as ie
inner join {{ source('raw_ethos', 'sections') }} as sec
    on json_extract_string(ie.section, '$.id') = sec.id
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sec.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'rooms') }} as rm
    on json_extract_string(ie.locations, '$[0].location.room.id') = rm.id
left join {{ source('raw_ethos', 'buildings') }} as b
    on json_extract_string(rm.building, '$.id') = b.id
