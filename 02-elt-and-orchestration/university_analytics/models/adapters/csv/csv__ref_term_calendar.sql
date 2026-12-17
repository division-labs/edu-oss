select
    cast(term_code as varchar) as term_code,
    cast(career_code as varchar) as career_code,
    cast(coverage_start_date as date) as coverage_start_date,
    cast(coverage_end_date as date) as coverage_end_date,
    cast(start_date as date) as start_date,
    cast(add_drop_deadline as date) as add_drop_deadline,
    cast(census_date as date) as census_date,
    cast(end_date as date) as end_date
from {{ source('raw_csv', 'term_calendar') }}
