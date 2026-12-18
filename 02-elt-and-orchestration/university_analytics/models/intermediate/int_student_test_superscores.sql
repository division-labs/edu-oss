with sat_sittings as (
    select
        person_id,
        composite_score,
        subscore_erw,
        subscore_math,
        is_considered_in_decision,
        is_superscore_eligible
    from {{ ref('stg_sis__test_scores') }}
    where
        test_type_code = 'SAT'
        and test_scale_version = 'SAT_2016'
        and is_official is TRUE
),

sat_agg as (
    select
        person_id,
        max(composite_score) as sat_highest_single_sitting,
        max(case when is_superscore_eligible then subscore_erw end) as sat_superscore_erw,
        max(case when is_superscore_eligible then subscore_math end) as sat_superscore_math,
        max(
            case when is_considered_in_decision then composite_score end
        ) as sat_cds_single_sitting,
        max(
            case
                when is_considered_in_decision and is_superscore_eligible
                    then subscore_erw
            end
        ) as sat_cds_ss_erw,
        max(
            case
                when is_considered_in_decision and is_superscore_eligible
                    then subscore_math
            end
        ) as sat_cds_ss_math,
        bool_or(is_considered_in_decision) as has_cds_considered_sat
    from sat_sittings
    group by 1
),

act_sittings as (
    select
        person_id,
        composite_score,
        subscore_english,
        subscore_math,
        subscore_reading,
        subscore_science,
        is_considered_in_decision,
        is_superscore_eligible
    from {{ ref('stg_sis__test_scores') }}
    where
        test_type_code = 'ACT'
        and is_official is TRUE
),

act_agg as (
    select
        person_id,
        max(composite_score) as act_highest_single_sitting,
        max(case when is_superscore_eligible then subscore_english end) as act_ss_eng,
        max(case when is_superscore_eligible then subscore_math end) as act_ss_math,
        max(case when is_superscore_eligible then subscore_reading end) as act_ss_read,
        max(case when is_superscore_eligible then subscore_science end) as act_ss_sci,
        max(
            case when is_considered_in_decision then composite_score end
        ) as act_cds_single_sitting,
        bool_or(is_considered_in_decision) as has_cds_considered_act
    from act_sittings
    group by 1
),

act_superscore as (
    select
        person_id,
        act_highest_single_sitting,
        act_cds_single_sitting,
        has_cds_considered_act,
        act_ss_eng,
        act_ss_math,
        act_ss_read,
        act_ss_sci,
        greatest(
            act_highest_single_sitting,
            coalesce(
                case
                    when act_ss_eng is not NULL and act_ss_math is not NULL and act_ss_read is not NULL
                        then cast(
                            floor(
                                (
                                    act_ss_eng + act_ss_math + act_ss_read
                                    + coalesce(act_ss_sci, 0)
                                ) * 1.0
                                / (case when act_ss_sci is not NULL then 4.0 else 3.0 end)
                                + 0.5
                            ) as smallint
                        )
                end,
                act_highest_single_sitting
            )
        ) as act_superscore_composite
    from act_agg
),

persons as (
    select distinct person_id from sat_agg
    union
    select distinct person_id from act_superscore
)

select
    p.person_id,
    sa.sat_highest_single_sitting,
    sa.sat_cds_single_sitting,
    aa.act_highest_single_sitting,
    aa.act_superscore_composite,
    aa.act_cds_single_sitting,
    c_single.sat_concorded_composite as act_single_concorded_sat,
    c_ss.sat_concorded_composite as act_superscore_concorded_sat,
    coalesce(
        greatest(sa.sat_highest_single_sitting, sa.sat_superscore_erw + sa.sat_superscore_math),
        sa.sat_highest_single_sitting
    ) as sat_superscore_total,
    coalesce(
        greatest(sa.sat_cds_single_sitting, sa.sat_cds_ss_erw + sa.sat_cds_ss_math),
        sa.sat_cds_single_sitting
    ) as sat_cds_superscore_total,
    coalesce(sa.has_cds_considered_sat, FALSE) as has_cds_considered_sat,
    coalesce(aa.has_cds_considered_act, FALSE) as has_cds_considered_act,
    greatest(
        coalesce(sa.sat_highest_single_sitting, 0),
        coalesce(c_single.sat_concorded_composite, 0)
    ) as best_concorded_sat_single,
    greatest(
        coalesce(
            greatest(sa.sat_highest_single_sitting, sa.sat_superscore_erw + sa.sat_superscore_math),
            sa.sat_highest_single_sitting,
            0
        ),
        coalesce(c_ss.sat_concorded_composite, 0)
    ) as best_concorded_sat_superscore
from persons as p
left join sat_agg as sa
    on p.person_id = sa.person_id
left join act_superscore as aa
    on p.person_id = aa.person_id
left join {{ ref('seed_act_sat_concordance') }} as c_single
    on aa.act_highest_single_sitting = c_single.act_composite
left join {{ ref('seed_act_sat_concordance') }} as c_ss
    on aa.act_superscore_composite = c_ss.act_composite
