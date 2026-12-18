with latest_room as (
    select
        *,
        row_number() over (
            partition by slbrdef_bldg_code, slbrdef_room_number
            order by slbrdef_term_code_eff desc
        ) as rn
    from {{ source('raw_banner', 'slbrdef') }}
)

select
    false as has_hybrid_av,
    true as is_general_purpose_classroom,
    cast(slbrdef_bldg_code || '-' || slbrdef_room_number as varchar) as room_id,
    cast(slbrdef_bldg_code as varchar) as building_code,
    cast(slbrdef_room_number as varchar) as room_number,
    cast(coalesce(slbrdef_room_type, 'LECTURE') as varchar) as room_type_code,
    cast(coalesce(slbrdef_capacity, 40) as smallint) as seat_capacity,
    cast(coalesce(slbrdef_area, 900) as integer) as asf_sqft
from latest_room
where rn = 1
