{{ config(materialized='table', schema='silver') }}

with candidate_addresses as (
    select
        p.canonical_person_id,
        p.person_geo_hash,
        p.address_hash,
        p.home_state_code as state_code,
        p.home_county_fips as county_fips,
        p.home_postal_prefix as postal_prefix,
        'HOME' as address_type
    from {{ ref('int_person_pseudonym_crosswalk') }} as p
),

ranked_by_preset as (
    select
        h.hierarchy_preset,
        c.canonical_person_id,
        c.person_geo_hash,
        c.address_hash,
        c.address_type as selected_address_type,
        c.state_code as raw_state_code,
        c.county_fips as raw_county_fips,
        c.postal_prefix as raw_postal_prefix
    from {{ ref('seed_address_hierarchy_presets') }} as h
    inner join candidate_addresses as c
        on h.address_type = c.address_type
    qualify row_number() over (
        partition by h.hierarchy_preset, c.canonical_person_id
        order by h.priority_rank asc
    ) = 1
)

select
    r.hierarchy_preset,
    r.canonical_person_id,
    r.person_geo_hash,
    r.address_hash,
    r.selected_address_type,
    g.census_tract,
    g.census_block_group,
    g.geoid_tract_11,
    coalesce(g.county_fips, r.raw_county_fips) as resolved_county_fips,
    coalesce(c.state_code, r.raw_state_code) as resolved_state_code,
    coalesce(g.matched_lat, c.centroid_lat) as resolved_lat,
    coalesce(g.matched_lon, c.centroid_lon) as resolved_lon,
    coalesce(g.miles_to_campus, c.miles_to_campus) as resolved_miles_to_campus,
    coalesce(c.is_rural, false) as is_rural,
    coalesce(c.is_broadband_desert, false) as is_broadband_desert,
    case
        when g.geocode_precision in ('EXACT_STREET', 'INTERPOLATED_STREET') then g.geocode_precision
        when g.geocode_precision = 'ZCTA_FALLBACK' and c.county_fips is not null then 'ZCTA_FALLBACK'
        when c.county_fips is not null then 'COUNTY_FALLBACK'
        when r.raw_state_code = 'XX' or g.geocode_precision = 'UNMAPPED_NON_US' then 'UNMAPPED_NON_US'
        else 'UNMAPPED_MISSING'
    end as geocode_precision
from ranked_by_preset as r
left join {{ ref('dim_geocoded_addresses') }} as g
    on r.address_hash = g.address_hash
left join {{ ref('dim_geo_catchment') }} as c
    on coalesce(g.county_fips, r.raw_county_fips) = c.county_fips
