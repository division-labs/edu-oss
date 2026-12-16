SELECT
    person_id,
    career_id,
    term_code,
    attempted_credits
FROM {{ ref('stg_sis__term_records') }}
WHERE attempted_credits > 24.0
