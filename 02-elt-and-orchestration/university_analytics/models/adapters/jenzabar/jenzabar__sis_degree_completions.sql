select
    cast(id_num as bigint) as person_id,
    cast(seq_num_2 as smallint) as degree_seq,
    'CAMP_01' as award_campus_code,
    cast(degree_cde as varchar) as program_code,
    cast(major_1 as varchar) as plan_code,
    cast(concentration_1 as varchar) as subplan_code,
    cast(1 as smallint) as ipeds_major_num,
    cast(dte_degr_conferred as date) as conferral_date,
    cast(honors_cde as varchar) as honors_code,
    cast(id_num as bigint) * 100 + case upper(coalesce(div_cde, 'UG'))
        when 'UG' then 1
        when 'GR' then 2
        else 9
    end as career_id,
    cast(id_num as bigint) * 100000 + cast(seq_num_2 as bigint) as stack_id,
    cast(grad_yr as varchar) || cast(grad_trm as varchar) as award_term_code,
    (coalesce(cur_degree, 'Y') = 'Y') as is_primary_award
from {{ source('raw_jenzabar', 'degree_history') }}
where dte_degr_conferred is not null
