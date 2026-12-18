select
    true as is_hard_credit,
    cast((hash(c.id) & 9223372036854775807) as bigint) as gift_id,
    cast(
        (
            hash(
                json_extract_string(
                    c.allocations,
                    '$[0].donor.constituent.id'
                )
            ) & 9223372036854775807
        ) as bigint
    ) as constituent_id,
    cast(
        coalesce(
            year(try_cast(json_extract_string(c.activity_dates, '$[0].date') as date)),
            2026
        ) as smallint
    ) as fiscal_year,
    cast(
        coalesce(
            try_cast(json_extract_string(c.activity_dates, '$[0].date') as date),
            current_date
        ) as date
    ) as gift_date,
    cast(upper(coalesce(c.type, 'OUTRIGHT')) as varchar) as gift_type_code,
    cast('ANNUAL_FUND' as varchar) as designation_purpose,
    cast('UNRESTRICTED' as varchar) as fund_restriction_type,
    cast(0.00 as numeric(12, 2)) as pledge_commitment_usd,
    cast(
        coalesce(
            try_cast(json_extract_string(c.amounts, '$.total.value') as numeric(12, 2)),
            0.00
        ) as numeric(12, 2)
    ) as amount_usd
from {{ source('raw_ethos', 'contributions') }} as c
