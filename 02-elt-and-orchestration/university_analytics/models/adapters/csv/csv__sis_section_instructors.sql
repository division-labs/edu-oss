select
    cast(term_code as varchar) as term_code,
    cast(crn as varchar) as crn,
    cast(person_id as bigint) as person_id,
    cast(coalesce(instructional_role_code, 'PRIMARY') as varchar) as instructional_role_code,
    cast(coalesce(responsibility_pct, 100.00) as numeric(5, 2)) as responsibility_pct,
    cast(coalesce(workload_fte, 0.25) as numeric(4, 2)) as workload_fte,
    coalesce(cast(is_primary_instructor as boolean), true) as is_primary_instructor
from {{ source('raw_csv', 'section_instructors') }}
