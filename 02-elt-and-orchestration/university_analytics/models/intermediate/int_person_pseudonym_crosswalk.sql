{{ config(materialized='table', schema='silver') }}

{% set salt = env_var('EDUOSS_PSEUDONYM_SALT', 'eduoss-demo-pseudonym-salt') %}

with canonical_students as (
    select
        s.person_id,
        s.home_state_code,
        s.home_county_fips,
        s.home_postal_prefix,
        coalesce(s.merged_into_person_id, s.person_id) as canonical_person_id
    from {{ ref('stg_sis__students') }} as s
    qualify row_number() over (
        partition by coalesce(s.merged_into_person_id, s.person_id)
        order by s.updated_at desc nulls last, s.person_id asc
    ) = 1
)

select
    canonical_person_id,
    person_id,
    home_state_code,
    home_county_fips,
    home_postal_prefix,
    sha256('{{ salt }}:research:' || cast(canonical_person_id as varchar)) as person_research_hash,
    sha256('{{ salt }}:geo:' || cast(canonical_person_id as varchar)) as person_geo_hash,
    sha256('{{ salt }}:exchange:' || cast(canonical_person_id as varchar)) as person_external_exchange_hash,
    sha256(
        '|'
        || upper(trim(coalesce(cast(home_county_fips as varchar), '')))
        || '|'
        || upper(trim(coalesce(cast(home_state_code as varchar), '')))
        || '|'
        || upper(trim(coalesce(cast(home_postal_prefix as varchar), '')))
    ) as address_hash
from canonical_students
