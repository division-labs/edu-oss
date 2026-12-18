with campuses as (
    select
        max(ipeds_unitid) as ipeds_unitid,
        count(*) as campus_n,
        count(case when is_online_campus then 1 end) as online_campus_n
    from {{ ref('seed_campuses') }}
    where is_active is TRUE
),

terms as (
    select
        academic_year,
        academic_year_label,
        max(case when term_code like '%3' then term_code end) as fall_term_code
    from {{ sis_source('ref_terms') }}
    group by 1, 2
),

housing_rates as (
    select
        4900.00 as published_board_annual_usd,
        round(avg(term_rate_usd) * 2.0, 2) as published_room_annual_usd
    from {{ sis_source('ref_residence_halls') }}
),

tuition as (
    select
        t.academic_year,
        max(
            case
                when tr.career_code = 'UG' and tr.residency_code = 'IN'
                    then tr.fulltime_flat_rate * 2.0
            end
        ) as ug_in_state_tuition_annual_usd,
        max(
            case
                when tr.career_code = 'UG' and tr.residency_code = 'IN'
                    then tr.mandatory_fee_per_term * 2.0
            end
        ) as ug_mandatory_fees_annual_usd,
        max(
            case
                when tr.career_code = 'UG' and tr.residency_code = 'OUT'
                    then tr.fulltime_flat_rate * 2.0
            end
        ) as ug_out_state_tuition_annual_usd,
        max(
            case
                when tr.career_code = 'GR' and tr.residency_code = 'IN'
                    then tr.per_credit_rate * 24.0
            end
        ) as gr_in_state_tuition_annual_usd,
        max(
            case
                when tr.career_code = 'GR' and tr.residency_code = 'OUT'
                    then tr.per_credit_rate * 24.0
            end
        ) as gr_out_state_tuition_annual_usd
    from terms as t
    left join {{ ref('seed_tuition_rates') }} as tr
        on
            tr.student_campus_code = '*'
            and coalesce(t.fall_term_code, cast(t.academic_year as varchar) || '3')
            >= cast(tr.effective_from_term as varchar)
            and (
                tr.effective_to_term is NULL
                or coalesce(t.fall_term_code, cast(t.academic_year as varchar) || '3')
                <= cast(tr.effective_to_term as varchar)
            )
    group by 1
)

select
    tu.academic_year,
    c.ipeds_unitid as unitid,
    c.campus_n,
    c.online_campus_n,
    tu.ug_in_state_tuition_annual_usd,
    tu.ug_mandatory_fees_annual_usd,
    tu.ug_out_state_tuition_annual_usd,
    tu.gr_in_state_tuition_annual_usd,
    tu.gr_out_state_tuition_annual_usd,
    hr.published_room_annual_usd,
    hr.published_board_annual_usd,
    round(coalesce(hr.published_room_annual_usd, 0.00) + hr.published_board_annual_usd, 2)
        as published_room_and_board_annual_usd,
    '{{ invocation_id }}' as invocation_id
from tuition as tu
cross join campuses as c
cross join housing_rates as hr
