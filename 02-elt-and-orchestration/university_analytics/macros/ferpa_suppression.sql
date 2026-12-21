{% macro ferpa_suppress_count(count_expr, threshold=none) -%}
{%- set enabled = var('ferpa_suppression_enabled', true) -%}
{%- set eff_threshold = threshold if threshold is not none else var('ferpa_suppression_threshold', 10) -%}
CASE
    WHEN {{ count_expr }} IS NULL THEN NULL
    WHEN {{ count_expr }} = 0 THEN 0
    {% if enabled -%}
    WHEN {{ count_expr }} < {{ eff_threshold }} THEN NULL
    {% endif -%}
    ELSE {{ count_expr }}
END
{%- endmacro %}

{% macro ferpa_suppression_status(count_expr, threshold=none) -%}
{%- set enabled = var('ferpa_suppression_enabled', true) -%}
{%- set eff_threshold = threshold if threshold is not none else var('ferpa_suppression_threshold', 10) -%}
CASE
    WHEN {{ count_expr }} IS NULL THEN 'MISSING'
    WHEN {{ count_expr }} = 0 THEN 'ZERO'
    {% if enabled -%}
    WHEN {{ count_expr }} < {{ eff_threshold }} THEN 'SUPPRESSED_LT_{{ eff_threshold }}'
    {% endif -%}
    ELSE 'VISIBLE'
END
{%- endmacro %}

{% macro ferpa_suppress_value(value_expr, count_expr, threshold=none) -%}
{%- set enabled = var('ferpa_suppression_enabled', true) -%}
{%- set eff_threshold = threshold if threshold is not none else var('ferpa_suppression_threshold', 10) -%}
CASE
    WHEN {{ count_expr }} IS NULL OR {{ count_expr }} <= 0 THEN NULL
    {% if enabled -%}
    WHEN {{ count_expr }} < {{ eff_threshold }} THEN NULL
    {% endif -%}
    ELSE {{ value_expr }}
END
{%- endmacro %}
