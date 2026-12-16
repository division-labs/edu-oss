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
)

select
    tt.academic_year,
    tt.student_campus_code,
    count(distinct tt.person_id) as billed_students,
    round(sum(tt.gross_tuition_fees), 2) as gross_tuition_fees,
    round(sum(case when tt.aid_attr_rn = 1 then coalesce(a.unfunded_inst_aid, 0) else 0 end), 2) as unfunded_institutional_discount,
    round(sum(case when tt.aid_attr_rn = 1 then coalesce(a.endowed_inst_aid, 0) else 0 end), 2) as endowed_aid_offset,
    round(sum(tt.gross_tuition_fees) - sum(case when tt.aid_attr_rn = 1 then coalesce(a.unfunded_inst_aid, 0) else 0 end), 2) as net_tuition_revenue
from term_tuition as tt
left join aid_by_year as a
    on
        tt.person_id = a.person_id
        and tt.academic_year = a.aid_year
        and tt.aid_attr_rn = 1
group by 1, 2
