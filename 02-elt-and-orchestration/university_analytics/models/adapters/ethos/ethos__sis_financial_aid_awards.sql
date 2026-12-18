with award_periods as (
    select
        aw.id,
        unnest(try_cast(aw.awards_by_period as json[])) as p
    from {{ source('raw_ethos', 'student_financial_aid_awards') }} as aw
),

award_totals as (
    select
        ap.id,
        sum(
            coalesce(
                try_cast(json_extract_string(ap.p, '$.amounts.offered.amount') as double),
                0.00
            )
        ) as offered_amount,
        sum(
            coalesce(
                try_cast(json_extract_string(ap.p, '$.amounts.accepted.amount') as double),
                0.00
            )
        ) as accepted_amount,
        sum(
            coalesce(
                try_cast(json_extract_string(ap.p, '$.amounts.disbursed.amount') as double),
                0.00
            )
        ) as disbursed_amount,
        sum(
            coalesce(
                try_cast(json_extract_string(ap.p, '$.amounts.cancelled.amount') as double),
                0.00
            )
        ) as cancelled_amount,
        max(json_extract_string(ap.p, '$.status')) as aid_status_code
    from award_periods as ap
    group by 1
),

need_flat as (
    select
        json_extract_string(ns.applicant, '$.id') as applicant_id,
        json_extract_string(ns.aid_year, '$.id') as aid_year_id,
        unnest(try_cast(ns.needs_by_methodology as json[])) as m
    from {{ source('raw_ethos', 'student_financial_aid_need_summaries') }} as ns
),

need_agg as (
    select
        nf.applicant_id,
        nf.aid_year_id,
        max(try_cast(json_extract_string(nf.m, '$.expectedFamilyContribution') as double))
            as sai_index,
        max(try_cast(json_extract_string(nf.m, '$.costOfAttendance') as double))
            as cost_of_attendance
    from need_flat as nf
    group by 1, 2
)

select
    cast((hash(json_extract_string(aw.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(fy.code, '2025') as varchar) as aid_year,
    cast(coalesce(ff.code, json_extract_string(aw.award_fund, '$.id')) as varchar) as fund_code,
    cast(na.sai_index as integer) as sai_index,
    cast(coalesce(na.cost_of_attendance, 0.00) as numeric(10, 2)) as cost_of_attendance,
    cast(coalesce(awt.offered_amount, 0.00) as numeric(10, 2)) as offered_amount,
    cast(coalesce(awt.accepted_amount, 0.00) as numeric(10, 2)) as accepted_amount,
    cast(coalesce(awt.disbursed_amount, 0.00) as numeric(10, 2)) as disbursed_amount,
    cast(coalesce(awt.cancelled_amount, 0.00) as numeric(10, 2)) as cancelled_amount,
    cast(try_cast(aw.originally_offered_on as date) as date) as offer_date,
    cast(null as date) as disbursement_date,
    cast(coalesce(awt.aid_status_code, 'OFFR') as varchar) as aid_status_code,
    true as is_frozen
from {{ source('raw_ethos', 'student_financial_aid_awards') }} as aw
left join award_totals as awt
    on aw.id = awt.id
left join {{ source('raw_ethos', 'financial_aid_funds') }} as ff
    on json_extract_string(aw.award_fund, '$.id') = ff.id
left join {{ source('raw_ethos', 'financial_aid_years') }} as fy
    on json_extract_string(aw.aid_year, '$.id') = fy.id
left join need_agg as na
    on
        json_extract_string(aw.student, '$.id') = na.applicant_id
        and json_extract_string(aw.aid_year, '$.id') = na.aid_year_id
