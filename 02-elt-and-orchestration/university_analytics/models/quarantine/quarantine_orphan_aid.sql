{{ config(schema='quarantine') }}

with enrolled_persons as (
    select distinct person_id
    from {{ ref('stg_sis__term_records') }}
)

select
    fa.person_id,
    fa.aid_year,
    fa.fund_code,
    fa.disbursed_amount,
    'ORPHAN_DISBURSED_AID' as quarantine_reason_code,
    current_timestamp as quarantined_at
from {{ ref('stg_sis__financial_aid') }} as fa
left join enrolled_persons as ep
    on fa.person_id = ep.person_id
where
    fa.disbursed_amount > 0
    and ep.person_id is null
