with base as (
    select
        cohort_term_code as term_code,
        full_time_part_time,
        ipeds_race_ethnicity_code,
        sex_code,
        case
            when full_time_part_time = 'FT' then '01'
            else '15'
        end as line_code,
        case ipeds_race_ethnicity_code
            when 1 then 'EFNRAL'
            when 2 then 'EFHISP'
            when 3 then 'EFAIAN'
            when 4 then 'EFASIA'
            when 5 then 'EFBKAA'
            when 6 then 'EFNHPI'
            when 7 then 'EFWHIT'
            when 8 then 'EF2MOR'
            else 'EFUNKN'
        end as race_stem,
        case sex_code
            when 'M' then 'M'
            when 'F' then 'W'
            else 'T'
        end as sex_suffix,
        count(distinct canonical_person_id) as headcount_n
    from (
        select
            c.cohort_term_code,
            c.canonical_person_id,
            c.ipeds_race_ethnicity_code,
            c.sex_code,
            case when coalesce(t.attempted_credits, 0) >= 12.0 then 'FT' else 'PT' end as full_time_part_time
        from {{ ref('int_cohort_entry') }} as c
        inner join {{ ref('int_student_term_cohort') }} as t
            on
                c.canonical_person_id = t.canonical_person_id
                and c.cohort_term_code = t.term_code
        where
            c.cohort_admit_type_code = 'FTFT'
            and c.career_code = 'UG'
            and t.counts_in_census is TRUE
    ) as ftft
    group by 1, 2, 3, 4, 5, 6, 7
)

select
    '999999' as unitid,
    'EF1' as survsect,
    'A' as part,
    term_code,
    line_code,
    race_stem || sex_suffix as ipeds_var_name,
    headcount_n as var_value,
    'UNITID=999999|SURVSECT=EF1|PART=A|LINE=' || line_code || '|VAR=' || race_stem || sex_suffix || '|VAL=' || cast(headcount_n as VARCHAR) as kv_record,
    '{{ invocation_id }}' as invocation_id
from base
