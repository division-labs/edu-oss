{% macro sis_source(table_name) %}
    {% if var('source_mode', 'synthetic') == 'campus' and var('source_erp', 'synthetic') in ('banner', 'peoplesoft', 'jenzabar', 'csv', 'ethos') %}
        {{ return(ref(var('source_erp') ~ '__' ~ table_name)) }}
    {% else %}
        {{ return(source('raw_sis', table_name)) }}
    {% endif %}
{% endmacro %}
