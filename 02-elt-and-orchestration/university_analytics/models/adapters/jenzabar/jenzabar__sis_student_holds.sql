select
    true as blocks_registration,
    false as blocks_transcript,
    cast(abs(hash(id_num || '-' || hold_cde || '-' || hold_dte)) as bigint) as hold_id,
    cast(id_num as bigint) as person_id,
    cast('202530' as varchar) as term_code,
    cast(hold_cde as varchar) as hold_type_code,
    cast(
        case
            when hold_amt is not null and hold_amt > 0 then 'FINANCIAL'
            else 'ADVISING'
        end as varchar
    ) as hold_category,
    cast(hold_amt as numeric(10, 2)) as amount_owed_usd,
    cast(hold_dte as timestamp) as placed_at,
    cast(hold_release_dte as timestamp) as released_at,
    cast(null as varchar) as release_reason_code
from {{ source('raw_jenzabar', 'hold_tran') }}
