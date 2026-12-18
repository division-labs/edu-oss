select
    true as is_frozen,
    'ETHOS' as frozen_by,
    cast((hash(sap.id) & 9223372036854775807) as bigint) as stack_id,
    cast((hash(json_extract_string(sap.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        (
            hash(
                json_extract_string(sap.student, '$.id')
                || '::'
                || coalesce(al.code, 'UG')
            ) & 9223372036854775807
        ) as bigint
    ) as career_id,
    cast(
        coalesce(
            ap.code,
            strftime(try_cast(sap.start_on as date), '%Y%m'),
            '202530'
        ) as varchar
    ) as term_code,
    cast(
        case when lower(coalesce(sap.preference, '')) = 'primary' then 1 else 2 end as smallint
    ) as program_seq,
    cast(1 as smallint) as plan_seq,
    cast(coalesce(try_cast(sap.start_on as date), current_date) as date) as effdt,
    cast(1 as smallint) as effseq,
    cast(coalesce(prg.code, json_extract_string(sap.program, '$.id')) as varchar)
        as program_code,
    cast(
        coalesce(
            disc.abbreviation,
            json_extract_string(sap.disciplines, '$[0].discipline.id'),
            'UNDEC'
        ) as varchar
    ) as plan_code,
    cast(null as varchar) as subplan_code,
    cast(coalesce(st.code, 'CAMP_01') as varchar) as program_campus_code,
    cast('DATA' as varchar) as action_code,
    cast(null as varchar) as action_reason_code,
    (lower(coalesce(sap.preference, 'primary')) = 'primary') as is_primary_for_career,
    current_timestamp as frozen_at,
    case lower(coalesce(json_extract_string(sap.enrollment_status, '$.status'), ''))
        when 'complete' then 'COMP'
        when 'inactive' then 'DISC'
        else 'ACTV'
    end as program_status_code
from {{ source('raw_ethos', 'student_academic_programs') }} as sap
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(sap.academic_level, '$.id') = al.id
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sap.academic_periods, '$.starting.id') = ap.id
left join {{ source('raw_ethos', 'academic_programs') }} as prg
    on json_extract_string(sap.program, '$.id') = prg.id
left join {{ source('raw_ethos', 'academic_disciplines') }} as disc
    on json_extract_string(sap.disciplines, '$[0].discipline.id') = disc.id
left join {{ source('raw_ethos', 'sites') }} as st
    on json_extract_string(sap.site, '$.id') = st.id
