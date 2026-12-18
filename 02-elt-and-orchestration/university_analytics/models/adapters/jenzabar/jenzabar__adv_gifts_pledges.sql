select
    cast(null as bigint) as gift_id,
    cast(null as bigint) as constituent_id,
    cast(null as smallint) as fiscal_year,
    cast(null as date) as gift_date,
    cast(null as varchar) as gift_type_code,
    cast(null as varchar) as designation_purpose,
    cast(null as varchar) as fund_restriction_type,
    true as is_hard_credit,
    cast(0.00 as numeric(12, 2)) as pledge_commitment_usd,
    cast(null as numeric(12, 2)) as amount_usd
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
