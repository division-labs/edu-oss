select
    c.constituent_id,
    c.person_id,
    c.constituent_type_code,
    c.first_degree_year,
    c.primary_college_code,
    c.is_living,
    c.is_degree_holder,
    c.is_solicitable,
    c.lifetime_giving_usd,
    c.wealth_rating_tier,
    g.gift_id,
    g.fiscal_year,
    g.gift_date,
    g.gift_type_code,
    g.designation_purpose,
    g.fund_restriction_type,
    g.is_hard_credit,
    g.pledge_commitment_usd,
    g.amount_usd
from {{ sis_source('adv_constituents') }} as c
left join {{ sis_source('adv_gifts_pledges') }} as g
    on c.constituent_id = g.constituent_id
