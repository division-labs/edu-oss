select
    cast(strm as varchar) as term_code,
    cast(term_begin_dt as date) as coverage_start_date,
    cast(term_end_dt as date) as coverage_end_date,
    cast(term_begin_dt as date) as start_date,
    cast(coalesce(census_dt, cast(term_begin_dt as date) + interval '14 days') as date)
        as census_date,
    cast(term_end_dt as date) as end_date,
    case acad_career
        when 'UGRD' then 'UG'
        when 'GRAD' then 'GR'
        else coalesce(acad_career, 'UG')
    end as career_code,
    cast(term_begin_dt as date) + interval '10 days' as add_drop_deadline
from {{ source('raw_peoplesoft', 'ps_term_tbl') }}
