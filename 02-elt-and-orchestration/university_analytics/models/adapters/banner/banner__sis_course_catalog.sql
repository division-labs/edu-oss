with latest as (
    select
        *,
        row_number() over (
            partition by scbcrse_subj_code, scbcrse_crse_numb
            order by scbcrse_eff_term desc
        ) as rn
    from {{ source('raw_banner', 'scbcrse') }}
)

select
    cast(abs(hash(scbcrse_subj_code || '-' || scbcrse_crse_numb)) as bigint) as course_id,
    cast(scbcrse_subj_code as varchar) as subject_code,
    cast(scbcrse_crse_numb as varchar) as course_number,
    cast(scbcrse_title as varchar) as course_title,
    'UG' as course_level_code,
    false as is_gen_ed,
    coalesce(scbcrse_coll_code, 'ARTS') as college_code,
    coalesce(scbcrse_dept_code, scbcrse_subj_code) as dept_code,
    coalesce(scbcrse_cipc_code, '24.0101') as cip_code_6,
    (cast(coalesce(try_cast(left(scbcrse_crse_numb, 3) as integer), 100) as integer) < 200)
        as is_gateway_course,
    (cast(coalesce(try_cast(left(scbcrse_crse_numb, 3) as integer), 100) as integer) < 100)
        as is_developmental
from latest
where rn = 1
