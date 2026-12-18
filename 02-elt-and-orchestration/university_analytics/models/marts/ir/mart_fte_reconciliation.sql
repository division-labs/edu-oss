select
    academic_year,
    term_code,
    career_code,
    student_campus_code,
    count(distinct canonical_person_id) as unduplicated_headcount,
    sum(case when enrollment_load_code = 'FT' then 1 else 0 end) as ft_career_records,
    sum(case when enrollment_load_code = 'PT' then 1 else 0 end) as pt_career_records,
    round(sum(fte_eligible_credits), 2) as total_fte_eligible_credits,
    round(sum(fte_ipeds_ef), 2) as fte_ipeds_ef,
    round(sum(fte_cds_onethird), 2) as fte_cds_onethird,
    round(sum(fte_budget_capped), 2) as fte_budget_capped,
    round(sum(fte_term_sch_equiv), 2) as fte_term_sch_equiv,
    round(sum(fte_ipeds_e12_annual_contrib), 2) as fte_ipeds_e12_annual_contrib
from {{ ref('int_student_fte_metrics') }}
group by 1, 2, 3, 4
