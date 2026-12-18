select
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(abs(hash(emplid || '-UG')) as bigint) as career_id,
    cast(cohort_code as varchar) as cohort_code,
    cast(strm as varchar) as cohort_term_code,
    cast(null as varchar) as end_term_code,
    (coalesce(eff_status, 'A') = 'A') as is_active
from {{ source('raw_peoplesoft', 'ps_stdnt_cohort') }}
