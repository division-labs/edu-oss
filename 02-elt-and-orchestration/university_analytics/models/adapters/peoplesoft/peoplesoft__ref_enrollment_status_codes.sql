select
    'N' as enrollment_status_code,
    true as counts_as_enrolled,
    true as counts_in_census,
    false as is_term_withdrawal
union all
select
    'W' as enrollment_status_code,
    false as counts_as_enrolled,
    false as counts_in_census,
    true as is_term_withdrawal
union all
select
    'C' as enrollment_status_code,
    false as counts_as_enrolled,
    false as counts_in_census,
    true as is_term_withdrawal
union all
select
    'ENRL' as enrollment_status_code,
    true as counts_as_enrolled,
    true as counts_in_census,
    false as is_term_withdrawal
