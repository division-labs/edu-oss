select
    false as is_prime_time,
    cast(mp.strm as varchar) as term_code,
    cast(mp.crse_id || '-' || mp.class_section as varchar) as crn,
    cast(mp.class_mtg_nbr as smallint) as meeting_seq,
    cast(ft.bldg_cd as varchar) as building_code,
    cast(mp.facility_id as varchar) as room_id,
    cast(coalesce(mp.stnd_mtg_pat, 'TBA') as varchar) as days_pattern,
    cast(try_cast(mp.meeting_time_start as time) as time) as start_time,
    cast(try_cast(mp.meeting_time_end as time) as time) as end_time,
    cast(2.50 as numeric(4, 2)) as weekly_contact_hours
from {{ source('raw_peoplesoft', 'ps_class_mtg_pat') }} as mp
left join {{ source('raw_peoplesoft', 'ps_facility_tbl') }} as ft
    on mp.facility_id = ft.facility_id
