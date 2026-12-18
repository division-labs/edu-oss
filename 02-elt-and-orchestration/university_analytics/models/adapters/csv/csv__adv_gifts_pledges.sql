select
    cast(gift_id as bigint) as gift_id,
    cast(constituent_id as bigint) as constituent_id,
    cast(fiscal_year as smallint) as fiscal_year,
    cast(gift_date as date) as gift_date,
    cast(gift_type_code as varchar) as gift_type_code,
    cast(designation_purpose as varchar) as designation_purpose,
    cast(fund_restriction_type as varchar) as fund_restriction_type,
    cast(coalesce(pledge_commitment_usd, 0.00) as numeric(12, 2)) as pledge_commitment_usd,
    cast(amount_usd as numeric(12, 2)) as amount_usd,
    coalesce(cast(is_hard_credit as boolean), true) as is_hard_credit
from {{ source('raw_csv', 'adv_gifts_pledges') }}
