select
    sm.term_code,
    sm.crn,
    sm.meeting_seq,
    sm.building_code,
    b.campus_code,
    b.building_name,
    b.year_built,
    b.asf_gross_sqft,
    b.asf_instructional_sqft,
    b.deferred_maintenance_usd,
    b.facility_condition_index,
    sm.room_id,
    r.room_number,
    r.room_type_code,
    r.seat_capacity,
    r.asf_sqft,
    r.has_hybrid_av,
    r.is_general_purpose_classroom,
    sm.days_pattern,
    sm.start_time,
    sm.end_time,
    sm.weekly_contact_hours,
    sm.is_prime_time,
    cs.combined_section_id,
    cs.is_combined_primary
from {{ sis_source('sis_section_meetings') }} as sm
inner join {{ sis_source('sis_class_sections') }} as cs
    on sm.term_code = cs.term_code and sm.crn = cs.crn
left join {{ sis_source('ref_rooms') }} as r
    on sm.room_id = r.room_id
left join {{ sis_source('ref_buildings') }} as b
    on sm.building_code = b.building_code
