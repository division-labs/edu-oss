"""Certified Superset dashboard specs, per-tab chart builders, native/cross-filters, and SQL Lab queries."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import duckdb
from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
BI_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(BI_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from eduoss.core.env import resolve_blueprint_path
from superset.client import SupersetClient
from superset.duckdb_snapshots import BI_DUCKDB, load_column_governance_descriptions

DASHBOARD_SPEC_PATH = resolve_blueprint_path(
    "04-bi-and-analytics/superset/institutional_analytics_dashboard.json",
    REPO_ROOT,
)

DASHBOARD_LABEL_COLORS: dict[str, str] = {
    "CAMP_01": "#0072B2",
    "CAMP_02": "#E69F00",
    "CAMP_03": "#009E73",
    "CAMP_ONL": "#CC79A7",
    "true": "#0072B2",
    "false": "#D55E00",
    "Pell Eligible": "#0072B2",
    "Non-Pell": "#D55E00",
    "True": "#0072B2",
    "False": "#D55E00",
    "Gross Tuition & Fees": "#0072B2",
    "Unfunded Institutional Discount": "#D55E00",
    "Net Tuition Revenue": "#009E73",
    "Applicants": "#56B4E9",
    "Admitted": "#E69F00",
    "Enrolled (FTFT)": "#009E73",
    "Admit Rate (%)": "#0072B2",
    "Yield Rate (%)": "#009E73",
    "Institutional Discount Rate (%)": "#D55E00",
    "Endowed Aid Offset (%)": "#009E73",
    "Gateway Course": "#D55E00",
    "Developmental": "#CC79A7",
    "Standard Course": "#0072B2",
}

DASHBOARD_CSS = """
    .dashboard-component-chart-holder {
        border-radius: 8px;
        border: 1px solid #e2e8f0;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06);
        background: #ffffff;
    }
    .dashboard-markdown {
        border-left: 4px solid #0072B2;
        background: #f8fafc;
        border-radius: 6px;
        padding: 10px 16px;
    }
"""


def load_dashboard_spec(spec_path: Path = DASHBOARD_SPEC_PATH) -> dict[str, object]:
    """Load the declarative Certified Dashboard, RBAC, and RLS specification."""
    return dict(json.loads(spec_path.read_text(encoding="utf-8")))


def _simple_metric(col: str, agg: str = "SUM", label: str | None = None) -> dict[str, object]:
    """Build a Superset SIMPLE metric specification for ``col`` and ``agg``.

    Args:
        col: Dataset column name aggregated by the metric.
        agg: SQL aggregation operator (default ``"SUM"``).
        label: Optional display label; defaults to ``"{agg}({col})"``.

    Returns:
        Superset SIMPLE metric dictionary.
    """
    return {
        "expressionType": "SIMPLE",
        "column": {"column_name": col},
        # Apply requested aggregation function and human-readable chart label.
        "aggregate": agg,
        "label": label or f"{agg}({col})",
    }


def _pell_status_expr() -> dict[str, object]:
    """Build a SQL ad-hoc dimension mapping ``is_entry_pell_eligible`` to labels.

    Returns:
        Superset SQL expression dimension dictionary for Pell status.
    """
    return {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }


def _census_filter() -> list[dict[str, object]]:
    """Build a Superset ad-hoc WHERE clause restricting rows to official census.

    Returns:
        Single-element Superset ad-hoc filter list matching ``snapshot_type = 'census'``.
    """
    return [
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            # Restrict snapshot_type strictly to official census records.
            "subject": "snapshot_type",
            "operator": "==",
            "comparator": "census",
        }
    ]


def _make_native_filter(
    *,
    filter_id: str,
    name: str,
    dataset_id: int,
    column_name: str,
    root_path: list[str],
    charts_in_scope: list[int],
    tabs_in_scope: list[str],
    excluded: list[int] | None = None,
) -> dict[str, object]:
    """Construct an Apache Superset 4.x tab-scoped native select filter.

    Args:
        filter_id: Stable Superset native filter identifier.
        name: Human-readable filter label shown in the dashboard filter bar.
        dataset_id: Backing Superset dataset ID supplying filter values.
        column_name: Column name within ``dataset_id`` filtered by this control.
        root_path: Tab IDs defining the root scope of the filter.
        charts_in_scope: Chart IDs receiving filter predicates from this control.
        tabs_in_scope: Tab IDs where this filter is active.
        excluded: Optional chart IDs explicitly excluded from filter propagation.

    Returns:
        Superset ``NATIVE_FILTER`` configuration dictionary.
    """
    return {
        "id": filter_id,
        "name": name,
        "filterType": "filter_select",
        # Bind target dataset/column and initialize empty default filter state.
        "type": "NATIVE_FILTER",
        "targets": [{"datasetId": dataset_id, "column": {"name": column_name}}],
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
        # Enable multi-select without empty-filter short-circuiting and attach tab/chart scope.
        "controlValues": {"enableEmptyFilter": False, "multiSelect": True},
        "scope": {"rootPath": root_path, "excluded": list(excluded or [])},
        "chartsInScope": list(charts_in_scope),
        "tabsInScope": list(tabs_in_scope),
    }


def build_dashboard_native_filters(
    datasets: dict[str, int],
    chart_groups: dict[str, list[int]],
    *,
    has_ftft_ret: bool = True,
    has_ipeds_gr: bool = True,
) -> list[dict[str, object]]:
    """Build grain-accurate, tab-scoped Superset native filters.

    Preserves Higher Ed role-playing campus and term column boundaries across tabs.

    Args:
        datasets: Mapping from dataset table name to Superset dataset ID.
        chart_groups: Tab- and grain-grouped chart ID lists for filter scoping.
        has_ftft_ret: Whether ``mart_ipeds_retention`` contains non-null rates.
        has_ipeds_gr: Whether ``mart_ipeds_fall_enrollment_gr`` contains non-null rates.

    Returns:
        Ordered list of Superset ``NATIVE_FILTER`` configuration objects.
    """
    t1_kpis = chart_groups["tab1_kpis"]
    t1_term_charts = chart_groups["tab1_term_charts"]
    t1_all = [*t1_kpis, *t1_term_charts]
    t2_charts = chart_groups["tab2"]
    # Unpack Tab 3 through Tab 5 chart ID lists so each filter targets matching grains.
    t3_charts = chart_groups["tab3"]
    t4_charts = chart_groups["tab4"]
    t5_cds = chart_groups["tab5_cds"]
    t5_grad = chart_groups["tab5_grad"]
    # Unpack Tab 6 planning, milestone, and current-quarter calendar chart IDs.
    t6_term = chart_groups["tab6_term"]
    t6_milestones = chart_groups["tab6_milestones"]
    t6_where_now = chart_groups["tab6_where_now"]

    # Seed Tab 1 enrollment term and cross-tab student campus native filters.
    filters: list[dict[str, object]] = [
        # Filter Tab 1 enrollment trajectory and census table by term_code.
        _make_native_filter(
            filter_id="NATIVE_FILTER-TERM",
            name="Term Code (Enrollment)",
            dataset_id=datasets["sem_enrollment_kpis"],
            # Exclude latest-term KPI cards so headline numbers stay anchored to Fall 2025.
            column_name="term_code",
            root_path=["TAB-1"],
            excluded=t1_kpis,
            # Limit filter scope strictly to non-KPI Tab 1 enrollment charts.
            charts_in_scope=t1_term_charts,
            tabs_in_scope=["TAB-1"],
        ),
        # Scope student_campus_code across Enrollment (Tab 1) and Net Tuition (Tab 4).
        _make_native_filter(
            filter_id="NATIVE_FILTER-CAMPUS",
            name="Student Campus",
            dataset_id=datasets["sem_enrollment_kpis"],
            # Share student-home campus dimension across Tabs 1 and 4 only.
            column_name="student_campus_code",
            root_path=["TAB-1", "TAB-4"],
            charts_in_scope=[*t1_all, *t4_charts],
            tabs_in_scope=["TAB-1", "TAB-4"],
        ),
    ]

    # Bind Tab 2 filters to FTFT retention cohort columns or persistence fallback columns.
    if has_ftft_ret:
        filters.extend(
            [
                # Filter FTFT retention charts by entering cohort term_code.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-COHORT-TERM",
                    name="Entry Cohort Term",
                    dataset_id=datasets["mart_ipeds_retention"],
                    # Scope Entry Cohort Term strictly to Tab 2 retention charts.
                    column_name="cohort_term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                # Filter FTFT retention charts by entering academic college.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-ENTRY-COLLEGE",
                    name="Entry College",
                    dataset_id=datasets["mart_ipeds_retention"],
                    # Keep entry_college_code isolated to Tab 2 so RLS and grains align.
                    column_name="entry_college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )
    else:
        # Fall back to term-to-term persistence filters when FTFT retention is sparse.
        filters.extend(
            [
                # Filter Tab 2 persistence fallback charts by reporting term_code.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-TERM",
                    name="Persistence Term",
                    dataset_id=datasets["mart_student_risk_holds"],
                    # Scope persistence term_code filter to Tab 2 fallback charts.
                    column_name="term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                # Filter persistence fallback charts by current college_code.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-COLLEGE",
                    name="College",
                    dataset_id=datasets["mart_student_risk_holds"],
                    # Bind college_code filter strictly to Tab 2 risk-holds charts.
                    column_name="college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )

    # Select the active graduation outcomes dataset for Tab 5 cohort filtering.
    grad_ds_key = "mart_ipeds_fall_enrollment_gr" if has_ipeds_gr else "mart_ipeds_gr_om_outcomes"
    filters.extend(
        [
            # Tab 3 course term filter bound to gateway/developmental DFW charts.
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-TERM",
                name="Course Term",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Scope Course Term filter strictly to Tab 3 DFW bottleneck charts.
                column_name="term_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 3 class delivery campus filter kept separate from student_campus_code.
            _make_native_filter(
                filter_id="NATIVE_FILTER-CLASS-CAMPUS",
                name="Delivery Campus",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Preserve instructional class_campus_code role-playing separation on Tab 3.
                column_name="class_campus_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 3 course-offering college filter for Engineering Dean and Provost drill-downs.
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-COLLEGE",
                name="College (Course)",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Scope course-offering college_code strictly to Tab 3 charts.
                column_name="college_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 3 academic subject filter for gateway bottleneck triage.
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-SUBJECT",
                name="Subject",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Scope subject_code filter strictly to Tab 3 DFW charts.
                column_name="subject_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 4 academic year filter for gross/net tuition and discount trends.
            _make_native_filter(
                filter_id="NATIVE_FILTER-ACADEMIC-YEAR",
                name="Academic Year",
                dataset_id=datasets["mart_net_tuition_aid"],
                # Scope academic_year filter strictly to Tab 4 financial charts.
                column_name="academic_year",
                root_path=["TAB-4"],
                charts_in_scope=t4_charts,
                tabs_in_scope=["TAB-4"],
            ),
            # Tab 5 CDS admissions reporting term filter excluding 6-year graduation charts.
            _make_native_filter(
                filter_id="NATIVE_FILTER-CDS-TERM",
                name="CDS Reporting Term",
                dataset_id=datasets["mart_cds_enrollment_admissions"],
                # Isolate reporting_term_code to CDS admissions charts on Tab 5.
                column_name="reporting_term_code",
                root_path=["TAB-5"],
                excluded=t5_grad,
                # Restrict filter impact strictly to CDS admissions funnel charts.
                charts_in_scope=t5_cds,
                tabs_in_scope=["TAB-5"],
            ),
            # Tab 5 graduation cohort term filter excluding CDS admissions funnel charts.
            _make_native_filter(
                filter_id="NATIVE_FILTER-GRAD-COHORT-TERM",
                name="Grad Cohort Term",
                dataset_id=datasets[grad_ds_key],
                # Isolate cohort_term_code to IPEDS graduation charts on Tab 5.
                column_name="cohort_term_code",
                root_path=["TAB-5"],
                excluded=t5_cds,
                # Restrict filter impact strictly to IPEDS 6-year graduation charts.
                charts_in_scope=t5_grad,
                tabs_in_scope=["TAB-5"],
            ),
            # Tab 6 planning term filter excluding the fixed current-quarter calendar table.
            _make_native_filter(
                filter_id="NATIVE_FILTER-PLANNING-TERM",
                name="Planning Term",
                dataset_id=datasets["fct_institutional_planning_events"],
                # Scope planning term_code to milestone, survey, and SLA charts on Tab 6.
                column_name="term_code",
                root_path=["TAB-6"],
                excluded=t6_where_now,
                # Apply planning term filter to term-grained Tab 6 charts only.
                charts_in_scope=t6_term,
                tabs_in_scope=["TAB-6"],
            ),
            # Tab 6 event category filter scoped strictly to the planning milestones stacked bar.
            _make_native_filter(
                filter_id="NATIVE_FILTER-EVENT-CATEGORY",
                name="Event Category",
                dataset_id=datasets["fct_institutional_planning_events"],
                # Exclude non-milestone Tab 6 charts that lack an event_category column.
                column_name="event_category",
                root_path=["TAB-6"],
                excluded=[cid for cid in [*t6_term, *t6_where_now] if cid not in t6_milestones],
                # Bind event category selection strictly to the quarterly milestones bar chart.
                charts_in_scope=t6_milestones,
                tabs_in_scope=["TAB-6"],
            ),
        ]
    )
    # Return complete ordered native filter list for dashboard json_metadata.
    return filters


def build_dashboard_chart_configuration(
    tab_chart_groups: dict[str, list[int]],
) -> tuple[dict[str, object], dict[str, object]]:
    """Build per-tab Superset cross-filter configuration.

    Keeps interactive click cross-filtering scoped strictly within compatible tab grains.

    Args:
        tab_chart_groups: Mapping from tab ID (e.g., ``"TAB-1"``) to its chart IDs.

    Returns:
        Tuple of ``(chart_configuration, global_chart_configuration)`` dicts.
    """
    all_ids: list[int] = []
    chart_config: dict[str, object] = {}
    for tab_id, cids in tab_chart_groups.items():
        all_ids.extend(cids)
        # Register per-chart crossFilter scope excluding the emitting chart itself.
        for cid in cids:
            peers = [other for other in cids if other != cid]
            chart_config[str(cid)] = {
                "id": cid,
                # Keep click cross-filtering inside the owning tab's compatible dataset grain.
                "crossFilters": {
                    "scope": {"rootPath": [tab_id], "excluded": [cid]},
                    "chartsInScope": peers,
                },
            }
    # Build top-level global chart configuration referencing all active dashboard charts.
    global_config: dict[str, object] = {
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "chartsInScope": all_ids,
    }
    return chart_config, global_config


def _bi_has_non_null(schema_table: str, column: str, *, bi_duckdb: Path = BI_DUCKDB) -> bool:
    """Return ``True`` if ``schema_table.column`` has at least one non-null value.

    Args:
        schema_table: Qualified ``schema.table`` name in the BI DuckDB snapshot.
        column: Column name checked for non-null values.
        bi_duckdb: Path to the read-only BI DuckDB file.

    Returns:
        ``True`` if populated or if the snapshot file is unavailable; else ``False``.
    """
    if not bi_duckdb.is_file():
        return True
    try:
        # Open read-only connection and count non-null values in the target metric column.
        con = connect_duckdb(bi_duckdb, read_only=True)
        try:
            row = con.execute(f"SELECT COUNT({column}) FROM {schema_table}").fetchone()
            return bool(row and int(row[0]) > 0)
        finally:
            # Always release read-only DuckDB file handle promptly.
            con.close()
    except duckdb.Error:
        return True


def _chart_node(cid: int, width: int, height: int, parents: list[str]) -> dict[str, object]:
    """Construct a Superset v2 dashboard grid layout leaf node for chart ``cid``.

    Args:
        cid: Provisioned Superset chart ID.
        width: Grid column width (1 to 12).
        height: Grid row height units.
        parents: Ordered ancestor component IDs in the Superset layout tree.

    Returns:
        Superset v2 ``CHART`` layout node dictionary.
    """
    return {
        "type": "CHART",
        "id": f"CHART-{cid}",
        # Chart leaves have no children and carry grid sizing metadata.
        "children": [],
        "parents": parents,
        "meta": {"width": width, "height": height, "chartId": cid},
    }


def register_certified_datasets(
    client: SupersetClient,
    bi_db_id: int,
    exported_bi_tables: set[str],
    *,
    analyst_db_id: int | None = None,
    exported_analyst_tables: set[str] | None = None,
) -> tuple[dict[str, int], list[int]]:
    """Register Certified BI datasets and optional IR Analyst datasets with tooltips.

    Args:
        client: Authenticated Superset REST API client.
        bi_db_id: Superset database ID for ``eduoss_duckdb_bi``.
        exported_bi_tables: Set of ``schema.table`` strings present in the BI DuckDB.
        analyst_db_id: Optional Superset database ID for ``eduoss_duckdb_analyst``.
        exported_analyst_tables: Optional set of ``schema.table`` names in Analyst DuckDB.

    Returns:
        Tuple of ``(bi_datasets_map, analyst_dataset_ids)``.
    """
    analyst_dataset_ids: list[int] = []
    if analyst_db_id is not None and exported_analyst_tables:
        # Register canonical frozen snapshots and operational Silver tables exported by policy.
        for sch, tbl in (
            ("main_snapshots", "v_student_term_milestones"),
            ("main_snapshots", "snp_student_term_snapshots"),
            ("main_silver", "int_student_term_cohort"),
            # Register identity resolution and staged SIS core tables for ad-hoc IR SQL Lab.
            ("main_silver", "int_student_identity_resolved"),
            ("main_silver", "stg_sis__students"),
            ("main_silver", "stg_sis__enrollments"),
        ):
            # Register each analyst dataset only if it was actually exported into the snapshot.
            if f"{sch}.{tbl}" in exported_analyst_tables:
                analyst_dataset_ids.append(client.ensure_dataset(analyst_db_id, sch, tbl))

    # Register certified L1/L2 Gold marts and Semantic views backing the 6-tab Executive dashboard.
    datasets = {
        # Tab 1 and Tab 2 datasets: enrollment KPIs, census control totals, retention, and holds.
        "sem_enrollment_kpis": client.ensure_dataset(bi_db_id, "main_semantic", "sem_enrollment_kpis"),
        "mart_census_control_totals": client.ensure_dataset(bi_db_id, "main_gold", "mart_census_control_totals"),
        "mart_ipeds_retention": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_retention"),
        "mart_student_risk_holds": client.ensure_dataset(bi_db_id, "main_gold", "mart_student_risk_holds"),
        # Tab 3 through Tab 5 datasets: DFW bottlenecks, net tuition, CDS admissions, and IPEDS GR.
        "mart_course_bottlenecks": client.ensure_dataset(bi_db_id, "main_gold", "mart_course_bottlenecks"),
        "mart_net_tuition_aid": client.ensure_dataset(bi_db_id, "main_gold", "mart_net_tuition_aid"),
        "mart_cds_enrollment_admissions": client.ensure_dataset(bi_db_id, "main_gold", "mart_cds_enrollment_admissions"),
        "mart_ipeds_fall_enrollment_gr": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_fall_enrollment_gr"),
        # Statutory IPEDS Outcome Measures, EF1 upload, and institutional calendar dimensions.
        "mart_ipeds_gr_om_outcomes": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_gr_om_outcomes"),
        "mart_ipeds_ef_key_value_upload": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_ef_key_value_upload"),
        "dim_academic_calendar": client.ensure_dataset(bi_db_id, "main_gold", "dim_academic_calendar"),
        "dim_institutional_calendar": client.ensure_dataset(bi_db_id, "main_gold", "dim_institutional_calendar"),
        # Tab 6 planning, survey cooldown conflict, and data refresh SLA datasets.
        "fct_institutional_planning_events": client.ensure_dataset(bi_db_id, "main_gold", "fct_institutional_planning_events"),
        "fct_survey_calendar_conflicts": client.ensure_dataset(bi_db_id, "main_gold", "fct_survey_calendar_conflicts"),
        "sem_institutional_calendar": client.ensure_dataset(bi_db_id, "main_semantic", "sem_institutional_calendar"),
        "fct_data_refresh_schedule": client.ensure_dataset(bi_db_id, "main_gold", "fct_data_refresh_schedule"),
        # Register refresh calendar dimension and semantic SLA view for freshness probes.
        "dim_data_refresh_calendar": client.ensure_dataset(bi_db_id, "main_gold", "dim_data_refresh_calendar"),
        "sem_data_refresh_calendar": client.ensure_dataset(bi_db_id, "main_semantic", "sem_data_refresh_calendar"),
    }
    # Dynamically register every remaining Certified BI Gold/Semantic table exported into university_lakehouse_bi.duckdb.
    for fq_tbl in sorted(exported_bi_tables):
        # Skip unqualified names before unpacking schema and table identifiers.
        if "." not in fq_tbl:
            continue
        sch, tbl = fq_tbl.split(".", maxsplit=1)
        if sch in ("main_gold", "main_semantic") and tbl not in datasets:
            # Register remaining BI Gold/Semantic dataset via idempotent client call.
            datasets[tbl] = client.ensure_dataset(bi_db_id, sch, tbl)

    # Sync governed column descriptions onto every registered BI and Analyst Superset dataset.
    col_descriptions = load_column_governance_descriptions()
    for ds_id in [*datasets.values(), *analyst_dataset_ids]:
        client.sync_dataset_column_descriptions(ds_id, col_descriptions)
    return datasets, analyst_dataset_ids


def _resolve_latest_kpi_anchors(bi_duckdb: Path | None = None) -> tuple[str, int]:
    """Dynamically resolve latest census `term_code` and `academic_year` from BI DuckDB.

    Args:
        bi_duckdb: Optional explicit BI DuckDB snapshot path overriding tier resolution.

    Returns:
        Tuple `(latest_term_code, latest_academic_year)` anchoring Tab 1 KPI callouts.
    """
    from eduoss.core.clients import connect_duckdb, resolve_analytics_duckdb_path

    # Resolve target BI DuckDB snapshot path and initialize empty anchor accumulators.
    target = bi_duckdb if bi_duckdb is not None else resolve_analytics_duckdb_path("bi")
    latest_term = ""
    latest_ay = 0
    if target.is_file():
        # Open the read-only BI snapshot to query live census term and academic year watermarks.
        con = connect_duckdb(target, read_only=True)
        try:
            try:
                # Query maximum census enrollment term code from the semantic KPI view.
                r_t = con.execute(
                    "SELECT MAX(term_code) FROM main_semantic.sem_enrollment_kpis WHERE snapshot_type = 'census'"
                ).fetchone()
                # Record the discovered census term code when non-empty.
                if r_t and r_t[0]:
                    latest_term = str(r_t[0])
            except duckdb.Error:
                # Ignore missing semantic view during partial bootstrap runs.
                pass
            try:
                # Query maximum academic year present in the net tuition and aid mart.
                r_ay = con.execute("SELECT MAX(academic_year) FROM main_gold.mart_net_tuition_aid").fetchone()
                if r_ay and r_ay[0] is not None:
                    latest_ay = int(r_ay[0])
            except duckdb.Error:
                # Ignore missing net-tuition mart during partial bootstrap runs.
                pass
        finally:
            # Always release read-only DuckDB handles before returning.
            con.close()
    # Fall back to environment overrides when the BI snapshot is absent or empty.
    if not latest_term:
        latest_term = os.getenv("EDUOSS_LATEST_CENSUS_TERM", "20253").strip() or "20253"
    # Fall back to configured academic year override when mart_net_tuition_aid returned no anchor.
    if latest_ay <= 0:
        latest_ay = int(os.getenv("EDUOSS_LATEST_ACADEMIC_YEAR", "2025") or "2025")
    return latest_term, latest_ay


def build_tab1_enrollment_charts(
    client: SupersetClient,
    datasets: dict[str, int],
    *,
    bi_duckdb: Path | None = None,
) -> dict[str, int]:
    """Provision Tab 1 (Enrollment & Census) KPI cards, bar charts, and census table.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.

    Returns:
        Mapping from Tab 1 chart key to provisioned Superset chart ID.
    """
    latest_term, latest_ay = _resolve_latest_kpi_anchors(bi_duckdb)
    census_eq = _census_filter()
    latest_term_filter = [
        *census_eq,
        # Append term_code == 20253 predicate on top of the frozen census filter.
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            # Anchor KPI total cards to Fall 2025 so cross-term trends stay readable.
            "subject": "term_code",
            "operator": "==",
            "comparator": latest_term,
        },
    ]
    # Define shared enrollment, instructional SCH, and net tuition aggregate metrics.
    m_hc = _simple_metric("headcount_by_student_campus", "SUM", "Census Headcount")
    m_sch = _simple_metric("sch_by_class_campus", "SUM", "Instructional SCH")
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    # Provision headline KPI card for Fall 2025 unduplicated student-campus headcount.
    kpi_headcount = client.ensure_chart(
        f"Latest Fall Census Headcount (Term {latest_term})",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            # Render formatted integer total with census governance subheader.
            "viz_type": "big_number_total",
            "metric": m_hc,
            "subheader": "Unduplicated Student Campus Headcount (snapshot_type = 'census')",
            "y_axis_format": ",d",
            # Apply frozen census and Fall 2025 term filter predicates.
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                # Populate explicit query_context filters for Redis cache warm-up.
                "metrics": [m_hc],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": latest_term},
                ],
            }
        ],
        # Document official 10th-day census grain in chart metadata.
        description=f"Official 10th-day census unduplicated headcount across all campuses for Term {latest_term}.",
    )
    # Provision headline KPI card for Fall 2025 attempted instructional SCH.
    kpi_sch = client.ensure_chart(
        f"Latest Fall Instructional SCH (Term {latest_term})",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            # Render formatted integer SCH total with census subheader.
            "viz_type": "big_number_total",
            "metric": m_sch,
            "subheader": "Total Attempted Student Credit Hours (snapshot_type = 'census')",
            "y_axis_format": ",d",
            # Apply frozen census and Fall 2025 term filter predicates.
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                # Populate query_context filters matching adhoc_filters above.
                "metrics": [m_sch],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": latest_term},
                ],
            }
        ],
        # Document official 10th-day census attempted credit hours grain.
        description=f"Official 10th-day census attempted student credit hours (SCH) for Term {latest_term}.",
    )
    # Provision headline KPI card for Academic Year 2025 net tuition revenue.
    kpi_net_tuition = client.ensure_chart(
        f"Latest Official Net Tuition Revenue (AY {latest_ay})",
        datasets["mart_net_tuition_aid"],
        "big_number_total",
        {
            # Format net tuition revenue as whole USD dollars with methodology subheader.
            "viz_type": "big_number_total",
            "metric": m_net,
            "subheader": f"Gross Tuition minus Unfunded Institutional Discounts (AY {latest_ay})",
            "y_axis_format": "$,.0f",
            # Restrict headline financial KPI strictly to Academic Year 2025.
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    # Filter academic_year equality to AY 2025.
                    "subject": "academic_year",
                    "operator": "==",
                    "comparator": str(latest_ay),
                }
            ],
        },
        queries=[
            {
                # Mirror AY 2025 predicate in query_context for chart data API queries.
                "metrics": [m_net],
                "filters": [{"col": "academic_year", "op": "==", "val": latest_ay}],
            }
        ],
        # Describe NACUBO-aligned net tuition calculation on the chart card.
        description=f"Official net tuition revenue for Academic Year {latest_ay} after unfunded institutional discounts.",
    )
    # Provision multi-term stacked bar chart for census headcount by student campus.
    bar_headcount = client.ensure_chart(
        "Unduplicated Census Headcount by Student Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            # Group stacked bars by term_code and student_campus_code under census filter.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_hc],
            "groupby": ["student_campus_code"],
            # Enable stacked Okabe-Ito colorblind-safe bars with rich hover tooltips.
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            # Format axes cleanly with explicit margins for WCAG readability.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            # Position axis titles with breathing room around tick labels.
            "x_axis_title_margin": 30,
            "y_axis_title": "Headcount",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        # Supply explicit query_context sorted chronologically by term_code.
        queries=[
            {
                # Sort chronologically by term_code for multi-year headcount trajectory.
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_hc],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                "orderby": [["term_code", True]],
                # Cap query row limit safely above institutional term x campus cardinality.
                "row_limit": 1000,
            }
        ],
        description="Stacked bar trajectory of official census headcount by student_campus_code (2018-2025).",
    )
    # Provision multi-term stacked bar chart for instructional SCH across campuses.
    bar_sch = client.ensure_chart(
        "Instructional SCH by Class Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            # Group stacked SCH bars by term_code and campus under official census filter.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_sch],
            "groupby": ["student_campus_code"],
            # Enable stacked Okabe-Ito palette with legend and rich tooltips.
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            # Configure integer axis formatting and readable axis title margins.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            # Place SCH title above the y-axis for uncluttered layout.
            "x_axis_title_margin": 30,
            "y_axis_title": "SCH",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        # Supply explicit query_context sorted chronologically by term_code.
        queries=[
            {
                # Order stacked SCH bars chronologically by term_code.
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_sch],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                "orderby": [["term_code", True]],
                # Cap query row limit safely above institutional term x campus cardinality.
                "row_limit": 1000,
            }
        ],
        description="Stacked bar view of official census instructional SCH by campus across academic terms.",
    )
    # Provision WCAG-accessible tabular control totals paired with Tab 1 charts.
    tbl_census = client.ensure_chart(
        "Census Control Totals Summary",
        datasets["mart_census_control_totals"],
        "table",
        {
            # Render raw census reconciliation rows with client-side search enabled.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Expose term, campus, headcount, attempted credits, and Pell career counts.
                "term_code",
                "student_campus_code",
                "unduplicated_headcount",
                # Include attempted credit hours and Pell career record totals.
                "total_attempted_credits",
                "pell_career_records",
            ],
            # Filter strictly to census snapshots and paginate at 15 rows.
            "adhoc_filters": census_eq,
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible WCAG 2.1 AA summary table of census control totals and Pell career counts.",
    )
    # Return named Tab 1 chart ID mapping for layout and filter registration.
    return {
        "kpi_headcount": kpi_headcount,
        "kpi_sch": kpi_sch,
        "kpi_net_tuition": kpi_net_tuition,
        # Include trajectory bar charts and accessible census control totals table.
        "bar_headcount": bar_headcount,
        "bar_sch": bar_sch,
        "tbl_census": tbl_census,
    }


def build_tab2_retention_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 2 (Retention & Equity Gaps) retention and fallback charts.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.

    Returns:
        Mapping from Tab 2 chart key to provisioned Superset chart ID.
    """
    m_ret = _simple_metric("retention_rate_pct", "AVG", "Avg Retention Rate (%)")
    # Build human-readable Pell vs. Non-Pell legend dimension for retention series.
    pell_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    # Provision grouped bar chart comparing FTFT retention by entry college and Pell status.
    bar_retention = client.ensure_chart(
        "FTFT Retention Rate (%) by College & Pell",
        datasets["mart_ipeds_retention"],
        "echarts_timeseries_bar",
        {
            # Group bars by entry_college_code and Pell status with direct value labels.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "entry_college_code",
            "metrics": [m_ret],
            "groupby": [pell_expr],
            # Pin y-axis to 0-100 percent using Okabe-Ito colorblind-safe palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format retention percentages to one decimal place with clear axis titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Entry College",
            "x_axis_title_margin": 30,
            # Place percentage title cleanly above the y-axis ticks.
            "y_axis_title": "Retention (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort alphabetically by entry_college_code for consistent comparison.
                "columns": ["entry_college_code", pell_expr],
                "metrics": [m_ret],
                "orderby": [["entry_college_code", True]],
                "row_limit": 500,
            }
        ],
        # Document FTFT equity-gap comparison purpose on the chart card.
        description="Grouped comparison of FTFT Fall-to-Fall retention by entry college and Pell eligibility.",
    )
    # Provision FERPA small-cell suppressed cohort table accompanying the retention chart.
    tbl_retention = client.ensure_chart(
        "Fall-to-Fall FTFT Retention by College & Pell",
        datasets["mart_ipeds_retention"],
        "table",
        {
            # Expose raw suppressed cohort counts, retention rates, and suppression status.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Identify cohort term, entering college, and Pell eligibility flag.
                "cohort_term_code",
                "entry_college_code",
                "is_entry_pell_eligible",
                # Include FERPA-suppressed numerator, denominator, rate, and audit flag.
                "cohort_n_suppressed",
                "retained_n_suppressed",
                "retention_rate_pct",
                "suppression_status",
            ],
            # Paginate at 15 rows with client-side search for WCAG 2.1 AA accessibility.
            "page_length": 15,
            "include_search": True,
        },
        description="FERPA small-cell suppressed (n < 10) cohort retention table paired with the equity gap chart.",
    )
    # Build term-to-term persistence fallback charts when synthetic FTFT spans are sparse.
    m_persist = _simple_metric("next_term_persistence_pct", "AVG", "Avg Persistence Rate (%)")
    # Format current-term Pell eligibility as readable legend labels for fallback chart.
    pell_persist_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    # Provision grouped bar chart for term-to-term persistence by college and Pell status.
    bar_persistence = client.ensure_chart(
        "Term-to-Term Persistence Rate (%) by College & Pell",
        datasets["mart_student_risk_holds"],
        "echarts_timeseries_bar",
        {
            # Group persistence bars by college_code and Pell status with direct labels.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "college_code",
            "metrics": [m_persist],
            "groupby": [pell_persist_expr],
            # Apply Okabe-Ito colorblind-safe palette and 0-100 percentage bounds.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format persistence percentages to one decimal place with readable margins.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "College",
            "x_axis_title_margin": 30,
            # Place y-axis percentage label above the axis for visual clarity.
            "y_axis_title": "Persistence (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order colleges alphabetically for consistent equity-gap comparison.
                "columns": ["college_code", pell_persist_expr],
                "metrics": [m_persist],
                "orderby": [["college_code", True]],
                "row_limit": 500,
            }
        ],
        # Document persistence fallback chart and FERPA n < 10 suppression guarantee.
        description="Term-to-term persistence rate by college and Pell eligibility with FERPA n < 10 suppression preserved.",
    )
    # Provision accessible hold-risk and persistence detail table paired with fallback chart.
    tbl_risk_holds = client.ensure_chart(
        "Term-to-Term Persistence & Hold Risk by College",
        datasets["mart_student_risk_holds"],
        "table",
        {
            # Render raw hold-category rows with FERPA-suppressed student counts and GPA.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Identify term, college, hold category, and Pell status dimensions.
                "term_code",
                "college_code",
                "hold_category",
                "is_pell_eligible",
                # Expose suppressed counts, GPA, next-term persistence, and suppression flag.
                "student_n_suppressed",
                "avg_term_gpa",
                "next_term_persistence_pct",
                "suppression_status",
            ],
            # Enable 15-row pagination and table search for keyboard accessibility.
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible summary of student hold risk, average GPA, and FERPA-suppressed persistence rates.",
    )
    # Return both primary FTFT retention and fallback persistence chart IDs.
    return {
        "bar_retention": bar_retention,
        "tbl_retention": tbl_retention,
        # Include persistence fallback bar and hold-risk detail table IDs.
        "bar_persistence": bar_persistence,
        "tbl_risk_holds": tbl_risk_holds,
    }


def build_tab3_bottlenecks_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 3 (Course Bottlenecks & DFW) subject, modality, and course charts.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.

    Returns:
        Mapping from Tab 3 chart key to provisioned Superset chart ID.
    """
    m_dfw = _simple_metric("dfw_rate_pct", "AVG", "Avg DFW Rate (%)")
    # Provision horizontal bar chart ranking gateway and developmental subjects by DFW rate.
    bar_dfw = client.ensure_chart(
        "Gateway & Developmental DFW Rate (%) by Subject",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            # Render horizontal bars ranked by DFW rate across delivery campuses.
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "subject_code",
            "metrics": [m_dfw],
            # Group by instructional class_campus_code using Okabe-Ito color scheme.
            "groupby": ["class_campus_code"],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            # Format DFW percentages and provide generous left margin for subject codes.
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "x_axis_title": "Subject",
            "x_axis_title_margin": 60,
            # Position DFW axis title cleanly above the horizontal axis.
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                # Sort descending by average DFW rate so highest bottlenecks appear first.
                "columns": ["subject_code", "class_campus_code"],
                "metrics": [m_dfw],
                "orderby": [[m_dfw, False]],
                "row_limit": 200,
            }
        ],
        # Describe gateway/developmental bottleneck ranking chart.
        description="Horizontal bar chart ranking gateway and developmental subjects by average DFW rate.",
    )
    # Provision course-level detail table exposing enrollment volume, SCH, and DFW rate.
    tbl_dfw = client.ensure_chart(
        "Gateway & Developmental Enrollment vs. DFW Rate",
        datasets["mart_course_bottlenecks"],
        "table",
        {
            # Render raw course bottleneck records with interactive search enabled.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Identify academic term, subject code, and course number.
                "term_code",
                "subject_code",
                "course_number",
                # Include delivery campus, census enrollment, instructional SCH, and DFW rate.
                "class_campus_code",
                "enrollment_n",
                "sch_by_class_campus",
                "dfw_rate_pct",
            ],
            # Paginate table at 15 rows for scannable triage.
            "page_length": 15,
            "include_search": True,
        },
        description="Course-level bottleneck table showing enrollment volume, SCH, and DFW rate.",
    )
    # Classify courses into Gateway, Developmental, and Standard tiers for modality analysis.
    course_tier_expr = {
        "expressionType": "SQL",
        "sqlExpression": (
            # Prioritize Gateway flag, then Developmental flag, defaulting to Standard Course.
            "CASE WHEN is_gateway_course THEN 'Gateway Course' "
            "WHEN is_developmental THEN 'Developmental' ELSE 'Standard Course' END"
        ),
        "label": "Course Tier",
    }
    # Provision grouped bar chart comparing residential vs. online DFW rates by course tier.
    bar_dfw_modality = client.ensure_chart(
        "Campus & Modality DFW Comparison",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            # Plot class_campus_code on x-axis grouped by derived course tier expression.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "class_campus_code",
            "metrics": [m_dfw],
            "groupby": [course_tier_expr],
            # Display direct percentage labels on 0-100 y-axis with Okabe-Ito palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format DFW percentages to one decimal place with explicit axis titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Class Campus / Modality",
            "x_axis_title_margin": 30,
            # Place DFW title above the y-axis ticks.
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort alphabetically by class_campus_code so residential and online align.
                "columns": ["class_campus_code", course_tier_expr],
                "metrics": [m_dfw],
                "orderby": [["class_campus_code", True]],
                "row_limit": 200,
            }
        ],
        # Document residential vs. online modality DFW comparison.
        description="Online (CAMP_ONL) vs. residential DFW comparison across gateway, developmental, and standard courses.",
    )
    # Return Tab 3 bottleneck chart IDs for dashboard layout binding.
    return {
        "bar_dfw": bar_dfw,
        "bar_dfw_modality": bar_dfw_modality,
        "tbl_dfw": tbl_dfw,
    }


def build_tab4_net_tuition_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 4 (Net Tuition & Aid) revenue, campus share, and discount charts.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.

    Returns:
        Mapping from Tab 4 chart key to provisioned Superset chart ID.
    """
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    m_gross = _simple_metric("gross_tuition_fees", "SUM", "Gross Tuition & Fees")
    m_disc = _simple_metric("unfunded_institutional_discount", "SUM", "Unfunded Institutional Discount")
    # Compute ratio-of-sums institutional discount rate to avoid Simpson's paradox.
    m_disc_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(unfunded_institutional_discount) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Institutional Discount Rate (%)",
    }
    # Compute ratio-of-sums endowed aid offset separately from unfunded discounts.
    m_endow_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(endowed_aid_offset) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Endowed Aid Offset (%)",
    }
    # Provision multi-series bar chart comparing gross tuition, discount, and net tuition.
    bar_tuition = client.ensure_chart(
        "Net Tuition Revenue & Institutional Discount by Academic Year",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_bar",
        {
            # Plot gross, unfunded discount, and net revenue side by side per academic year.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "academic_year",
            "metrics": [m_gross, m_disc, m_net],
            "show_legend": True,
            # Use Okabe-Ito palette with USD currency formatting and categorical year axis.
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": "$,.0f",
            # Force categorical x-axis so academic_year integers render without decimals.
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            "y_axis_title": "USD ($)",
            # Position currency axis label cleanly above the top tick.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                # Sort chronologically by academic_year across the multi-year window.
                "columns": ["academic_year"],
                "metrics": [m_gross, m_disc, m_net],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        # Document multi-series tuition revenue decomposition on the chart card.
        description="Multi-series financial comparison of gross tuition, unfunded institutional discount, and net tuition revenue.",
    )
    # Provision donut breakdown of cumulative gross tuition share by student campus.
    donut_tuition_campus = client.ensure_chart(
        "Gross Tuition Share by Student Campus",
        datasets["mart_net_tuition_aid"],
        "pie",
        {
            # Render Okabe-Ito donut chart with direct percentage labels per campus.
            "viz_type": "pie",
            "groupby": ["student_campus_code"],
            "metric": m_gross,
            "donut": True,
            # Size donut ring radii and enable direct percentage callouts.
            "innerRadius": 42,
            "outerRadius": 68,
            "show_labels": True,
            "label_type": "percent",
            # Display legend and format tooltip amounts as whole USD dollars.
            "show_legend": True,
            "color_scheme": "okabeIto",
            "number_format": "$,.0f",
        },
        queries=[
            {
                # Rank campus slices descending by gross tuition and fees.
                "columns": ["student_campus_code"],
                "metrics": [m_gross],
                "orderby": [[m_gross, False]],
                "row_limit": 50,
            }
        ],
        # Describe campus gross tuition share visualization.
        description="Donut breakdown of cumulative gross tuition & fees by student_campus_code with direct % labels.",
    )
    # Provision dual-line trend contrasting institutional discount rate vs. endowed offset.
    line_discount_rate = client.ensure_chart(
        "Institutional Discount Rate (%) & Endowed Aid Offset",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_line",
        {
            # Plot ratio-of-sums discount rate and endowed offset across academic years.
            "viz_type": "echarts_timeseries_line",
            "x_axis": "academic_year",
            "metrics": [m_disc_rate, m_endow_rate],
            "show_legend": True,
            # Show direct point labels with Okabe-Ito colors on a 0-100 percent scale.
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            # Force categorical year labels and place Rate (%) above y-axis ticks.
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            # Position percentage axis label cleanly above the top tick.
            "y_axis_title": "Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order academic years chronologically for multi-year trend readability.
                "columns": ["academic_year"],
                "metrics": [m_disc_rate, m_endow_rate],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        # Document financial sustainability ratio trend.
        description="Multi-year trend comparing unfunded institutional discount rate against endowed aid offset as a share of gross tuition.",
    )
    # Return Tab 4 financial chart IDs for dashboard layout and filter registration.
    return {
        "bar_tuition": bar_tuition,
        "donut_tuition_campus": donut_tuition_campus,
        "line_discount_rate": line_discount_rate,
    }


def build_tab5_admissions_grad_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 5 (Admissions Funnel & IPEDS 6-Yr Graduation) charts.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.

    Returns:
        Mapping from Tab 5 chart key to provisioned Superset chart ID.
    """
    pell_expr = _pell_status_expr()
    m_apps = _simple_metric("cds_c1_applicants", "SUM", "Applicants")
    m_admit = _simple_metric("cds_c1_admitted", "SUM", "Admitted")
    # Define matriculated FTFT count plus admit-rate and yield-rate averages.
    m_enr = _simple_metric("cds_c1_enrolled", "SUM", "Enrolled (FTFT)")
    m_admit_rate = _simple_metric("admit_rate_pct", "AVG", "Admit Rate (%)")
    m_yield_rate = _simple_metric("yield_rate_pct", "AVG", "Yield Rate (%)")
    # Provision CDS Section C applicants, admitted, and enrolled funnel bar chart.
    bar_cds_funnel = client.ensure_chart(
        "CDS Section C — FTFT Admissions Funnel by Term",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_bar",
        {
            # Plot applicant, admit, and enrolled counts per reporting term.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "reporting_term_code",
            "metrics": [m_apps, m_admit, m_enr],
            "show_legend": True,
            # Format counts as integers with Okabe-Ito colors and rich tooltips.
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            # Configure readable x/y axis titles and margins.
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Students",
            "y_axis_title_position": "Top",
            # Keep vertical spacing above y-axis ticks.
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort reporting terms chronologically across admissions cycles.
                "columns": ["reporting_term_code"],
                "metrics": [m_apps, m_admit, m_enr],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        # Document Common Data Set Section C admissions funnel provenance.
        description="Common Data Set (CDS) Section C applicants, admitted, and matriculated FTFT students.",
    )
    # Provision CDS admit rate and yield rate dual-line trend chart.
    line_admit_yield = client.ensure_chart(
        "CDS Admit Rate (%) & Yield Rate (%) Trend",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_line",
        {
            # Plot admit rate and matriculation yield rate across reporting terms.
            "viz_type": "echarts_timeseries_line",
            "x_axis": "reporting_term_code",
            "metrics": [m_admit_rate, m_yield_rate],
            "show_legend": True,
            # Show direct point labels on a 0-100 percentage scale using Okabe-Ito palette.
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            # Pin y-axis bounds and configure axis titles with consistent margins.
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Rate (%)",
            # Place y-axis label at top for unobstructed percentage readability.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order reporting terms chronologically for trend analysis.
                "columns": ["reporting_term_code"],
                "metrics": [m_admit_rate, m_yield_rate],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        # Document CDS admit/yield ratio trend chart.
        description="CDS Section C admit rate and matriculation yield rate trend across reporting terms.",
    )

    # Provision IPEDS 150% 6-year graduation rate chart by attendance status and Pell.
    m_grad150 = _simple_metric("grad_rate_150_pct", "AVG", "Avg 150% Grad Rate (%)")
    # Build FT/PT by Pell grouped bar chart from mart_ipeds_fall_enrollment_gr.
    bar_ipeds_gr = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            # Compare 150% completion rates across FT/PT attendance and entering Pell groups.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "full_time_part_time",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            # Enable direct value labels and Okabe-Ito colors on 0-100 percentage bounds.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Configure one-decimal percentage ticks and axis titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Attendance Status",
            "x_axis_title_margin": 30,
            # Place graduation percentage label cleanly above the y-axis.
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort attendance categories deterministically for chart consistency.
                "columns": ["full_time_part_time", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["full_time_part_time", True]],
                "row_limit": 100,
            }
        ],
        # Document IPEDS GR 150% completion breakdown by attendance and Pell.
        description="IPEDS GR 150% completion rate by FT/PT attendance and entering Pell eligibility.",
    )
    # Provision IPEDS 150% 6-year graduation equity breakdown by race/ethnicity and sex.
    bar_ipeds_gr_race = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            # Plot NCES race/ethnicity codes grouped by sex_code with FERPA suppression.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "ipeds_race_ethnicity_code",
            "metrics": [m_grad150],
            "groupby": ["sex_code"],
            # Render direct percentage labels with Okabe-Ito colorblind-safe series colors.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Force categorical x-axis so numeric IPEDS codes render as discrete buckets.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "IPEDS Race/Ethnicity Code",
            # Add readable margins around x/y axis titles.
            "x_axis_title_margin": 30,
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        # Supply query_context ordered by NCES race/ethnicity code.
        queries=[
            {
                # Order race/ethnicity codes ascending for standard IPEDS tabular layout.
                "columns": ["ipeds_race_ethnicity_code", "sex_code"],
                "metrics": [m_grad150],
                "orderby": [["ipeds_race_ethnicity_code", True]],
                "row_limit": 200,
            }
        ],
        # Document IPEDS race/ethnicity and sex graduation equity chart.
        description="IPEDS 150% 6-year graduation rate by race/ethnicity and sex with FERPA n < 10 suppression preserved.",
    )
    # Provision IPEDS Outcome Measures 150% fallback chart for broader cohort coverage.
    bar_ipeds_gr_om = client.ensure_chart(
        "IPEDS Outcome Measures 150% Grad Rate (%) by Cohort & Pell",
        datasets["mart_ipeds_gr_om_outcomes"],
        "echarts_timeseries_bar",
        {
            # Compare Outcome Measures cohort groups split by entering Pell status.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "om_cohort_group",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            # Enable direct labels and Okabe-Ito colors on 0-100 percent scale.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format completion rates to one decimal place with clear axis titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Outcome Measures Cohort",
            "x_axis_title_margin": 30,
            # Place graduation percentage label above the y-axis ticks.
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort Outcome Measures cohorts deterministically by cohort label.
                "columns": ["om_cohort_group", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["om_cohort_group", True]],
                "row_limit": 100,
            }
        ],
        # Document Outcome Measures 150% completion chart.
        description="IPEDS Outcome Measures 150% completion rate by cohort group and entering Pell status.",
    )
    # Return named Tab 5 chart IDs covering CDS admissions and IPEDS graduation views.
    return {
        "bar_cds_funnel": bar_cds_funnel,
        "line_admit_yield": line_admit_yield,
        # Include primary IPEDS GR charts plus Outcome Measures fallback chart.
        "bar_ipeds_gr": bar_ipeds_gr,
        "bar_ipeds_gr_race": bar_ipeds_gr_race,
        "bar_ipeds_gr_om": bar_ipeds_gr_om,
    }


def build_tab6_planning_refresh_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 6 (Planning & Refresh) milestones, survey, SLA, and calendar charts.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.

    Returns:
        Mapping from Tab 6 chart key to provisioned Superset chart ID.
    """
    m_evt_cnt = _simple_metric("event_id", "COUNT", "Planning Milestones")
    # Build quarterly milestone stacked bar chart from fct_institutional_planning_events.
    bar_planning_milestones = client.ensure_chart(
        "Planning Milestones by Category & Quarter",
        datasets["fct_institutional_planning_events"],
        "echarts_timeseries_bar",
        {
            # Stack milestone counts per calendar quarter grouped by event_category.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "calendar_quarter_label",
            "metrics": [m_evt_cnt],
            "groupby": ["event_category"],
            # Move legend to bottom so wide category names never crowd the plot area.
            "stack": "Stack",
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": False,
            # Apply Okabe-Ito palette, integer formatting, and categorical quarter axis.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            # Add readable axis titles and top-aligned y-axis label.
            "x_axis_title": "Calendar Quarter",
            "x_axis_title_margin": 30,
            "y_axis_title": "Milestones",
            "y_axis_title_position": "Top",
            # Maintain clean margin above milestone count ticks.
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order calendar quarters chronologically across the planning horizon.
                "columns": ["calendar_quarter_label", "event_category"],
                "metrics": [m_evt_cnt],
                "orderby": [["calendar_quarter_label", True]],
                "row_limit": 500,
            }
        ],
        # Document cross-office planning milestone chart.
        description="Stacked distribution of academic, budget, accreditation, statutory, and survey milestones across quarters.",
    )
    # Define survey governance metrics tracking eligibility, response volume, and conflicts.
    m_elig = _simple_metric("eligible_sample_n", "SUM", "Eligible Sample (n)")
    m_resp = _simple_metric("respondent_n", "SUM", "Respondents (n)")
    m_conf = _simple_metric("conflict_count", "SUM", "Cooldown Conflicts")
    # Provision grouped bar chart highlighting survey fatigue and 30-day cooldown overlaps.
    bar_survey_conflicts = client.ensure_chart(
        "Survey Sample Eligibility vs. Respondents & Conflicts",
        datasets["fct_survey_calendar_conflicts"],
        "echarts_timeseries_bar",
        {
            # Plot eligible sample, completed respondents, and cooldown conflicts per instrument.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "instrument_code",
            "metrics": [m_elig, m_resp, m_conf],
            "show_legend": True,
            # Keep bottom legend and direct numeric bar labels with Okabe-Ito colors.
            "legendOrientation": "bottom",
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Rotate instrument codes slightly without truncation so full names stay legible.
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "truncateXAxis": False,
            "x_axis_label_rotate": 15,
            # Configure readable survey instrument x-axis and count y-axis titles.
            "x_axis_title": "Survey Instrument",
            "x_axis_title_margin": 30,
            "y_axis_title": "Count",
            "y_axis_title_position": "Top",
            # Reserve vertical space above top count tick.
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order survey instruments alphabetically for predictable governance review.
                "columns": ["instrument_code"],
                "metrics": [m_elig, m_resp, m_conf],
                "orderby": [["instrument_code", True]],
                "row_limit": 100,
            }
        ],
        # Document 30-day survey cooldown governance chart.
        description="Grouped comparison of eligible survey sample size, completed responses, and 30-day cooldown conflicts by instrument.",
    )
    # Provision horizontal SLA latency bar chart across data domains and refresh windows.
    m_sla_hrs = _simple_metric("sla_max_latency_hours", "MAX", "Max SLA Latency (hrs)")
    # Build horizontal bar chart from sem_data_refresh_calendar grouped by window_kind.
    bar_refresh_sla = client.ensure_chart(
        "Data Refresh SLA Latency by Domain & Window Kind",
        datasets["sem_data_refresh_calendar"],
        "echarts_timeseries_bar",
        {
            # Render horizontal bars comparing max SLA hours by analytical domain.
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "data_domain",
            "metrics": [m_sla_hrs],
            # Group bars by refresh window kind with direct hour values and Okabe-Ito palette.
            "groupby": ["window_kind"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            # Omit redundant x-axis title so horizontal domain labels use full left width.
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "",
            # Place SLA Latency (hrs) label at top of the horizontal axis.
            "x_axis_title_margin": 0,
            "y_axis_title": "SLA Latency (hrs)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 24,
        },
        # Supply query_context ordered alphabetically by analytical data_domain.
        queries=[
            {
                # Sort analytical domains alphabetically for operational SLA auditing.
                "columns": ["data_domain", "window_kind"],
                "metrics": [m_sla_hrs],
                "orderby": [["data_domain", True]],
                "row_limit": 200,
            }
        ],
        # Describe operational SLA freshness and maintenance window visualization.
        description="Horizontal SLA latency & planned maintenance overview across analytical domains.",
    )
    # Provision current-quarter daily calendar table highlighting active campus milestones.
    tbl_where_now = client.ensure_chart(
        "Where Are We Now? — Current Quarter Calendar",
        datasets["sem_institutional_calendar"],
        "table",
        {
            # Expose daily calendar fields summarizing overlapping campus planning cycles.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Show calendar date and fiscal quarter heading columns first.
                "calendar_date",
                "fiscal_quarter_label",
                # Include planning cycle, academic term phase, and active milestone summary.
                "planning_cycle_code",
                "term_phase_code",
                "active_planning_events_summary",
            ],
            # Pin table rows to the active calendar quarter via semantic boolean flag.
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    # Filter strictly to is_current_calendar_quarter = true rows.
                    "subject": "is_current_calendar_quarter",
                    "operator": "==",
                    "comparator": "true",
                }
            ],
            # Paginate at 15 rows with interactive search enabled for quick triage.
            "page_length": 15,
            "include_search": True,
        },
        # Document current-quarter planning calendar table purpose.
        description="Curated current-quarter daily institutional planning calendar surfacing overlapping academic, budget, strategic, statutory, and survey windows.",
    )
    # Return Tab 6 planning, survey, SLA, and calendar chart IDs.
    return {
        "bar_planning_milestones": bar_planning_milestones,
        "bar_survey_conflicts": bar_survey_conflicts,
        # Include SLA bar chart and Where Are We Now current-quarter table IDs.
        "bar_refresh_sla": bar_refresh_sla,
        "tbl_where_now": tbl_where_now,
    }


def build_dashboard_position_json(
    *,
    t1: dict[str, int],
    t2_bar: int,
    t2_tbl: int,
    t3: dict[str, int],
    t4: dict[str, int],
    t5: dict[str, int],
    t5_bot_charts: list[int],
    t6: dict[str, int],
) -> dict[str, object]:
    """Assemble the 6-tab Apache Superset v2 dashboard grid layout.

    Args:
        t1: Tab 1 (Enrollment & Census) chart ID map.
        t2_bar: Active Tab 2 bar chart ID (FTFT retention or persistence fallback).
        t2_tbl: Active Tab 2 table chart ID (FTFT retention or risk holds fallback).
        t3: Tab 3 (Course Bottlenecks & DFW) chart ID map.
        t4: Tab 4 (Net Tuition & Aid) chart ID map.
        t5: Tab 5 (Admissions & 6-Yr Grad) chart ID map.
        t5_bot_charts: Active bottom-row Tab 5 graduation chart IDs.
        t6: Tab 6 (Planning & Refresh) chart ID map.

    Returns:
        Superset v2 ``position_json`` grid hierarchy dictionary.
    """
    kpi_headcount = t1["kpi_headcount"]
    kpi_sch = t1["kpi_sch"]
    kpi_net_tuition = t1["kpi_net_tuition"]
    bar_headcount = t1["bar_headcount"]
    # Unpack remaining Tab 1 and Tab 3 bottleneck chart IDs.
    bar_sch = t1["bar_sch"]
    tbl_census = t1["tbl_census"]
    bar_dfw = t3["bar_dfw"]
    bar_dfw_modality = t3["bar_dfw_modality"]
    # Unpack Tab 3 table and Tab 4 net tuition financial chart IDs.
    tbl_dfw = t3["tbl_dfw"]
    bar_tuition = t4["bar_tuition"]
    donut_tuition_campus = t4["donut_tuition_campus"]
    line_discount_rate = t4["line_discount_rate"]
    # Unpack Tab 5 admissions funnel and Tab 6 planning/refresh chart IDs.
    bar_cds_funnel = t5["bar_cds_funnel"]
    line_admit_yield = t5["line_admit_yield"]
    bar_planning_milestones = t6["bar_planning_milestones"]
    bar_survey_conflicts = t6["bar_survey_conflicts"]
    # Unpack Tab 6 bottom-row SLA bar and current-quarter calendar table IDs.
    bar_refresh_sla = t6["bar_refresh_sla"]
    tbl_where_now = t6["tbl_where_now"]

    # Construct root Superset v2 layout tree with certification banner and 6 tabs.
    position_json: dict[str, object] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        # Configure top dashboard header title node.
        "HEADER_ID": {
            "type": "HEADER",
            "id": "HEADER_ID",
            "meta": {"text": "edu-oss Institutional Analytics (Certified)"},
        },
        # Place governance banner row above the 6-tab main navigation container.
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            # Stack banner row on top of the tabbed analytics workspace.
            "children": ["ROW-BANNER", "TABS-MAIN"],
            "parents": ["ROOT_ID"],
        },
        # Define full-width transparent row holding the certification Markdown callout.
        "ROW-BANNER": {
            "type": "ROW",
            "id": "ROW-BANNER",
            # Mount the single full-width certification Markdown card inside this row.
            "children": ["MARKDOWN-BANNER"],
            "parents": ["ROOT_ID", "GRID_ID"],
            # Keep banner row background transparent so CSS styles govern surface chrome.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Render census governance, FERPA n < 10 suppression, and WCAG 2.1 AA banner.
        "MARKDOWN-BANNER": {
            "type": "MARKDOWN",
            "id": "MARKDOWN-BANNER",
            # Markdown leaves have no child components inside the grid tree.
            "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-BANNER"],
            # Span all 12 grid columns with compact height for executive header banner.
            "meta": {
                "width": 12,
                "height": 13,
                # Embed certified census snapshot badge, FERPA note, and WCAG palette notice.
                "code": (
                    "**Institutionally Certified IR Analytics** | `snapshot_type = 'census'` | `snapshot_version = 1`  \n"
                    "All retention cells with `n < 10` apply **FERPA complementary suppression**. "
                    "Charts use the **Okabe-Ito** colorblind-safe palette with direct data labels and accessible summary tables (ADA Title II / WCAG 2.1 AA)."
                ),
            },
        },
        # Declare ordered 6-tab navigation container for institutional analytics domains.
        "TABS-MAIN": {
            "type": "TABS",
            "id": "TABS-MAIN",
            # Register TAB-1 through TAB-6 in executive presentation order.
            "children": ["TAB-1", "TAB-2", "TAB-3", "TAB-4", "TAB-5", "TAB-6"],
            "parents": ["ROOT_ID", "GRID_ID"],
        },
        # Tab 1
        "TAB-1": {
            "type": "TAB",
            "id": "TAB-1",
            "children": ["ROW-T1-KPI", "ROW-T1-BARS", "ROW-T1-TBL"],
            # Bind Tab 1 to TABS-MAIN with its human-readable navigation title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Enrollment & Census"},
        },
        # Arrange three 4-column headline KPI cards across the top row of Tab 1.
        "ROW-T1-KPI": {
            "type": "ROW",
            "id": "ROW-T1-KPI",
            "children": [f"CHART-{kpi_headcount}", f"CHART-{kpi_sch}", f"CHART-{kpi_net_tuition}"],
            # Keep transparent row background for uniform card shadows.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place Tab 1 KPI cards (4 cols each) and dual trajectory bar row (6 cols each).
        f"CHART-{kpi_headcount}": _chart_node(kpi_headcount, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_sch}": _chart_node(kpi_sch, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_net_tuition}": _chart_node(kpi_net_tuition, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        # Define middle row hosting headcount and instructional SCH stacked bars.
        "ROW-T1-BARS": {
            "type": "ROW",
            "id": "ROW-T1-BARS",
            "children": [f"CHART-{bar_headcount}", f"CHART-{bar_sch}"],
            # Attach middle row under TAB-1 with transparent background.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place paired 6-column enrollment bar charts and bottom full-width table row.
        f"CHART-{bar_headcount}": _chart_node(bar_headcount, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        f"CHART-{bar_sch}": _chart_node(bar_sch, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        "ROW-T1-TBL": {
            # Render census control totals summary table across all 12 columns.
            "type": "ROW",
            "id": "ROW-T1-TBL",
            "children": [f"CHART-{tbl_census}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            # Keep transparent row styling and embed the 12-column census table node.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_census}": _chart_node(tbl_census, 12, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-TBL"]),
        # Tab 2
        "TAB-2": {
            "type": "TAB",
            "id": "TAB-2",
            "children": ["ROW-T2-MAIN"],
            # Bind Tab 2 under TABS-MAIN with equity-gap label.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Retention & Equity Gaps"},
        },
        # Pair retention/persistence bar chart beside its FERPA-suppressed table.
        "ROW-T2-MAIN": {
            "type": "ROW",
            "id": "ROW-T2-MAIN",
            "children": [f"CHART-{t2_bar}", f"CHART-{t2_tbl}"],
            # Keep row container transparent so panel borders separate cleanly.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Size Tab 2 panels at 5 columns (bar chart) and 7 columns (detail table).
        f"CHART-{t2_bar}": _chart_node(t2_bar, 5, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        f"CHART-{t2_tbl}": _chart_node(t2_tbl, 7, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        # Tab 3
        "TAB-3": {
            "type": "TAB",
            "id": "TAB-3",
            "children": ["ROW-T3-TOP", "ROW-T3-BOT"],
            # Bind Tab 3 under TABS-MAIN with DFW bottlenecks label.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Course Bottlenecks & DFW"},
        },
        # Place subject DFW ranking and campus modality comparison side by side.
        "ROW-T3-TOP": {
            "type": "ROW",
            "id": "ROW-T3-TOP",
            "children": [f"CHART-{bar_dfw}", f"CHART-{bar_dfw_modality}"],
            # Keep top row transparent inside Tab 3.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Render dual 6-column DFW charts above the full-width bottleneck course table.
        f"CHART-{bar_dfw}": _chart_node(bar_dfw, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        f"CHART-{bar_dfw_modality}": _chart_node(bar_dfw_modality, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        "ROW-T3-BOT": {
            # Host 12-column course-level bottleneck table across bottom row.
            "type": "ROW",
            "id": "ROW-T3-BOT",
            "children": [f"CHART-{tbl_dfw}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            # Keep transparent row styling and embed the 12-column DFW table node.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_dfw}": _chart_node(tbl_dfw, 12, 46, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-BOT"]),
        # Tab 4
        "TAB-4": {
            "type": "TAB",
            "id": "TAB-4",
            "children": ["ROW-T4-TOP", "ROW-T4-BOT"],
            # Bind Tab 4 under TABS-MAIN with financial aid label.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Net Tuition & Aid"},
        },
        # Place multi-year net tuition bar beside campus gross tuition donut.
        "ROW-T4-TOP": {
            "type": "ROW",
            "id": "ROW-T4-TOP",
            "children": [f"CHART-{bar_tuition}", f"CHART-{donut_tuition_campus}"],
            # Keep transparent row styling for Tab 4 top row.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Size Tab 4 top row as 7+5 columns above full-width discount rate line trend.
        f"CHART-{bar_tuition}": _chart_node(bar_tuition, 7, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        f"CHART-{donut_tuition_campus}": _chart_node(donut_tuition_campus, 5, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        "ROW-T4-BOT": {
            # Render discount rate and endowed aid offset trend across all 12 columns.
            "type": "ROW",
            "id": "ROW-T4-BOT",
            "children": [f"CHART-{line_discount_rate}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            # Keep transparent row styling and embed the 12-column discount trend chart.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{line_discount_rate}": _chart_node(line_discount_rate, 12, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-BOT"]),
        # Tab 5
        "TAB-5": {
            "type": "TAB",
            "id": "TAB-5",
            "children": ["ROW-T5-TOP", "ROW-T5-BOT"],
            # Bind Tab 5 under TABS-MAIN with admissions and graduation label.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Admissions & 6-Yr Grad"},
        },
        # Place CDS admissions funnel and admit/yield trend side by side on top row.
        "ROW-T5-TOP": {
            "type": "ROW",
            "id": "ROW-T5-TOP",
            "children": [f"CHART-{bar_cds_funnel}", f"CHART-{line_admit_yield}"],
            # Keep transparent row styling for Tab 5 top row.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place dual 6-column CDS charts above dynamic 1- or 2-panel IPEDS GR row.
        f"CHART-{bar_cds_funnel}": _chart_node(bar_cds_funnel, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        f"CHART-{line_admit_yield}": _chart_node(line_admit_yield, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        "ROW-T5-BOT": {
            # Dynamically adapt bottom row children to primary GR pair or OM fallback.
            "type": "ROW",
            "id": "ROW-T5-BOT",
            "children": [f"CHART-{cid}" for cid in t5_bot_charts],
            # Attach row under TAB-5 with transparent background.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Split bottom row 6+6 when both IPEDS GR charts are active, else full 12-col width.
        **{
            f"CHART-{cid}": _chart_node(
                cid,
                6 if len(t5_bot_charts) == 2 else 12,
                # Keep uniform 48-unit panel height across Tab 5 graduation charts.
                48,
                ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-BOT"],
            )
            for cid in t5_bot_charts
        },
        # Tab 6
        "TAB-6": {
            "type": "TAB",
            "id": "TAB-6",
            "children": ["ROW-T6-TOP", "ROW-T6-BOT"],
            # Bind Tab 6 under TABS-MAIN with planning and refresh title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Planning & Refresh"},
        },
        # Place quarterly planning milestones beside survey cooldown conflicts on top row.
        "ROW-T6-TOP": {
            "type": "ROW",
            "id": "ROW-T6-TOP",
            "children": [f"CHART-{bar_planning_milestones}", f"CHART-{bar_survey_conflicts}"],
            # Keep transparent row styling for Tab 6 top row.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place 6-column top row panels above 6-column SLA latency and current-quarter table.
        f"CHART-{bar_planning_milestones}": _chart_node(bar_planning_milestones, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        f"CHART-{bar_survey_conflicts}": _chart_node(bar_survey_conflicts, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        "ROW-T6-BOT": {
            # Pair operational refresh SLA chart beside the Where Are We Now calendar table.
            "type": "ROW",
            "id": "ROW-T6-BOT",
            "children": [f"CHART-{bar_refresh_sla}", f"CHART-{tbl_where_now}"],
            # Attach bottom row under TAB-6 with transparent styling.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Size Tab 6 bottom panels equally at 6 columns each.
        f"CHART-{bar_refresh_sla}": _chart_node(bar_refresh_sla, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
        f"CHART-{tbl_where_now}": _chart_node(tbl_where_now, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
    }
    return position_json


def seed_sql_lab_starter_queries(
    client: SupersetClient,
    db_id: int,
    *,
    superset_public_origin: str,
    frappe_public_origin: str,
    openmetadata_public_url: str,
    cookbook_public_url: str,
) -> int:
    """Seed canonical SQL Lab starter queries linked to governance portals.

    Args:
        client: Authenticated Superset REST API client.
        db_id: Target Superset BI database ID for saved SQL Lab queries.
        superset_public_origin: Public Superset origin URL used in deep links.
        frappe_public_origin: Public Frappe Helpdesk origin URL for KB links.
        openmetadata_public_url: Public OpenMetadata URL for glossary/lineage links.
        cookbook_public_url: Public Cookbook URL for SOP deep links.

    Returns:
        Number of starter saved queries ensured in Superset.
    """
    saved_queries = [
        # Starter 1: Official Census Headcount and Instructional SCH from semantic KPI view.
        (
            "Official Census Headcount & SCH by Campus",
            "main_semantic",
            (
                "SELECT term_code,\n"
                "       student_campus_code,\n"
                "       headcount_by_student_campus,\n"
                "       sch_by_class_campus\n"
                "FROM main_semantic.sem_enrollment_kpis\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            # Include deep links to Executive Dashboard, OpenMetadata glossary, and Frappe KB.
            f"Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). Dashboard: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | Glossary & Lineage: {openmetadata_public_url}/ | KB: {frappe_public_origin}/helpdesk/kb",
        ),
        # Starter 2: FERPA-suppressed Fall-to-Fall FTFT retention by college and Pell status.
        (
            "Fall-to-Fall FTFT Retention (FERPA Suppressed)",
            "main_gold",
            (
                "SELECT cohort_term_code,\n"
                "       entry_college_code,\n"
                "       is_entry_pell_eligible,\n"
                "       cohort_n_suppressed,\n"
                "       retained_n_suppressed,\n"
                "       retention_rate_pct,\n"
                "       suppression_status\n"
                "FROM main_gold.mart_ipeds_retention\n"
                "ORDER BY cohort_term_code DESC, entry_college_code;"
            ),
            # Link analysts directly to Tab 2 retention charts and OpenMetadata lineage.
            f"Disaggregated FTFT retention by college and entering Pell status with FERPA n < 10 suppression. Dashboard Tab 2: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {openmetadata_public_url}/",
        ),
        # Starter 3: Gateway and developmental course DFW bottlenecks ranked by severity.
        (
            "Gateway & Developmental Course DFW Bottlenecks",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       class_campus_code,\n"
                "       subject_code,\n"
                "       course_number,\n"
                "       enrollment_n,\n"
                "       sch_by_class_campus,\n"
                "       dfw_rate_pct\n"
                "FROM main_gold.mart_course_bottlenecks\n"
                "WHERE is_gateway_course IS TRUE OR is_developmental IS TRUE\n"
                "ORDER BY dfw_rate_pct DESC, enrollment_n DESC;"
            ),
            # Link analysts to Tab 3 bottleneck charts and OpenMetadata glossary definitions.
            f"Primary-component census enrollment and DFW rate using effective_final_grade. Dashboard Tab 3: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {openmetadata_public_url}/",
        ),
        # Starter 4: Net tuition revenue separating unfunded discounts from endowed aid.
        (
            "Net Tuition Revenue (Unfunded Discount vs Endowed Aid)",
            "main_gold",
            (
                "SELECT academic_year,\n"
                "       student_campus_code,\n"
                "       billed_students,\n"
                "       gross_tuition_fees,\n"
                "       unfunded_institutional_discount,\n"
                "       endowed_aid_offset,\n"
                "       net_tuition_revenue\n"
                "FROM main_gold.mart_net_tuition_aid\n"
                "ORDER BY academic_year DESC, student_campus_code;"
            ),
            # Link analysts to Tab 4 financial charts and OpenMetadata catalog lineage.
            f"Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. Dashboard Tab 4: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {openmetadata_public_url}/",
        ),
        # Starter 5: Official 10th-day census control totals and Pell career reconciliation audit.
        (
            "Census Control Totals & Pell Career Audit",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       snapshot_type,\n"
                "       snapshot_version,\n"
                "       is_official_filing,\n"
                "       student_campus_code,\n"
                "       unduplicated_headcount,\n"
                "       total_attempted_credits,\n"
                "       pell_career_records\n"
                "FROM main_gold.mart_census_control_totals\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            # Link control totals reconciliation query to Frappe KB and OpenMetadata.
            f"Official 10th-day census control totals for reconciliation against IPEDS / state reporting. Frappe KB: {frappe_public_origin}/helpdesk/kb | OpenMetadata: {openmetadata_public_url}/",
        ),
        # Starter 6: NCES IPEDS EF1 key-value statutory upload extract linked to Cookbook SOP-01.
        (
            "IPEDS EF1 Key-Value Statutory Upload",
            "main_gold",
            (
                "SELECT unitid,\n"
                "       survsect,\n"
                "       part,\n"
                "       term_code,\n"
                "       line_code,\n"
                "       ipeds_var_name,\n"
                "       var_value,\n"
                "       kv_record\n"
                "FROM main_gold.mart_ipeds_ef_key_value_upload\n"
                "ORDER BY term_code DESC, line_code, ipeds_var_name;"
            ),
            # Link statutory EF1 export directly to Zensical Cookbook SOP-01 and OpenMetadata.
            f"NCES IPEDS Data Collection System (DCS) EF1 key-value upload strings ready for statutory submission. Zensical Cookbook SOP-01: {cookbook_public_url}/runbooks/sop-01-ipeds-fall-enrollment/ | OpenMetadata: {openmetadata_public_url}/",
        ),
    ]
    # Upsert each starter query sequentially with light pacing for Superset metadata DB stability.
    for sq_label, sq_schema, sq_sql, sq_desc in saved_queries:
        time.sleep(0.05)
        client.ensure_saved_query(sq_label, db_id, sq_schema, sq_sql, sq_desc)
    return len(saved_queries)


def provision_certified_dashboard(
    client: SupersetClient,
    db_id: int,
    datasets: dict[str, int],
    *,
    superset_public_origin: str,
    frappe_public_origin: str,
    openmetadata_public_url: str,
    cookbook_public_url: str,
    bi_duckdb: Path = BI_DUCKDB,
) -> tuple[int, list[int], int]:
    """Provision all 6 Certified dashboard tabs, filters, layout, and SQL queries.

    Args:
        client: Authenticated Superset REST API client.
        db_id: Superset BI DuckDB connection ID.
        datasets: Mapping from dataset table name to Superset dataset ID.
        superset_public_origin: Public Superset origin URL for query links.
        frappe_public_origin: Public Frappe Helpdesk origin URL for KB links.
        openmetadata_public_url: Public OpenMetadata URL for catalog links.
        cookbook_public_url: Public Cookbook URL for SOP links.
        bi_duckdb: Path to BI DuckDB snapshot used to probe sparse metrics.

    Returns:
        Tuple of ``(dashboard_id, active_chart_ids, saved_query_count)``.
    """
    t1 = build_tab1_enrollment_charts(client, datasets)
    t2 = build_tab2_retention_charts(client, datasets)
    t3 = build_tab3_bottlenecks_charts(client, datasets)
    t4 = build_tab4_net_tuition_charts(client, datasets)
    # Provision charts for Tabs 5 and 6 (Admissions/Grad and Planning/Refresh).
    t5 = build_tab5_admissions_grad_charts(client, datasets)
    t6 = build_tab6_planning_refresh_charts(client, datasets)

    # Probe BI DuckDB for non-null FTFT retention and 6-yr GR metrics to select active panels.
    has_ftft_ret = _bi_has_non_null("main_gold.mart_ipeds_retention", "retention_rate_pct", bi_duckdb=bi_duckdb)
    has_ipeds_gr = _bi_has_non_null("main_gold.mart_ipeds_fall_enrollment_gr", "grad_rate_150_pct", bi_duckdb=bi_duckdb)
    t2_bar = t2["bar_retention"] if has_ftft_ret else t2["bar_persistence"]
    t2_tbl = t2["tbl_retention"] if has_ftft_ret else t2["tbl_risk_holds"]
    # Use dual IPEDS GR charts when populated, falling back to Outcome Measures otherwise.
    t5_bot_charts = [t5["bar_ipeds_gr"], t5["bar_ipeds_gr_race"]] if has_ipeds_gr else [t5["bar_ipeds_gr_om"]]

    # Collect ordered list of all chart IDs actively placed onto the 6-tab layout.
    all_chart_ids = [
        # Tab 1 headline KPI cards and enrollment trajectory charts.
        t1["kpi_headcount"],
        t1["kpi_sch"],
        t1["kpi_net_tuition"],
        t1["bar_headcount"],
        # Tab 1 SCH/table plus active Tab 2 retention/persistence panels.
        t1["bar_sch"],
        t1["tbl_census"],
        t2_bar,
        t2_tbl,
        # Tab 3 DFW bottleneck charts and Tab 4 net tuition bar chart.
        t3["bar_dfw"],
        t3["bar_dfw_modality"],
        t3["tbl_dfw"],
        t4["bar_tuition"],
        # Remaining Tab 4 financial charts and Tab 5 admissions funnel/rate charts.
        t4["donut_tuition_campus"],
        t4["line_discount_rate"],
        t5["bar_cds_funnel"],
        t5["line_admit_yield"],
        # Active Tab 5 graduation charts and all four Tab 6 planning/refresh panels.
        *t5_bot_charts,
        t6["bar_planning_milestones"],
        t6["bar_survey_conflicts"],
        t6["bar_refresh_sla"],
        # Include the Where Are We Now current-quarter calendar table.
        t6["tbl_where_now"],
    ]

    # Assemble the 6-tab Superset v2 dashboard grid layout JSON tree.
    position_json = build_dashboard_position_json(
        t1=t1,
        t2_bar=t2_bar,
        t2_tbl=t2_tbl,
        # Pass Tabs 3 through 6 chart collections into the layout composer.
        t3=t3,
        t4=t4,
        t5=t5,
        t5_bot_charts=t5_bot_charts,
        # Bind Tab 6 planning and operational SLA chart IDs.
        t6=t6,
    )

    # Group chart IDs by grain so native filters never mix incompatible role-playing columns.
    chart_groups: dict[str, list[int]] = {
        "tab1_kpis": [t1["kpi_headcount"], t1["kpi_sch"], t1["kpi_net_tuition"]],
        "tab1_term_charts": [t1["bar_headcount"], t1["bar_sch"], t1["tbl_census"]],
        "tab2": [t2_bar, t2_tbl],
        # Group Tab 3 bottlenecks, Tab 4 net tuition, and Tab 5 CDS/grad panels.
        "tab3": [t3["bar_dfw"], t3["bar_dfw_modality"], t3["tbl_dfw"]],
        "tab4": [t4["bar_tuition"], t4["donut_tuition_campus"], t4["line_discount_rate"]],
        "tab5_cds": [t5["bar_cds_funnel"], t5["line_admit_yield"]],
        "tab5_grad": list(t5_bot_charts),
        # Partition Tab 6 into term-scoped, milestone-only, and fixed current-quarter groups.
        "tab6_term": [t6["bar_planning_milestones"], t6["bar_survey_conflicts"], t6["bar_refresh_sla"]],
        "tab6_milestones": [t6["bar_planning_milestones"]],
        "tab6_where_now": [t6["tbl_where_now"]],
    }
    # Build grain-isolated native filters and per-tab cross-filter scopes.
    native_filters = build_dashboard_native_filters(
        datasets,
        chart_groups,
        # Propagate FTFT retention and IPEDS GR availability flags to Tab 2/5 filters.
        has_ftft_ret=has_ftft_ret,
        has_ipeds_gr=has_ipeds_gr,
    )
    # Build per-tab cross-filter configuration keeping click filters within each tab.
    chart_config, global_chart_config = build_dashboard_chart_configuration(
        {
            "TAB-1": [t1["kpi_headcount"], t1["kpi_sch"], t1["kpi_net_tuition"], t1["bar_headcount"], t1["bar_sch"], t1["tbl_census"]],
            "TAB-2": [t2_bar, t2_tbl],
            "TAB-3": [t3["bar_dfw"], t3["bar_dfw_modality"], t3["tbl_dfw"]],
            # Scope Tabs 4, 5, and 6 interactive click cross-filtering to their own tabs.
            "TAB-4": [t4["bar_tuition"], t4["donut_tuition_campus"], t4["line_discount_rate"]],
            "TAB-5": [t5["bar_cds_funnel"], t5["line_admit_yield"], *t5_bot_charts],
            "TAB-6": [t6["bar_planning_milestones"], t6["bar_survey_conflicts"], t6["bar_refresh_sla"], t6["tbl_where_now"]],
        }
    )
    # Compose dashboard json_metadata binding Okabe-Ito palette, colors, and filters.
    json_metadata: dict[str, object] = {
        "cross_filters_enabled": True,
        "color_scheme": "okabeIto",
        "chart_configuration": chart_config,
        # Attach global cross-filter scope, deterministic series colors, and native filters.
        "global_chart_configuration": global_chart_config,
        "label_colors": DASHBOARD_LABEL_COLORS,
        "native_filter_configuration": native_filters,
    }

    # Upsert the certified executive dashboard and attach active charts cleanly.
    dash_id = client.ensure_dashboard(
        "edu-oss Institutional Analytics (Certified)",
        "eduoss-executive-command-center",
        position_json,
        # Pass native filter/color metadata and custom institutional dashboard CSS.
        json_metadata,
        css=DASHBOARD_CSS,
    )
    # Explicitly link every active chart to the dashboard so RBAC permissions inherit cleanly.
    active_chart_set = set(all_chart_ids)
    for cid in all_chart_ids:
        # Attach each active chart explicitly to dash_id via Superset chart PUT API.
        link_resp = client.session.put(
            f"{client.base_url}/api/v1/chart/{cid}",
            json={"dashboards": [dash_id]},
            timeout=30,
        )
        # Fail fast if Superset rejects linking any chart to the executive dashboard.
        link_resp.raise_for_status()
    # Detach stale legacy charts previously attached to this dashboard so exports stay clean.
    attached_resp = client.session.get(
        f"{client.base_url}/api/v1/dashboard/{dash_id}/charts",
        timeout=30,
    )
    # Inspect currently linked charts and unlink any obsolete chart not in active_chart_set.
    if attached_resp.ok:
        for ch in attached_resp.json().get("result", []):
            # Skip non-mapping payloads and unlink any chart absent from active_chart_set.
            if not isinstance(ch, dict):
                continue
            cid = int(ch["id"])
            if cid not in active_chart_set:
                # Clear dashboard linkage on obsolete fallback charts.
                client.session.put(
                    f"{client.base_url}/api/v1/chart/{cid}",
                    json={"dashboards": []},
                    timeout=30,
                )

    # Seed the 6 canonical SQL Lab starter queries linked to Dashboard, Glossary, KB, and Cookbook.
    saved_count = seed_sql_lab_starter_queries(
        client,
        db_id,
        superset_public_origin=superset_public_origin,
        # Pass reverse-proxy URLs for Frappe KB, OpenMetadata, and Zensical Cookbook.
        frappe_public_origin=frappe_public_origin,
        openmetadata_public_url=openmetadata_public_url,
        cookbook_public_url=cookbook_public_url,
    )
    return dash_id, all_chart_ids, saved_count
