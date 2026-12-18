select
    true as is_hard_credit,
    cast(abs(hash(agbgift_pidm || '-' || agbgift_gift_no)) as bigint) as gift_id,
    cast(agbgift_pidm as bigint) as constituent_id,
    cast(coalesce(try_cast(agbgift_fisc_code as smallint), 2026) as smallint) as fiscal_year,
    cast(agbgift_gift_date as date) as gift_date,
    cast(coalesce(agbgift_gift_code, 'OUTRIGHT') as varchar) as gift_type_code,
    cast('ANNUAL_FUND' as varchar) as designation_purpose,
    cast('UNRESTRICTED' as varchar) as fund_restriction_type,
    cast(0.00 as numeric(12, 2)) as pledge_commitment_usd,
    cast(agbgift_amt_tot as numeric(12, 2)) as amount_usd
from {{ source('raw_banner', 'agbgift') }}
