select
    cast(d.id_num as bigint) as person_id,
    cast(1 as smallint) as career_seq,
    'FTFT' as admit_type_code,
    cast(null as varchar) as completed_term_code,
    cast(d.career_gpa as numeric(4, 3)) as cum_gpa,
    cast(coalesce(d.career_hrs_earned, 0.0) as numeric(6, 2)) as cum_earned_credits,
    'JENZABAR' as source_system_code,
    'JENZABAR' as source_user_id,
    cast(d.user_dttm as timestamp) as created_at,
    'JENZABAR' as created_by,
    cast(d.user_dttm as timestamp) as updated_at,
    'JENZABAR' as updated_by,
    cast(d.id_num as bigint) * 100 + case upper(coalesce(d.div_cde, 'UG'))
        when 'UG' then 1
        when 'GR' then 2
        else 9
    end as career_id,
    upper(coalesce(d.div_cde, 'UG')) as career_code,
    coalesce(m.loc_cde, 'CAMP_01') as student_campus_code,
    cast(m.entrance_yr as varchar) || cast(m.entrance_trm as varchar) as admit_term_code,
    case when d.exit_reason is null then 'ACTV' else 'COMP' end as career_status_code
from {{ source('raw_jenzabar', 'student_div_mast') }} as d
left join {{ source('raw_jenzabar', 'student_master') }} as m
    on d.id_num = m.id_num
