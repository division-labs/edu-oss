select distinct
    cast(shrgrde_code as varchar) as grade_code,
    cast(coalesce(shrgrde_quality_points, 0.0) as numeric(4, 2)) as grade_points,
    (coalesce(shrgrde_gpa_ind, 'N') = 'Y') as counts_in_gpa,
    (coalesce(shrgrde_completed_ind, 'N') = 'Y') as counts_as_earned,
    (
        cast(shrgrde_code as varchar) in ('D', 'D+', 'D-', 'F', 'W', 'WF')
        or coalesce(shrgrde_passed_ind, 'Y') = 'N'
    ) as counts_as_dfw
from {{ source('raw_banner', 'shrgrde') }}
