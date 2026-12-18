with section_enrl as (
    select
        term_code,
        crn,
        count(*) as enrolled_n
    from {{ ref('stg_sis__enrollments') }}
    where
        counts_in_census is TRUE
        and is_primary_component is TRUE
    group by 1, 2
),

meetings_dedup as (
    select
        sm.term_code,
        sm.campus_code,
        sm.building_code,
        sm.building_name,
        sm.room_id,
        sm.room_type_code,
        sm.seat_capacity,
        sm.asf_sqft,
        sm.is_general_purpose_classroom,
        sm.facility_condition_index,
        sm.deferred_maintenance_usd,
        sm.is_prime_time,
        sm.weekly_contact_hours,
        coalesce(sm.combined_section_id, sm.term_code || '::' || sm.crn) as slot_group_key,
        sum(coalesce(se.enrolled_n, 0)) as slot_enrolled_n
    from {{ ref('stg_space__section_meetings') }} as sm
    left join section_enrl as se
        on sm.term_code = se.term_code and sm.crn = se.crn
    where sm.room_id is not NULL
    group by 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14
),

room_term as (
    select
        term_code,
        campus_code,
        building_code,
        building_name,
        room_id,
        room_type_code,
        seat_capacity,
        asf_sqft,
        is_general_purpose_classroom,
        facility_condition_index,
        deferred_maintenance_usd,
        count(*) as scheduled_section_slots,
        sum(weekly_contact_hours) as weekly_room_hours,
        sum(case when is_prime_time then weekly_contact_hours else 0.0 end)
            as prime_time_hours,
        avg(least(1.5, slot_enrolled_n * 1.0 / nullif(seat_capacity, 0)))
            as avg_seat_fill_ratio
    from meetings_dedup
    group by 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11
)

select
    term_code,
    campus_code,
    building_code,
    building_name,
    room_id,
    room_type_code,
    seat_capacity,
    asf_sqft,
    is_general_purpose_classroom,
    facility_condition_index,
    deferred_maintenance_usd,
    scheduled_section_slots,
    round(weekly_room_hours, 2) as weekly_room_hours,
    round(100.0 * weekly_room_hours / 40.0, 2) as room_utilization_pct_40h,
    round(100.0 * prime_time_hours / nullif(weekly_room_hours, 0), 2) as prime_time_share_pct,
    round(100.0 * avg_seat_fill_ratio, 2) as seat_fill_rate_pct
from room_term
