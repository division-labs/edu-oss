select
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(completion_term as varchar) as award_term_code,
    cast(coalesce(try_cast(stdnt_degr as smallint), 1) as smallint) as degree_seq,
    'CAMP_01' as award_campus_code,
    cast(degree as varchar) as program_code,
    cast(degree as varchar) as plan_code,
    cast(null as varchar) as subplan_code,
    cast(1 as smallint) as ipeds_major_num,
    cast(degr_confer_dt as date) as conferral_date,
    cast(honors_prefix as varchar) as honors_code,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) * 100
    + case acad_career when 'UGRD' then 1 when 'GRAD' then 2 else 9 end as career_id,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) * 100000
    + cast(coalesce(try_cast(stdnt_degr as bigint), 1) as bigint) as stack_id,
    (coalesce(try_cast(stdnt_degr as integer), 1) = 1) as is_primary_award
from {{ source('raw_peoplesoft', 'ps_acad_degr') }}
where degr_confer_dt is not null
