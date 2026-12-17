select
    cast(sfrstcr_pidm as bigint) as person_id,
    cast(sfrstcr_term_code as varchar) as term_code,
    cast(sfrstcr_crn as varchar) as crn,
    cast(sfrstcr_rsts_code as varchar) as reg_status_code,
    cast(coalesce(sfrstcr_bill_hr, sfrstcr_credit_hr, 0.0) as numeric(5, 2))
        as credit_hours_billed,
    cast(sfrstcr_grde_code_mid as varchar) as midterm_grade,
    cast(sfrstcr_grde_code as varchar) as final_grade,
    cast(null as varchar) as amended_grade,
    cast(null as timestamp) as amended_grade_at,
    cast(null as varchar) as amended_grade_by,
    cast(null as varchar) as repeat_status_code,
    cast(sfrstcr_add_date as timestamp) as enrolled_at,
    cast(null as timestamp) as dropped_at,
    cast(null as timestamp) as withdrawn_at,
    cast(null as date) as last_attendance_date,
    true as is_frozen,
    cast(sfrstcr_pidm as bigint) * 100 + case coalesce(sfrstcr_levl_code, 'UG')
        when 'UG' then 1
        when 'GR' then 2
        when 'PB' then 3
        when 'LAW' then 4
        when 'MED' then 5
        else 9
    end as career_id,
    coalesce(sfrstcr_gmod_code, 'STD') as grade_mode_code
from {{ source('raw_banner', 'sfrstcr') }}
