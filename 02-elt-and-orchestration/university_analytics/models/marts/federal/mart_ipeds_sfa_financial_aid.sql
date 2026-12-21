with fall_ug as (
    select
        academic_year,
        person_id,
        canonical_person_id,
        residency_code,
        (
            cohort_admit_type_code = 'FTFT'
            and term_code = cohort_term_code
            and enrollment_load_code = 'FT'
        ) as is_sfa_group2_ftft
    from {{ ref('int_student_term_cohort') }}
    where
        career_code = 'UG'
        and term_code like '%3'
        and counts_in_census is TRUE
),

aid_person_yr as (
    select
        aid_year,
        person_id,
        min(sai_index) as sai_index,
        max(cost_of_attendance) as cost_of_attendance,
        sum(
            case when fund_type_code in ('GRANT', 'SCHOL') then disbursed_amount else 0.00 end
        ) as total_grant_aid,
        sum(case when is_pell_grant then disbursed_amount else 0.00 end) as pell_grant_aid,
        sum(case when fund_type_code = 'LOAN' then disbursed_amount else 0.00 end) as loan_aid,
        bool_or(is_title_iv and disbursed_amount > 0) as has_title_iv_aid
    from {{ ref('stg_sis__financial_aid') }}
    group by 1, 2
),

joined as (
    select
        u.academic_year,
        u.canonical_person_id,
        case when u.is_sfa_group2_ftft then 'GROUP_2_FTFT' else 'GROUP_1_ALL_UG' end
            as sfa_cohort_group,
        case
            when ap.sai_index is NULL then 'NO_FAFSA'
            when ap.sai_index <= 0 then 'INCOME_0_30K_SAI_LE_0'
            when ap.sai_index <= 3000 then 'INCOME_30_48K'
            when ap.sai_index <= 6500 then 'INCOME_48_75K'
            when ap.sai_index <= 12000 then 'INCOME_75_110K'
            else 'INCOME_GT_110K'
        end as sfa_income_sai_band,
        coalesce(ap.total_grant_aid, 0.00) as total_grant_aid,
        coalesce(ap.pell_grant_aid, 0.00) as pell_grant_aid,
        coalesce(ap.loan_aid, 0.00) as loan_aid,
        coalesce(ap.cost_of_attendance, 26500.00) as cost_of_attendance,
        coalesce(ap.has_title_iv_aid, FALSE) as has_title_iv_aid
    from fall_ug as u
    left join aid_person_yr as ap
        on u.person_id = ap.person_id and u.academic_year = ap.aid_year
),

agg as (
    select
        academic_year,
        sfa_cohort_group,
        sfa_income_sai_band,
        count(distinct canonical_person_id) as student_n,
        count(
            distinct case when total_grant_aid > 0 then canonical_person_id end
        ) as grant_recipients_n,
        count(
            distinct case when pell_grant_aid > 0 then canonical_person_id end
        ) as pell_recipients_n,
        count(
            distinct case when loan_aid > 0 then canonical_person_id end
        ) as loan_recipients_n,
        avg(case when total_grant_aid > 0 then total_grant_aid end) as avg_grant_raw,
        avg(case when pell_grant_aid > 0 then pell_grant_aid end) as avg_pell_raw,
        avg(
            case when has_title_iv_aid then greatest(0.00, cost_of_attendance - total_grant_aid) end
        ) as avg_net_price_title_iv_raw
    from joined
    group by 1, 2, 3
)

select
    academic_year,
    sfa_cohort_group,
    sfa_income_sai_band,
    {{ ferpa_suppress_count('student_n') }} as student_n_suppressed,
    {{ ferpa_suppress_count('grant_recipients_n') }} as grant_recipients_n_suppressed,
    {{ ferpa_suppress_count('pell_recipients_n') }} as pell_recipients_n_suppressed,
    {{ ferpa_suppress_count('loan_recipients_n') }} as loan_recipients_n_suppressed,
    {{ ferpa_suppression_status('student_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(avg_grant_raw, 2)', 'grant_recipients_n') }}
        as avg_grant_aid_usd_suppressed,
    {{ ferpa_suppress_value('round(avg_pell_raw, 2)', 'pell_recipients_n') }}
        as avg_pell_aid_usd_suppressed,
    {{ ferpa_suppress_value('round(avg_net_price_title_iv_raw, 2)', 'student_n') }}
        as avg_net_price_title_iv_usd_suppressed,
    '{{ invocation_id }}' as invocation_id
from agg
