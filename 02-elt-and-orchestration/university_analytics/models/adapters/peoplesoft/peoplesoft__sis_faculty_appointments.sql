with latest_job as (
    select
        *,
        row_number() over (partition by emplid, empl_rcd order by effdt desc, effseq desc) as rn
    from {{ source('raw_peoplesoft', 'ps_job') }}
)

select
    false as is_adjunct,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast('202530' as varchar) as term_code,
    cast('CAMP_01' as varchar) as appointment_campus_code,
    cast(coalesce(deptid, 'GEN') as varchar) as primary_dept_code,
    cast('ARTS' as varchar) as primary_college_code,
    cast(coalesce(jobcode, 'INSTR') as varchar) as rank_code,
    cast('TT' as varchar) as tenure_status_code,
    cast('UNKN' as varchar) as highest_degree_code,
    cast(least(greatest(coalesce(fte, 1.00), 0.01), 1.00) as numeric(4, 2)) as fte_allocation,
    cast(9 as smallint) as contract_months,
    cast('INSTRUCTION' as varchar) as ipeds_hr_category,
    cast(null as varchar) as secondary_dept_code,
    cast(null as varchar) as secondary_college_code,
    cast(100.00 as numeric(5, 2)) as primary_dept_fte_pct,
    cast(annual_rt as numeric(10, 2)) as salary_base_annual,
    cast(annual_rt as numeric(10, 2)) as salary_9mo_equated,
    cast('BAND_NA' as varchar) as salary_band
from latest_job
where rn = 1
