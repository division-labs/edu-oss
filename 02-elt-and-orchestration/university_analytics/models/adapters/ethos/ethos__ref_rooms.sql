select
    true as is_general_purpose_classroom,
    false as has_hybrid_av,
    cast(coalesce(b.code, b.id, '') || '-' || coalesce(r.number, r.id) as varchar) as room_id,
    cast(coalesce(b.code, json_extract_string(r.building, '$.id')) as varchar) as building_code,
    cast(coalesce(r.number, r.id) as varchar) as room_number,
    cast(
        upper(coalesce(json_extract_string(r.room_types, '$[0].type'), 'LECTURE')) as varchar
    ) as room_type_code,
    cast(
        coalesce(
            try_cast(json_extract_string(r.occupancies, '$[0].maxOccupancy') as smallint),
            40
        ) as smallint
    ) as seat_capacity,
    cast(900 as integer) as asf_sqft
from {{ source('raw_ethos', 'rooms') }} as r
left join {{ source('raw_ethos', 'buildings') }} as b
    on json_extract_string(r.building, '$.id') = b.id
