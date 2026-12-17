"""Unit & integration tests for the SOURCE_MODE=synthetic|campus ingestion router (Issue #8)."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from typing import ClassVar, Self

import duckdb
import pytest
from dagster import build_asset_context
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

from ingestion.connectors import (
    CAMPUS_ERPS,
    ConnectorConfig,
    build_dbt_cli_args,
    get_dbt_build_vars,
    load_connector_config,
    register_campus_connector,
    reset_campus_connectors,
    route_bronze_ingestion,
    sync_postgres_ods_to_duckdb,
)


@pytest.fixture(autouse=True)
def _restore_connectors() -> object:
    reset_campus_connectors()
    yield
    reset_campus_connectors()


def test_load_connector_config_defaults_and_validation(tmp_path: Path) -> None:
    cfg = load_connector_config({"DUCKDB_PATH": str(tmp_path / "lake.duckdb")})
    assert cfg.source_mode == "synthetic"
    assert cfg.source_erp == "synthetic"
    assert cfg.ingestion_target == "lakehouse"
    assert cfg.ingestion_tier == 3
    assert cfg.raw_schema == "raw_sis"
    assert cfg.dbt_raw_sis_schema == "raw_sis"
    assert build_dbt_cli_args(cfg) == ["build"]

    campus_cfg = load_connector_config(
        {
            "SOURCE_MODE": "campus",
            "SOURCE_ERP": "banner",
            "INGESTION_TARGET": "postgres_ods",
            "INGESTION_TIER": "2",
        }
    )
    assert campus_cfg.source_mode == "campus"
    assert campus_cfg.source_erp == "banner"
    assert campus_cfg.ingestion_target == "postgres_ods"
    assert campus_cfg.ingestion_tier == 2
    assert campus_cfg.raw_schema == "raw_banner"
    assert campus_cfg.dbt_raw_sis_schema == "raw_banner_adapter"

    cli_args = build_dbt_cli_args(campus_cfg)
    assert cli_args[0] == "build"
    assert cli_args[1] == "--vars"
    assert json.loads(cli_args[2]) == {
        "ingestion_target": "postgres_ods",
        "ingestion_tier": 2,
        "source_erp": "banner",
        "source_mode": "campus",
    }

    with pytest.raises(ValueError, match="Invalid SOURCE_MODE"):
        load_connector_config({"SOURCE_MODE": "invalid"})
    with pytest.raises(ValueError, match="SOURCE_MODE=campus"):
        load_connector_config({"SOURCE_MODE": "campus", "SOURCE_ERP": "synthetic"})
    with pytest.raises(ValueError, match="SOURCE_MODE=synthetic"):
        load_connector_config({"SOURCE_MODE": "synthetic", "SOURCE_ERP": "banner"})
    with pytest.raises(ValueError, match="Invalid INGESTION_TARGET"):
        load_connector_config({"INGESTION_TARGET": "snowflake"})
    with pytest.raises(ValueError, match="Invalid INGESTION_TIER"):
        load_connector_config({"INGESTION_TIER": "4"})


def test_route_bronze_ingestion_preserves_synthetic_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr("ingestion.dlt_sis_bronze.run_sis_bronze", lambda: calls.append("sis"))
    monkeypatch.setattr(
        "ingestion.dlt_external_sources.run_external_bronze",
        lambda seed=42: calls.append(f"ext:{seed}"),
    )

    cfg = load_connector_config({})
    res = route_bronze_ingestion(cfg)
    assert calls == ["sis", "ext:42"]
    assert res.raw_schema == "raw_sis"
    assert res.ods_synced is False
    assert res.as_asset_value() == "bronze_loaded:synthetic:synthetic:lakehouse:tier3"


@pytest.mark.parametrize("erp", CAMPUS_ERPS)
def test_route_bronze_ingestion_campus_dispatches_and_blocks_silent_fallback(
    erp: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp=erp,  # type: ignore[arg-type]
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=tmp_path / "lake.duckdb",
    )
    # Never silently fall back to synthetic data when campus extractor is missing or unconfigured
    expected_exc = NotImplementedError if erp in {"ethos", "csv"} else RuntimeError
    with pytest.raises(expected_exc):
        route_bronze_ingestion(cfg)

    invoked: list[tuple[str, str, int]] = []

    def fake_connector(c: ConnectorConfig) -> dict[str, object]:
        invoked.append((c.source_erp, c.ingestion_target, c.ingestion_tier))
        return {"tables": ["spriden", "sgbstdn"]}

    register_campus_connector(erp, fake_connector)
    ods_calls: list[str] = []
    monkeypatch.setattr(
        "ingestion.connectors.router.sync_postgres_ods_to_duckdb",
        lambda ods_schema, duckdb_path, tables=None: ods_calls.append(ods_schema) or list(tables or ()),
    )

    res = route_bronze_ingestion(cfg)
    assert invoked == [(erp, "lakehouse", 1)]
    assert ods_calls == []
    assert res.raw_schema == f"raw_{erp}"
    assert res.tables_loaded == ("spriden", "sgbstdn")
    assert res.ods_synced is False
    assert res.dbt_vars == get_dbt_build_vars(cfg)


def test_postgres_ods_target_triggers_sync_to_duckdb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duckdb_file = tmp_path / "ods_lakehouse.duckdb"
    register_campus_connector(
        "peoplesoft",
        lambda c: {"tables": ["ps_stdnt_car_term"]},
    )

    class FakeCursor:
        description: ClassVar[list[tuple[str]]] = [("emplid",), ("strm",)]

        def __init__(self) -> None:
            self._fetched = False

        def execute(self, query: object, params: object = None) -> None:
            self._fetched = False

        def fetchmany(self, size: int) -> list[tuple[str, str]]:
            if self._fetched:
                return []
            self._fetched = True
            return [("00012345", "20253")]

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class FakeConn:
        def set_session(self, **kwargs: object) -> None:
            assert kwargs.get("readonly") is True

        def cursor(self) -> FakeCursor:
            return FakeCursor()

        def close(self) -> None:
            return None

    monkeypatch.setattr("ingestion.connectors.router.psycopg2.connect", lambda **kw: FakeConn())
    synced = sync_postgres_ods_to_duckdb(
        "raw_peoplesoft",
        duckdb_file,
        tables=["ps_stdnt_car_term"],
    )
    assert synced == ["ps_stdnt_car_term"]

    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        rows = con.execute("SELECT emplid, strm FROM raw_peoplesoft.ps_stdnt_car_term;").fetchall()
        assert rows == [("00012345", "20253")]
    finally:
        con.close()

    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="peoplesoft",
        ingestion_target="postgres_ods",
        ingestion_tier=1,
        duckdb_path=duckdb_file,
    )
    res = route_bronze_ingestion(cfg)
    assert res.ods_synced is True
    assert res.tables_loaded == ("ps_stdnt_car_term",)


def test_dagster_sis_and_external_bronze_uses_router(monkeypatch: pytest.MonkeyPatch) -> None:
    from orchestration.definitions import sis_and_external_bronze

    monkeypatch.setenv("SOURCE_MODE", "campus")
    monkeypatch.setenv("SOURCE_ERP", "ethos")
    monkeypatch.setenv("INGESTION_TARGET", "lakehouse")
    monkeypatch.setenv("INGESTION_TIER", "2")
    register_campus_connector("ethos", lambda c: {"tables": ["persons", "academic-periods"]})

    ctx = build_asset_context()
    out = sis_and_external_bronze(ctx)
    assert out == "bronze_loaded:campus:ethos:lakehouse:tier2"


def test_validate_env_checks_source_routing() -> None:
    mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    validate_fn = mod["validate_environment"]

    cfg = validate_fn(
        {
            "EDUOSS_ENV": "dev",
            "SOURCE_MODE": "campus",
            "SOURCE_ERP": "ethos",
            "INGESTION_TARGET": "postgres_ods",
            "INGESTION_TIER": "2",
        }
    )
    assert cfg.source_mode == "campus"
    assert cfg.source_erp == "ethos"
    assert cfg.ingestion_target == "postgres_ods"
    assert cfg.ingestion_tier == 2

    with pytest.raises(ValidationError):
        validate_fn({"SOURCE_MODE": "campus", "SOURCE_ERP": "synthetic"})
    with pytest.raises(ValidationError):
        validate_fn({"INGESTION_TIER": "invalid"})
