with section_inst as (
    select
        json_extract_string(si.instructor, '$.id') as instructor_id,
        coalesce(ap.code, json_extract_string(sec.academic_period, '$.id')) as term_code,
        coalesce(st.code, 'CAMP_01') as appointment_campus_code,
        max(coalesce(si.responsibility_percentage, 100.0)) as max_resp
    from {{ source('raw_ethos', 'section_instructors') }} as si
    inner join {{ source('raw_ethos', 'sections') }} as sec
        on json_extract_string(si.section, '$.id') = sec.id
    left join {{ source('raw_ethos', 'academic_periods') }} as ap
        on json_extract_string(sec.academic_period, '$.id') = ap.id
    left join {{ source('raw_ethos', 'sites') }} as st
        on json_extract_string(sec.site, '$.id') = st.id
    group by 1, 2, 3
)

select
    cast((hash(json_extract_string(inst.instructor, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(si.term_code, '202530') as varchar) as term_code,
    cast(coalesce(si.appointment_campus_code, st_inst.code, 'CAMP_01') as varchar)
        as appointment_campus_code,
    cast(coalesce(u.code, 'GEN') as varchar) as primary_dept_code,
    cast(coalesce(u.code, 'GEN') as varchar) as primary_college_code,
    cast(coalesce(json_extract_string(inst.category, '$.id'), 'INSTR') as varchar) as rank_code,
    cast(coalesce(json_extract_string(inst.tenure, '$.id'), 'NT') as varchar)
        as tenure_status_code,
    cast('UNKN' as varchar) as highest_degree_code,
    cast(
        least(greatest(coalesce(si.max_resp / 100.0, 1.00), 0.01), 1.00) as numeric(4, 2)
    ) as fte_allocation,
    cast(9 as smallint) as contract_months,
    cast('INSTRUCTION' as varchar) as ipeds_hr_category,
    false as is_adjunct,
    cast(null as varchar) as secondary_dept_code,
    cast(null as varchar) as secondary_college_code,
    cast(100.00 as numeric(5, 2)) as primary_dept_fte_pct,
    cast(
        try_cast(json_extract_string(jb.salaries, '$[0].amount.value') as numeric(10, 2))
        as numeric(10, 2)
    ) as salary_base_annual,
    cast(
        try_cast(json_extract_string(jb.salaries, '$[0].amount.value') as numeric(10, 2))
        as numeric(10, 2)
    ) as salary_9mo_equated,
    cast('BAND_NA' as varchar) as salary_band,
    'ETHOS' as source_system_code,
    'ETHOS' as source_user_id,
    'ETHOS' as created_by,
    'ETHOS' as updated_by,
    current_timestamp as created_at,
    current_timestamp as updated_at
from {{ source('raw_ethos', 'instructors') }} as inst
left join section_inst as si
    on json_extract_string(inst.instructor, '$.id') = si.instructor_id
left join {{ source('raw_ethos', 'sites') }} as st_inst
    on json_extract_string(inst.primary_location, '$.id') = st_inst.id
left join {{ source('raw_ethos', 'educational_institution_units') }} as u
    on json_extract_string(inst.institutional_units, '$[0].unit.id') = u.id
left join {{ source('raw_ethos', 'institution_jobs') }} as jb
    on json_extract_string(inst.instructor, '$.id') = json_extract_string(jb.person, '$.id')
