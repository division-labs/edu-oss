select
    c.career_id,
    c.person_id,
    id.canonical_person_id,
    c.career_code,
    c.admit_term_code as cohort_term_code,
    t.academic_year as cohort_academic_year,
    t.academic_year_label as cohort_academic_year_label,
    c.admit_type_code as cohort_admit_type_code,
    c.student_campus_code as entry_campus_code,
    pps.college_code as entry_college_code,
    pps.program_code as entry_program_code,
    pps.plan_code as entry_plan_code,
    pps.cip_code_6 as entry_cip_code_6,
    id.is_first_gen as is_entry_first_gen,
    id.ipeds_race_ethnicity_code,
    id.sex_code,
    coalesce(tr.is_pell_eligible, FALSE) as is_entry_pell_eligible
from {{ ref('stg_sis__careers') }} as c
inner join {{ ref('int_student_identity_resolved') }} as id
    on c.person_id = id.person_id
left join {{ source('raw_sis', 'ref_terms') }} as t
    on c.admit_term_code = t.term_code
left join {{ ref('int_program_plan_stack_ranked') }} as pps
    on
        c.person_id = pps.person_id
        and c.career_id = pps.career_id
        and c.admit_term_code = pps.term_code
left join {{ ref('stg_sis__term_records') }} as tr
    on
        c.person_id = tr.person_id
        and c.career_id = tr.career_id
        and c.admit_term_code = tr.term_code
