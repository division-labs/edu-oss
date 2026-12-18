select
    cast(ssbsect_term_code as varchar) as term_code,
    cast(ssbsect_crn as varchar) as crn,
    cast(abs(hash(ssbsect_subj_code || '-' || ssbsect_crse_numb)) as bigint) as course_id,
    true as is_primary_component,
    cast(null as varchar) as combined_section_id,
    true as is_combined_primary,
    coalesce(ssbsect_camp_code, 'CAMP_01') as class_campus_code,
    coalesce(ssbsect_insm_code, 'F2F') as instructional_method_code,
    coalesce(ssbsect_schd_code, 'LEC') as component_code,
    coalesce(ssbsect_ptrm_code, '1') as session_code
from {{ source('raw_banner', 'ssbsect') }}
