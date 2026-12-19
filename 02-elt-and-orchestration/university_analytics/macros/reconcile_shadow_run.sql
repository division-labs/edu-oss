{% macro _resolve_shadow_relation(relation_spec, default_relation) %}
  {% if relation_spec is none or relation_spec | string | trim == '' %}
    {{ return(default_relation) }}
  {% endif %}
  {% set parts = (relation_spec | string | trim).split('.') %}
  {% if parts | length == 1 %}
    {% set rel = adapter.get_relation(database=target.database, schema=target.schema, identifier=parts[0]) %}
  {% elif parts | length == 2 %}
    {% set rel = adapter.get_relation(database=target.database, schema=parts[0], identifier=parts[1]) %}
  {% elif parts | length == 3 %}
    {% set rel = adapter.get_relation(database=parts[0], schema=parts[1], identifier=parts[2]) %}
  {% else %}
    {{ exceptions.raise_compiler_error("Invalid legacy_relation '" ~ relation_spec ~ "'. Use table, schema.table, or db.schema.table.") }}
  {% endif %}
  {% if rel is none %}
    {{ exceptions.raise_compiler_error("Legacy shadow relation '" ~ relation_spec ~ "' does not exist in target warehouse.") }}
  {% endif %}
  {{ return(rel) }}
{% endmacro %}

{% macro _shadow_model_key_spec(target_model) %}
  {% if target_model == 'mart_census_control_totals' %}
    {{ return({
      'pk': "term_code || '|' || student_campus_code || '|' || snapshot_type || '|' || cast(snapshot_version as varchar)",
      'exclude': ['invocation_id']
    }) }}
  {% elif target_model == 'mart_ipeds_retention' %}
    {{ return({
      'pk': "cohort_term_code || '|' || entry_college_code || '|' || cast(is_entry_pell_eligible as varchar)",
      'exclude': []
    }) }}
  {% elif target_model == 'mart_net_tuition_aid' %}
    {{ return({
      'pk': "cast(academic_year as varchar) || '|' || student_campus_code",
      'exclude': []
    }) }}
  {% else %}
    {{ exceptions.raise_compiler_error("Unsupported target_model '" ~ target_model ~ "'. Expected mart_census_control_totals, mart_ipeds_retention, or mart_net_tuition_aid.") }}
  {% endif %}
{% endmacro %}

{% macro compare_census_totals(legacy_relation=none, target_model='mart_census_control_totals', primary_key=none, exclude_columns=none, fail_on_variance=false) %}
  {% if not execute %}
    {{ return(none) }}
  {% endif %}

  {% set target_rel = ref(target_model) %}
  {% set legacy_rel = _resolve_shadow_relation(legacy_relation, target_rel) %}
  {% set spec = _shadow_model_key_spec(target_model) %}
  {% set pk_expr = primary_key if primary_key is not none else spec['pk'] %}
  {% set excl = exclude_columns if exclude_columns is not none else spec['exclude'] %}

  {% if legacy_relation is none or legacy_relation | string | trim == '' %}
    {{ log("[audit_helper] No legacy_relation provided; running baseline self-reconciliation against " ~ target_rel, info=True) }}
  {% else %}
    {{ log("[audit_helper] Reconciling legacy=" ~ legacy_rel ~ " vs target=" ~ target_rel, info=True) }}
  {% endif %}

  {% set row_count_sql %}
    {{ audit_helper.compare_row_counts(a_relation=legacy_rel, b_relation=target_rel) }}
  {% endset %}
  {% set row_counts = run_query(row_count_sql) %}
  {% set legacy_rows = row_counts.rows[0][1] | int %}
  {% set target_rows = row_counts.rows[1][1] | int %}
  {% set row_delta = target_rows - legacy_rows %}
  {{ log("[audit_helper] Row counts: legacy=" ~ legacy_rows ~ ", target=" ~ target_rows ~ ", delta=" ~ row_delta, info=True) }}

  {% set col_audit_sql %}
    {{ audit_helper.compare_all_columns(
      a_relation=legacy_rel,
      b_relation=target_rel,
      primary_key=pk_expr,
      exclude_columns=excl,
      summarize=true
    ) }}
  {% endset %}
  {% set col_results = run_query(col_audit_sql) %}

  {% set ns = namespace(variances=0) %}
  {% for r in col_results.rows %}
    {% set col_name = r[0] %}
    {% set perfect = r[1] | int %}
    {% set null_a = r[2] | int %}
    {% set null_b = r[3] | int %}
    {% set miss_a = r[4] | int %}
    {% set miss_b = r[5] | int %}
    {% set conflict = r[6] | int %}
    {% set diff_total = null_a + null_b + miss_a + miss_b + conflict %}
    {% if diff_total > 0 %}
      {% set ns.variances = ns.variances + diff_total %}
    {% endif %}
    {{ log(
      "  col=" ~ col_name
      ~ " perfect=" ~ perfect
      ~ " null_in_a=" ~ null_a
      ~ " null_in_b=" ~ null_b
      ~ " missing_a=" ~ miss_a
      ~ " missing_b=" ~ miss_b
      ~ " conflicting=" ~ conflict,
      info=True
    ) }}
  {% endfor %}

  {% set total_variances = ns.variances + (row_delta | abs) %}
  {% if total_variances == 0 %}
    {{ log("[audit_helper] PASS: Zero row or column variance for " ~ target_model, info=True) }}
  {% else %}
    {{ log("[audit_helper] VARIANCE DETECTED for " ~ target_model ~ " (total_issues=" ~ total_variances ~ ")", info=True) }}
    {% if fail_on_variance %}
      {{ exceptions.raise_compiler_error("Shadow reconciliation failed for " ~ target_model ~ " with " ~ total_variances ~ " variance count(s).") }}
    {% endif %}
  {% endif %}
{% endmacro %}

{% macro compare_all_shadow_marts(legacy_schema=none, fail_on_variance=false) %}
  {% if not execute %}
    {{ return(none) }}
  {% endif %}

  {% set targets = [
    ('mart_census_control_totals', 'mart_census_control_totals'),
    ('mart_ipeds_retention', 'mart_ipeds_retention'),
    ('mart_net_tuition_aid', 'mart_net_tuition_aid'),
  ] %}
  {% for model_name, legacy_tbl in targets %}
    {% set leg_arg = (legacy_schema ~ '.' ~ legacy_tbl) if legacy_schema else none %}
    {{ compare_census_totals(legacy_relation=leg_arg, target_model=model_name, fail_on_variance=fail_on_variance) }}
  {% endfor %}
{% endmacro %}
