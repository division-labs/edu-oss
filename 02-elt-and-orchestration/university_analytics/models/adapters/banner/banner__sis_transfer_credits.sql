select
    'TRNS' as credit_source_type_code,
    true as is_applied_to_degree,
    cast(
        abs(hash(shrtrce_pidm || '-' || shrtrce_trit_seq_no || '-' || shrtrce_seq_no)) as bigint
    ) as transfer_credit_id,
    cast(shrtrce_pidm as bigint) as person_id,
    cast(shrtrce_term_code_eff as varchar) as applied_term_code,
    cast(null as varchar) as source_institution_ceeb,
    cast(
        coalesce(shrtrce_subj_code, '') || ' ' || coalesce(shrtrce_crse_numb, '') as varchar
    ) as source_course_code,
    cast(
        abs(hash(coalesce(shrtrce_subj_code, '') || '-' || coalesce(shrtrce_crse_numb, '')))
        as bigint
    ) as equivalent_course_id,
    cast(coalesce(shrtrce_credit_hours, 0.00) as numeric(5, 2)) as credits_attempted,
    cast(coalesce(shrtrce_credit_hours, 0.00) as numeric(5, 2)) as credits_accepted,
    cast(shrtrce_grde_code as varchar) as transfer_grade,
    cast(shrtrce_pidm as bigint) * 100 + case coalesce(shrtrce_levl_code, 'UG')
        when 'UG' then 1
        when 'GR' then 2
        else 9
    end as career_id
from {{ source('raw_banner', 'shrtrce') }}
