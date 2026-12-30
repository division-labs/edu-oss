{{ config(materialized='table', schema='gold') }}

-- Regional Enrollment Cliff & Geospatial Catchment Mart.
-- Resolves student admissions funnel strictly under HOME_ORIGIN preset joined to ACS, WICHE, RUCA/SVI, and CCD feeders.

with origin_addresses as (
    select
        canonical_person_id,
        resolved_county_fips,
        resolved_state_code,
        geocode_precision
    from {{ ref('int_person_address_resolved') }}
    where hierarchy_preset = 'HOME_ORIGIN'
),

admissions_with_origin as (
    select
        a.admit_term_code,
        a.intended_campus_code,
        a.is_prospect,
        a.is_applied,
        a.is_admitted,
        a.is_confirmed,
        a.is_matriculated,
        a.is_melted,
        coalesce(o.resolved_county_fips, 'UNMAPPED') as county_fips,
        coalesce(o.resolved_state_code, 'XX') as state_code
    from {{ ref('stg_sis__admissions') }} as a
    inner join {{ ref('stg_sis__students') }} as s
        on a.person_id = s.person_id
    left join origin_addresses as o
        on coalesce(s.merged_into_person_id, s.person_id) = o.canonical_person_id
),

funnel_by_county as (
    select
        admit_term_code,
        intended_campus_code,
        county_fips,
        state_code,
        sum(case when is_prospect then 1 else 0 end) as prospects_n,
        sum(case when is_applied then 1 else 0 end) as applicants_n,
        sum(case when is_admitted then 1 else 0 end) as admits_n,
        sum(case when is_confirmed then 1 else 0 end) as confirmed_n,
        sum(case when is_matriculated then 1 else 0 end) as enrolled_n,
        sum(case when is_melted then 1 else 0 end) as melted_n
    from admissions_with_origin
    group by 1, 2, 3, 4
),

feeder_by_county as (
    select
        county_fips,
        count(*) as feeder_hs_count,
        sum(enrollment_g9_g12) as feeder_hs_enrollment_g9_g12,
        sum(graduating_seniors_est) as feeder_hs_graduating_seniors_est,
        sum(case when is_title_i then 1 else 0 end) as title_i_feeder_count
    from {{ ref('dim_feeder_high_schools') }}
    group by 1
)

select
    f.admit_term_code,
    f.intended_campus_code,
    f.county_fips,
    f.state_code,
    g.county_name,
    g.zcta,
    f.prospects_n,
    f.applicants_n,
    f.admits_n,
    f.confirmed_n,
    f.enrolled_n,
    f.melted_n,
    g.median_household_income,
    g.pct_bachelors_plus,
    g.pct_broadband_access,
    g.pct_poverty,
    g.youth_pop_10_19,
    g.youth_cliff_pct_change_10yr,
    g.adult_scnc_pop_25_plus,
    g.pct_adult_scnc,
    g.ruca_code,
    g.svi_percentile,
    g.miles_to_campus,
    g.centroid_lat,
    g.centroid_lon,
    g.geojson_point,
    st.wiche_hs_grads_pct_change_10yr,
    coalesce(g.is_rural, false) as is_rural,
    coalesce(g.is_broadband_desert, false) as is_broadband_desert,
    coalesce(fd.feeder_hs_count, 0) as feeder_hs_count,
    coalesce(fd.feeder_hs_enrollment_g9_g12, 0) as feeder_hs_enrollment_g9_g12,
    coalesce(fd.feeder_hs_graduating_seniors_est, 0) as feeder_hs_graduating_seniors_est,
    coalesce(fd.title_i_feeder_count, 0) as title_i_feeder_count,
    {{ ferpa_suppress_count('f.enrolled_n') }} as enrolled_n_suppressed,
    round(100.0 * f.admits_n / nullif(f.applicants_n, 0), 2) as admit_rate_pct,
    round(100.0 * f.enrolled_n / nullif(f.admits_n, 0), 2) as yield_rate_pct,
    round(100.0 * f.melted_n / nullif(f.confirmed_n, 0), 2) as summer_melt_rate_pct
from funnel_by_county as f
left join {{ ref('dim_geo_catchment') }} as g
    on f.county_fips = g.county_fips
left join {{ ref('dim_state_higher_ed_benchmarks') }} as st
    on f.state_code = st.state_code
left join feeder_by_county as fd
    on f.county_fips = fd.county_fips
