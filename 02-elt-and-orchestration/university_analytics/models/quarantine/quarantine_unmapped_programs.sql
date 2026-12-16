{{ config(schema='quarantine') }}

select
    pps.person_id,
    pps.career_id,
    pps.stack_id,
    pps.program_code,
    pps.plan_code,
    pps.program_status_code,
    'UNMAPPED_PROGRAM_CODE' as quarantine_reason_code,
    coalesce(pps.subplan_code, '') as subplan_code,
    current_timestamp as quarantined_at
from {{ ref('stg_sis__program_plan_stack') }} as pps
left join {{ ref('seed_program_plan_crosswalk') }} as xw
    on
        pps.program_code = xw.program_code
        and pps.plan_code = xw.plan_code
        and coalesce(pps.subplan_code, '') = coalesce(xw.subplan_code, '')
where xw.program_code is NULL
