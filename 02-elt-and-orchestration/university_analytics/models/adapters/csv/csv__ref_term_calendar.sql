with csv_cal as (
    select
        cast(term_code as varchar) as term_code,
        cast(career_code as varchar) as career_code,
        cast(coverage_start_date as date) as coverage_start_date,
        cast(coverage_end_date as date) as coverage_end_date,
        cast(start_date as date) as start_date,
        cast(add_drop_deadline as date) as add_drop_deadline,
        cast(census_date as date) as erp_census_date,
        cast(midterm_date as date) as erp_midterm_date,
        cast(end_date as date) as end_date
    from {{ source('raw_csv', 'term_calendar') }}
)

select
    c.term_code,
    c.career_code,
    c.coverage_start_date,
    c.coverage_end_date,
    c.start_date,
    c.add_drop_deadline,
    c.end_date,
    coalesce(ov.census_date, c.erp_census_date) as census_date,
    coalesce(ov.midterm_date, c.erp_midterm_date) as midterm_date
from csv_cal as c
left join {{ ref('seed_term_calendar_overrides') }} as ov
    on
        c.term_code = ov.term_code
        and c.career_code = ov.career_code
