select
    false as is_third_party_sponsor,
    false as is_bad_debt_writeoff,
    cast(abs(hash(t.tbraccd_pidm || '-' || t.tbraccd_tran_number)) as bigint) as payment_id,
    cast(t.tbraccd_pidm as bigint) as person_id,
    cast(t.tbraccd_term_code as varchar) as term_code,
    cast(t.tbraccd_effective_date as date) as payment_date,
    cast(t.tbraccd_detail_code as varchar) as payment_source_code,
    cast(abs(t.tbraccd_amount) as numeric(10, 2)) as amount_usd
from {{ source('raw_banner', 'tbraccd') }} as t
inner join {{ source('raw_banner', 'tbbdetc') }} as d
    on t.tbraccd_detail_code = d.tbbdetc_detail_code
where upper(d.tbbdetc_type_ind) = 'P'
