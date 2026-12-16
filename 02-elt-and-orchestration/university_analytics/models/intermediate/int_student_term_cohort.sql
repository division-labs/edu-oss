select
    tr.person_id,
    ce.canonical_person_id,
    tr.career_id,
    ce.career_code,
    tr.term_code,
    t.term_seq,
    t.major_term_seq,
    t.academic_year,
    t.academic_year_label,
    tr.student_campus_code,
    tr.student_type_code,
    tr.enrollment_status_code,
    tr.counts_as_enrolled,
    tr.counts_in_census,
    tr.is_term_withdrawal,
    tr.enrollment_load_code,
    tr.residency_code,
    tr.attempted_credits,
    tr.earned_credits,
    tr.term_gpa,
    tr.cum_gpa,
    tr.is_pell_eligible,
    ce.cohort_term_code,
    ce.cohort_academic_year,
    ce.cohort_admit_type_code,
    ce.entry_college_code,
    ce.is_entry_pell_eligible,
    ce.is_entry_first_gen,
    ce.ipeds_race_ethnicity_code,
    ce.sex_code,
    pps.program_code,
    pps.plan_code,
    pps.college_code,
    pps.dept_code,
    pps.cip_code_6,
    pps.offering_status_code,
    tr.is_frozen,
    tr.updated_at,
    sum(tr.earned_credits) over (
        partition by tr.person_id, tr.career_id
        order by t.term_seq
        rows between unbounded preceding and current row
    ) as cum_inst_earned_credits,
    sum(tr.attempted_credits) over (
        partition by tr.person_id, tr.career_id
        order by t.term_seq
        rows between unbounded preceding and current row
    ) as cum_inst_attempted_credits,
    (
        tr.cum_gpa < 2.00
        or (
            sum(tr.attempted_credits) over (
                partition by tr.person_id, tr.career_id
                order by t.term_seq
                rows between unbounded preceding and current row
            ) > 0
            and (
                sum(tr.earned_credits)
                    over (
                        partition by tr.person_id, tr.career_id
                        order by t.term_seq
                        rows between unbounded preceding and current row
                    )
                / sum(tr.attempted_credits) over (
                    partition by tr.person_id, tr.career_id
                    order by t.term_seq
                    rows between unbounded preceding and current row
                )
            ) < 0.67
        )
    ) as is_sap_early_warning
from {{ ref('stg_sis__term_records') }} as tr
inner join {{ ref('int_cohort_entry') }} as ce
    on tr.person_id = ce.person_id and tr.career_id = ce.career_id
inner join {{ source('raw_sis', 'ref_terms') }} as t
    on tr.term_code = t.term_code
left join {{ ref('int_program_plan_stack_ranked') }} as pps
    on
        tr.person_id = pps.person_id
        and tr.career_id = pps.career_id
        and tr.term_code = pps.term_code
