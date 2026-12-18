-- Faculty appointment FTE and primary department split percentages must remain bounded
select
    person_id,
    term_code,
    fte_allocation,
    primary_dept_fte_pct
from {{ ref('stg_sis__faculty_appointments') }}
where
    fte_allocation <= 0
    or fte_allocation > 1.00
    or primary_dept_fte_pct <= 0
    or primary_dept_fte_pct > 100.00
