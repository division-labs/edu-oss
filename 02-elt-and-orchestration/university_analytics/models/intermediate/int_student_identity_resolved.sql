select
    s.person_id,
    s.university_id,
    s.birth_date,
    s.sex_code,
    s.citizenship_code,
    s.visa_type,
    s.is_hispanic_latino,
    s.is_race_aian,
    s.is_race_asian,
    s.is_race_black,
    s.is_race_nhpi,
    s.is_race_white,
    s.ipeds_race_ethnicity_code,
    s.is_first_gen,
    s.has_ferpa_directory_opt_out,
    s.hs_gpa,
    s.sat_composite,
    s.act_composite,
    crm.slate_person_guid,
    crm.common_app_id,
    crm.source_name as crm_source_name,
    coalesce(s.merged_into_person_id, s.person_id) as canonical_person_id,
    (s.merged_into_person_id is not NULL) as is_duplicate_merged
from {{ ref('stg_sis__students') }} as s
left join {{ ref('stg_crm__prospects_apps') }} as crm
    on s.person_id = crm.person_id
qualify row_number() over (partition by s.person_id order by crm.ingested_at desc nulls last) = 1
