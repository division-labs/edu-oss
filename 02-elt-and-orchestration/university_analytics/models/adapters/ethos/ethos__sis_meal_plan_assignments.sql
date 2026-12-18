select
    cast((hash(json_extract_string(mp.person, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(ap.code, '202530') as varchar) as term_code,
    cast('UNLIM_PLUS' as varchar) as meal_plan_code,
    cast(
        coalesce(
            try_cast(
                json_extract_string(mp.assigned_rates, '$[0].rate.amount.value') as numeric(8, 2)
            ),
            2450.00
        ) as numeric(8, 2)
    ) as billed_meal_rate,
    cast(upper(coalesce(mp.status, 'ACTIVE')) as varchar) as plan_status_code
from {{ source('raw_ethos', 'meal_plan_assignments') }} as mp
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(mp.academic_period, '$.id') = ap.id
