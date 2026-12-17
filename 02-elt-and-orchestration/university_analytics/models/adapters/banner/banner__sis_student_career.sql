with ranked as (
    select
        sgbstdn_pidm,
        sgbstdn_camp_code,
        sgbstdn_term_code_admit,
        sgbstdn_admt_code,
        sgbstdn_stst_code,
        sgbstdn_term_code_eff,
        sgbstdn_activity_date,
        sgbstdn_user_id,
        coalesce(sgbstdn_levl_code, 'UG') as career_code,
        row_number() over (
            partition by sgbstdn_pidm, coalesce(sgbstdn_levl_code, 'UG')
            order by sgbstdn_term_code_eff asc
        ) as rn_first
    from {{ source('raw_banner', 'sgbstdn') }}
)

select
    cast(sgbstdn_pidm as bigint) as person_id,
    cast(career_code as varchar) as career_code,
    cast(1 as smallint) as career_seq,
    cast(null as varchar) as completed_term_code,
    cast(null as numeric(4, 3)) as cum_gpa,
    cast(0.0 as numeric(6, 2)) as cum_earned_credits,
    'BANNER' as source_system_code,
    cast(sgbstdn_activity_date as timestamp) as created_at,
    cast(sgbstdn_activity_date as timestamp) as updated_at,
    cast(sgbstdn_pidm as bigint) * 100 + case career_code
        when 'UG' then 1
        when 'GR' then 2
        when 'PB' then 3
        when 'LAW' then 4
        when 'MED' then 5
        else 9
    end as career_id,
    coalesce(sgbstdn_camp_code, 'CAMP_01') as student_campus_code,
    coalesce(sgbstdn_term_code_admit, sgbstdn_term_code_eff) as admit_term_code,
    coalesce(sgbstdn_admt_code, 'FTFT') as admit_type_code,
    case
        when sgbstdn_stst_code = 'AS' then 'ACTV'
        else coalesce(sgbstdn_stst_code, 'ACTV')
    end as career_status_code,
    coalesce(sgbstdn_user_id, 'BANNER') as source_user_id,
    coalesce(sgbstdn_user_id, 'BANNER') as created_by,
    coalesce(sgbstdn_user_id, 'BANNER') as updated_by
from ranked
where rn_first = 1
