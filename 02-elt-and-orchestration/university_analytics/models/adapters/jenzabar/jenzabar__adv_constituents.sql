select
    cast(null as bigint) as constituent_id,
    cast(null as bigint) as person_id,
    cast(null as varchar) as constituent_type_code,
    cast(null as smallint) as first_degree_year,
    cast(null as varchar) as primary_college_code,
    true as is_living,
    true as is_degree_holder,
    true as is_solicitable,
    cast(0.00 as numeric(12, 2)) as lifetime_giving_usd,
    cast(null as varchar) as wealth_rating_tier
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
