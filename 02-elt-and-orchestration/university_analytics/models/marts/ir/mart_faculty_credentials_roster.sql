{% set min_grad_credits = var('accred_min_in_discipline_grad_credits', 18) %}
{% set terminal_codes = var('accred_terminal_degree_codes', ['PHD', 'EDD', 'MD', 'JD', 'DNP', 'MFA', 'DMA', 'DBA', 'PHARMD']) %}
{% set masters_codes = var('accred_masters_degree_codes', ['MS', 'MA', 'MBA', 'MPH', 'MSN', 'MED', 'MPA', 'MSW']) %}

with sections as (
    select
        term_code,
        crn,
        max(class_campus_code) as class_campus_code,
        max(college_code) as college_code,
        max(dept_code) as dept_code,
        max(subject_code) as subject_code,
        max(course_number) as course_number,
        max(course_title) as course_title,
        max(course_level_code) as course_level_code,
        count(*) as section_enrolled_n
    from {{ ref('stg_sis__enrollments') }}
    where
        counts_in_census is TRUE
        and is_primary_component is TRUE
    group by 1, 2
),

instructor_sections as (
    select
        s.term_code,
        s.crn,
        s.class_campus_code,
        s.college_code,
        s.dept_code,
        s.subject_code,
        s.course_number,
        s.course_title,
        s.course_level_code,
        s.section_enrolled_n,
        si.person_id,
        si.instructional_role_code,
        si.is_primary_instructor,
        fa.rank_code,
        fa.tenure_status_code,
        fa.is_adjunct,
        fa.primary_dept_code,
        coalesce(
            fa.primary_dept_code is not NULL
            and fa.primary_dept_code <> s.dept_code
            and coalesce(fa.secondary_dept_code, '') <> s.dept_code,
            FALSE
        ) as is_cross_dept_assignment,
        coalesce(px.person_research_hash, sha256('faculty:' || cast(si.person_id as varchar)))
            as instructor_research_hash,
        coalesce(upper(trim(fa.highest_degree_code)), 'UNKN') as highest_degree,
        coalesce(
            cast(ov.in_discipline_grad_credits as integer),
            case
                when
                    coalesce(upper(trim(fa.highest_degree_code)), '') in (
                        {% for code in terminal_codes %}
                            '{{ code }}'{% if not loop.last %}, {% endif %}
                        {% endfor %}
                    )
                    then 36
                when
                    coalesce(upper(trim(fa.highest_degree_code)), '') in (
                        {% for code in masters_codes %}
                            '{{ code }}'{% if not loop.last %}, {% endif %}
                        {% endfor %}
                    )
                    then {{ min_grad_credits }}
                else 0
            end
        ) as in_discipline_grad_credits,
        coalesce(cast(ov.tested_experience_approved as boolean), FALSE) as tested_experience_approved,
        nullif(trim(cast(ov.exception_signoff_by as varchar)), '') as exception_signoff_by,
        try_cast(ov.exception_signoff_date as date) as exception_signoff_date
    from sections as s
    inner join {{ ref('stg_sis__section_instructors') }} as si
        on s.term_code = si.term_code and s.crn = si.crn
    left join {{ ref('stg_sis__faculty_appointments') }} as fa
        on si.person_id = fa.person_id and si.term_code = fa.term_code
    left join {{ ref('seed_faculty_credential_overrides') }} as ov
        on
            cast(si.term_code as varchar) = cast(ov.term_code as varchar)
            and cast(si.crn as varchar) = cast(ov.crn as varchar)
            and cast(si.person_id as varchar) = cast(ov.person_id as varchar)
    left join {{ ref('int_person_pseudonym_crosswalk') }} as px
        on si.person_id = px.person_id
),

classified as (
    select
        term_code,
        crn,
        class_campus_code,
        college_code,
        dept_code,
        subject_code,
        course_number,
        course_title,
        course_level_code,
        section_enrolled_n,
        instructor_research_hash,
        instructional_role_code,
        is_primary_instructor,
        rank_code,
        tenure_status_code,
        is_adjunct,
        is_cross_dept_assignment,
        highest_degree,
        in_discipline_grad_credits,
        tested_experience_approved,
        exception_signoff_by,
        exception_signoff_date,
        case
            when
                highest_degree in (
                    {% for code in terminal_codes %}
                        '{{ code }}'{% if not loop.last %}, {% endif %}
                    {% endfor %}
                )
                and in_discipline_grad_credits >= {{ min_grad_credits }}
                then 'QUALIFIED_TERMINAL_DEGREE'
            when
                course_level_code in ('UG', 'DEV')
                and highest_degree in (
                    {% for code in masters_codes %}
                        '{{ code }}'{% if not loop.last %}, {% endif %}
                    {% endfor %}
                )
                and in_discipline_grad_credits >= {{ min_grad_credits }}
                then 'QUALIFIED_MASTERS_18_CREDITS'
            when tested_experience_approved is TRUE
                then 'QUALIFIED_TESTED_EXPERIENCE'
            when exception_signoff_by is not NULL
                then 'EXCEPTION_APPROVED'
            else 'REQUIRES_CREDENTIAL_REVIEW'
        end as qualification_status
    from instructor_sections
)

select
    term_code,
    crn,
    class_campus_code,
    college_code,
    dept_code,
    subject_code,
    course_number,
    course_title,
    course_level_code,
    section_enrolled_n,
    instructor_research_hash,
    instructional_role_code,
    is_primary_instructor,
    rank_code,
    tenure_status_code,
    is_adjunct,
    is_cross_dept_assignment,
    highest_degree,
    in_discipline_grad_credits,
    tested_experience_approved,
    exception_signoff_by,
    exception_signoff_date,
    qualification_status,
    (qualification_status <> 'REQUIRES_CREDENTIAL_REVIEW') as meets_accreditor_standard
from classified
