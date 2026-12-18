-- National Study of Instructional Costs and Productivity (Delaware Cost Study)
with dept_sch as (
    select
        rt.academic_year,
        e.college_code,
        e.dept_code,
        e.course_level_code,
        left(e.cip_code_6, 5) as cip_code_4,
        round(sum(e.credit_hours_billed), 2) as sch_delivered
    from {{ ref('stg_sis__enrollments') }} as e
    inner join {{ sis_source('ref_terms') }} as rt
        on e.term_code = rt.term_code
    where
        e.counts_in_census is TRUE
        and e.is_primary_component is TRUE
    group by 1, 2, 3, 4, 5
),

dept_faculty as (
    select
        rt.academic_year,
        fa.primary_college_code as college_code,
        fa.primary_dept_code as dept_code,
        round(sum(fa.fte_allocation), 2) as faculty_fte,
        round(sum(coalesce(fa.salary_base_annual, 0.00)), 2) as direct_faculty_salary_usd
    from {{ ref('stg_sis__faculty_appointments') }} as fa
    inner join {{ sis_source('ref_terms') }} as rt
        on fa.term_code = rt.term_code
    where fa.ipeds_hr_category = 'INSTRUCTION'
    group by 1, 2, 3
)

select
    ds.academic_year,
    ds.college_code,
    ds.dept_code,
    ds.cip_code_4,
    ds.course_level_code,
    ds.sch_delivered,
    df.faculty_fte,
    df.direct_faculty_salary_usd,
    round(ds.sch_delivered / nullif(df.faculty_fte, 0), 2) as sch_per_faculty_fte,
    round(df.direct_faculty_salary_usd / nullif(ds.sch_delivered, 0), 2)
        as direct_instructional_cost_per_sch,
    '{{ invocation_id }}' as invocation_id
from dept_sch as ds
left join dept_faculty as df
    on
        ds.academic_year = df.academic_year
        and ds.college_code = df.college_code
        and ds.dept_code = df.dept_code
