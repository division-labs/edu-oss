with latest_decision as (
    select
        dt.code as decision_code,
        d.decided_on,
        json_extract_string(d.application, '$.id') as app_id,
        lower(coalesce(cast(dt.decision_categories as varchar), '')) as categories_str,
        row_number() over (
            partition by json_extract_string(d.application, '$.id')
            order by d.decided_on desc nulls last, d.id desc
        ) as rn
    from {{ source('raw_ethos', 'admission_decisions') }} as d
    left join {{ source('raw_ethos', 'admission_decision_types') }} as dt
        on json_extract_string(d.decision_type, '$.id') = dt.id
)

select
    ld.decision_code,
    false as is_prospect,
    'ETHOS' as source_system_code,
    cast((hash(json_extract_string(app.applicant, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(ap.code, '202530') as varchar) as admit_term_code,
    cast(
        row_number() over (
            partition by
                json_extract_string(app.applicant, '$.id'),
                coalesce(ap.code, '202530')
            order by app.applied_on asc nulls last, app.id asc
        ) as smallint
    ) as app_seq,
    cast(coalesce(aat.code, 'FTFT') as varchar) as admit_type_code,
    cast(coalesce(st.code, 'CAMP_01') as varchar) as intended_campus_code,
    cast(coalesce(al.code, 'UG') as varchar) as intended_career_code,
    cast(coalesce(prg.code, 'BS-GEN') as varchar) as intended_program_code,
    cast(coalesce(disc.abbreviation, 'UNDEC') as varchar) as intended_plan_code,
    cast(null as timestamp) as prospected_at,
    cast(try_cast(app.applied_on as timestamp) as timestamp) as applied_at,
    cast(try_cast(app.applied_on as timestamp) as timestamp) as completed_at,
    cast(try_cast(coalesce(app.admitted_on, ld.decided_on) as timestamp) as timestamp)
        as admitted_at,
    cast(try_cast(app.matriculated_on as timestamp) as timestamp) as registered_at,
    cast(try_cast(app.matriculated_on as timestamp) as timestamp) as matriculated_at,
    cast(null as smallint) as test_score_quintile,
    cast(null as numeric(4, 2)) as hs_gpa,
    (app.applied_on is not null) as is_applied,
    (app.applied_on is not null) as is_complete,
    (app.admitted_on is not null or ld.categories_str like '%admit%') as is_admitted,
    (app.matriculated_on is not null or ld.categories_str like '%accept%') as is_confirmed,
    (app.matriculated_on is not null) as is_registered,
    (app.matriculated_on is not null) as is_matriculated,
    case
        when
            app.matriculated_on is not null
            or ld.categories_str like '%accept%'
            then try_cast(coalesce(ld.decided_on, app.admitted_on) as timestamp)
    end as confirmed_at
from {{ source('raw_ethos', 'admission_applications') }} as app
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(app.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'sites') }} as st
    on json_extract_string(app.site, '$.id') = st.id
left join {{ source('raw_ethos', 'admission_application_types') }} as aat
    on json_extract_string(app.type, '$.id') = aat.id
left join {{ source('raw_ethos', 'academic_programs') }} as prg
    on json_extract_string(app.application_academic_programs, '$[0].program.id') = prg.id
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(prg.academic_level, '$.id') = al.id
left join {{ source('raw_ethos', 'academic_disciplines') }} as disc
    on json_extract_string(
        app.application_academic_programs,
        '$[0].disciplines[0].discipline.id'
    ) = disc.id
left join latest_decision as ld
    on app.id = ld.app_id and ld.rn = 1
