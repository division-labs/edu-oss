select
    cast(room_id as varchar) as room_id,
    cast(building_code as varchar) as building_code,
    cast(room_number as varchar) as room_number,
    cast(room_type_code as varchar) as room_type_code,
    cast(seat_capacity as smallint) as seat_capacity,
    cast(asf_sqft as integer) as asf_sqft,
    coalesce(cast(has_hybrid_av as boolean), false) as has_hybrid_av,
    coalesce(cast(is_general_purpose_classroom as boolean), true)
        as is_general_purpose_classroom
from {{ source('raw_csv', 'rooms') }}
