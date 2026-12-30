{{ config(materialized='table', schema='silver') }}

with oews as (
    select
        cip_code_6,
        soc_code,
        soc_title,
        regional_employment,
        projected_growth_10yr_pct,
        median_annual_wage,
        p25_annual_wage,
        p75_annual_wage,
        data_vintage
    from {{ source('raw_public', 'bls_oews_labor') }}
),

latest_cpi as (
    select
        calendar_year as cpi_reference_year,
        cpi_u_annual_avg,
        deflator_to_2025,
        higher_ed_eci_index,
        higher_ed_eci_yoy_pct
    from {{ source('raw_public', 'bls_cpi_u_deflators') }}
    qualify row_number() over (order by calendar_year desc) = 1
)

select
    o.cip_code_6,
    o.soc_code,
    o.soc_title,
    o.regional_employment,
    o.projected_growth_10yr_pct,
    o.median_annual_wage,
    o.p25_annual_wage,
    o.p75_annual_wage,
    c.cpi_reference_year,
    c.higher_ed_eci_index,
    c.higher_ed_eci_yoy_pct,
    o.data_vintage,
    round(o.median_annual_wage * coalesce(c.deflator_to_2025, 1.0), 0) as real_2025_median_wage,
    coalesce(c.deflator_to_2025, 1.0) as cpi_deflator_to_2025
from oews as o
left join latest_cpi as c
    on true
