with ps_cal as (
    select
        cast(strm as varchar) as term_code,
        cast(term_begin_dt as date) as coverage_start_date,
        cast(term_end_dt as date) as coverage_end_date,
        cast(term_begin_dt as date) as start_date,
        cast(term_end_dt as date) as end_date,
        cast(coalesce(census_dt, cast(term_begin_dt as date) + interval '14 days') as date)
            as erp_census_date,
        case acad_career
            when 'UGRD' then 'UG'
            when 'GRAD' then 'GR'
            else coalesce(acad_career, 'UG')
        end as career_code,
        cast(term_begin_dt as date) + interval '10 days' as add_drop_deadline
    from {{ source('raw_peoplesoft', 'ps_term_tbl') }}
)

select
    p.term_code,
    p.coverage_start_date,
    p.coverage_end_date,
    p.start_date,
    p.end_date,
    p.career_code,
    p.add_drop_deadline,
    cast(ov.midterm_date as date) as midterm_date,
    coalesce(ov.census_date, p.erp_census_date) as census_date
from ps_cal as p
left join {{ ref('seed_term_calendar_overrides') }} as ov
    on
        p.term_code = ov.term_code
        and p.career_code = ov.career_code
