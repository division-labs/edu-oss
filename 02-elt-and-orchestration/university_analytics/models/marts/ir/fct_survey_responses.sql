select
    f.canonical_person_id,
    f.term_code,
    f.instrument_code,
    f.stratum_code,
    1 as wave_seq,
    1.0 as design_weight,
    case
        when mod(abs(hash(f.canonical_person_id)), 10) < 3 then 'COMPLETE_1100'
        when mod(abs(hash(f.canonical_person_id)), 10) < 5 then 'PARTIAL_1200'
        when mod(abs(hash(f.canonical_person_id)), 10) < 8 then 'NONCONTACT_3100'
        else 'REFUSAL_2110'
    end as aapor_disposition_code,
    case
        when mod(abs(hash(f.canonical_person_id)), 10) < 3 then 3.33
        else 0.0
    end as poststrat_weight
from {{ ref('fct_survey_frame') }} as f
where f.is_eligible_for_sample is TRUE
