{% set std_hours = var('space_standard_weekly_hours', 40.0) %}
{% set prime_hours_denom = var('space_prime_time_weekly_hours', 20.0) %}
{% set offpeak_hours_denom = var('space_off_peak_weekly_hours', 20.0) %}
{% set prime_congested_pct = var('space_prime_congested_pct', 75.0) %}
{% set offpeak_idle_pct = var('space_off_peak_idle_pct', 35.0) %}
{% set high_util_pct = var('space_high_util_pct', 65.0) %}
{% set underutil_pct = var('space_underutilized_pct', 35.0) %}
{% set fci_poor = var('space_fci_poor_threshold', 0.10) %}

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

term_cal_summary as (
    select
        term_code,
        count(case when is_instructional_day is TRUE then 1 end) as instructional_days_in_term,
        count(case when term_phase_code in ('ADD_DROP', 'IN_TERM') and is_weekend is FALSE and is_campus_break_or_closure is TRUE then 1 end) as break_days_in_term,
        count(case when term_phase_code in ('ADD_DROP', 'IN_TERM') and is_weekend is FALSE then 1 end) as scheduled_weekdays_in_term
    from {{ ref('dim_institutional_calendar') }}
    where career_code = 'UG' and term_code is not NULL
    group by 1
),

room_term as (
    select
        md.term_code,
        md.campus_code,
        md.building_code,
        md.building_name,
        md.room_id,
        md.room_type_code,
        md.seat_capacity,
        md.asf_sqft,
        md.is_general_purpose_classroom,
        md.facility_condition_index,
        md.deferred_maintenance_usd,
        count(*) as scheduled_section_slots,
        sum(md.weekly_contact_hours) as weekly_room_hours,
        sum(case when md.is_prime_time then md.weekly_contact_hours else 0.0 end)
            as prime_time_hours,
        sum(case when not md.is_prime_time then md.weekly_contact_hours else 0.0 end)
            as off_peak_hours,
        avg(least(1.5, md.slot_enrolled_n * 1.0 / nullif(md.seat_capacity, 0)))
            as avg_seat_fill_ratio,
        avg(
            case
                when md.is_prime_time
                    then least(1.5, md.slot_enrolled_n * 1.0 / nullif(md.seat_capacity, 0))
            end
        ) as prime_time_seat_fill_ratio,
        avg(
            case
                when not md.is_prime_time
                    then least(1.5, md.slot_enrolled_n * 1.0 / nullif(md.seat_capacity, 0))
            end
        ) as off_peak_seat_fill_ratio
    from meetings_dedup as md
    group by 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11
),

scored as (
    select
        rt.term_code,
        rt.campus_code,
        rt.building_code,
        rt.building_name,
        rt.room_id,
        rt.room_type_code,
        rt.seat_capacity,
        rt.asf_sqft,
        rt.is_general_purpose_classroom,
        rt.facility_condition_index,
        rt.deferred_maintenance_usd,
        rt.scheduled_section_slots,
        round(rt.weekly_room_hours, 2) as weekly_room_hours,
        round(rt.prime_time_hours, 2) as prime_time_hours,
        round(rt.off_peak_hours, 2) as off_peak_hours,
        round(100.0 * rt.weekly_room_hours / {{ std_hours }}, 2) as room_utilization_pct_40h,
        round(100.0 * rt.prime_time_hours / {{ prime_hours_denom }}, 2) as prime_time_utilization_pct,
        round(100.0 * rt.off_peak_hours / {{ offpeak_hours_denom }}, 2) as off_peak_utilization_pct,
        coalesce(tcs.instructional_days_in_term, 0) as instructional_days_in_term,
        coalesce(tcs.break_days_in_term, 0) as break_days_in_term,
        round(
            (100.0 * rt.weekly_room_hours / {{ std_hours }})
            * coalesce(tcs.instructional_days_in_term * 1.0 / nullif(tcs.scheduled_weekdays_in_term, 0), 1.0),
            2
        ) as calendar_adjusted_utilization_pct,
        round(100.0 * rt.prime_time_hours / nullif(rt.weekly_room_hours, 0), 2) as prime_time_share_pct,
        round(100.0 * rt.avg_seat_fill_ratio, 2) as seat_fill_rate_pct,
        round(100.0 * rt.prime_time_seat_fill_ratio, 2) as prime_time_seat_fill_pct,
        round(100.0 * rt.off_peak_seat_fill_ratio, 2) as off_peak_seat_fill_pct,
        round(rt.deferred_maintenance_usd / nullif(rt.asf_sqft, 0), 2) as deferred_maintenance_per_asf_usd,
        round(
            rt.deferred_maintenance_usd / nullif(rt.weekly_room_hours, 0),
            2
        ) as deferred_maintenance_per_weekly_hour_usd
    from room_term as rt
    left join term_cal_summary as tcs
        on rt.term_code = tcs.term_code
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
    weekly_room_hours,
    prime_time_hours,
    off_peak_hours,
    room_utilization_pct_40h,
    prime_time_utilization_pct,
    off_peak_utilization_pct,
    instructional_days_in_term,
    break_days_in_term,
    calendar_adjusted_utilization_pct,
    prime_time_share_pct,
    seat_fill_rate_pct,
    prime_time_seat_fill_pct,
    off_peak_seat_fill_pct,
    deferred_maintenance_per_asf_usd,
    deferred_maintenance_per_weekly_hour_usd,
    case
        when
            prime_time_utilization_pct >= {{ prime_congested_pct }}
            and off_peak_utilization_pct < {{ offpeak_idle_pct }}
            then 'PRIME_CONGESTED_OFFPEAK_IDLE'
        when room_utilization_pct_40h >= {{ high_util_pct }}
            then 'HIGH_UTILIZATION'
        when
            room_utilization_pct_40h < {{ underutil_pct }}
            and coalesce(facility_condition_index, 0.0) >= {{ fci_poor }}
            then 'UNDERUTILIZED_HIGH_DEFERRED_MAINT'
        when room_utilization_pct_40h < {{ underutil_pct }}
            then 'UNDERUTILIZED'
        else 'BALANCED'
    end as space_congestion_band
from scored
