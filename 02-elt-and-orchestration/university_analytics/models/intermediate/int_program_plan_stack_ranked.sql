with ranked as (
    select
        p.*,
        row_number() over (
            partition by p.person_id, p.career_id, p.term_code
            order by
                case when p.program_status_code = 'ACTV' then 0 else 1 end,
                case when p.is_primary_for_career then 0 else 1 end,
                p.program_seq asc,
                p.plan_seq asc,
                p.effdt desc,
                p.effseq desc
        ) as stack_rn
    from {{ ref('stg_sis__program_plan_stack') }} as p
)

select
    r.*,
    xw.program_title,
    xw.plan_title,
    xw.plan_type_code,
    xw.degree_code,
    xw.ipeds_award_level_code,
    xw.college_code,
    xw.dept_code,
    xw.cip_code_6,
    xw.is_dhs_stem_designated,
    xw.is_stem_pbf_eligible,
    xw.accreditation_body_code,
    xw.primary_soc_code,
    xw.offering_status_code
from ranked as r
left join {{ ref('seed_program_plan_crosswalk') }} as xw
    on
        r.program_code = xw.program_code
        and r.plan_code = xw.plan_code
        and r.subplan_code = coalesce(xw.subplan_code, '')
        and xw.campus_code = '*'
        and r.term_code >= cast(xw.effective_from_term as VARCHAR)
        and (xw.effective_to_term is NULL or r.term_code <= cast(xw.effective_to_term as VARCHAR))
where r.stack_rn = 1
