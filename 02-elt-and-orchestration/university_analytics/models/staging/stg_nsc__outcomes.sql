select
    your_unique_identifier as university_id,
    person_id,
    college_code_branch,
    college_name,
    college_state,
    two_year_four_year,
    public_private,
    cast(enrollment_begin as DATE) as enrollment_begin_date,
    cast(enrollment_end as DATE) as enrollment_end_date,
    enrollment_status as nsc_enrollment_status_code,
    cast(graduation_date as DATE) as external_graduation_date,
    degree_title as external_degree_title,
    major_cip_1 as external_cip_code_6,
    (record_found = 'Y') as is_record_found,
    (graduated = 'Y') as is_external_graduate
from {{ source('raw_external', 'nsc_student_tracker') }}
