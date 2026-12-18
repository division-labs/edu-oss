select
    true as blocks_registration,
    false as blocks_transcript,
    cast((hash(ph.id) & 9223372036854775807) as bigint) as hold_id,
    cast((hash(json_extract_string(ph.person, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast('202530' as varchar) as term_code,
    cast(coalesce(pht.code, 'FIN_BURSAR') as varchar) as hold_type_code,
    cast(upper(coalesce(pht.category, 'FINANCIAL')) as varchar) as hold_category,
    cast(null as numeric(10, 2)) as amount_owed_usd,
    cast(try_cast(ph.start_on as timestamp) as timestamp) as placed_at,
    cast(try_cast(ph.end_on as timestamp) as timestamp) as released_at,
    cast(null as varchar) as release_reason_code
from {{ source('raw_ethos', 'person_holds') }} as ph
left join {{ source('raw_ethos', 'person_hold_types') }} as pht
    on json_extract_string(ph.type, '$.id') = pht.id
