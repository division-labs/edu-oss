select
    'C' as reg_status_code,
    true as counts_as_enrolled,
    true as counts_in_census,
    false as counts_as_withdrawal
union all
select
    'H' as reg_status_code,
    true as counts_as_enrolled,
    true as counts_in_census,
    false as counts_as_withdrawal
union all
select
    'D' as reg_status_code,
    false as counts_as_enrolled,
    false as counts_in_census,
    true as counts_as_withdrawal
union all
select
    'W' as reg_status_code,
    false as counts_as_enrolled,
    false as counts_in_census,
    true as counts_as_withdrawal
