select
    cast((hash(json_extract_string(sac.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        (
            hash(
                json_extract_string(sac.student, '$.id')
                || '::'
                || coalesce(al.code, 'UG')
            ) & 9223372036854775807
        ) as bigint
    ) as career_id,
    cast(
        (hash(json_extract_string(sac.student_program, '$.id')) & 9223372036854775807) as bigint
    ) as stack_id,
    cast(
        coalesce(
            ap.code,
            strftime(try_cast(sac.graduated_on as date), '%Y%m'),
            '202530'
        ) as varchar
    ) as award_term_code,
    cast(
        row_number() over (
            partition by
                json_extract_string(sac.student, '$.id'),
                coalesce(al.code, 'UG'),
                coalesce(ap.code, '202530')
            order by sac.graduated_on asc, sac.id asc
        ) as smallint
    ) as degree_seq,
    cast(coalesce(st.code, 'CAMP_01') as varchar) as award_campus_code,
    cast(
        coalesce(
            prg.code,
            ac.abbreviation,
            'BS'
        ) as varchar
    ) as program_code,
    cast(
        coalesce(
            disc.abbreviation,
            'UNDEC'
        ) as varchar
    ) as plan_code,
    cast(null as varchar) as subplan_code,
    cast(1 as smallint) as ipeds_major_num,
    cast(try_cast(sac.graduated_on as date) as date) as conferral_date,
    cast(json_extract_string(sac.recognitions, '$[0].recognition.id') as varchar) as honors_code,
    true as is_primary_award
from {{ source('raw_ethos', 'student_academic_credentials') }} as sac
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(sac.academic_level, '$.id') = al.id
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sac.graduation_academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'student_academic_programs') }} as sap
    on json_extract_string(sac.student_program, '$.id') = sap.id
left join {{ source('raw_ethos', 'sites') }} as st
    on json_extract_string(sap.site, '$.id') = st.id
left join {{ source('raw_ethos', 'academic_programs') }} as prg
    on json_extract_string(sap.program, '$.id') = prg.id
left join {{ source('raw_ethos', 'academic_credentials') }} as ac
    on json_extract_string(sac.credentials, '$[0].credential.id') = ac.id
left join {{ source('raw_ethos', 'academic_disciplines') }} as disc
    on json_extract_string(sac.disciplines, '$[0].discipline.id') = disc.id
