select
    true as is_living,
    true as is_degree_holder,
    true as is_solicitable,
    cast((hash(cp.id) & 9223372036854775807) as bigint) as constituent_id,
    cast(
        case
            when json_extract_string(cp.person, '$.id') is not null
                then (hash(json_extract_string(cp.person, '$.id')) & 9223372036854775807)
        end as bigint
    ) as person_id,
    cast(upper(coalesce(json_extract_string(cp.affiliation, '$.type'), 'ALUMNI')) as varchar)
        as constituent_type_code,
    cast(try_cast(json_extract_string(cp.affiliation, '$.classYear') as smallint) as smallint)
        as first_degree_year,
    cast('ARTS' as varchar) as primary_college_code,
    cast(0.00 as numeric(12, 2)) as lifetime_giving_usd,
    cast('BASE' as varchar) as wealth_rating_tier
from {{ source('raw_ethos', 'constituent_persons') }} as cp
