select
    cast(slbbldg_bldg_code as varchar) as building_code,
    cast(coalesce(slbbldg_camp_code, 'CAMP_01') as varchar) as campus_code,
    cast(coalesce(slbbldg_desc, slbbldg_bldg_code) as varchar) as building_name,
    cast(1990 as smallint) as year_built,
    cast(null as smallint) as year_renovated,
    cast(80000 as integer) as asf_gross_sqft,
    cast(52000 as integer) as asf_instructional_sqft,
    cast(0.00 as numeric(12, 2)) as deferred_maintenance_usd,
    cast(0.150 as numeric(4, 3)) as facility_condition_index
from {{ source('raw_banner', 'slbbldg') }}
