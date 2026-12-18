with latest_fac as (
    select
        *,
        row_number() over (partition by setid, facility_id order by effdt desc) as rn
    from {{ source('raw_peoplesoft', 'ps_facility_tbl') }}
)

select
    false as has_hybrid_av,
    true as is_general_purpose_classroom,
    cast(facility_id as varchar) as room_id,
    cast(bldg_cd as varchar) as building_code,
    cast(coalesce(room, facility_id) as varchar) as room_number,
    cast(coalesce(facility_type, 'LECTURE') as varchar) as room_type_code,
    cast(coalesce(room_capacity, 40) as smallint) as seat_capacity,
    cast(900 as integer) as asf_sqft
from latest_fac
where rn = 1
