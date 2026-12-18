select
    'BILLED' as charge_status_code,
    true as is_frozen,
    cast(abs(hash(t.tbraccd_pidm || '-' || t.tbraccd_tran_number)) as bigint) as charge_id,
    cast(t.tbraccd_pidm as bigint) as person_id,
    cast(t.tbraccd_term_code as varchar) as term_code,
    cast(coalesce(try_cast(left(t.tbraccd_term_code, 4) as smallint), 2025) + 1 as smallint)
        as fiscal_year,
    cast(t.tbraccd_detail_code as varchar) as charge_code,
    cast(t.tbraccd_effective_date as date) as charge_date,
    cast(t.tbraccd_amount as numeric(10, 2)) as gross_amount,
    cast(0.00 as numeric(10, 2)) as waiver_amount,
    cast(0.00 as numeric(10, 2)) as refund_amount,
    cast(t.tbraccd_amount as numeric(10, 2)) as net_billed_amount,
    cast(t.tbraccd_pidm as bigint) * 100 + 1 as career_id
from {{ source('raw_banner', 'tbraccd') }} as t
left join {{ source('raw_banner', 'tbbdetc') }} as d
    on t.tbraccd_detail_code = d.tbbdetc_detail_code
where coalesce(upper(d.tbbdetc_type_ind), 'C') = 'C'
