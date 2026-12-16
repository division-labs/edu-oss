SELECT
    person_id,
    career_id,
    term_code,
    program_code,
    plan_code
FROM {{ ref('int_program_plan_stack_ranked') }}
WHERE cip_code_6 IS NULL
