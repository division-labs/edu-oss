select
    cast(n.id_num as bigint) as person_id,
    cast(n.id_num as varchar) as university_id,
    cast(null as varchar) as ssn_hash,
    cast(n.first_name as varchar) as legal_first_name,
    cast(n.last_name as varchar) as legal_last_name,
    cast(b.birth_dte as date) as birth_date,
    cast(b.visa_type as varchar) as visa_type,
    cast(b.veteran_status as varchar) as veteran_status_code,
    false as has_ferpa_directory_opt_out,
    cast(b.high_school_cde as varchar) as high_school_ceeb,
    cast(null as numeric(4, 2)) as hs_gpa,
    cast(null as smallint) as sat_composite,
    cast(null as smallint) as act_composite,
    cast(null as bigint) as merged_into_person_id,
    cast(null as timestamp) as merged_at,
    cast(null as varchar) as merged_by,
    'JENZABAR' as source_system_code,
    cast(n.user_dttm as timestamp) as created_at,
    cast(coalesce(b.user_dttm, n.user_dttm) as timestamp) as updated_at,
    (coalesce(e.hispanic_latino, 'N') = 'Y') as is_hispanic_latino,
    (coalesce(e.am_indian_alaskan, 'N') = 'Y') as is_race_aian,
    (coalesce(e.asian, 'N') = 'Y') as is_race_asian,
    (coalesce(e.black_african_amer, 'N') = 'Y') as is_race_black,
    (coalesce(e.hawaiian_pac_isl, 'N') = 'Y') as is_race_nhpi,
    (coalesce(e.white, 'N') = 'Y') as is_race_white,
    coalesce(b.gender, 'U') as sex_code,
    coalesce(b.citizen_of, 'US') as citizenship_code,
    (coalesce(b.first_generation, 'N') = 'Y') as is_first_gen,
    coalesce(n.user_name, 'JENZABAR') as source_user_id,
    coalesce(n.user_name, 'JENZABAR') as created_by,
    coalesce(n.user_name, 'JENZABAR') as updated_by
from {{ source('raw_jenzabar', 'name_master') }} as n
left join {{ source('raw_jenzabar', 'biograph_master') }} as b
    on n.id_num = b.id_num
left join {{ source('raw_jenzabar', 'ethnic_race_report') }} as e
    on n.id_num = e.id_num
