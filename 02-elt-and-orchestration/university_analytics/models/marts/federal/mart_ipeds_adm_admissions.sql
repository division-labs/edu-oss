with app_base as (
    select
        aa.admit_term_code,
        st.sex_code,
        aa.person_id,
        aa.is_applied,
        aa.is_admitted,
        aa.is_matriculated,
        ts.has_cds_considered_sat,
        ts.has_cds_considered_act,
        ts.sat_cds_superscore_total,
        ts.act_cds_single_sitting
    from {{ ref('stg_sis__admissions') }} as aa
    inner join {{ ref('stg_sis__students') }} as st
        on aa.person_id = st.person_id
    left join {{ ref('int_student_test_superscores') }} as ts
        on aa.person_id = ts.person_id
    where
        aa.admit_type_code = 'FTFT'
        and aa.intended_career_code = 'UG'
)

select
    admit_term_code,
    sex_code,
    count(distinct case when is_applied then person_id end) as applicants_n,
    count(distinct case when is_admitted then person_id end) as admitted_n,
    count(distinct case when is_matriculated then person_id end) as enrolled_n,
    count(
        distinct case when is_matriculated and has_cds_considered_sat then person_id end
    ) as sat_submitted_n,
    count(
        distinct case when is_matriculated and has_cds_considered_act then person_id end
    ) as act_submitted_n,
    round(
        quantile_cont(
            case when is_matriculated and has_cds_considered_sat then sat_cds_superscore_total end,
            0.25
        ),
        0
    ) as sat_total_25th,
    round(
        quantile_cont(
            case when is_matriculated and has_cds_considered_sat then sat_cds_superscore_total end,
            0.50
        ),
        0
    ) as sat_total_50th,
    round(
        quantile_cont(
            case when is_matriculated and has_cds_considered_sat then sat_cds_superscore_total end,
            0.75
        ),
        0
    ) as sat_total_75th,
    round(
        quantile_cont(
            case when is_matriculated and has_cds_considered_act then act_cds_single_sitting end,
            0.25
        ),
        0
    ) as act_composite_25th,
    round(
        quantile_cont(
            case when is_matriculated and has_cds_considered_act then act_cds_single_sitting end,
            0.50
        ),
        0
    ) as act_composite_50th,
    round(
        quantile_cont(
            case when is_matriculated and has_cds_considered_act then act_cds_single_sitting end,
            0.75
        ),
        0
    ) as act_composite_75th,
    '{{ invocation_id }}' as invocation_id
from app_base
group by 1, 2
