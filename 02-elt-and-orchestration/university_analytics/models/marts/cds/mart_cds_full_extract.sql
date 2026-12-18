-- Common Data Set (CDS) Complete Quantitative Sections (B, C, F, G, H, I)
with cds_b_c_f as (
    select
        reporting_term_code,
        cast(left(reporting_term_code, 4) as smallint) as academic_year,
        total_ug_headcount,
        full_time_ug_headcount,
        part_time_ug_headcount,
        cds_ug_fte_onethird,
        cds_c1_applicants,
        cds_c1_admitted,
        cds_c1_enrolled,
        admit_rate_pct,
        yield_rate_pct,
        cds_sat_25th,
        cds_sat_75th,
        cds_act_25th,
        cds_act_75th,
        cds_pct_ftft_living_on_campus,
        cds_pct_ug_living_on_campus
    from {{ ref('mart_cds_enrollment_admissions') }}
    where reporting_term_code like '%3'
),

cds_g as (
    select
        academic_year,
        ug_in_state_tuition_annual_usd,
        ug_mandatory_fees_annual_usd,
        ug_out_state_tuition_annual_usd,
        published_room_and_board_annual_usd
    from {{ ref('mart_ipeds_ic_institutional') }}
),

cds_h as (
    select
        academic_year,
        round(sum(unfunded_institutional_discount + endowed_aid_offset), 2)
            as total_inst_scholarship_grant_aid_usd,
        round(avg(institutional_discount_rate_pct), 2) as avg_inst_discount_rate_pct
    from {{ ref('mart_net_tuition_aid') }}
    group by 1
),

cds_i as (
    select
        reporting_term_code,
        pct_faculty_full_time,
        pct_faculty_terminal_degree,
        student_faculty_ratio_cds,
        class_size_under_20_pct,
        class_size_20_to_29_pct,
        class_size_50_to_99_pct,
        class_size_100_plus_pct
    from {{ ref('mart_usnews_ranking_extract') }}
)

select
    b.reporting_term_code,
    b.academic_year,
    b.total_ug_headcount as cds_b1_ug_headcount,
    b.full_time_ug_headcount as cds_b1_ug_ft_headcount,
    b.part_time_ug_headcount as cds_b1_ug_pt_headcount,
    b.cds_ug_fte_onethird as cds_b1_ug_fte,
    b.cds_c1_applicants,
    b.cds_c1_admitted,
    b.cds_c1_enrolled,
    b.admit_rate_pct as cds_c1_admit_rate_pct,
    b.yield_rate_pct as cds_c1_yield_rate_pct,
    b.cds_sat_25th as cds_c9_sat_25th,
    b.cds_sat_75th as cds_c9_sat_75th,
    b.cds_act_25th as cds_c9_act_25th,
    b.cds_act_75th as cds_c9_act_75th,
    b.cds_pct_ftft_living_on_campus as cds_f1_pct_ftft_housed,
    b.cds_pct_ug_living_on_campus as cds_f1_pct_ug_housed,
    g.ug_in_state_tuition_annual_usd as cds_g1_in_state_tuition,
    g.ug_out_state_tuition_annual_usd as cds_g1_out_state_tuition,
    g.ug_mandatory_fees_annual_usd as cds_g1_required_fees,
    g.published_room_and_board_annual_usd as cds_g1_room_and_board,
    h.total_inst_scholarship_grant_aid_usd as cds_h1_institutional_aid_usd,
    h.avg_inst_discount_rate_pct as cds_h2_avg_discount_rate_pct,
    i.pct_faculty_full_time as cds_i1_pct_faculty_full_time,
    i.pct_faculty_terminal_degree as cds_i1_pct_faculty_terminal_degree,
    i.student_faculty_ratio_cds as cds_i2_student_faculty_ratio,
    i.class_size_under_20_pct as cds_i3_class_size_under_20_pct,
    i.class_size_20_to_29_pct as cds_i3_class_size_20_to_29_pct,
    i.class_size_50_to_99_pct as cds_i3_class_size_50_to_99_pct,
    i.class_size_100_plus_pct as cds_i3_class_size_100_plus_pct,
    '{{ invocation_id }}' as invocation_id
from cds_b_c_f as b
left join cds_g as g
    on b.academic_year = g.academic_year
left join cds_h as h
    on b.academic_year = h.academic_year
left join cds_i as i
    on b.reporting_term_code = i.reporting_term_code
