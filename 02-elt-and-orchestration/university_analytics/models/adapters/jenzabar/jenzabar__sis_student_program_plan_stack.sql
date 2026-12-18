select
    cast(dh.id_num as bigint) as person_id,
    cast(1 as smallint) as program_seq,
    cast(dh.seq_num_2 as smallint) as plan_seq,
    cast(dh.entry_dte as date) as effdt,
    cast(1 as smallint) as effseq,
    cast(dh.degree_cde as varchar) as program_code,
    cast(coalesce(dh.major_1, 'UNDEC') as varchar) as plan_code,
    cast(dh.concentration_1 as varchar) as subplan_code,
    'DATA' as action_code,
    cast(null as varchar) as action_reason_code,
    true as is_frozen,
    cast(dh.user_dttm as timestamp) as frozen_at,
    'JENZABAR' as frozen_by,
    cast(dh.id_num as bigint) * 100000 + cast(dh.seq_num_2 as bigint) as stack_id,
    cast(dh.id_num as bigint) * 100 + case upper(coalesce(dh.div_cde, 'UG'))
        when 'UG' then 1
        when 'GR' then 2
        else 9
    end as career_id,
    coalesce(
        cast(dh.grad_yr as varchar) || cast(dh.grad_trm as varchar),
        cast(m.most_recnt_yr_enr as varchar) || cast(m.most_recnt_trm_enr as varchar)
    ) as term_code,
    coalesce(m.loc_cde, 'CAMP_01') as program_campus_code,
    case when dh.dte_degr_conferred is not null then 'COMP' else 'ACTV' end
        as program_status_code,
    (coalesce(dh.cur_degree, 'Y') = 'Y') as is_primary_for_career
from {{ source('raw_jenzabar', 'degree_history') }} as dh
left join {{ source('raw_jenzabar', 'student_master') }} as m
    on dh.id_num = m.id_num
