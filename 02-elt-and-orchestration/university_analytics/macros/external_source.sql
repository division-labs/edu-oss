{% macro external_source(table_name) %}
    {% set target_rel = source('raw_external', table_name) %}
    {% if not execute %}
        {{ return(target_rel) }}
    {% endif %}
    {% set active_tier = var('ingestion_tier', 3) | int %}
    {% set req_tier = canonical_entity_tier(table_name) | int %}
    {% if active_tier < req_tier %}
        {{ return(canonical_empty_relation(table_name)) }}
    {% endif %}
    {% set is_optional = (canonical_entity_is_optional(table_name) | trim) == 'true' %}
    {% set existing = adapter.get_relation(
        database=target_rel.database,
        schema=target_rel.schema,
        identifier=target_rel.identifier,
    ) %}
    {% if is_optional and existing is none %}
        {{ return(canonical_empty_relation(table_name)) }}
    {% endif %}
    {{ return(target_rel) }}
{% endmacro %}
