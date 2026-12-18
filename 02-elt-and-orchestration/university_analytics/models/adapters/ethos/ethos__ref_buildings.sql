select
    cast(coalesce(b.code, b.id) as varchar) as building_code,
    cast(coalesce(st.code, 'CAMP_01') as varchar) as campus_code,
    cast(coalesce(b.title, b.code, b.id) as varchar) as building_name,
    cast(1990 as smallint) as year_built,
    cast(null as smallint) as year_renovated,
    cast(80000 as integer) as asf_gross_sqft,
    cast(52000 as integer) as asf_instructional_sqft,
    cast(0.00 as numeric(12, 2)) as deferred_maintenance_usd,
    cast(0.150 as numeric(4, 3)) as facility_condition_index
from {{ source('raw_ethos', 'buildings') }} as b
left join {{ source('raw_ethos', 'sites') }} as st
    on json_extract_string(b.site, '$.id') = st.id
