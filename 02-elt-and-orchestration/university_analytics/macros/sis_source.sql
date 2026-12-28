{% macro sis_source(table_name) %}
    {% set active_tier = var('ingestion_tier', 3) | int %}
    {% set req_tier = canonical_entity_tier(table_name) | int %}
    {% if active_tier < req_tier %}
        {{ return(canonical_empty_relation(table_name)) }}
    {% endif %}
    {% set use_campus = var('source_mode', 'synthetic') == 'campus' and var('source_erp', 'synthetic') in ('banner', 'peoplesoft', 'jenzabar', 'csv', 'ethos') %}
    {% set target_rel = ref(var('source_erp') ~ '__' ~ table_name) if use_campus else source('raw_sis', table_name) %}
    {{ return(target_rel) }}
{% endmacro %}

