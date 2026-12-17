with ranked as (
    select
        *,
        row_number() over (
            partition by emplid, acad_career, stdnt_car_nbr
            order by effdt desc, effseq desc
        ) as rn
    from {{ source('raw_peoplesoft', 'ps_acad_prog') }}
)

select
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(coalesce(stdnt_car_nbr, 0) + 1 as smallint) as career_seq,
    'FTFT' as admit_type_code,
    cast(null as varchar) as completed_term_code,
    cast(null as numeric(4, 3)) as cum_gpa,
    cast(0.0 as numeric(6, 2)) as cum_earned_credits,
    'PEOPLESOFT' as source_system_code,
    'PEOPLESOFT' as source_user_id,
    cast(lastupddttm as timestamp) as created_at,
    'PEOPLESOFT' as created_by,
    cast(lastupddttm as timestamp) as updated_at,
    'PEOPLESOFT' as updated_by,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) * 100
    + cast(coalesce(stdnt_car_nbr, 0) as bigint) * 10
    + case acad_career when 'UGRD' then 1 when 'GRAD' then 2 else 9 end as career_id,
    case acad_career
        when 'UGRD' then 'UG'
        when 'GRAD' then 'GR'
        else coalesce(acad_career, 'UG')
    end as career_code,
    coalesce(campus, 'CAMP_01') as student_campus_code,
    coalesce(admit_term, strm) as admit_term_code,
    case prog_status
        when 'AC' then 'ACTV'
        when 'CM' then 'COMP'
        else coalesce(prog_status, 'ACTV')
    end as career_status_code
from ranked
where rn = 1
