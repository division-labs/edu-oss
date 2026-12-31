{{ config(materialized='table', schema='gold') }}

-- Audited Institutional Financial Health Ratios:
-- 1. NACUBO / Prager, Sealy & Co. Composite Financial Index (CFI: Primary Reserve 35%, Viability 20%, RONA 20%, NOR 25%)
-- 2. U.S. Dept. of Education Federal Financial Responsibility Composite Score (34 CFR 668.172)

with gl_annual as (
    select
        fiscal_year,
        campus_code,
        round(sum(case when is_revenue is true then amount_usd else 0.0 end), 2) as operating_revenues_usd,
        round(sum(case when is_revenue is false then amount_usd else 0.0 end), 2) as operating_expenses_usd
    from {{ ref('stg_finance__gl_transactions') }}
    group by 1, 2
),

ratios as (
    select
        g.fiscal_year,
        g.campus_code,
        g.operating_revenues_usd,
        g.operating_expenses_usd,
        bs.expendable_net_assets_usd,
        bs.unrestricted_net_assets_usd,
        bs.total_net_assets_usd,
        bs.prior_total_net_assets_usd,
        bs.long_term_debt_usd,
        bs.total_assets_usd,
        bs.audit_opinion_status,
        round(g.operating_revenues_usd - g.operating_expenses_usd, 2) as operating_surplus_usd,
        round(bs.expendable_net_assets_usd / nullif(g.operating_expenses_usd, 0.0), 4) as primary_reserve_ratio,
        round(bs.expendable_net_assets_usd / nullif(bs.long_term_debt_usd, 0.0), 4) as viability_ratio,
        round(
            (bs.total_net_assets_usd - bs.prior_total_net_assets_usd) / nullif(bs.prior_total_net_assets_usd, 0.0),
            4
        ) as rona_ratio,
        round(
            (g.operating_revenues_usd - g.operating_expenses_usd) / nullif(g.operating_revenues_usd, 0.0),
            4
        ) as net_operating_revenues_ratio,
        round(bs.total_net_assets_usd / nullif(bs.total_assets_usd, 0.0), 4) as equity_ratio,
        case
            when bs.fiscal_year is not null then 'AUDITED_INPUTS_PRESENT'
            else 'MISSING_BALANCE_SHEET_INPUTS'
        end as balance_sheet_status
    from gl_annual as g
    left join {{ ref('seed_balance_sheet_inputs') }} as bs
        on g.fiscal_year = bs.fiscal_year and g.campus_code = bs.campus_code
),

scored as (
    select
        fiscal_year,
        campus_code,
        balance_sheet_status,
        operating_revenues_usd,
        operating_expenses_usd,
        operating_surplus_usd,
        expendable_net_assets_usd,
        unrestricted_net_assets_usd,
        total_net_assets_usd,
        long_term_debt_usd,
        total_assets_usd,
        audit_opinion_status,
        primary_reserve_ratio,
        viability_ratio,
        rona_ratio,
        net_operating_revenues_ratio,
        equity_ratio,
        -- NACUBO CFI strength factors clamped to [-4.0, 10.0] (NULL when input ratio is NULL)
        case
            when primary_reserve_ratio is not null
                then round(least(10.0, greatest(-4.0, primary_reserve_ratio / 0.133)), 3)
        end as cfi_primary_reserve_strength,
        case
            when viability_ratio is not null
                then round(least(10.0, greatest(-4.0, viability_ratio / 0.417)), 3)
        end as cfi_viability_strength,
        case
            when rona_ratio is not null
                then round(least(10.0, greatest(-4.0, rona_ratio / 0.020)), 3)
        end as cfi_rona_strength,
        case
            when net_operating_revenues_ratio is not null
                then round(least(10.0, greatest(-4.0, net_operating_revenues_ratio / 0.013)), 3)
        end as cfi_nor_strength,
        -- ED 34 CFR 668.172 strength scores clamped to [-1.0, 3.0] (weights: 40% PR, 40% Equity, 20% Net Income)
        case
            when primary_reserve_ratio is not null
                then round(least(3.0, greatest(-1.0, primary_reserve_ratio * 10.0)), 3)
        end as ed_primary_reserve_score,
        case
            when equity_ratio is not null
                then round(least(3.0, greatest(-1.0, equity_ratio * 6.0)), 3)
        end as ed_equity_score,
        case
            when net_operating_revenues_ratio is not null
                then round(
                    least(
                        3.0,
                        greatest(
                            -1.0,
                            case
                                when net_operating_revenues_ratio >= 0.0
                                    then 1.0 + (50.0 * net_operating_revenues_ratio)
                                else 1.0 + (25.0 * net_operating_revenues_ratio)
                            end
                        )
                    ),
                    3
                )
        end as ed_net_income_score
    from ratios
)

select
    fiscal_year,
    campus_code,
    balance_sheet_status,
    operating_revenues_usd,
    operating_expenses_usd,
    operating_surplus_usd,
    expendable_net_assets_usd,
    unrestricted_net_assets_usd,
    total_net_assets_usd,
    long_term_debt_usd,
    total_assets_usd,
    audit_opinion_status,
    primary_reserve_ratio,
    viability_ratio,
    rona_ratio,
    net_operating_revenues_ratio,
    equity_ratio,
    cfi_primary_reserve_strength,
    cfi_viability_strength,
    cfi_rona_strength,
    cfi_nor_strength,
    ed_primary_reserve_score,
    ed_equity_score,
    ed_net_income_score,
    case
        when balance_sheet_status = 'AUDITED_INPUTS_PRESENT'
            then round(
                (0.35 * cfi_primary_reserve_strength)
                + (0.20 * cfi_viability_strength)
                + (0.20 * cfi_rona_strength)
                + (0.25 * cfi_nor_strength),
                2
            )
    end as nacubo_cfi_score,
    case
        when balance_sheet_status = 'AUDITED_INPUTS_PRESENT'
            then round(
                (0.40 * ed_primary_reserve_score)
                + (0.40 * ed_equity_score)
                + (0.20 * ed_net_income_score),
                2
            )
    end as ed_composite_score,
    case
        when balance_sheet_status <> 'AUDITED_INPUTS_PRESENT' then 'MISSING_BALANCE_SHEET_INPUTS'
        when ((0.40 * ed_primary_reserve_score) + (0.40 * ed_equity_score) + (0.20 * ed_net_income_score)) >= 1.5
            then 'FINANCIALLY_RESPONSIBLE'
        when ((0.40 * ed_primary_reserve_score) + (0.40 * ed_equity_score) + (0.20 * ed_net_income_score)) >= 1.0
            then 'ZONE'
        else 'BELOW_THRESHOLD'
    end as ed_financial_responsibility_band
from scored
