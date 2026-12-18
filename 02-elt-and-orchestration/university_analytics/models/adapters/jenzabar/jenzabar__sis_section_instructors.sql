select
    'PRIMARY' as instructional_role_code,
    true as is_primary_instructor,
    cast(yr_cde || trm_cde as varchar) as term_code,
    cast(crs_cde as varchar) as crn,
    cast(id_num as bigint) as person_id,
    cast(coalesce(load_pct, 100.00) as numeric(5, 2)) as responsibility_pct,
    cast(least(greatest(coalesce(load_pct, 100.00) / 400.0, 0.01), 1.00) as numeric(4, 2))
        as workload_fte
from {{ source('raw_jenzabar', 'faculty_load_table') }}
