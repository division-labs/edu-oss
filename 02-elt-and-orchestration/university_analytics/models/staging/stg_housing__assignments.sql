select
    ha.person_id,
    ha.career_id,
    ha.term_code,
    ha.hall_code,
    rh.campus_code,
    rh.hall_name,
    rh.hall_tier,
    rh.design_bed_capacity,
    rh.offline_maintenance_beds,
    ha.room_occupancy_type,
    ha.housing_status_code,
    ha.billed_housing_rate,
    ha.prorated_credit_usd,
    ha.move_in_date,
    ha.move_out_date,
    mp.meal_plan_code,
    (rh.design_bed_capacity - rh.offline_maintenance_beds) as operational_bed_capacity,
    (ha.billed_housing_rate - ha.prorated_credit_usd) as net_housing_billed,
    coalesce(mp.billed_meal_rate, 0.00) as billed_meal_rate
from {{ sis_source('sis_housing_assignments') }} as ha
left join {{ sis_source('ref_residence_halls') }} as rh
    on ha.hall_code = rh.hall_code
left join {{ sis_source('sis_meal_plan_assignments') }} as mp
    on ha.person_id = mp.person_id and ha.term_code = mp.term_code
