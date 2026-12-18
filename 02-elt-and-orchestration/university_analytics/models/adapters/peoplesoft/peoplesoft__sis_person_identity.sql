with latest_name as (
    select
        *,
        row_number() over (partition by emplid order by effdt desc, lastupddttm desc) as rn
    from {{ source('raw_peoplesoft', 'ps_person_name') }}
    where coalesce(name_type, 'PRI') = 'PRI'
),

ethn as (
    select
        emplid,
        bool_or(coalesce(hisp_latino, 'N') = 'Y') as is_hispanic_latino,
        bool_or(ethnic_grp_cd = 'AMIND') as is_race_aian,
        bool_or(ethnic_grp_cd = 'ASIAN') as is_race_asian,
        bool_or(ethnic_grp_cd = 'BLACK') as is_race_black,
        bool_or(ethnic_grp_cd = 'PACIF') as is_race_nhpi,
        bool_or(ethnic_grp_cd = 'WHITE') as is_race_white
    from {{ source('raw_peoplesoft', 'ps_ethnicity_dtl') }}
    group by 1
)

select
    cast(coalesce(try_cast(n.emplid as bigint), abs(hash(n.emplid))) as bigint) as person_id,
    cast(n.emplid as varchar) as university_id,
    cast(null as varchar) as ssn_hash,
    cast(n.first_name as varchar) as legal_first_name,
    cast(n.last_name as varchar) as legal_last_name,
    cast(p.birthdate as date) as birth_date,
    cast(null as varchar) as visa_type,
    false as is_first_gen,
    cast(null as varchar) as veteran_status_code,
    cast(null as varchar) as high_school_ceeb,
    cast(null as numeric(4, 2)) as hs_gpa,
    cast(null as smallint) as sat_composite,
    cast(null as smallint) as act_composite,
    cast(null as varchar) as home_state_code,
    cast(null as varchar) as home_county_fips,
    cast(null as varchar) as home_postal_prefix,
    'USA' as origin_country_code,
    cast(null as bigint) as merged_into_person_id,
    cast(null as timestamp) as merged_at,
    cast(null as varchar) as merged_by,
    'PEOPLESOFT' as source_system_code,
    'PEOPLESOFT' as source_user_id,
    cast(n.lastupddttm as timestamp) as created_at,
    'PEOPLESOFT' as created_by,
    cast(coalesce(p.lastupddttm, n.lastupddttm) as timestamp) as updated_at,
    'PEOPLESOFT' as updated_by,
    coalesce(e.is_hispanic_latino, false) as is_hispanic_latino,
    coalesce(e.is_race_aian, false) as is_race_aian,
    coalesce(e.is_race_asian, false) as is_race_asian,
    coalesce(e.is_race_black, false) as is_race_black,
    coalesce(e.is_race_nhpi, false) as is_race_nhpi,
    coalesce(e.is_race_white, false) as is_race_white,
    coalesce(p.sex, 'U') as sex_code,
    coalesce(p.citizenship_status, 'US') as citizenship_code,
    (coalesce(p.ferpa, 'N') = 'Y') as has_ferpa_directory_opt_out
from latest_name as n
left join {{ source('raw_peoplesoft', 'ps_personal_data') }} as p
    on n.emplid = p.emplid
left join ethn as e
    on n.emplid = e.emplid
where n.rn = 1
