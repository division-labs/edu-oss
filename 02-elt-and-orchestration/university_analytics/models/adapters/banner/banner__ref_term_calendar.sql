select
    cast(t.stvterm_code as varchar) as term_code,
    'UG' as career_code,
    cast(t.stvterm_start_date as date) as coverage_start_date,
    cast(t.stvterm_end_date as date) as coverage_end_date,
    cast(t.stvterm_start_date as date) as start_date,
    cast(t.stvterm_end_date as date) as end_date,
    cast(t.stvterm_start_date as date) + interval '10 days' as add_drop_deadline,
    cast(t.stvterm_start_date as date) + interval '14 days' as census_date
from {{ source('raw_banner', 'stvterm') }} as t
