select distinct
    cast(crse_grade_input as varchar) as grade_code,
    cast(coalesce(grade_points, 0.0) as numeric(4, 2)) as grade_points,
    (coalesce(include_in_gpa, 'N') = 'Y') as counts_in_gpa,
    (coalesce(earn_credit, 'N') = 'Y') as counts_as_earned,
    (cast(crse_grade_input as varchar) in ('D', 'D+', 'D-', 'F', 'W', 'WF')) as counts_as_dfw
from {{ source('raw_peoplesoft', 'ps_grade_tbl') }}
