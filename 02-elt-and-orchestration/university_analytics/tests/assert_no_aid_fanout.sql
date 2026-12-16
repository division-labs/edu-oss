WITH raw_aid AS (
    SELECT SUM(disbursed_amount) AS raw_disbursed
    FROM {{ ref('stg_sis__financial_aid') }}
    WHERE gl_fund_type_code = 'UNRESTRICTED_OP'
),
mart_aid AS (
    SELECT SUM(unfunded_institutional_discount) AS mart_disbursed
    FROM {{ ref('mart_net_tuition_aid') }}
)
SELECT
    r.raw_disbursed,
    m.mart_disbursed
FROM raw_aid AS r
CROSS JOIN mart_aid AS m
WHERE ABS(COALESCE(r.raw_disbursed, 0) - COALESCE(m.mart_disbursed, 0)) > 1.00
