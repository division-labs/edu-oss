with cal_days as (
    select
        calendar_date,
        fiscal_year,
        fiscal_year_label,
        fiscal_quarter,
        fiscal_quarter_label,
        calendar_quarter_label,
        planning_cycle_code,
        term_code,
        term_phase_code
    from {{ ref('dim_institutional_calendar') }}
    where career_code in ('UG', 'ALL')
    qualify row_number() over (partition by calendar_date order by case when career_code = 'UG' then 0 else 1 end) = 1
),

gl_enriched as (
    select
        c.calendar_quarter_label,
        c.planning_cycle_code,
        c.term_phase_code,
        g.campus_code,
        g.fund_type_code,
        g.ipeds_functional_class,
        g.is_revenue,
        g.amount_usd,
        coalesce(c.fiscal_year, g.fiscal_year) as fiscal_year,
        coalesce(c.fiscal_year_label, 'FY' || right(cast(g.fiscal_year as VARCHAR), 2)) as fiscal_year_label,
        coalesce(c.fiscal_quarter, 1) as fiscal_quarter,
        coalesce(c.fiscal_quarter_label, 'FY' || right(cast(g.fiscal_year as VARCHAR), 2) || '-Q1') as fiscal_quarter_label,
        coalesce(c.term_code, g.term_code) as term_code
    from {{ ref('stg_finance__gl_transactions') }} as g
    left join cal_days as c
        on g.posted_date = c.calendar_date
)

select
    fiscal_year,
    fiscal_year_label,
    fiscal_quarter,
    fiscal_quarter_label,
    calendar_quarter_label,
    planning_cycle_code,
    term_code,
    term_phase_code,
    campus_code,
    fund_type_code,
    ipeds_functional_class,
    is_revenue,
    round(sum(amount_usd), 2) as total_amount_usd
from gl_enriched
group by 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12
