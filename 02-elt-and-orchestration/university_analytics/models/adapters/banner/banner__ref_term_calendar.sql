select
    'UG' as career_code,
    cast(t.stvterm_code as varchar) as term_code,
    cast(t.stvterm_start_date as date) as coverage_start_date,
    cast(t.stvterm_end_date as date) as coverage_end_date,
    cast(t.stvterm_start_date as date) as start_date,
    cast(t.stvterm_end_date as date) as end_date,
    cast(ov.midterm_date as date) as midterm_date,
    cast(t.stvterm_start_date as date) + interval '10 days' as add_drop_deadline,
    coalesce(
        ov.census_date,
        cast(t.stvterm_start_date as date) + interval '14 days'
    ) as census_date
from {{ source('raw_banner', 'stvterm') }} as t
left join {{ ref('seed_term_calendar_overrides') }} as ov
    on
        cast(t.stvterm_code as varchar) = ov.term_code
        and ov.career_code = 'UG'
