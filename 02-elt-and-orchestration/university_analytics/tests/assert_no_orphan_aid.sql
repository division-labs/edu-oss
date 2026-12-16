SELECT
    fa.person_id,
    fa.aid_year,
    fa.fund_code
FROM {{ ref('stg_sis__financial_aid') }} AS fa
WHERE fa.disbursed_amount > 0
  AND NOT EXISTS (
      SELECT 1
      FROM {{ ref('int_student_term_cohort') }} AS stc
      WHERE stc.person_id = fa.person_id
        AND stc.academic_year = fa.aid_year
        AND stc.counts_in_census IS TRUE
  )
