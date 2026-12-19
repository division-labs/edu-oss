{% macro qa_max_classification(referenced_relation_cte) %}
select
    count(*) as matched_columns,
    max(g.sensitivity_rank) as max_sensitivity_rank,
    case max(g.sensitivity_rank)
        when 4 then 'L4_Restricted'
        when 3 then 'L3_Confidential'
        when 2 then 'L2_Internal'
        when 1 then 'L1_Public'
        else 'UNKNOWN'
    end as max_sensitivity_level,
    max(g.ferpa_rank) as max_ferpa_rank,
    case max(g.ferpa_rank)
        when 4 then 'T4_FERPA_Record'
        when 3 then 'T3_Directory_Info'
        when 2 then 'T2_Deidentified_Suppressed'
        when 1 then 'T1_Non_FERPA'
        else 'UNKNOWN'
    end as max_ferpa_tier,
    bool_or(g.is_pii) as any_pii,
    bool_or(g.is_rhi) as any_rhi,
    bool_or(g.is_phi) as any_phi,
    bool_or(g.is_ferpa_record) as any_ferpa_record,
    bool_or(g.is_title_iv) as any_title_iv
from {{ referenced_relation_cte }} as ref_cols
inner join {{ ref('sem_column_governance') }} as g
    on ref_cols.table_schema = g.table_schema
    and ref_cols.table_name = g.table_name
    and (
        ref_cols.column_name is null
        or lower(ref_cols.column_name) = g.column_name
    )
{% endmacro %}
