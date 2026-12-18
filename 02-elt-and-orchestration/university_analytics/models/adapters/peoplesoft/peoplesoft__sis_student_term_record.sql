select
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(strm as varchar) as term_code,
    cast(withdraw_date as timestamp) as term_withdrawn_at,
    cast(null as varchar) as term_withdrawn_by,
    cast(withdraw_reason as varchar) as term_withdrawal_reason_code,
    cast(last_date_attended as date) as last_attendance_date,
    'IN' as residency_code,
    cast(coalesce(unt_taken_prgrss, 0.0) as numeric(6, 2)) as attempted_credits,
    cast(coalesce(unt_passd_prgrss, 0.0) as numeric(6, 2)) as earned_credits,
    cast(cur_gpa as numeric(4, 3)) as term_gpa,
    cast(cum_gpa as numeric(4, 3)) as cum_gpa,
    false as is_pell_eligible,
    cast(null as bigint) as advisor_id,
    true as is_frozen,
    cast(lastupddttm as timestamp) as frozen_at,
    'PEOPLESOFT' as frozen_by,
    cast(lastupddttm as timestamp) as updated_at,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) * 100
    + cast(coalesce(stdnt_car_nbr, 0) as bigint) * 10
    + case acad_career when 'UGRD' then 1 when 'GRAD' then 2 else 9 end as career_id,
    coalesce(campus, 'CAMP_01') as student_campus_code,
    coalesce(admit_type, 'CONT') as student_type_code,
    coalesce(withdraw_code, 'N') as enrollment_status_code,
    coalesce(acad_standing, 'GOOD') as academic_standing_code,
    coalesce(academic_load, 'FT') as enrollment_load_code
from {{ source('raw_peoplesoft', 'ps_stdnt_car_term') }}
