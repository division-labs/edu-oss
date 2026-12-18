select
    true as is_living,
    true as is_degree_holder,
    true as is_solicitable,
    cast(apbcons_pidm as bigint) as constituent_id,
    cast(apbcons_pidm as bigint) as person_id,
    cast('ALUMNI' as varchar) as constituent_type_code,
    cast(try_cast(apbcons_pref_clas as smallint) as smallint) as first_degree_year,
    cast(coalesce(apbcons_coll_code_pref, 'ARTS') as varchar) as primary_college_code,
    cast(0.00 as numeric(12, 2)) as lifetime_giving_usd,
    cast('BASE' as varchar) as wealth_rating_tier
from {{ source('raw_banner', 'apbcons') }}
