with creds as (
    select
        p.id,
        unnest(try_cast(p.credentials as json[])) as c
    from {{ source('raw_ethos', 'persons') }} as p
),

cred_id as (
    select
        cr.id,
        max(
            case
                when
                    json_extract_string(cr.c, '$.type')
                    in ('bannerId', 'bannerSourcedId', 'colleaguePersonId')
                    then json_extract_string(cr.c, '$.value')
            end
        ) as erp_university_id,
        max(
            case
                when json_extract_string(cr.c, '$.type') in ('bannerId', 'bannerSourcedId')
                    then 'BANNER'
                when json_extract_string(cr.c, '$.type') = 'colleaguePersonId'
                    then 'COLLEAGUE'
            end
        ) as detected_erp
    from creds as cr
    group by 1
),

names_flat as (
    select
        p.id,
        unnest(try_cast(p.names as json[])) as n
    from {{ source('raw_ethos', 'persons') }} as p
),

name_pick as (
    select
        nf.id,
        coalesce(
            max(
                case
                    when lower(coalesce(json_extract_string(nf.n, '$.preference'), '')) = 'preferred'
                        then json_extract_string(nf.n, '$.firstName')
                end
            ),
            max(json_extract_string(nf.n, '$.firstName'))
        ) as first_name,
        coalesce(
            max(
                case
                    when lower(coalesce(json_extract_string(nf.n, '$.preference'), '')) = 'preferred'
                        then json_extract_string(nf.n, '$.lastName')
                end
            ),
            max(json_extract_string(nf.n, '$.lastName'))
        ) as last_name
    from names_flat as nf
    group by 1
),

races_flat as (
    select
        p.id,
        unnest(try_cast(p.races as json[])) as r
    from {{ source('raw_ethos', 'persons') }} as p
),

race_flags as (
    select
        rf.id,
        bool_or(
            lower(coalesce(cast(rf.r as varchar), '')) like '%americanindian%'
        ) as is_race_aian,
        bool_or(
            lower(coalesce(cast(rf.r as varchar), '')) like '%asian%'
        ) as is_race_asian,
        bool_or(
            lower(coalesce(cast(rf.r as varchar), '')) like '%black%'
        ) as is_race_black,
        bool_or(
            lower(coalesce(cast(rf.r as varchar), '')) like '%pacificislander%'
        ) as is_race_nhpi,
        bool_or(
            lower(coalesce(cast(rf.r as varchar), '')) like '%white%'
        ) as is_race_white
    from races_flat as rf
    group by 1
)

select
    false as is_first_gen,
    'ETHOS' as source_user_id,
    'ETHOS' as created_by,
    'ETHOS' as updated_by,
    cast((hash(p.id) & 9223372036854775807) as bigint) as person_id,
    cast(
        coalesce(
            c.erp_university_id,
            json_extract_string(p.credentials, '$[0].value'),
            p.id
        ) as varchar
    ) as university_id,
    cast(null as varchar) as ssn_hash,
    cast(
        coalesce(n.first_name, json_extract_string(p.names, '$[0].firstName')) as varchar
    ) as legal_first_name,
    cast(
        coalesce(n.last_name, json_extract_string(p.names, '$[0].lastName')) as varchar
    ) as legal_last_name,
    cast(try_cast(p.date_of_birth as date) as date) as birth_date,
    cast(null as varchar) as visa_type,
    cast(json_extract_string(p.veteran_status, '$.id') as varchar) as veteran_status_code,
    cast(null as varchar) as high_school_ceeb,
    cast(null as numeric(4, 2)) as hs_gpa,
    cast(null as smallint) as sat_composite,
    cast(null as smallint) as act_composite,
    cast(null as varchar) as home_state_code,
    cast(null as varchar) as home_county_fips,
    cast(null as varchar) as home_postal_prefix,
    cast('USA' as varchar) as origin_country_code,
    cast(null as bigint) as merged_into_person_id,
    cast(null as timestamp) as merged_at,
    cast(null as varchar) as merged_by,
    coalesce(
        lower(cast(p.ethnicity as varchar)) like '%hispanic%'
        and lower(cast(p.ethnicity as varchar)) not like '%nonhispanic%'
        and lower(cast(p.ethnicity as varchar)) not like '%non-hispanic%',
        false
    ) as is_hispanic_latino,
    coalesce(r.is_race_aian, false) as is_race_aian,
    coalesce(r.is_race_asian, false) as is_race_asian,
    coalesce(r.is_race_black, false) as is_race_black,
    coalesce(r.is_race_nhpi, false) as is_race_nhpi,
    coalesce(r.is_race_white, false) as is_race_white,
    (p.privacy_status is not null) as has_ferpa_directory_opt_out,
    coalesce(c.detected_erp, 'ETHOS') as source_system_code,
    current_timestamp as created_at,
    current_timestamp as updated_at,
    case lower(coalesce(p.gender, ''))
        when 'male' then 'M'
        when 'female' then 'F'
        else 'U'
    end as sex_code,
    case
        when
            p.citizenship_status is not null
            and lower(cast(p.citizenship_status as varchar)) like '%non%'
            then 'NRA'
        else 'US'
    end as citizenship_code
from {{ source('raw_ethos', 'persons') }} as p
left join cred_id as c
    on p.id = c.id
left join name_pick as n
    on p.id = n.id
left join race_flags as r
    on p.id = r.id
