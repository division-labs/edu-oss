{% macro eduoss_fiscal_year(date_expr) -%}
    {%- set fy_start = (var('fiscal_year_start_month', env_var('EDUOSS_FISCAL_YEAR_START_MONTH', '7')) | int) -%}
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
    {%- set fy_start = (var('fiscal_year_start_month', env_var('EDUOSS_FISCAL_YEAR_START_MONTH', '7')) | int) -%}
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

{% macro eduoss_calendar_system() -%}
    cast('{{ (var("calendar_system", env_var("EDUOSS_CALENDAR_SYSTEM", "SEMESTER")) | upper) }}' as VARCHAR)
{%- endmacro %}

{% macro eduoss_term_season_name(term_code_expr, term_season_code_expr, start_date_expr) -%}
    {%- set cal_sys = (var('calendar_system', env_var('EDUOSS_CALENDAR_SYSTEM', 'SEMESTER')) | upper) -%}
    case
        when upper(coalesce({{ term_season_code_expr }}, '')) in ('FA', 'FALL', 'AU', 'AUTUMN') then 'FALL'
        when upper(coalesce({{ term_season_code_expr }}, '')) in ('WI', 'WIN', 'WINTER', 'W') then 'WINTER'
        when upper(coalesce({{ term_season_code_expr }}, '')) in ('SP', 'SPR', 'SPRING') then 'SPRING'
        when upper(coalesce({{ term_season_code_expr }}, '')) in ('SU', 'SUM', 'SUMMER') then 'SUMMER'
        when extract(month from {{ start_date_expr }}) between 8 and 10 then 'FALL'
        when extract(month from {{ start_date_expr }}) in (12, 1, 2)
            then {% if cal_sys == 'QUARTER' %}'WINTER'{% else %}'SPRING'{% endif %}
        when extract(month from {{ start_date_expr }}) in (3, 4) then 'SPRING'
        when extract(month from {{ start_date_expr }}) between 5 and 7 then 'SUMMER'
        when coalesce({{ term_season_code_expr }}, right({{ term_code_expr }}, 1)) = '3' then 'FALL'
        when coalesce({{ term_season_code_expr }}, right({{ term_code_expr }}, 1)) = '4' then 'WINTER'
        when coalesce({{ term_season_code_expr }}, right({{ term_code_expr }}, 1)) = '2' then 'SUMMER'
        else 'SPRING'
    end
{%- endmacro %}

