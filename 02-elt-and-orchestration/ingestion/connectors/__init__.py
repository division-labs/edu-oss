"""Pluggable campus connector router and Server 1 Postgres ODS mirror utilities (M0.2.3-01)."""

from __future__ import annotations

from ingestion.connectors.router import (
    CAMPUS_ERPS,
    INGESTION_TARGETS,
    INGESTION_TIERS,
    SOURCE_MODES,
    CampusConnectorFn,
    ConnectorConfig,
    IngestionRouterResult,
    build_dbt_cli_args,
    get_campus_connector,
    get_dbt_build_vars,
    load_connector_config,
    register_campus_connector,
    reset_campus_connectors,
    route_bronze_ingestion,
    sync_postgres_ods_to_duckdb,
)
from ingestion.connectors.sql_sis import (
    ERP_TABLE_CATALOGS,
    SqlTableSpec,
    build_sql_erp_connection_uri,
    get_source_pacing_config,
    get_table_specs_for_erp,
    is_in_peak_blackout_window,
    reconcile_soft_deletes_pk_diff,
    register_sql_sis_connectors,
    run_sql_sis_connector,
)

__all__ = [
    "CAMPUS_ERPS",
    "ERP_TABLE_CATALOGS",
    "INGESTION_TARGETS",
    "INGESTION_TIERS",
    "SOURCE_MODES",
    "CampusConnectorFn",
    "ConnectorConfig",
    "IngestionRouterResult",
    "SqlTableSpec",
    "build_dbt_cli_args",
    "build_sql_erp_connection_uri",
    "get_campus_connector",
    "get_dbt_build_vars",
    "get_source_pacing_config",
    "get_table_specs_for_erp",
    "is_in_peak_blackout_window",
    "load_connector_config",
    "reconcile_soft_deletes_pk_diff",
    "register_campus_connector",
    "register_sql_sis_connectors",
    "reset_campus_connectors",
    "route_bronze_ingestion",
    "run_sql_sis_connector",
    "sync_postgres_ods_to_duckdb",
]
