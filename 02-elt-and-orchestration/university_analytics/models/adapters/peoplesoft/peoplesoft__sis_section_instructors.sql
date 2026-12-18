select
    cast(ia.strm as varchar) as term_code,
    cast(ia.crse_id || '-' || ia.class_section as varchar) as crn,
    cast(coalesce(try_cast(ia.emplid as bigint), abs(hash(ia.emplid))) as bigint) as person_id,
    cast(coalesce(ia.instr_role, 'PRIMARY') as varchar) as instructional_role_code,
    cast(coalesce(ia.instr_load_factor, 100.00) as numeric(5, 2)) as responsibility_pct,
    cast(least(greatest(coalesce(ia.instr_load_factor, 100.00) / 400.0, 0.01), 1.00) as numeric(4, 2))
        as workload_fte,
    (coalesce(ia.instr_role, 'PI') = 'PI') as is_primary_instructor
from {{ source('raw_peoplesoft', 'ps_instr_assign') }} as ia
