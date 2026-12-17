select
    cast(t.id_num as bigint) as person_id,
    cast(t.withdrawal_dte as timestamp) as term_withdrawn_at,
    cast(null as varchar) as term_withdrawn_by,
    cast(null as varchar) as term_withdrawal_reason_code,
    cast(t.withdrawal_dte as date) as last_attendance_date,
    cast(coalesce(t.hrs_attempted, 0.0) as numeric(6, 2)) as attempted_credits,
    cast(coalesce(t.hrs_earned, 0.0) as numeric(6, 2)) as earned_credits,
    cast(t.term_gpa as numeric(4, 3)) as term_gpa,
    cast(t.career_gpa as numeric(4, 3)) as cum_gpa,
    false as is_pell_eligible,
    cast(null as bigint) as advisor_id,
    true as is_frozen,
    cast(t.user_dttm as timestamp) as frozen_at,
    'JENZABAR' as frozen_by,
    cast(t.user_dttm as timestamp) as updated_at,
    cast(t.id_num as bigint) * 100 + case upper(coalesce(t.div_cde, 'UG'))
        when 'UG' then 1
        when 'GR' then 2
        else 9
    end as career_id,
    cast(t.yr_cde as varchar) || cast(t.trm_cde as varchar) as term_code,
    coalesce(m.loc_cde, 'CAMP_01') as student_campus_code,
    coalesce(t.class_cde, 'CONT') as student_type_code,
    coalesce(t.transaction_sts, 'C') as enrollment_status_code,
    coalesce(m.residency_cde, 'IN') as residency_code,
    coalesce(t.academic_probation, 'GOOD') as academic_standing_code,
    coalesce(t.pt_ft_sts, 'FT') as enrollment_load_code
from {{ source('raw_jenzabar', 'stud_term_sum_div') }} as t
left join {{ source('raw_jenzabar', 'student_master') }} as m
    on t.id_num = m.id_num
