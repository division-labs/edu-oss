select
    cast((hash(json_extract_string(ha.person, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast((hash(json_extract_string(ha.person, '$.id') || '::UG') & 9223372036854775807) as bigint)
        as career_id,
    cast(coalesce(ap.code, '202530') as varchar) as term_code,
    cast(coalesce(b.code, 'RH_QUAD') as varchar) as hall_code,
    cast('DOUBLE' as varchar) as room_occupancy_type,
    cast(upper(coalesce(ha.status, 'CHECKED_IN')) as varchar) as housing_status_code,
    cast(
        coalesce(
            try_cast(
                json_extract_string(ha.room_rates, '$[0].rate.amount.value') as numeric(8, 2)
            ),
            3800.00
        ) as numeric(8, 2)
    ) as billed_housing_rate,
    cast(0.00 as numeric(8, 2)) as prorated_credit_usd,
    cast(try_cast(ha.start_on as date) as date) as move_in_date,
    cast(try_cast(ha.end_on as date) as date) as move_out_date
from {{ source('raw_ethos', 'housing_assignments') }} as ha
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(ha.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'rooms') }} as rm
    on json_extract_string(ha.room, '$.id') = rm.id
left join {{ source('raw_ethos', 'buildings') }} as b
    on json_extract_string(rm.building, '$.id') = b.id
