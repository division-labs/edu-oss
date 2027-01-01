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
    return {
        "expressionType": "SIMPLE",
        "column": {"column_name": col},
        "aggregate": agg,
        "label": label or f"{agg}({col})",
    }


def _pell_status_expr() -> dict[str, object]:
    return {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }


def _census_filter() -> list[dict[str, object]]:
    return [
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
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
    """Construct an Apache Superset 4.x tab-scoped native select filter."""
    return {
        "id": filter_id,
        "name": name,
        "filterType": "filter_select",
        "type": "NATIVE_FILTER",
        "targets": [{"datasetId": dataset_id, "column": {"name": column_name}}],
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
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
    """Build grain-accurate, tab-scoped Superset native filters preserving Higher Ed role-playing columns."""
    t1_kpis = chart_groups["tab1_kpis"]
    t1_term_charts = chart_groups["tab1_term_charts"]
    t1_all = [*t1_kpis, *t1_term_charts]
    t2_charts = chart_groups["tab2"]
    t3_charts = chart_groups["tab3"]
    t4_charts = chart_groups["tab4"]
    t5_cds = chart_groups["tab5_cds"]
    t5_grad = chart_groups["tab5_grad"]
    t6_term = chart_groups["tab6_term"]
    t6_milestones = chart_groups["tab6_milestones"]
    t6_where_now = chart_groups["tab6_where_now"]

    filters: list[dict[str, object]] = [
        _make_native_filter(
            filter_id="NATIVE_FILTER-TERM",
            name="Term Code (Enrollment)",
            dataset_id=datasets["sem_enrollment_kpis"],
            column_name="term_code",
            root_path=["TAB-1"],
            excluded=t1_kpis,
            charts_in_scope=t1_term_charts,
            tabs_in_scope=["TAB-1"],
        ),
        _make_native_filter(
            filter_id="NATIVE_FILTER-CAMPUS",
            name="Student Campus",
            dataset_id=datasets["sem_enrollment_kpis"],
            column_name="student_campus_code",
            root_path=["TAB-1", "TAB-4"],
            charts_in_scope=[*t1_all, *t4_charts],
            tabs_in_scope=["TAB-1", "TAB-4"],
        ),
    ]

    if has_ftft_ret:
        filters.extend(
            [
                _make_native_filter(
                    filter_id="NATIVE_FILTER-COHORT-TERM",
                    name="Entry Cohort Term",
                    dataset_id=datasets["mart_ipeds_retention"],
                    column_name="cohort_term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                _make_native_filter(
                    filter_id="NATIVE_FILTER-ENTRY-COLLEGE",
                    name="Entry College",
                    dataset_id=datasets["mart_ipeds_retention"],
                    column_name="entry_college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )
    else:
        filters.extend(
            [
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-TERM",
                    name="Persistence Term",
                    dataset_id=datasets["mart_student_risk_holds"],
                    column_name="term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-COLLEGE",
                    name="College",
                    dataset_id=datasets["mart_student_risk_holds"],
                    column_name="college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )

    grad_ds_key = "mart_ipeds_fall_enrollment_gr" if has_ipeds_gr else "mart_ipeds_gr_om_outcomes"
    filters.extend(
        [
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-TERM",
                name="Course Term",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="term_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-CLASS-CAMPUS",
                name="Delivery Campus",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="class_campus_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-COLLEGE",
                name="College (Course)",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="college_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-SUBJECT",
                name="Subject",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="subject_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-ACADEMIC-YEAR",
                name="Academic Year",
                dataset_id=datasets["mart_net_tuition_aid"],
                column_name="academic_year",
                root_path=["TAB-4"],
                charts_in_scope=t4_charts,
                tabs_in_scope=["TAB-4"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-CDS-TERM",
                name="CDS Reporting Term",
                dataset_id=datasets["mart_cds_enrollment_admissions"],
                column_name="reporting_term_code",
                root_path=["TAB-5"],
                excluded=t5_grad,
                charts_in_scope=t5_cds,
                tabs_in_scope=["TAB-5"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-GRAD-COHORT-TERM",
                name="Grad Cohort Term",
                dataset_id=datasets[grad_ds_key],
                column_name="cohort_term_code",
                root_path=["TAB-5"],
                excluded=t5_cds,
                charts_in_scope=t5_grad,
                tabs_in_scope=["TAB-5"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-PLANNING-TERM",
                name="Planning Term",
                dataset_id=datasets["fct_institutional_planning_events"],
                column_name="term_code",
                root_path=["TAB-6"],
                excluded=t6_where_now,
                charts_in_scope=t6_term,
                tabs_in_scope=["TAB-6"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-EVENT-CATEGORY",
                name="Event Category",
                dataset_id=datasets["fct_institutional_planning_events"],
                column_name="event_category",
                root_path=["TAB-6"],
                excluded=[cid for cid in [*t6_term, *t6_where_now] if cid not in t6_milestones],
                charts_in_scope=t6_milestones,
                tabs_in_scope=["TAB-6"],
            ),
        ]
    )
    return filters


def build_dashboard_chart_configuration(
    tab_chart_groups: dict[str, list[int]],
) -> tuple[dict[str, object], dict[str, object]]:
    """Build per-tab Superset cross-filter configuration so interactive clicks stay within compatible grains."""
    all_ids: list[int] = []
    chart_config: dict[str, object] = {}
    for tab_id, cids in tab_chart_groups.items():
        all_ids.extend(cids)
        for cid in cids:
            peers = [other for other in cids if other != cid]
            chart_config[str(cid)] = {
                "id": cid,
                "crossFilters": {
                    "scope": {"rootPath": [tab_id], "excluded": [cid]},
                    "chartsInScope": peers,
                },
            }
    global_config: dict[str, object] = {
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "chartsInScope": all_ids,
    }
    return chart_config, global_config


def _bi_has_non_null(schema_table: str, column: str, *, bi_duckdb: Path = BI_DUCKDB) -> bool:
    if not bi_duckdb.is_file():
        return True
    try:
        con = connect_duckdb(bi_duckdb, read_only=True)
        try:
            row = con.execute(f"SELECT COUNT({column}) FROM {schema_table}").fetchone()
            return bool(row and int(row[0]) > 0)
        finally:
            con.close()
    except duckdb.Error:
        return True


def _chart_node(cid: int, width: int, height: int, parents: list[str]) -> dict[str, object]:
    return {
        "type": "CHART",
        "id": f"CHART-{cid}",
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
    """Register Certified BI datasets and optional IR Analyst datasets and sync column tooltips."""
    analyst_dataset_ids: list[int] = []
    if analyst_db_id is not None and exported_analyst_tables:
        for sch, tbl in (
            ("main_snapshots", "v_student_term_milestones"),
            ("main_snapshots", "snp_student_term_snapshots"),
            ("main_silver", "int_student_term_cohort"),
            ("main_silver", "int_student_identity_resolved"),
            ("main_silver", "stg_sis__students"),
            ("main_silver", "stg_sis__enrollments"),
        ):
            if f"{sch}.{tbl}" in exported_analyst_tables:
                analyst_dataset_ids.append(client.ensure_dataset(analyst_db_id, sch, tbl))

    datasets = {
        "sem_enrollment_kpis": client.ensure_dataset(bi_db_id, "main_semantic", "sem_enrollment_kpis"),
        "mart_census_control_totals": client.ensure_dataset(bi_db_id, "main_gold", "mart_census_control_totals"),
        "mart_ipeds_retention": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_retention"),
        "mart_student_risk_holds": client.ensure_dataset(bi_db_id, "main_gold", "mart_student_risk_holds"),
        "mart_course_bottlenecks": client.ensure_dataset(bi_db_id, "main_gold", "mart_course_bottlenecks"),
        "mart_net_tuition_aid": client.ensure_dataset(bi_db_id, "main_gold", "mart_net_tuition_aid"),
        "mart_cds_enrollment_admissions": client.ensure_dataset(bi_db_id, "main_gold", "mart_cds_enrollment_admissions"),
        "mart_ipeds_fall_enrollment_gr": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_fall_enrollment_gr"),
        "mart_ipeds_gr_om_outcomes": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_gr_om_outcomes"),
        "mart_ipeds_ef_key_value_upload": client.ensure_dataset(bi_db_id, "main_gold", "mart_ipeds_ef_key_value_upload"),
        "dim_academic_calendar": client.ensure_dataset(bi_db_id, "main_gold", "dim_academic_calendar"),
        "dim_institutional_calendar": client.ensure_dataset(bi_db_id, "main_gold", "dim_institutional_calendar"),
        "fct_institutional_planning_events": client.ensure_dataset(bi_db_id, "main_gold", "fct_institutional_planning_events"),
        "fct_survey_calendar_conflicts": client.ensure_dataset(bi_db_id, "main_gold", "fct_survey_calendar_conflicts"),
        "sem_institutional_calendar": client.ensure_dataset(bi_db_id, "main_semantic", "sem_institutional_calendar"),
        "fct_data_refresh_schedule": client.ensure_dataset(bi_db_id, "main_gold", "fct_data_refresh_schedule"),
        "dim_data_refresh_calendar": client.ensure_dataset(bi_db_id, "main_gold", "dim_data_refresh_calendar"),
        "sem_data_refresh_calendar": client.ensure_dataset(bi_db_id, "main_semantic", "sem_data_refresh_calendar"),
    }
    # Dynamically register every remaining Certified BI Gold/Semantic table exported into university_lakehouse_bi.duckdb.
    for fq_tbl in sorted(exported_bi_tables):
        if "." not in fq_tbl:
            continue
        sch, tbl = fq_tbl.split(".", maxsplit=1)
        if sch in ("main_gold", "main_semantic") and tbl not in datasets:
            datasets[tbl] = client.ensure_dataset(bi_db_id, sch, tbl)

    col_descriptions = load_column_governance_descriptions()
    for ds_id in [*datasets.values(), *analyst_dataset_ids]:
        client.sync_dataset_column_descriptions(ds_id, col_descriptions)
    return datasets, analyst_dataset_ids


def _resolve_latest_kpi_anchors(bi_duckdb: Path | None = None) -> tuple[str, int]:
    """Dynamically resolve latest census `term_code` and `academic_year` from BI DuckDB."""
    from eduoss.core.clients import connect_duckdb, resolve_analytics_duckdb_path

    target = bi_duckdb if bi_duckdb is not None else resolve_analytics_duckdb_path("bi")
    latest_term = ""
    latest_ay = 0
    if target.is_file():
        con = connect_duckdb(target, read_only=True)
        try:
            try:
                r_t = con.execute(
                    "SELECT MAX(term_code) FROM main_semantic.sem_enrollment_kpis WHERE snapshot_type = 'census'"
                ).fetchone()
                if r_t and r_t[0]:
                    latest_term = str(r_t[0])
            except duckdb.Error:
                pass
            try:
                r_ay = con.execute("SELECT MAX(academic_year) FROM main_gold.mart_net_tuition_aid").fetchone()
                if r_ay and r_ay[0] is not None:
                    latest_ay = int(r_ay[0])
            except duckdb.Error:
                pass
        finally:
            con.close()
    if not latest_term:
        latest_term = os.getenv("EDUOSS_LATEST_CENSUS_TERM", "20253").strip() or "20253"
    if latest_ay <= 0:
        latest_ay = int(os.getenv("EDUOSS_LATEST_ACADEMIC_YEAR", "2025") or "2025")
    return latest_term, latest_ay


def build_tab1_enrollment_charts(
    client: SupersetClient,
    datasets: dict[str, int],
    *,
    bi_duckdb: Path | None = None,
) -> dict[str, int]:
    """Provision Tab 1 (Enrollment & Census) KPI cards, bar charts, and census table."""
    latest_term, latest_ay = _resolve_latest_kpi_anchors(bi_duckdb)
    census_eq = _census_filter()
    latest_term_filter = [
        *census_eq,
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "term_code",
            "operator": "==",
            "comparator": latest_term,
        },
    ]
    m_hc = _simple_metric("headcount_by_student_campus", "SUM", "Census Headcount")
    m_sch = _simple_metric("sch_by_class_campus", "SUM", "Instructional SCH")
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    kpi_headcount = client.ensure_chart(
        f"Latest Fall Census Headcount (Term {latest_term})",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            "viz_type": "big_number_total",
            "metric": m_hc,
            "subheader": "Unduplicated Student Campus Headcount (snapshot_type = 'census')",
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                "metrics": [m_hc],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": latest_term},
                ],
            }
        ],
        description=f"Official 10th-day census unduplicated headcount across all campuses for Term {latest_term}.",
    )
    kpi_sch = client.ensure_chart(
        f"Latest Fall Instructional SCH (Term {latest_term})",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            "viz_type": "big_number_total",
            "metric": m_sch,
            "subheader": "Total Attempted Student Credit Hours (snapshot_type = 'census')",
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                "metrics": [m_sch],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": latest_term},
                ],
            }
        ],
        description=f"Official 10th-day census attempted student credit hours (SCH) for Term {latest_term}.",
    )
    kpi_net_tuition = client.ensure_chart(
        f"Latest Official Net Tuition Revenue (AY {latest_ay})",
        datasets["mart_net_tuition_aid"],
        "big_number_total",
        {
            "viz_type": "big_number_total",
            "metric": m_net,
            "subheader": f"Gross Tuition minus Unfunded Institutional Discounts (AY {latest_ay})",
            "y_axis_format": "$,.0f",
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "academic_year",
                    "operator": "==",
                    "comparator": str(latest_ay),
                }
            ],
        },
        queries=[
            {
                "metrics": [m_net],
                "filters": [{"col": "academic_year", "op": "==", "val": latest_ay}],
            }
        ],
        description=f"Official net tuition revenue for Academic Year {latest_ay} after unfunded institutional discounts.",
    )
    bar_headcount = client.ensure_chart(
        "Unduplicated Census Headcount by Student Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_hc],
            "groupby": ["student_campus_code"],
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            "x_axis_title_margin": 30,
            "y_axis_title": "Headcount",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_hc],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar trajectory of official census headcount by student_campus_code (2018-2025).",
    )
    bar_sch = client.ensure_chart(
        "Instructional SCH by Class Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_sch],
            "groupby": ["student_campus_code"],
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            "x_axis_title_margin": 30,
            "y_axis_title": "SCH",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_sch],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar view of official census instructional SCH by campus across academic terms.",
    )
    tbl_census = client.ensure_chart(
        "Census Control Totals Summary",
        datasets["mart_census_control_totals"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                "student_campus_code",
                "unduplicated_headcount",
                "total_attempted_credits",
                "pell_career_records",
            ],
            "adhoc_filters": census_eq,
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible WCAG 2.1 AA summary table of census control totals and Pell career counts.",
    )
    return {
        "kpi_headcount": kpi_headcount,
        "kpi_sch": kpi_sch,
        "kpi_net_tuition": kpi_net_tuition,
        "bar_headcount": bar_headcount,
        "bar_sch": bar_sch,
        "tbl_census": tbl_census,
    }


def build_tab2_retention_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 2 (Retention & Equity Gaps) FTFT retention and persistence fallback charts."""
    m_ret = _simple_metric("retention_rate_pct", "AVG", "Avg Retention Rate (%)")
    pell_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    bar_retention = client.ensure_chart(
        "FTFT Retention Rate (%) by College & Pell",
        datasets["mart_ipeds_retention"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "entry_college_code",
            "metrics": [m_ret],
            "groupby": [pell_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Entry College",
            "x_axis_title_margin": 30,
            "y_axis_title": "Retention (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["entry_college_code", pell_expr],
                "metrics": [m_ret],
                "orderby": [["entry_college_code", True]],
                "row_limit": 500,
            }
        ],
        description="Grouped comparison of FTFT Fall-to-Fall retention by entry college and Pell eligibility.",
    )
    tbl_retention = client.ensure_chart(
        "Fall-to-Fall FTFT Retention by College & Pell",
        datasets["mart_ipeds_retention"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "cohort_term_code",
                "entry_college_code",
                "is_entry_pell_eligible",
                "cohort_n_suppressed",
                "retained_n_suppressed",
                "retention_rate_pct",
                "suppression_status",
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="FERPA small-cell suppressed (n < 10) cohort retention table paired with the equity gap chart.",
    )
    m_persist = _simple_metric("next_term_persistence_pct", "AVG", "Avg Persistence Rate (%)")
    pell_persist_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    bar_persistence = client.ensure_chart(
        "Term-to-Term Persistence Rate (%) by College & Pell",
        datasets["mart_student_risk_holds"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "college_code",
            "metrics": [m_persist],
            "groupby": [pell_persist_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "College",
            "x_axis_title_margin": 30,
            "y_axis_title": "Persistence (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["college_code", pell_persist_expr],
                "metrics": [m_persist],
                "orderby": [["college_code", True]],
                "row_limit": 500,
            }
        ],
        description="Term-to-term persistence rate by college and Pell eligibility with FERPA n < 10 suppression preserved.",
    )
    tbl_risk_holds = client.ensure_chart(
        "Term-to-Term Persistence & Hold Risk by College",
        datasets["mart_student_risk_holds"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                "college_code",
                "hold_category",
                "is_pell_eligible",
                "student_n_suppressed",
                "avg_term_gpa",
                "next_term_persistence_pct",
                "suppression_status",
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible summary of student hold risk, average GPA, and FERPA-suppressed persistence rates.",
    )
    return {
        "bar_retention": bar_retention,
        "tbl_retention": tbl_retention,
        "bar_persistence": bar_persistence,
        "tbl_risk_holds": tbl_risk_holds,
    }


def build_tab3_bottlenecks_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 3 (Course Bottlenecks & DFW) subject, modality, and course-level charts."""
    m_dfw = _simple_metric("dfw_rate_pct", "AVG", "Avg DFW Rate (%)")
    bar_dfw = client.ensure_chart(
        "Gateway & Developmental DFW Rate (%) by Subject",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "subject_code",
            "metrics": [m_dfw],
            "groupby": ["class_campus_code"],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "x_axis_title": "Subject",
            "x_axis_title_margin": 60,
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                "columns": ["subject_code", "class_campus_code"],
                "metrics": [m_dfw],
                "orderby": [[m_dfw, False]],
                "row_limit": 200,
            }
        ],
        description="Horizontal bar chart ranking gateway and developmental subjects by average DFW rate.",
    )
    tbl_dfw = client.ensure_chart(
        "Gateway & Developmental Enrollment vs. DFW Rate",
        datasets["mart_course_bottlenecks"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                "subject_code",
                "course_number",
                "class_campus_code",
                "enrollment_n",
                "sch_by_class_campus",
                "dfw_rate_pct",
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="Course-level bottleneck table showing enrollment volume, SCH, and DFW rate.",
    )
    course_tier_expr = {
        "expressionType": "SQL",
        "sqlExpression": (
            "CASE WHEN is_gateway_course THEN 'Gateway Course' "
            "WHEN is_developmental THEN 'Developmental' ELSE 'Standard Course' END"
        ),
        "label": "Course Tier",
    }
    bar_dfw_modality = client.ensure_chart(
        "Campus & Modality DFW Comparison",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "class_campus_code",
            "metrics": [m_dfw],
            "groupby": [course_tier_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Class Campus / Modality",
            "x_axis_title_margin": 30,
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["class_campus_code", course_tier_expr],
                "metrics": [m_dfw],
                "orderby": [["class_campus_code", True]],
                "row_limit": 200,
            }
        ],
        description="Online (CAMP_ONL) vs. residential DFW comparison across gateway, developmental, and standard courses.",
    )
    return {
        "bar_dfw": bar_dfw,
        "bar_dfw_modality": bar_dfw_modality,
        "tbl_dfw": tbl_dfw,
    }


def build_tab4_net_tuition_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 4 (Net Tuition & Aid) revenue, campus share, and discount-rate charts."""
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    m_gross = _simple_metric("gross_tuition_fees", "SUM", "Gross Tuition & Fees")
    m_disc = _simple_metric("unfunded_institutional_discount", "SUM", "Unfunded Institutional Discount")
    m_disc_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(unfunded_institutional_discount) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Institutional Discount Rate (%)",
    }
    m_endow_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(endowed_aid_offset) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Endowed Aid Offset (%)",
    }
    bar_tuition = client.ensure_chart(
        "Net Tuition Revenue & Institutional Discount by Academic Year",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "academic_year",
            "metrics": [m_gross, m_disc, m_net],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": "$,.0f",
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            "y_axis_title": "USD ($)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                "columns": ["academic_year"],
                "metrics": [m_gross, m_disc, m_net],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        description="Multi-series financial comparison of gross tuition, unfunded institutional discount, and net tuition revenue.",
    )
    donut_tuition_campus = client.ensure_chart(
        "Gross Tuition Share by Student Campus",
        datasets["mart_net_tuition_aid"],
        "pie",
        {
            "viz_type": "pie",
            "groupby": ["student_campus_code"],
            "metric": m_gross,
            "donut": True,
            "innerRadius": 42,
            "outerRadius": 68,
            "show_labels": True,
            "label_type": "percent",
            "show_legend": True,
            "color_scheme": "okabeIto",
            "number_format": "$,.0f",
        },
        queries=[
            {
                "columns": ["student_campus_code"],
                "metrics": [m_gross],
                "orderby": [[m_gross, False]],
                "row_limit": 50,
            }
        ],
        description="Donut breakdown of cumulative gross tuition & fees by student_campus_code with direct % labels.",
    )
    line_discount_rate = client.ensure_chart(
        "Institutional Discount Rate (%) & Endowed Aid Offset",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_line",
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "academic_year",
            "metrics": [m_disc_rate, m_endow_rate],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            "y_axis_title": "Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["academic_year"],
                "metrics": [m_disc_rate, m_endow_rate],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        description="Multi-year trend comparing unfunded institutional discount rate against endowed aid offset as a share of gross tuition.",
    )
    return {
        "bar_tuition": bar_tuition,
        "donut_tuition_campus": donut_tuition_campus,
        "line_discount_rate": line_discount_rate,
    }


def build_tab5_admissions_grad_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 5 (Admissions Funnel & IPEDS 6-Yr Graduation) charts."""
    pell_expr = _pell_status_expr()
    m_apps = _simple_metric("cds_c1_applicants", "SUM", "Applicants")
    m_admit = _simple_metric("cds_c1_admitted", "SUM", "Admitted")
    m_enr = _simple_metric("cds_c1_enrolled", "SUM", "Enrolled (FTFT)")
    m_admit_rate = _simple_metric("admit_rate_pct", "AVG", "Admit Rate (%)")
    m_yield_rate = _simple_metric("yield_rate_pct", "AVG", "Yield Rate (%)")
    bar_cds_funnel = client.ensure_chart(
        "CDS Section C — FTFT Admissions Funnel by Term",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "reporting_term_code",
            "metrics": [m_apps, m_admit, m_enr],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Students",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["reporting_term_code"],
                "metrics": [m_apps, m_admit, m_enr],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        description="Common Data Set (CDS) Section C applicants, admitted, and matriculated FTFT students.",
    )
    line_admit_yield = client.ensure_chart(
        "CDS Admit Rate (%) & Yield Rate (%) Trend",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_line",
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "reporting_term_code",
            "metrics": [m_admit_rate, m_yield_rate],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["reporting_term_code"],
                "metrics": [m_admit_rate, m_yield_rate],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        description="CDS Section C admit rate and matriculation yield rate trend across reporting terms.",
    )

    m_grad150 = _simple_metric("grad_rate_150_pct", "AVG", "Avg 150% Grad Rate (%)")
    bar_ipeds_gr = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "full_time_part_time",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Attendance Status",
            "x_axis_title_margin": 30,
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["full_time_part_time", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["full_time_part_time", True]],
                "row_limit": 100,
            }
        ],
        description="IPEDS GR 150% completion rate by FT/PT attendance and entering Pell eligibility.",
    )
    bar_ipeds_gr_race = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "ipeds_race_ethnicity_code",
            "metrics": [m_grad150],
            "groupby": ["sex_code"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "IPEDS Race/Ethnicity Code",
            "x_axis_title_margin": 30,
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["ipeds_race_ethnicity_code", "sex_code"],
                "metrics": [m_grad150],
                "orderby": [["ipeds_race_ethnicity_code", True]],
                "row_limit": 200,
            }
        ],
        description="IPEDS 150% 6-year graduation rate by race/ethnicity and sex with FERPA n < 10 suppression preserved.",
    )
    bar_ipeds_gr_om = client.ensure_chart(
        "IPEDS Outcome Measures 150% Grad Rate (%) by Cohort & Pell",
        datasets["mart_ipeds_gr_om_outcomes"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "om_cohort_group",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Outcome Measures Cohort",
            "x_axis_title_margin": 30,
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["om_cohort_group", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["om_cohort_group", True]],
                "row_limit": 100,
            }
        ],
        description="IPEDS Outcome Measures 150% completion rate by cohort group and entering Pell status.",
    )
    return {
        "bar_cds_funnel": bar_cds_funnel,
        "line_admit_yield": line_admit_yield,
        "bar_ipeds_gr": bar_ipeds_gr,
        "bar_ipeds_gr_race": bar_ipeds_gr_race,
        "bar_ipeds_gr_om": bar_ipeds_gr_om,
    }


def build_tab6_planning_refresh_charts(client: SupersetClient, datasets: dict[str, int]) -> dict[str, int]:
    """Provision Tab 6 (Planning & Refresh) milestones, survey cooldown, SLA, and Where-Now charts."""
    m_evt_cnt = _simple_metric("event_id", "COUNT", "Planning Milestones")
    bar_planning_milestones = client.ensure_chart(
        "Planning Milestones by Category & Quarter",
        datasets["fct_institutional_planning_events"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "calendar_quarter_label",
            "metrics": [m_evt_cnt],
            "groupby": ["event_category"],
            "stack": "Stack",
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "Calendar Quarter",
            "x_axis_title_margin": 30,
            "y_axis_title": "Milestones",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["calendar_quarter_label", "event_category"],
                "metrics": [m_evt_cnt],
                "orderby": [["calendar_quarter_label", True]],
                "row_limit": 500,
            }
        ],
        description="Stacked distribution of academic, budget, accreditation, statutory, and survey milestones across quarters.",
    )
    m_elig = _simple_metric("eligible_sample_n", "SUM", "Eligible Sample (n)")
    m_resp = _simple_metric("respondent_n", "SUM", "Respondents (n)")
    m_conf = _simple_metric("conflict_count", "SUM", "Cooldown Conflicts")
    bar_survey_conflicts = client.ensure_chart(
        "Survey Sample Eligibility vs. Respondents & Conflicts",
        datasets["fct_survey_calendar_conflicts"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "instrument_code",
            "metrics": [m_elig, m_resp, m_conf],
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "truncateXAxis": False,
            "x_axis_label_rotate": 15,
            "x_axis_title": "Survey Instrument",
            "x_axis_title_margin": 30,
            "y_axis_title": "Count",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["instrument_code"],
                "metrics": [m_elig, m_resp, m_conf],
                "orderby": [["instrument_code", True]],
                "row_limit": 100,
            }
        ],
        description="Grouped comparison of eligible survey sample size, completed responses, and 30-day cooldown conflicts by instrument.",
    )
    m_sla_hrs = _simple_metric("sla_max_latency_hours", "MAX", "Max SLA Latency (hrs)")
    bar_refresh_sla = client.ensure_chart(
        "Data Refresh SLA Latency by Domain & Window Kind",
        datasets["sem_data_refresh_calendar"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "data_domain",
            "metrics": [m_sla_hrs],
            "groupby": ["window_kind"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "",
            "x_axis_title_margin": 0,
            "y_axis_title": "SLA Latency (hrs)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 24,
        },
        queries=[
            {
                "columns": ["data_domain", "window_kind"],
                "metrics": [m_sla_hrs],
                "orderby": [["data_domain", True]],
                "row_limit": 200,
            }
        ],
        description="Horizontal SLA latency & planned maintenance overview across analytical domains.",
    )
    tbl_where_now = client.ensure_chart(
        "Where Are We Now? — Current Quarter Calendar",
        datasets["sem_institutional_calendar"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "calendar_date",
                "fiscal_quarter_label",
                "planning_cycle_code",
                "term_phase_code",
                "active_planning_events_summary",
            ],
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "is_current_calendar_quarter",
                    "operator": "==",
                    "comparator": "true",
                }
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="Curated current-quarter daily institutional planning calendar surfacing overlapping academic, budget, strategic, statutory, and survey windows.",
    )
    return {
        "bar_planning_milestones": bar_planning_milestones,
        "bar_survey_conflicts": bar_survey_conflicts,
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
    """Assemble the 6-tab Apache Superset v2 dashboard grid layout."""
    kpi_headcount = t1["kpi_headcount"]
    kpi_sch = t1["kpi_sch"]
    kpi_net_tuition = t1["kpi_net_tuition"]
    bar_headcount = t1["bar_headcount"]
    bar_sch = t1["bar_sch"]
    tbl_census = t1["tbl_census"]
    bar_dfw = t3["bar_dfw"]
    bar_dfw_modality = t3["bar_dfw_modality"]
    tbl_dfw = t3["tbl_dfw"]
    bar_tuition = t4["bar_tuition"]
    donut_tuition_campus = t4["donut_tuition_campus"]
    line_discount_rate = t4["line_discount_rate"]
    bar_cds_funnel = t5["bar_cds_funnel"]
    line_admit_yield = t5["line_admit_yield"]
    bar_planning_milestones = t6["bar_planning_milestones"]
    bar_survey_conflicts = t6["bar_survey_conflicts"]
    bar_refresh_sla = t6["bar_refresh_sla"]
    tbl_where_now = t6["tbl_where_now"]

    position_json: dict[str, object] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "HEADER_ID": {
            "type": "HEADER",
            "id": "HEADER_ID",
            "meta": {"text": "edu-oss Institutional Analytics (Certified)"},
        },
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            "children": ["ROW-BANNER", "TABS-MAIN"],
            "parents": ["ROOT_ID"],
        },
        "ROW-BANNER": {
            "type": "ROW",
            "id": "ROW-BANNER",
            "children": ["MARKDOWN-BANNER"],
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "MARKDOWN-BANNER": {
            "type": "MARKDOWN",
            "id": "MARKDOWN-BANNER",
            "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-BANNER"],
            "meta": {
                "width": 12,
                "height": 13,
                "code": (
                    "**Institutionally Certified IR Analytics** | `snapshot_type = 'census'` | `snapshot_version = 1`  \n"
                    "All retention cells with `n < 10` apply **FERPA complementary suppression**. "
                    "Charts use the **Okabe-Ito** colorblind-safe palette with direct data labels and accessible summary tables (ADA Title II / WCAG 2.1 AA)."
                ),
            },
        },
        "TABS-MAIN": {
            "type": "TABS",
            "id": "TABS-MAIN",
            "children": ["TAB-1", "TAB-2", "TAB-3", "TAB-4", "TAB-5", "TAB-6"],
            "parents": ["ROOT_ID", "GRID_ID"],
        },
        # Tab 1
        "TAB-1": {
            "type": "TAB",
            "id": "TAB-1",
            "children": ["ROW-T1-KPI", "ROW-T1-BARS", "ROW-T1-TBL"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Enrollment & Census"},
        },
        "ROW-T1-KPI": {
            "type": "ROW",
            "id": "ROW-T1-KPI",
            "children": [f"CHART-{kpi_headcount}", f"CHART-{kpi_sch}", f"CHART-{kpi_net_tuition}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{kpi_headcount}": _chart_node(kpi_headcount, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_sch}": _chart_node(kpi_sch, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_net_tuition}": _chart_node(kpi_net_tuition, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        "ROW-T1-BARS": {
            "type": "ROW",
            "id": "ROW-T1-BARS",
            "children": [f"CHART-{bar_headcount}", f"CHART-{bar_sch}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_headcount}": _chart_node(bar_headcount, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        f"CHART-{bar_sch}": _chart_node(bar_sch, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        "ROW-T1-TBL": {
            "type": "ROW",
            "id": "ROW-T1-TBL",
            "children": [f"CHART-{tbl_census}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_census}": _chart_node(tbl_census, 12, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-TBL"]),
        # Tab 2
        "TAB-2": {
            "type": "TAB",
            "id": "TAB-2",
            "children": ["ROW-T2-MAIN"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Retention & Equity Gaps"},
        },
        "ROW-T2-MAIN": {
            "type": "ROW",
            "id": "ROW-T2-MAIN",
            "children": [f"CHART-{t2_bar}", f"CHART-{t2_tbl}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{t2_bar}": _chart_node(t2_bar, 5, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        f"CHART-{t2_tbl}": _chart_node(t2_tbl, 7, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        # Tab 3
        "TAB-3": {
            "type": "TAB",
            "id": "TAB-3",
            "children": ["ROW-T3-TOP", "ROW-T3-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Course Bottlenecks & DFW"},
        },
        "ROW-T3-TOP": {
            "type": "ROW",
            "id": "ROW-T3-TOP",
            "children": [f"CHART-{bar_dfw}", f"CHART-{bar_dfw_modality}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_dfw}": _chart_node(bar_dfw, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        f"CHART-{bar_dfw_modality}": _chart_node(bar_dfw_modality, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        "ROW-T3-BOT": {
            "type": "ROW",
            "id": "ROW-T3-BOT",
            "children": [f"CHART-{tbl_dfw}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_dfw}": _chart_node(tbl_dfw, 12, 46, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-BOT"]),
        # Tab 4
        "TAB-4": {
            "type": "TAB",
            "id": "TAB-4",
            "children": ["ROW-T4-TOP", "ROW-T4-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Net Tuition & Aid"},
        },
        "ROW-T4-TOP": {
            "type": "ROW",
            "id": "ROW-T4-TOP",
            "children": [f"CHART-{bar_tuition}", f"CHART-{donut_tuition_campus}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_tuition}": _chart_node(bar_tuition, 7, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        f"CHART-{donut_tuition_campus}": _chart_node(donut_tuition_campus, 5, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        "ROW-T4-BOT": {
            "type": "ROW",
            "id": "ROW-T4-BOT",
            "children": [f"CHART-{line_discount_rate}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{line_discount_rate}": _chart_node(line_discount_rate, 12, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-BOT"]),
        # Tab 5
        "TAB-5": {
            "type": "TAB",
            "id": "TAB-5",
            "children": ["ROW-T5-TOP", "ROW-T5-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Admissions & 6-Yr Grad"},
        },
        "ROW-T5-TOP": {
            "type": "ROW",
            "id": "ROW-T5-TOP",
            "children": [f"CHART-{bar_cds_funnel}", f"CHART-{line_admit_yield}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_cds_funnel}": _chart_node(bar_cds_funnel, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        f"CHART-{line_admit_yield}": _chart_node(line_admit_yield, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        "ROW-T5-BOT": {
            "type": "ROW",
            "id": "ROW-T5-BOT",
            "children": [f"CHART-{cid}" for cid in t5_bot_charts],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        **{
            f"CHART-{cid}": _chart_node(
                cid,
                6 if len(t5_bot_charts) == 2 else 12,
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
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Planning & Refresh"},
        },
        "ROW-T6-TOP": {
            "type": "ROW",
            "id": "ROW-T6-TOP",
            "children": [f"CHART-{bar_planning_milestones}", f"CHART-{bar_survey_conflicts}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_planning_milestones}": _chart_node(bar_planning_milestones, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        f"CHART-{bar_survey_conflicts}": _chart_node(bar_survey_conflicts, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        "ROW-T6-BOT": {
            "type": "ROW",
            "id": "ROW-T6-BOT",
            "children": [f"CHART-{bar_refresh_sla}", f"CHART-{tbl_where_now}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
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
    """Idempotently seed canonical SQL Lab starter queries linked to Dashboard, Glossary, KB, and Cookbook."""
    saved_queries = [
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
            f"Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). Dashboard: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | Glossary & Lineage: {openmetadata_public_url}/ | KB: {frappe_public_origin}/helpdesk/kb",
        ),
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
            f"Disaggregated FTFT retention by college and entering Pell status with FERPA n < 10 suppression. Dashboard Tab 2: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {openmetadata_public_url}/",
        ),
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
            f"Primary-component census enrollment and DFW rate using effective_final_grade. Dashboard Tab 3: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {openmetadata_public_url}/",
        ),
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
            f"Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. Dashboard Tab 4: {superset_public_origin}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {openmetadata_public_url}/",
        ),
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
            f"Official 10th-day census control totals for reconciliation against IPEDS / state reporting. Frappe KB: {frappe_public_origin}/helpdesk/kb | OpenMetadata: {openmetadata_public_url}/",
        ),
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
            f"NCES IPEDS Data Collection System (DCS) EF1 key-value upload strings ready for statutory submission. Zensical Cookbook SOP-01: {cookbook_public_url}/runbooks/sop-01-ipeds-fall-enrollment/ | OpenMetadata: {openmetadata_public_url}/",
        ),
    ]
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
    """Provision all 6 Certified dashboard tabs, native/cross-filters, dashboard layout, and starter queries."""
    t1 = build_tab1_enrollment_charts(client, datasets)
    t2 = build_tab2_retention_charts(client, datasets)
    t3 = build_tab3_bottlenecks_charts(client, datasets)
    t4 = build_tab4_net_tuition_charts(client, datasets)
    t5 = build_tab5_admissions_grad_charts(client, datasets)
    t6 = build_tab6_planning_refresh_charts(client, datasets)

    has_ftft_ret = _bi_has_non_null("main_gold.mart_ipeds_retention", "retention_rate_pct", bi_duckdb=bi_duckdb)
    has_ipeds_gr = _bi_has_non_null("main_gold.mart_ipeds_fall_enrollment_gr", "grad_rate_150_pct", bi_duckdb=bi_duckdb)
    t2_bar = t2["bar_retention"] if has_ftft_ret else t2["bar_persistence"]
    t2_tbl = t2["tbl_retention"] if has_ftft_ret else t2["tbl_risk_holds"]
    t5_bot_charts = [t5["bar_ipeds_gr"], t5["bar_ipeds_gr_race"]] if has_ipeds_gr else [t5["bar_ipeds_gr_om"]]

    all_chart_ids = [
        t1["kpi_headcount"],
        t1["kpi_sch"],
        t1["kpi_net_tuition"],
        t1["bar_headcount"],
        t1["bar_sch"],
        t1["tbl_census"],
        t2_bar,
        t2_tbl,
        t3["bar_dfw"],
        t3["bar_dfw_modality"],
        t3["tbl_dfw"],
        t4["bar_tuition"],
        t4["donut_tuition_campus"],
        t4["line_discount_rate"],
        t5["bar_cds_funnel"],
        t5["line_admit_yield"],
        *t5_bot_charts,
        t6["bar_planning_milestones"],
        t6["bar_survey_conflicts"],
        t6["bar_refresh_sla"],
        t6["tbl_where_now"],
    ]

    position_json = build_dashboard_position_json(
        t1=t1,
        t2_bar=t2_bar,
        t2_tbl=t2_tbl,
        t3=t3,
        t4=t4,
        t5=t5,
        t5_bot_charts=t5_bot_charts,
        t6=t6,
    )

    chart_groups: dict[str, list[int]] = {
        "tab1_kpis": [t1["kpi_headcount"], t1["kpi_sch"], t1["kpi_net_tuition"]],
        "tab1_term_charts": [t1["bar_headcount"], t1["bar_sch"], t1["tbl_census"]],
        "tab2": [t2_bar, t2_tbl],
        "tab3": [t3["bar_dfw"], t3["bar_dfw_modality"], t3["tbl_dfw"]],
        "tab4": [t4["bar_tuition"], t4["donut_tuition_campus"], t4["line_discount_rate"]],
        "tab5_cds": [t5["bar_cds_funnel"], t5["line_admit_yield"]],
        "tab5_grad": list(t5_bot_charts),
        "tab6_term": [t6["bar_planning_milestones"], t6["bar_survey_conflicts"], t6["bar_refresh_sla"]],
        "tab6_milestones": [t6["bar_planning_milestones"]],
        "tab6_where_now": [t6["tbl_where_now"]],
    }
    native_filters = build_dashboard_native_filters(
        datasets,
        chart_groups,
        has_ftft_ret=has_ftft_ret,
        has_ipeds_gr=has_ipeds_gr,
    )
    chart_config, global_chart_config = build_dashboard_chart_configuration(
        {
            "TAB-1": [t1["kpi_headcount"], t1["kpi_sch"], t1["kpi_net_tuition"], t1["bar_headcount"], t1["bar_sch"], t1["tbl_census"]],
            "TAB-2": [t2_bar, t2_tbl],
            "TAB-3": [t3["bar_dfw"], t3["bar_dfw_modality"], t3["tbl_dfw"]],
            "TAB-4": [t4["bar_tuition"], t4["donut_tuition_campus"], t4["line_discount_rate"]],
            "TAB-5": [t5["bar_cds_funnel"], t5["line_admit_yield"], *t5_bot_charts],
            "TAB-6": [t6["bar_planning_milestones"], t6["bar_survey_conflicts"], t6["bar_refresh_sla"], t6["tbl_where_now"]],
        }
    )
    json_metadata: dict[str, object] = {
        "cross_filters_enabled": True,
        "color_scheme": "okabeIto",
        "chart_configuration": chart_config,
        "global_chart_configuration": global_chart_config,
        "label_colors": DASHBOARD_LABEL_COLORS,
        "native_filter_configuration": native_filters,
    }

    dash_id = client.ensure_dashboard(
        "edu-oss Institutional Analytics (Certified)",
        "eduoss-executive-command-center",
        position_json,
        json_metadata,
        css=DASHBOARD_CSS,
    )
    active_chart_set = set(all_chart_ids)
    for cid in all_chart_ids:
        link_resp = client.session.put(
            f"{client.base_url}/api/v1/chart/{cid}",
            json={"dashboards": [dash_id]},
            timeout=30,
        )
        link_resp.raise_for_status()
    attached_resp = client.session.get(
        f"{client.base_url}/api/v1/dashboard/{dash_id}/charts",
        timeout=30,
    )
    if attached_resp.ok:
        for ch in attached_resp.json().get("result", []):
            if not isinstance(ch, dict):
                continue
            cid = int(ch["id"])
            if cid not in active_chart_set:
                client.session.put(
                    f"{client.base_url}/api/v1/chart/{cid}",
                    json={"dashboards": []},
                    timeout=30,
                )

    saved_count = seed_sql_lab_starter_queries(
        client,
        db_id,
        superset_public_origin=superset_public_origin,
        frappe_public_origin=frappe_public_origin,
        openmetadata_public_url=openmetadata_public_url,
        cookbook_public_url=cookbook_public_url,
    )
    return dash_id, all_chart_ids, saved_count
