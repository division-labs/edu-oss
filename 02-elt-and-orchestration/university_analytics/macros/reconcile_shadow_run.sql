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
  {{ return(reconciliation_mart_spec(target_model)) }}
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

  {% for model_name in reconciliation_shadow_mart_names() %}
    {% set leg_arg = (legacy_schema ~ '.' ~ model_name) if legacy_schema else none %}
    {{ compare_census_totals(legacy_relation=leg_arg, target_model=model_name, fail_on_variance=fail_on_variance) }}
  {% endfor %}
{% endmacro %}

{% macro _quantized_projection_sql(relation, columns, quantize_digits=none) %}
  {%- set qmap = quantize_digits if quantize_digits is mapping else {} -%}
  {%- set rel_cols = adapter.get_columns_in_relation(relation) -%}
  {%- set type_by_col = {} -%}
  {%- for c in rel_cols -%}
    {%- do type_by_col.update({c.name | lower: c.data_type | upper}) -%}
  {%- endfor -%}
  select
  {%- for col in columns %}
    {%- set col_l = col | lower -%}
    {%- set dtype = type_by_col.get(col_l, '') -%}
    {%- set q_col = adapter.quote(col) -%}
    {%- if col_l in qmap %}
    round(cast({{ q_col }} as double), {{ qmap[col_l] | int }}) as {{ q_col }}
    {%- elif 'TIMESTAMP' in dtype %}
    timezone('UTC', cast({{ q_col }} as timestamptz)) as {{ q_col }}
    {%- else %}
    {{ q_col }}
    {%- endif %}{%- if not loop.last %},{% endif %}
  {%- endfor %}
  from {{ relation }}
{% endmacro %}

{% macro reconcile_contract_mart(target_model, primary_key_columns=none, legacy_relation=none, exclude_columns=none, quantize_digits=none, sample_limit=20, fail_on_variance=false) %}
  {% if not execute %}
    {{ return(none) }}
  {% endif %}

  {% if legacy_relation is none or legacy_relation | string | trim == '' %}
    {{ log("[audit_helper] UNVERIFIED_BASELINE: No legacy_relation provided for " ~ target_model ~ "; self-comparison cannot certify parity.", info=True) }}
    {{ return(none) }}
  {% endif %}

  {% set has_contract = reconciliation_has_mart_spec(target_model) %}
  {% set contract_spec = reconciliation_mart_spec(target_model) if has_contract else {'primary_key_columns': [], 'exclude': ['invocation_id'], 'quantize_digits': {}} %}
  {% set pk_cols = primary_key_columns if primary_key_columns is not none else contract_spec['primary_key_columns'] %}
  {% if (pk_cols | length) == 0 %}
    {{ exceptions.raise_compiler_error("reconcile_contract_mart requires primary_key_columns for unlisted mart '" ~ target_model ~ "'.") }}
  {% endif %}
  {% set target_rel = ref(target_model) %}
  {% set legacy_rel = _resolve_shadow_relation(legacy_relation, target_rel) %}
  {% set excl = exclude_columns if exclude_columns is not none else contract_spec['exclude'] %}
  {% set q_digits = quantize_digits if quantize_digits is not none else contract_spec['quantize_digits'] %}

  {% set row_count_sql %}
    {{ audit_helper.compare_row_counts(a_relation=legacy_rel, b_relation=target_rel) }}
  {% endset %}
  {% set row_counts = run_query(row_count_sql) %}
  {% set legacy_rows = row_counts.rows[0][1] | int %}
  {% set target_rows = row_counts.rows[1][1] | int %}
  {% set row_delta = target_rows - legacy_rows %}
  {{ log("[audit_helper] " ~ target_model ~ " row_counts: legacy=" ~ legacy_rows ~ ", target=" ~ target_rows ~ ", delta=" ~ row_delta, info=True) }}

  {% set schema_sql %}
    {{ audit_helper.compare_relation_columns(a_relation=legacy_rel, b_relation=target_rel) }}
  {% endset %}
  {% set schema_rows = run_query(schema_sql) %}
  {% set ns = namespace(schema_diffs=0, col_diffs=0, compare_cols=[]) %}
  {% set excl_lower = excl | map('lower') | list %}
  {% for r in schema_rows.rows %}
    {% set cname = r[0] | string %}
    {% set in_a_only = r[7] %}
    {% set in_b_only = r[8] %}
    {% set in_both = r[9] %}
    {% if (cname | lower) not in excl_lower %}
      {% if in_a_only or in_b_only %}
        {% set ns.schema_diffs = ns.schema_diffs + 1 %}
      {% elif in_both %}
        {% do ns.compare_cols.append(cname) %}
      {% endif %}
    {% endif %}
  {% endfor %}

  {% if ns.compare_cols | length > 0 %}
    {% set a_q = _quantized_projection_sql(legacy_rel, ns.compare_cols, q_digits) %}
    {% set b_q = _quantized_projection_sql(target_rel, ns.compare_cols, q_digits) %}
    {% set diff_cols_sql %}
      {{ audit_helper.compare_which_query_columns_differ(
        a_query=a_q,
        b_query=b_q,
        primary_key_columns=pk_cols,
        columns=ns.compare_cols
      ) }}
    {% endset %}
    {% set diff_cols = run_query(diff_cols_sql) %}
    {% for dr in diff_cols.rows %}
      {% if dr[1] %}
        {% set ns.col_diffs = ns.col_diffs + 1 %}
        {{ log("  differing_col=" ~ dr[0], info=True) }}
      {% endif %}
    {% endfor %}

    {% if ns.col_diffs > 0 or row_delta != 0 %}
      {% set classify_sql %}
        {{ audit_helper.compare_and_classify_query_results(
          a_query=a_q,
          b_query=b_q,
          primary_key_columns=pk_cols,
          columns=ns.compare_cols,
          sample_limit=sample_limit
        ) }}
      {% endset %}
      {% set classified = run_query(classify_sql) %}
      {% for cr in classified.rows %}
        {% if cr[-3] != 'identical' %}
          {{ log("  sample_diff status=" ~ cr[-3] ~ " total_in_status=" ~ cr[-2], info=True) }}
        {% endif %}
      {% endfor %}
    {% endif %}
  {% endif %}

  {% set total_issues = ns.schema_diffs + ns.col_diffs + (row_delta | abs) %}
  {% if total_issues == 0 %}
    {{ log("[audit_helper] PASS: " ~ target_model ~ " matches " ~ legacy_rel, info=True) }}
  {% else %}
    {{ log("[audit_helper] FAIL: " ~ target_model ~ " schema_diffs=" ~ ns.schema_diffs ~ " col_diffs=" ~ ns.col_diffs ~ " row_delta=" ~ row_delta, info=True) }}
    {% if fail_on_variance %}
      {{ exceptions.raise_compiler_error("Contract reconciliation failed for " ~ target_model) }}
    {% endif %}
  {% endif %}
{% endmacro %}
