select
    'UG' as career_code,
    cast(trm_begin_dte as date) as coverage_start_date,
    cast(trm_end_dte as date) as coverage_end_date,
    cast(trm_begin_dte as date) as start_date,
    cast(coalesce(census_dte, cast(trm_begin_dte as date) + interval '14 days') as date)
        as census_date,
    cast(trm_end_dte as date) as end_date,
    cast(yr_cde as varchar) || cast(trm_cde as varchar) as term_code,
    cast(trm_begin_dte as date) + interval '10 days' as add_drop_deadline
from {{ source('raw_jenzabar', 'year_term_table') }}
