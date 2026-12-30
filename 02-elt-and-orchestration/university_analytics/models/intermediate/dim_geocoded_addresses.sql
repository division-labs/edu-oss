{{ config(materialized='table', schema='silver') }}

select
    address_hash,
    match_status,
    match_type,
    geocode_precision,
    postal_code_5,
    matched_lat,
    matched_lon,
    state_fips,
    county_fips,
    census_tract,
    census_block_group,
    geoid_tract_11,
    miles_to_campus,
    geojson_point,
    geocoded_vintage
from {{ source('raw_public', 'census_geocoded_addresses') }}
