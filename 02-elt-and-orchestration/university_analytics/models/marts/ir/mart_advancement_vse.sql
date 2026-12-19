with cal_days as (
    select
        calendar_date,
        fiscal_quarter
    from {{ ref('dim_institutional_calendar') }}
    where career_code in ('UG', 'ALL')
    qualify row_number() over (partition by calendar_date order by case when career_code = 'UG' then 0 else 1 end) = 1
),

alumni_base as (
    select
        primary_college_code,
        count(
            distinct case
                when constituent_type_code = 'ALUMNI' and is_living and is_degree_holder
                    then constituent_id
            end
        ) as vse_alumni_solicitable_base
    from {{ ref('stg_advancement__giving') }}
    group by 1
),

gifts_agg as (
    select
        g.fiscal_year,
        g.primary_college_code,
        coalesce(g.fund_restriction_type, 'UNRESTRICTED') as fund_restriction_type,
        count(
            distinct case
                when
                    g.constituent_type_code = 'ALUMNI'
                    and g.is_living
                    and g.is_degree_holder
                    and g.is_hard_credit
                    and g.amount_usd > 0
                    then g.constituent_id
            end
        ) as vse_alumni_donors,
        round(
            sum(case when g.is_hard_credit then coalesce(g.amount_usd, 0.00) else 0.00 end),
            2
        ) as hard_credit_cash_usd,
        round(
            sum(case when g.is_hard_credit and coalesce(c.fiscal_quarter, 0) = 4 then coalesce(g.amount_usd, 0.00) else 0.00 end),
            2
        ) as q4_fiscal_close_cash_usd,
        round(sum(coalesce(g.pledge_commitment_usd, 0.00)), 2) as new_pledge_commitments_usd
    from {{ ref('stg_advancement__giving') }} as g
    left join cal_days as c
        on g.gift_date = c.calendar_date
    where g.gift_id is not NULL
    group by 1, 2, 3
)

select
    g.fiscal_year,
    g.primary_college_code,
    g.fund_restriction_type,
    g.vse_alumni_donors,
    g.hard_credit_cash_usd,
    g.q4_fiscal_close_cash_usd,
    g.new_pledge_commitments_usd,
    coalesce(ab.vse_alumni_solicitable_base, 0) as vse_alumni_solicitable_base,
    round(
        100.0 * g.vse_alumni_donors / nullif(ab.vse_alumni_solicitable_base, 0),
        2
    ) as alumni_participation_rate_pct
from gifts_agg as g
left join alumni_base as ab
    on g.primary_college_code = ab.primary_college_code
