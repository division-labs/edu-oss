select
    cast(coalesce(b.code, b.id) as varchar) as hall_code,
    cast(coalesce(st.code, 'CAMP_01') as varchar) as campus_code,
    cast(coalesce(b.title, b.code, b.id) as varchar) as hall_name,
    cast('SUITE' as varchar) as hall_tier,
    cast(400 as integer) as design_bed_capacity,
    cast(0 as integer) as offline_maintenance_beds,
    cast(4000.00 as numeric(8, 2)) as term_rate_usd,
    cast(2010 as smallint) as year_built
from {{ source('raw_ethos', 'buildings') }} as b
left join {{ source('raw_ethos', 'sites') }} as st
    on json_extract_string(b.site, '$.id') = st.id
where lower(coalesce(b.code, '')) like '%rh%' or lower(coalesce(b.title, '')) like '%hall%'
