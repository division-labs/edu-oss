with census_records as (
    select
        person_id,
        canonical_person_id,
        career_id,
        career_code,
        term_code,
        academic_year,
        student_campus_code,
        enrollment_load_code,
        attempted_credits
    from {{ ref('int_student_term_cohort') }}
    where counts_in_census is TRUE
),

audit_credits as (
    select
        person_id,
        career_id,
        term_code,
        sum(
            case when reg_status_code = 'AU' then credit_hours_billed else 0.00 end
        ) as audit_credit_hours
    from {{ ref('stg_sis__enrollments') }}
    group by 1, 2, 3
)

select
    cr.person_id,
    cr.canonical_person_id,
    cr.career_id,
    cr.career_code,
    cr.term_code,
    cr.academic_year,
    cr.student_campus_code,
    cr.enrollment_load_code,
    cr.attempted_credits,
    greatest(
        0.00,
        cr.attempted_credits - coalesce(ac.audit_credit_hours, 0.00)
    ) as fte_eligible_credits,
    case
        when r_ipeds.include_non_degree is FALSE and cr.career_code = 'ND' then 0.0
        when cr.enrollment_load_code = 'FT' then 1.0
        else coalesce(r_ipeds.parttime_headcount_factor, 0.403543)
    end as fte_ipeds_ef,
    case
        when r_cds.include_non_degree is FALSE and cr.career_code = 'ND' then 0.0
        when cr.enrollment_load_code = 'FT' then 1.0
        else coalesce(r_cds.parttime_headcount_factor, 0.333333)
    end as fte_cds_onethird,
    case
        when cr.enrollment_load_code = 'FT' and r_bud.cap_ft_at_one is TRUE then 1.0
        else least(
            1.0,
            greatest(
                0.0,
                (cr.attempted_credits - coalesce(ac.audit_credit_hours, 0.00))
                / r_bud.fulltime_credit_threshold
            )
        )
    end as fte_budget_capped,
    greatest(
        0.0,
        (cr.attempted_credits - coalesce(ac.audit_credit_hours, 0.00))
        / r_sch.credit_divisor
    ) as fte_term_sch_equiv,
    greatest(
        0.0,
        (cr.attempted_credits - coalesce(ac.audit_credit_hours, 0.00))
        / r_e12.credit_divisor
    ) as fte_ipeds_e12_annual_contrib
from census_records as cr
left join audit_credits as ac
    on
        cr.person_id = ac.person_id
        and cr.career_id = ac.career_id
        and cr.term_code = ac.term_code
left join {{ ref('seed_fte_rules') }} as r_ipeds
    on
        cr.career_code = r_ipeds.career_code
        and r_ipeds.fte_methodology_code = 'IPEDS_EF_4YR_PUB'
        and r_ipeds.calendar_system = 'SEMESTER'
left join {{ ref('seed_fte_rules') }} as r_cds
    on
        cr.career_code = r_cds.career_code
        and r_cds.fte_methodology_code = 'CDS_ONE_THIRD'
        and r_cds.calendar_system = 'SEMESTER'
left join {{ ref('seed_fte_rules') }} as r_bud
    on
        cr.career_code = r_bud.career_code
        and r_bud.fte_methodology_code = 'BUDGET_TERM_CAPPED'
        and r_bud.calendar_system = 'SEMESTER'
left join {{ ref('seed_fte_rules') }} as r_sch
    on
        cr.career_code = r_sch.career_code
        and r_sch.fte_methodology_code = 'INSTR_SCH_TERM'
        and r_sch.calendar_system = 'SEMESTER'
left join {{ ref('seed_fte_rules') }} as r_e12
    on
        cr.career_code = r_e12.career_code
        and r_e12.fte_methodology_code = 'IPEDS_E12_ANNUAL'
        and r_e12.calendar_system = 'SEMESTER'
