select
    person_id,
    university_id,
    ssn_hash,
    legal_first_name,
    legal_last_name,
    birth_date,
    is_hispanic_latino,
    is_race_aian,
    is_race_asian,
    is_race_black,
    is_race_nhpi,
    is_race_white,
    sex_code,
    citizenship_code,
    visa_type,
    is_first_gen,
    veteran_status_code,
    has_ferpa_directory_opt_out,
    high_school_ceeb,
    hs_gpa,
    sat_composite,
    act_composite,
    home_state_code,
    home_county_fips,
    home_postal_prefix,
    origin_country_code,
    merged_into_person_id,
    merged_at,
    merged_by,
    source_system_code,
    source_user_id,
    created_at,
    created_by,
    updated_at,
    updated_by,
    case
        when citizenship_code <> 'US' and visa_type is not NULL then 1
        when is_hispanic_latino is TRUE then 2
        when (
            (case when is_race_aian then 1 else 0 end)
            + (case when is_race_asian then 1 else 0 end)
            + (case when is_race_black then 1 else 0 end)
            + (case when is_race_nhpi then 1 else 0 end)
            + (case when is_race_white then 1 else 0 end)
        ) >= 2 then 8
        when is_race_aian then 3
        when is_race_asian then 4
        when is_race_black then 5
        when is_race_nhpi then 6
        when is_race_white then 7
        else 9
    end as ipeds_race_ethnicity_code
from {{ sis_source('sis_person_identity') }}
