-- Classroom space capacity must be positive and weekly room hours cannot exceed 168h/wk
select
    term_code,
    room_id,
    seat_capacity,
    weekly_room_hours
from {{ ref('mart_space_utilization') }}
where
    seat_capacity <= 0
    or weekly_room_hours < 0
    or weekly_room_hours > 168
