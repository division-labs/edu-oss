{{ config(materialized='table', schema='silver') }}

with ccd as (
    select
        high_school_ceeb,
        nces_school_id,
        school_name,
        state_code,
        county_fips,
        enrollment_g9_g12,
        graduating_seniors_est,
        is_title_i,
        pct_frl,
        data_vintage
    from {{ source('raw_public', 'nces_ccd_feeder_schools') }}
),

geo as (
    select
        county_fips,
        miles_to_campus,
        is_rural,
        is_broadband_desert,
        svi_percentile
    from {{ ref('dim_geo_catchment') }}
)

select
    c.high_school_ceeb,
    c.nces_school_id,
    c.school_name,
    c.state_code,
    c.county_fips,
    c.enrollment_g9_g12,
    c.graduating_seniors_est,
    c.is_title_i,
    c.pct_frl,
    g.miles_to_campus,
    g.svi_percentile,
    c.data_vintage,
    coalesce(g.is_rural, false) as is_rural,
    coalesce(g.is_broadband_desert, false) as is_broadband_desert
from ccd as c
left join geo as g
    on c.county_fips = g.county_fips
