{% macro ferpa_suppress_count(count_expr, threshold=10) -%}
CASE
    WHEN {{ count_expr }} IS NULL THEN NULL
    WHEN {{ count_expr }} = 0 THEN 0
    WHEN {{ count_expr }} < {{ threshold }} THEN NULL
    ELSE {{ count_expr }}
END
{%- endmacro %}

{% macro ferpa_suppression_status(count_expr, threshold=10) -%}
CASE
    WHEN {{ count_expr }} IS NULL THEN 'MISSING'
    WHEN {{ count_expr }} = 0 THEN 'ZERO'
    WHEN {{ count_expr }} < {{ threshold }} THEN 'SUPPRESSED_LT_10'
    ELSE 'VISIBLE'
END
{%- endmacro %}
