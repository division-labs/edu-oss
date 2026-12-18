select
    'UG' as career_code,
    cast(y.trm_begin_dte as date) as coverage_start_date,
    cast(y.trm_end_dte as date) as coverage_end_date,
    cast(y.trm_begin_dte as date) as start_date,
    cast(y.trm_end_dte as date) as end_date,
    cast(ov.midterm_date as date) as midterm_date,
    cast(y.yr_cde as varchar) || cast(y.trm_cde as varchar) as term_code,
    cast(y.trm_begin_dte as date) + interval '10 days' as add_drop_deadline,
    coalesce(
        ov.census_date,
        cast(coalesce(y.census_dte, cast(y.trm_begin_dte as date) + interval '14 days') as date)
    ) as census_date
from {{ source('raw_jenzabar', 'year_term_table') }} as y
left join {{ ref('seed_term_calendar_overrides') }} as ov
    on
        (cast(y.yr_cde as varchar) || cast(y.trm_cde as varchar)) = ov.term_code
        and ov.career_code = 'UG'
