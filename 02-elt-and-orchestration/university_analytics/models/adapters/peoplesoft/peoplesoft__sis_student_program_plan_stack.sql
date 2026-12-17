select
    cast(
        abs(hash(p.emplid || '-' || p.acad_career || '-' || p.stdnt_car_nbr || '-' || cast(p.effdt as varchar) || '-' || p.effseq || '-' || coalesce(pl.acad_plan, '')))
        as bigint
    ) as stack_id,
    cast(coalesce(try_cast(p.emplid as bigint), abs(hash(p.emplid))) as bigint) as person_id,
    cast(coalesce(p.strm, p.admit_term) as varchar) as term_code,
    cast(1 as smallint) as program_seq,
    cast(coalesce(pl.plan_sequence, 1) as smallint) as plan_seq,
    cast(p.effdt as date) as effdt,
    cast(coalesce(p.effseq, 0) as smallint) as effseq,
    cast(p.acad_prog as varchar) as program_code,
    cast(coalesce(pl.acad_plan, 'UNDEC') as varchar) as plan_code,
    cast(pl.acad_sub_plan as varchar) as subplan_code,
    cast(p.prog_reason as varchar) as action_reason_code,
    true as is_frozen,
    cast(p.lastupddttm as timestamp) as frozen_at,
    'PEOPLESOFT' as frozen_by,
    cast(coalesce(try_cast(p.emplid as bigint), abs(hash(p.emplid))) as bigint) * 100
    + cast(coalesce(p.stdnt_car_nbr, 0) as bigint) * 10
    + case p.acad_career when 'UGRD' then 1 when 'GRAD' then 2 else 9 end as career_id,
    coalesce(p.campus, 'CAMP_01') as program_campus_code,
    case p.prog_status
        when 'AC' then 'ACTV'
        when 'CM' then 'COMP'
        else coalesce(p.prog_status, 'ACTV')
    end as program_status_code,
    coalesce(p.prog_action, 'DATA') as action_code,
    (coalesce(pl.plan_sequence, 1) = 1) as is_primary_for_career
from {{ source('raw_peoplesoft', 'ps_acad_prog') }} as p
left join {{ source('raw_peoplesoft', 'ps_acad_plan') }} as pl
    on
        p.emplid = pl.emplid
        and p.acad_career = pl.acad_career
        and p.stdnt_car_nbr = pl.stdnt_car_nbr
        and p.effdt = pl.effdt
        and p.effseq = pl.effseq
