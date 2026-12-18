with tx_flat as (
    select
        gl.id as batch_id,
        unnest(try_cast(gl.transactions as json[])) as tx
    from {{ source('raw_ethos', 'general_ledger_transactions') }} as gl
)

select
    cast((hash(tf.batch_id) & 9223372036854775807) as bigint) as gl_tx_id,
    cast(
        coalesce(
            year(try_cast(json_extract_string(tf.tx, '$.transactionDate') as date)),
            2026
        ) as smallint
    ) as fiscal_year,
    cast(null as varchar) as term_code,
    cast('CAMP_01' as varchar) as campus_code,
    cast('UNRESTRICTED_OP' as varchar) as fund_type_code,
    cast(
        coalesce(
            json_extract_string(tf.tx, '$.type'),
            'EXP_INSTRUCTION'
        ) as varchar
    ) as ipeds_functional_class,
    cast(
        coalesce(
            json_extract_string(tf.tx, '$.transactionDetailLines[0].accountingString'),
            '50100'
        ) as varchar
    ) as natural_account_code,
    cast(
        coalesce(
            try_cast(
                json_extract_string(tf.tx, '$.transactionDetailLines[0].amount.value')
                as numeric(14, 2)
            ),
            0.00
        ) as numeric(14, 2)
    ) as amount_usd,
    cast(
        coalesce(
            try_cast(json_extract_string(tf.tx, '$.transactionDate') as date),
            current_date
        ) as date
    ) as posted_date
from tx_flat as tf
