SELECT
    dc.person_id,
    dc.career_id,
    dc.stack_id,
    pps.program_status_code
FROM {{ ref('stg_sis__completions') }} AS dc
LEFT JOIN {{ ref('stg_sis__program_plan_stack') }} AS pps
    ON dc.stack_id = pps.stack_id
WHERE dc.stack_id IS NOT NULL
  AND COALESCE(pps.program_status_code, '') <> 'COMP'
