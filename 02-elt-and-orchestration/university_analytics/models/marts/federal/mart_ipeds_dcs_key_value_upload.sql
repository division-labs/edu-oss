-- Unified NCES IPEDS Data Collection System (DCS) Key-Value Upload Mart
-- Emits standard UNITID|SURVSECT|PART|LINE|VAR|VAL records across IC, ADM, C, E12, EF1, GR, OM, SFA, F1A, HR
with unit_ref as (
    select coalesce(max(unitid), '999999') as unitid
    from {{ ref('mart_ipeds_ic_institutional') }}
),

ic_rows as (
    select
        'IC' as survsect,
        'B' as part,
        cast(academic_year as varchar) as reporting_period,
        '01' as line_code,
        'TUITION2' as ipeds_var_name,
        cast(round(coalesce(ug_in_state_tuition_annual_usd, 0), 0) as bigint) as var_value
    from {{ ref('mart_ipeds_ic_institutional') }}
    union all
    select
        'IC' as survsect,
        'B' as part,
        cast(academic_year as varchar) as reporting_period,
        '02' as line_code,
        'FEE2' as ipeds_var_name,
        cast(round(coalesce(ug_mandatory_fees_annual_usd, 0), 0) as bigint) as var_value
    from {{ ref('mart_ipeds_ic_institutional') }}
    union all
    select
        'IC' as survsect,
        'C' as part,
        cast(academic_year as varchar) as reporting_period,
        '01' as line_code,
        'RMBRD_CH' as ipeds_var_name,
        cast(round(coalesce(published_room_and_board_annual_usd, 0), 0) as bigint) as var_value
    from {{ ref('mart_ipeds_ic_institutional') }}
),

adm_rows as (
    select
        'ADM' as survsect,
        'A' as part,
        admit_term_code as reporting_period,
        case sex_code when 'M' then '01' when 'F' then '02' else '03' end as line_code,
        'APPL_' || sex_code as ipeds_var_name,
        cast(sum(applicants_n) as bigint) as var_value
    from {{ ref('mart_ipeds_adm_admissions') }}
    group by 1, 2, 3, 4, 5
    union all
    select
        'ADM' as survsect,
        'A' as part,
        admit_term_code as reporting_period,
        case sex_code when 'M' then '01' when 'F' then '02' else '03' end as line_code,
        'ADMSSN_' || sex_code as ipeds_var_name,
        cast(sum(admitted_n) as bigint) as var_value
    from {{ ref('mart_ipeds_adm_admissions') }}
    group by 1, 2, 3, 4, 5
),

ef_rows as (
    select
        survsect,
        part,
        term_code as reporting_period,
        line_code,
        ipeds_var_name,
        cast(var_value as bigint) as var_value
    from {{ ref('mart_ipeds_ef_key_value_upload') }}
),

e12_rows as (
    select distinct
        'E12' as survsect,
        'B' as part,
        cast(academic_year as varchar) as reporting_period,
        case ipeds_student_level when 'UG' then '01' else '02' end as line_code,
        'E12FTE_' || ipeds_student_level as ipeds_var_name,
        cast(round(coalesce(level_ipeds_e12_fte, 0), 0) as bigint) as var_value
    from {{ ref('mart_ipeds_e12_instructional') }}
),

c_rows as (
    select
        'C' as survsect,
        'A' as part,
        cast(rt.academic_year as varchar) as reporting_period,
        xw.ipeds_award_level_code as line_code,
        'AWD_LVL_' || xw.ipeds_award_level_code as ipeds_var_name,
        cast(count(*) as bigint) as var_value
    from {{ ref('stg_sis__completions') }} as comp
    inner join {{ sis_source('ref_terms') }} as rt
        on comp.award_term_code = rt.term_code
    left join {{ ref('seed_program_plan_crosswalk') }} as xw
        on
            comp.program_code = xw.program_code
            and comp.plan_code = xw.plan_code
            and coalesce(comp.subplan_code, '') = coalesce(xw.subplan_code, '')
            and xw.campus_code = '*'
    where xw.ipeds_award_level_code is not NULL
    group by 1, 2, 3, 4, 5
),

f_rows as (
    select
        'F1A' as survsect,
        case when is_revenue then 'B' else 'C' end as part,
        cast(fiscal_year as varchar) as reporting_period,
        '01' as line_code,
        ipeds_functional_class as ipeds_var_name,
        cast(round(sum(total_amount_usd), 0) as bigint) as var_value
    from {{ ref('mart_ipeds_finance_summary') }}
    group by 1, 2, 3, 4, 5
),

hr_rows as (
    select
        'HR' as survsect,
        'A' as part,
        term_code as reporting_period,
        rank_code as line_code,
        'FAC_FTE_' || tenure_status_code || '_' || rank_code as ipeds_var_name,
        cast(round(sum(appointed_fte), 0) as bigint) as var_value
    from {{ ref('mart_ipeds_hr_summary') }}
    group by 1, 2, 3, 4, 5
),

all_surveys as (
    select * from ic_rows
    union all
    select * from adm_rows
    union all
    select * from ef_rows
    union all
    select * from e12_rows
    union all
    select * from c_rows
    union all
    select * from f_rows
    union all
    select * from hr_rows
)

select
    u.unitid,
    a.survsect,
    a.part,
    a.reporting_period,
    a.line_code,
    a.ipeds_var_name,
    a.var_value,
    'UNITID=' || u.unitid
    || '|SURVSECT=' || a.survsect
    || '|PART=' || a.part
    || '|PERIOD=' || a.reporting_period
    || '|LINE=' || a.line_code
    || '|VAR=' || a.ipeds_var_name
    || '|VAL=' || cast(a.var_value as varchar) as kv_record,
    '{{ invocation_id }}' as invocation_id
from all_surveys as a
cross join unit_ref as u
