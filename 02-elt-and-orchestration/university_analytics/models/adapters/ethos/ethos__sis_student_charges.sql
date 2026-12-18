with periods as (
    select
        id,
        code,
        try_cast(json_extract_string(category, '$.parent.academicYear') as smallint)
            as academic_year
    from {{ source('raw_ethos', 'academic_periods') }}
)

select
    'BILLED' as charge_status_code,
    true as is_frozen,
    cast((hash(sc.id) & 9223372036854775807) as bigint) as charge_id,
    cast((hash(json_extract_string(sc.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast((hash(json_extract_string(sc.student, '$.id') || '::UG') & 9223372036854775807) as bigint)
        as career_id,
    cast(coalesce(ap.code, '202530') as varchar) as term_code,
    cast(coalesce(ap.academic_year, 2025) + 1 as smallint) as fiscal_year,
    cast(coalesce(art.code, 'TUITION_UG') as varchar) as charge_code,
    cast(try_cast(sc.chargeable_on as date) as date) as charge_date,
    cast(
        coalesce(
            try_cast(json_extract_string(sc.charged_amount, '$.value') as numeric(10, 2)),
            0.00
        ) as numeric(10, 2)
    ) as gross_amount,
    cast(0.00 as numeric(10, 2)) as waiver_amount,
    cast(0.00 as numeric(10, 2)) as refund_amount,
    cast(
        coalesce(
            try_cast(json_extract_string(sc.charged_amount, '$.value') as numeric(10, 2)),
            0.00
        ) as numeric(10, 2)
    ) as net_billed_amount
from {{ source('raw_ethos', 'student_charges') }} as sc
left join periods as ap
    on json_extract_string(sc.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'account_receivable_types') }} as art
    on json_extract_string(sc.funding_destination, '$.id') = art.id
