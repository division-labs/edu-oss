select distinct
    cast(grade_cde as varchar) as grade_code,
    cast(coalesce(quality_pnts, 0.0) as numeric(4, 2)) as grade_points,
    (coalesce(gpa_ind, 'N') = 'Y') as counts_in_gpa,
    (coalesce(earn_cred_ind, 'N') = 'Y') as counts_as_earned,
    (cast(grade_cde as varchar) in ('D', 'D+', 'D-', 'F', 'W', 'WF')) as counts_as_dfw
from {{ source('raw_jenzabar', 'grade_scale_def') }}
