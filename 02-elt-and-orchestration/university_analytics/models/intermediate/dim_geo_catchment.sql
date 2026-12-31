{{ config(materialized='table', schema='silver') }}

with acs as (
    select
        county_fips,
        zcta,
        postal_prefix,
        county_name,
        state_code,
        median_household_income,
        pct_bachelors_plus,
        gini_index,
        pct_broadband_access,
        pct_poverty,
        youth_pop_10_19,
        youth_cliff_pct_change_10yr,
        adult_scnc_pop_25_plus,
        pct_adult_scnc,
        data_vintage as acs_vintage
    from {{ source('raw_public', 'acs_geo_demographics') }}
),

spatial as (
    select
        county_fips,
        centroid_lat,
        centroid_lon,
        ruca_code,
        svi_percentile,
        miles_to_campus,
        is_rural,
        is_broadband_desert,
        geojson_point,
        data_vintage as spatial_vintage
    from {{ source('raw_public', 'geo_catchment_spatial') }}
)

select
    a.county_fips,
    a.zcta,
    a.postal_prefix,
    a.county_name,
    a.state_code,
    a.median_household_income,
    a.pct_bachelors_plus,
    a.gini_index,
    a.pct_broadband_access,
    a.pct_poverty,
    a.youth_pop_10_19,
    a.youth_cliff_pct_change_10yr,
    a.adult_scnc_pop_25_plus,
    a.pct_adult_scnc,
    s.centroid_lat,
    s.centroid_lon,
    s.ruca_code,
    s.svi_percentile,
    s.miles_to_campus,
    s.geojson_point,
    a.acs_vintage,
    s.spatial_vintage,
    coalesce(s.is_rural, false) as is_rural,
    coalesce(s.is_broadband_desert, a.pct_broadband_access < 80.0) as is_broadband_desert
from acs as a
left join spatial as s
    on a.county_fips = s.county_fips
