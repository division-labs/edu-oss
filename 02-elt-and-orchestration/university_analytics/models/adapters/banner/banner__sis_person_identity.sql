with current_id as (
    select
        spriden_pidm,
        spriden_id,
        spriden_last_name,
        spriden_first_name,
        spriden_user,
        spriden_activity_date,
        spriden_data_origin
    from {{ source('raw_banner', 'spriden') }}
    where spriden_change_ind is null
),

race_flags as (
    select
        gorprac_pidm,
        bool_or(gorprac_race_cde = '1') as is_race_aian,
        bool_or(gorprac_race_cde = '2') as is_race_asian,
        bool_or(gorprac_race_cde = '3') as is_race_black,
        bool_or(gorprac_race_cde = '4') as is_race_nhpi,
        bool_or(gorprac_race_cde = '5') as is_race_white
    from {{ source('raw_banner', 'gorprac') }}
    group by 1
)

select
    cast(i.spriden_pidm as bigint) as person_id,
    cast(i.spriden_id as varchar) as university_id,
    cast(null as varchar) as ssn_hash,
    cast(i.spriden_first_name as varchar) as legal_first_name,
    cast(i.spriden_last_name as varchar) as legal_last_name,
    cast(p.spbpers_birth_date as date) as birth_date,
    cast(null as varchar) as visa_type,
    false as is_first_gen,
    cast(p.spbpers_vetc_file_number as varchar) as veteran_status_code,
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
    cast(i.spriden_activity_date as timestamp) as created_at,
    cast(coalesce(p.spbpers_activity_date, i.spriden_activity_date) as timestamp) as updated_at,
    (coalesce(p.spbpers_ethn_cde, '') = '2') as is_hispanic_latino,
    coalesce(r.is_race_aian, false) as is_race_aian,
    coalesce(r.is_race_asian, false) as is_race_asian,
    coalesce(r.is_race_black, false) as is_race_black,
    coalesce(r.is_race_nhpi, false) as is_race_nhpi,
    coalesce(r.is_race_white, false) as is_race_white,
    coalesce(p.spbpers_sex, 'U') as sex_code,
    coalesce(p.spbpers_citz_code, 'US') as citizenship_code,
    (coalesce(p.spbpers_confid_ind, 'N') = 'Y') as has_ferpa_directory_opt_out,
    coalesce(i.spriden_data_origin, 'BANNER') as source_system_code,
    coalesce(i.spriden_user, 'BANNER') as source_user_id,
    coalesce(i.spriden_user, 'BANNER') as created_by,
    coalesce(i.spriden_user, 'BANNER') as updated_by
from current_id as i
left join {{ source('raw_banner', 'spbpers') }} as p
    on i.spriden_pidm = p.spbpers_pidm
left join race_flags as r
    on i.spriden_pidm = r.gorprac_pidm
