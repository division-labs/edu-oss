with term_tuition as (
    select
        stc.person_id,
        stc.career_id,
        stc.term_code,
        stc.academic_year,
        stc.student_campus_code,
        row_number() over (
            partition by stc.person_id, stc.academic_year
            order by case when stc.term_code like '%3' then 0 else 1 end, stc.term_seq asc, stc.career_id asc
        ) as aid_attr_rn,
        case
            when stc.attempted_credits >= tr.fulltime_credit_floor and tr.fulltime_flat_rate is not NULL
                then tr.fulltime_flat_rate + tr.mandatory_fee_per_term
            else (stc.attempted_credits * tr.per_credit_rate) + tr.mandatory_fee_per_term
        end as gross_tuition_fees
    from {{ ref('int_student_term_cohort') }} as stc
    left join {{ ref('seed_tuition_rates') }} as tr
        on
            stc.career_code = tr.career_code
            and coalesce(stc.residency_code, 'OUT') = tr.residency_code
            and tr.student_campus_code = '*'
            and stc.term_code >= cast(tr.effective_from_term as VARCHAR)
            and (tr.effective_to_term is NULL or stc.term_code <= cast(tr.effective_to_term as VARCHAR))
    where stc.counts_in_census is TRUE
),

aid_by_year as (
    select
        person_id,
        aid_year,
        sum(case when gl_fund_type_code = 'UNRESTRICTED_OP' then disbursed_amount else 0 end) as unfunded_inst_aid,
        sum(case when gl_fund_type_code = 'RESTRICTED_ENDOW' then disbursed_amount else 0 end) as endowed_inst_aid,
        sum(case when is_pell_grant then disbursed_amount else 0 end) as pell_aid
    from {{ ref('stg_sis__financial_aid') }}
    group by 1, 2
),

bursar_by_year as (
    select
        t.academic_year,
        sc.student_campus_code,
        sum(case when ch.is_tuition_revenue then ch.gross_amount else 0 end) as bursar_gross_tuition_fees,
        sum(case when ch.is_tuition_revenue then ch.waiver_amount else 0 end) as bursar_waivers,
        sum(case when ch.is_tuition_revenue then ch.refund_amount else 0 end) as bursar_refunds,
        sum(case when ch.is_tuition_revenue then ch.net_billed_amount else 0 end) as bursar_net_tuition
    from {{ ref('stg_sis__student_charges') }} as ch
    inner join {{ sis_source('ref_terms') }} as t
        on ch.term_code = t.term_code
    inner join {{ ref('stg_sis__careers') }} as sc
        on ch.career_id = sc.career_id
    where ch.charge_status_code <> 'REVERSED'
    group by 1, 2
),

distinct_student_campuses as (
    select distinct
        person_id,
        student_campus_code
    from {{ ref('stg_sis__careers') }}
),

writeoffs_by_year as (
    select
        t.academic_year,
        sc.student_campus_code,
        sum(case when p.is_bad_debt_writeoff then p.amount_usd else 0 end) as bad_debt_writeoff
    from {{ ref('stg_sis__student_payments') }} as p
    inner join {{ sis_source('ref_terms') }} as t
        on p.term_code = t.term_code
    inner join distinct_student_campuses as sc
        on p.person_id = sc.person_id
    group by 1, 2
),

sched_agg as (
    select
        tt.academic_year,
        tt.student_campus_code,
        count(distinct tt.person_id) as billed_students,
        round(sum(tt.gross_tuition_fees), 2) as gross_tuition_fees,
        round(sum(case when tt.aid_attr_rn = 1 then coalesce(a.unfunded_inst_aid, 0) else 0 end), 2)
            as unfunded_institutional_discount,
        round(sum(case when tt.aid_attr_rn = 1 then coalesce(a.endowed_inst_aid, 0) else 0 end), 2)
            as endowed_aid_offset,
        round(
            sum(tt.gross_tuition_fees)
            - sum(case when tt.aid_attr_rn = 1 then coalesce(a.unfunded_inst_aid, 0) else 0 end),
            2
        ) as net_tuition_revenue
    from term_tuition as tt
    left join aid_by_year as a
        on
            tt.person_id = a.person_id
            and tt.academic_year = a.aid_year
            and tt.aid_attr_rn = 1
    group by 1, 2
)

select
    sa.academic_year,
    sa.student_campus_code,
    sa.billed_students,
    sa.gross_tuition_fees,
    sa.unfunded_institutional_discount,
    sa.endowed_aid_offset,
    sa.net_tuition_revenue,
    round(coalesce(byr.bursar_gross_tuition_fees, sa.gross_tuition_fees), 2)
        as bursar_billed_gross_tuition_fees,
    round(coalesce(byr.bursar_waivers, 0.00) + sa.unfunded_institutional_discount, 2)
        as bursar_waivers_discounts,
    round(coalesce(byr.bursar_refunds, 0.00), 2) as bursar_r2t4_refunds,
    round(
        coalesce(byr.bursar_net_tuition, sa.gross_tuition_fees)
        - sa.unfunded_institutional_discount,
        2
    ) as bursar_net_tuition_revenue,
    round(
        100.0
        * (coalesce(byr.bursar_waivers, 0.00) + sa.unfunded_institutional_discount)
        / nullif(coalesce(byr.bursar_gross_tuition_fees, sa.gross_tuition_fees), 0),
        2
    ) as institutional_discount_rate_pct,
    round(coalesce(wo.bad_debt_writeoff, 0.00), 2) as bursar_bad_debt_writeoff
from sched_agg as sa
left join bursar_by_year as byr
    on
        sa.academic_year = byr.academic_year
        and sa.student_campus_code = byr.student_campus_code
left join writeoffs_by_year as wo
    on
        sa.academic_year = wo.academic_year
        and sa.student_campus_code = wo.student_campus_code
