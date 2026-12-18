select
    cast(shrdgmr_pidm as bigint) as person_id,
    cast(shrdgmr_term_code_grad as varchar) as award_term_code,
    cast(shrdgmr_seq_no as smallint) as degree_seq,
    cast(shrdgmr_program as varchar) as program_code,
    cast(shrdgmr_majr_code_1 as varchar) as plan_code,
    cast(shrdgmr_majr_code_conc_1 as varchar) as subplan_code,
    cast(1 as smallint) as ipeds_major_num,
    cast(shrdgmr_grad_date as date) as conferral_date,
    cast(shrdgmr_honr_code as varchar) as honors_code,
    cast(shrdgmr_pidm as bigint) * 100 + case coalesce(shrdgmr_levl_code, 'UG')
        when 'UG' then 1
        when 'GR' then 2
        when 'PB' then 3
        when 'LAW' then 4
        when 'MED' then 5
        else 9
    end as career_id,
    cast(shrdgmr_pidm as bigint) * 100000 + cast(shrdgmr_seq_no as bigint) as stack_id,
    coalesce(shrdgmr_camp_code, 'CAMP_01') as award_campus_code,
    (coalesce(shrdgmr_seq_no, 1) = 1) as is_primary_award
from {{ source('raw_banner', 'shrdgmr') }}
where coalesce(shrdgmr_degs_code, 'AW') in ('AW', 'GR')
