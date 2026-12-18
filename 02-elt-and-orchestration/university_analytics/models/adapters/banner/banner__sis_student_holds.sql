select
    true as blocks_registration,
    false as blocks_transcript,
    cast(abs(hash(sprhold_pidm || '-' || sprhold_hldd_code || '-' || sprhold_from_date)) as bigint)
        as hold_id,
    cast(sprhold_pidm as bigint) as person_id,
    cast('202530' as varchar) as term_code,
    cast(sprhold_hldd_code as varchar) as hold_type_code,
    cast(
        case
            when sprhold_amount_owed is not null and sprhold_amount_owed > 0 then 'FINANCIAL'
            else 'ADVISING'
        end as varchar
    ) as hold_category,
    cast(sprhold_amount_owed as numeric(10, 2)) as amount_owed_usd,
    cast(sprhold_from_date as timestamp) as placed_at,
    cast(sprhold_to_date as timestamp) as released_at,
    cast(null as varchar) as release_reason_code
from {{ source('raw_banner', 'sprhold') }}
