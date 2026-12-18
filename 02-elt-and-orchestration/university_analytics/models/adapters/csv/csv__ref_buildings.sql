select
    cast(building_code as varchar) as building_code,
    cast(campus_code as varchar) as campus_code,
    cast(building_name as varchar) as building_name,
    cast(year_built as smallint) as year_built,
    cast(year_renovated as smallint) as year_renovated,
    cast(asf_gross_sqft as integer) as asf_gross_sqft,
    cast(asf_instructional_sqft as integer) as asf_instructional_sqft,
    cast(coalesce(deferred_maintenance_usd, 0.00) as numeric(12, 2))
        as deferred_maintenance_usd,
    cast(coalesce(facility_condition_index, 0.150) as numeric(4, 3)) as facility_condition_index
from {{ source('raw_csv', 'buildings') }}
