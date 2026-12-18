select
    cast(l.sorlcur_pidm as bigint) as person_id,
    cast(l.sorlcur_term_code as varchar) as term_code,
    cast(coalesce(l.sorlcur_priority_no, 1) as smallint) as program_seq,
    cast(coalesce(f.sorlfos_priority_no, 1) as smallint) as plan_seq,
    cast(l.sorlcur_activity_date as date) as effdt,
    cast(coalesce(f.sorlfos_seqno, 1) as smallint) as effseq,
    cast(l.sorlcur_program as varchar) as program_code,
    cast(coalesce(f.sorlfos_majr_code, 'UNDEC') as varchar) as plan_code,
    cast(null as varchar) as subplan_code,
    cast(null as varchar) as action_reason_code,
    true as is_frozen,
    cast(l.sorlcur_activity_date as timestamp) as frozen_at,
    cast(l.sorlcur_pidm as bigint) * 100000 + cast(l.sorlcur_seqno as bigint) as stack_id,
    cast(l.sorlcur_pidm as bigint) * 100 + case coalesce(l.sorlcur_levl_code, 'UG')
        when 'UG' then 1
        when 'GR' then 2
        when 'PB' then 3
        when 'LAW' then 4
        when 'MED' then 5
        else 9
    end as career_id,
    coalesce(l.sorlcur_camp_code, 'CAMP_01') as program_campus_code,
    coalesce(l.sorlcur_cact_code, 'ACTV') as program_status_code,
    coalesce(f.sorlfos_csts_code, 'DATA') as action_code,
    (coalesce(l.sorlcur_priority_no, 1) = 1) as is_primary_for_career,
    coalesce(l.sorlcur_user_id, 'BANNER') as frozen_by
from {{ source('raw_banner', 'sorlcur') }} as l
left join {{ source('raw_banner', 'sorlfos') }} as f
    on
        l.sorlcur_pidm = f.sorlfos_pidm
        and l.sorlcur_seqno = f.sorlfos_lcur_seqno
