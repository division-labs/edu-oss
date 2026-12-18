with terms as (
    select
        code,
        start_on,
        end_on,
        census_dates,
        json_extract_string(category, '$.type') as category_type
    from {{ source('raw_ethos', 'academic_periods') }}
    where coalesce(json_extract_string(category, '$.type'), 'term') = 'term'
),

levels as (
    select distinct cast(code as varchar) as career_code
    from {{ source('raw_ethos', 'academic_levels') }}
)

select
    cast(t.code as varchar) as term_code,
    cast(coalesce(l.career_code, 'UG') as varchar) as career_code,
    cast(try_cast(t.start_on as date) as date) as coverage_start_date,
    cast(try_cast(t.end_on as date) as date) as coverage_end_date,
    cast(try_cast(t.start_on as date) as date) as start_date,
    cast(try_cast(t.start_on as date) + interval '7 days' as date) as add_drop_deadline,
    cast(
        coalesce(
            ov.census_date,
            try_cast(json_extract_string(t.census_dates, '$[0]') as date),
            try_cast(t.start_on as date) + interval '14 days'
        ) as date
    ) as census_date,
    cast(try_cast(t.end_on as date) as date) as end_date,
    cast(ov.midterm_date as date) as midterm_date
from terms as t
cross join levels as l
left join {{ ref('seed_term_calendar_overrides') }} as ov
    on
        cast(t.code as varchar) = ov.term_code
        and cast(coalesce(l.career_code, 'UG') as varchar) = ov.career_code
