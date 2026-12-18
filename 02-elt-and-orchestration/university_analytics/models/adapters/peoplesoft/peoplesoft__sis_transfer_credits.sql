select
    'TRNS' as credit_source_type_code,
    true as is_applied_to_degree,
    cast(abs(hash(emplid || '-' || articulation_term || '-' || model_nbr)) as bigint)
        as transfer_credit_id,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(abs(hash(emplid || '-' || coalesce(acad_career, 'UG'))) as bigint) as career_id,
    cast(articulation_term as varchar) as applied_term_code,
    cast(ext_org_id as varchar) as source_institution_ceeb,
    cast(null as varchar) as source_course_code,
    cast(null as bigint) as equivalent_course_id,
    cast(coalesce(unt_trnsfr, 0.00) as numeric(5, 2)) as credits_attempted,
    cast(coalesce(unt_trnsfr, 0.00) as numeric(5, 2)) as credits_accepted,
    cast(crse_grade_off as varchar) as transfer_grade
from {{ source('raw_peoplesoft', 'ps_trns_crse_sch') }}
