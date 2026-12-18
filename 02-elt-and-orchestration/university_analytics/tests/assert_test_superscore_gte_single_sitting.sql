-- Superscored SAT/ACT must never fall below the student's highest single-sitting composite
select
    person_id,
    sat_highest_single_sitting,
    sat_superscore_total,
    act_highest_single_sitting,
    act_superscore_composite
from {{ ref('int_student_test_superscores') }}
where
    (
        sat_highest_single_sitting is not NULL
        and sat_superscore_total < sat_highest_single_sitting
    )
    or (
        act_highest_single_sitting is not NULL
        and act_superscore_composite < act_highest_single_sitting
    )
