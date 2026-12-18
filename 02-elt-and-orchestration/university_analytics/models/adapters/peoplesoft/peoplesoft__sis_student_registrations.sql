select
    cast(e.emplid as bigint) as person_id,
    cast(e.strm as varchar) as term_code,
    cast(e.class_nbr as varchar) as crn,
    cast(e.stdnt_enrl_status as varchar) as reg_status_code,
    cast(coalesce(e.unt_billing, e.unt_earned, 0.0) as numeric(5, 2)) as credit_hours_billed,
    cast(null as varchar) as midterm_grade,
    cast(coalesce(e.crse_grade_input, e.crse_grade_off) as varchar) as final_grade,
    cast(null as varchar) as amended_grade,
    cast(null as timestamp) as amended_grade_at,
    cast(null as varchar) as amended_grade_by,
    cast(e.repeat_code as varchar) as repeat_status_code,
    cast(e.enrl_add_dt as timestamp) as enrolled_at,
    cast(e.enrl_drop_dt as timestamp) as dropped_at,
    cast(null as timestamp) as withdrawn_at,
    cast(e.last_date_attended as date) as last_attendance_date,
    true as is_frozen,
    cast(coalesce(try_cast(e.emplid as bigint), abs(hash(e.emplid))) as bigint) * 100
    + case e.acad_career when 'UGRD' then 1 when 'GRAD' then 2 else 9 end as career_id,
    coalesce(e.grading_basis_enrl, 'STD') as grade_mode_code
from {{ source('raw_peoplesoft', 'ps_stdnt_enrl') }} as e
