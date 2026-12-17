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

__all__ = [
    "CAMPUS_ERPS",
    "INGESTION_TARGETS",
    "INGESTION_TIERS",
    "SOURCE_MODES",
    "CampusConnectorFn",
    "ConnectorConfig",
    "IngestionRouterResult",
    "build_dbt_cli_args",
    "get_campus_connector",
    "get_dbt_build_vars",
    "load_connector_config",
    "register_campus_connector",
    "reset_campus_connectors",
    "route_bronze_ingestion",
    "sync_postgres_ods_to_duckdb",
]
