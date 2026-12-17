select
    cast(id_num as bigint) as person_id,
    cast(crs_cde as varchar) as crn,
    cast(coalesce(credit_hrs, 0.0) as numeric(5, 2)) as credit_hours_billed,
    'STD' as grade_mode_code,
    cast(midterm_gra_cde as varchar) as midterm_grade,
    cast(grade_cde as varchar) as final_grade,
    cast(null as varchar) as amended_grade,
    cast(null as timestamp) as amended_grade_at,
    cast(null as varchar) as amended_grade_by,
    cast(repeat_flag as varchar) as repeat_status_code,
    cast(add_dte as timestamp) as enrolled_at,
    cast(drop_dte as timestamp) as dropped_at,
    cast(null as timestamp) as withdrawn_at,
    cast(null as date) as last_attendance_date,
    true as is_frozen,
    cast(id_num as bigint) * 100 + case upper(coalesce(stud_div, 'UG'))
        when 'UG' then 1
        when 'GR' then 2
        else 9
    end as career_id,
    cast(yr_cde as varchar) || cast(trm_cde as varchar) as term_code,
    coalesce(transaction_sts, 'C') as reg_status_code
from {{ source('raw_jenzabar', 'student_crs_hist') }}
