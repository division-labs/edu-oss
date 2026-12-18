select
    false as has_hybrid_av,
    true as is_general_purpose_classroom,
    cast(bldg_cde || '-' || room_cde as varchar) as room_id,
    cast(bldg_cde as varchar) as building_code,
    cast(room_cde as varchar) as room_number,
    cast(coalesce(room_type, 'LECTURE') as varchar) as room_type_code,
    cast(coalesce(room_capacity, 40) as smallint) as seat_capacity,
    cast(900 as integer) as asf_sqft
from {{ source('raw_jenzabar', 'room_master') }}
