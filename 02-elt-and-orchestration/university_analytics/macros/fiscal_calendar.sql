{% macro eduoss_fiscal_year(date_expr) -%}
    {%- set fy_start = var('fiscal_year_start_month', 7) -%}
    {%- if fy_start == 1 -%}
        cast(extract(year from {{ date_expr }}) as SMALLINT)
    {%- else -%}
        case
            when extract(month from {{ date_expr }}) >= {{ fy_start }}
                then cast(extract(year from {{ date_expr }}) + 1 as SMALLINT)
            else cast(extract(year from {{ date_expr }}) as SMALLINT)
        end
    {%- endif -%}
{%- endmacro %}

{% macro eduoss_fiscal_year_label(date_expr) -%}
    'FY' || right(cast({{ eduoss_fiscal_year(date_expr) }} as VARCHAR), 2)
{%- endmacro %}

{% macro eduoss_fiscal_quarter(date_expr) -%}
    {%- set fy_start = var('fiscal_year_start_month', 7) -%}
    cast(floor(((cast(extract(month from {{ date_expr }}) as INTEGER) - {{ fy_start }} + 12) % 12) / 3.0) + 1 as SMALLINT)
{%- endmacro %}

{% macro eduoss_fiscal_quarter_label(date_expr) -%}
    {{ eduoss_fiscal_year_label(date_expr) }} || '-Q' || cast({{ eduoss_fiscal_quarter(date_expr) }} as VARCHAR)
{%- endmacro %}

{% macro eduoss_planning_cycle_code(date_expr) -%}
    'IP-' || {{ eduoss_fiscal_year_label(date_expr) }}
{%- endmacro %}

{% macro eduoss_is_leap_year(date_expr) -%}
    coalesce(
        (
            cast(extract(year from {{ date_expr }}) as INTEGER) % 4 = 0
            and cast(extract(year from {{ date_expr }}) as INTEGER) % 100 <> 0
        )
        or cast(extract(year from {{ date_expr }}) as INTEGER) % 400 = 0,
        FALSE
    )
{%- endmacro %}
