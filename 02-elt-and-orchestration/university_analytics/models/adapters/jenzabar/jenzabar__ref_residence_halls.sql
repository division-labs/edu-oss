select
    cast(null as varchar) as hall_code,
    cast(null as varchar) as campus_code,
    cast(null as varchar) as hall_name,
    cast(null as varchar) as hall_tier,
    cast(null as integer) as design_bed_capacity,
    cast(0 as integer) as offline_maintenance_beds,
    cast(null as numeric(8, 2)) as term_rate_usd,
    cast(null as smallint) as year_built
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
