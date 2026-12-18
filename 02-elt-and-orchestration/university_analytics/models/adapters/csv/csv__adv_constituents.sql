select
    cast(constituent_id as bigint) as constituent_id,
    cast(person_id as bigint) as person_id,
    cast(constituent_type_code as varchar) as constituent_type_code,
    cast(first_degree_year as smallint) as first_degree_year,
    cast(primary_college_code as varchar) as primary_college_code,
    cast(coalesce(lifetime_giving_usd, 0.00) as numeric(12, 2)) as lifetime_giving_usd,
    cast(wealth_rating_tier as varchar) as wealth_rating_tier,
    coalesce(cast(is_living as boolean), true) as is_living,
    coalesce(cast(is_degree_holder as boolean), true) as is_degree_holder,
    coalesce(cast(is_solicitable as boolean), true) as is_solicitable
from {{ source('raw_csv', 'adv_constituents') }}
