-- Accepted transfer credits cannot exceed attempted credits
select
    transfer_credit_id,
    credits_attempted,
    credits_accepted
from {{ ref('stg_sis__transfer_credits') }}
where
    credits_attempted < 0
    or credits_accepted < 0
    or credits_accepted > credits_attempted
