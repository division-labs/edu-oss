select
    cast(hall_code as varchar) as hall_code,
    cast(campus_code as varchar) as campus_code,
    cast(hall_name as varchar) as hall_name,
    cast(hall_tier as varchar) as hall_tier,
    cast(design_bed_capacity as integer) as design_bed_capacity,
    cast(coalesce(offline_maintenance_beds, 0) as integer) as offline_maintenance_beds,
    cast(term_rate_usd as numeric(8, 2)) as term_rate_usd,
    cast(year_built as smallint) as year_built
from {{ source('raw_csv', 'residence_halls') }}
