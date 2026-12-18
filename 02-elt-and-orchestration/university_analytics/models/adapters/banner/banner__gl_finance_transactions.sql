select
    cast(abs(hash(fgbtrnh_doc_code || '-' || fgbtrnh_seq_num)) as bigint) as gl_tx_id,
    cast(coalesce(try_cast(fgbtrnh_fsyr_code as smallint), 2026) as smallint) as fiscal_year,
    cast(null as varchar) as term_code,
    cast('CAMP_01' as varchar) as campus_code,
    cast('UNRESTRICTED_OP' as varchar) as fund_type_code,
    cast(
        case
            when left(coalesce(fgbtrnh_acct_code, ''), 1) = '4' then 'REV_TUITION_NET'
            else 'EXP_INSTRUCTION'
        end as varchar
    ) as ipeds_functional_class,
    cast(fgbtrnh_acct_code as varchar) as natural_account_code,
    cast(fgbtrnh_trans_amt as numeric(14, 2)) as amount_usd,
    cast(fgbtrnh_trans_date as date) as posted_date
from {{ source('raw_banner', 'fgbtrnh') }}
