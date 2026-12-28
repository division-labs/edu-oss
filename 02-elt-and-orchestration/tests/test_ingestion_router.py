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
    assert cfg.ingestion_target == "postgres_ods"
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
    assert res.as_asset_value() == "bronze_loaded:synthetic:synthetic:postgres_ods:tier3"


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
    with pytest.raises(RuntimeError):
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


def test_validate_env_checks_source_routing(tmp_path: Path) -> None:
    mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    validate_fn = mod["validate_environment"]

    cfg = validate_fn(
        {
            "EDUOSS_ENV": "sandbox",
            "SOURCE_MODE": "campus",
            "SOURCE_ERP": "ethos",
            "INGESTION_TARGET": "postgres_ods",
            "INGESTION_TIER": "2",
        },
        data_dir=tmp_path,
    )
    assert cfg.source_mode == "campus"
    assert cfg.source_erp == "ethos"
    assert cfg.ingestion_target == "postgres_ods"
    assert cfg.ingestion_tier == 2

    with pytest.raises(ValidationError):
        validate_fn({"SOURCE_MODE": "campus", "SOURCE_ERP": "synthetic"}, data_dir=tmp_path)
    with pytest.raises(ValidationError):
        validate_fn({"INGESTION_TIER": "invalid"}, data_dir=tmp_path)


def test_tier_scoped_dbt_cli_args_and_dlt_schema_contract() -> None:
    from ingestion.connectors import (
        TIER_1_DBT_SELECTORS,
        TIER_2_DBT_SELECTORS,
        resolve_dlt_schema_contract,
    )

    t1 = ConnectorConfig(source_mode="campus", source_erp="banner", ingestion_tier=1)
    t1_args = build_dbt_cli_args(t1)
    assert "--select" in t1_args
    assert list(TIER_1_DBT_SELECTORS) == t1_args[t1_args.index("--select") + 1 :]

    t2 = ConnectorConfig(source_mode="campus", source_erp="banner", ingestion_tier=2)
    t2_args = build_dbt_cli_args(t2)
    assert list(TIER_2_DBT_SELECTORS) == t2_args[t2_args.index("--select") + 1 :]

    t3 = ConnectorConfig(source_mode="campus", source_erp="banner", ingestion_tier=3)
    assert "--select" not in build_dbt_cli_args(t3)

    assert resolve_dlt_schema_contract("data_type_freeze") == {
        "tables": "evolve",
        "columns": "evolve",
        "data_type": "freeze",
    }
    assert resolve_dlt_schema_contract("freeze") == "freeze"
    assert resolve_dlt_schema_contract("evolve") == "evolve"
    with pytest.raises(ValueError, match="Invalid EDUOSS_DLT_SCHEMA_CONTRACT"):
        resolve_dlt_schema_contract("invalid")


def test_init_campus_onboarding_and_seed_validation(tmp_path: Path) -> None:
    import shutil

    mod = runpy.run_path(str(REPO_ROOT / "scripts" / "init_campus.py"))
    seeds_copy = tmp_path / "seeds"
    shutil.copytree(REPO_ROOT / "02-elt-and-orchestration/university_analytics/seeds", seeds_copy)

    assert mod["validate_seeds"](seeds_copy) == []

    mod["configure_campus_seed"](
        unitid="246810",
        seeds_dir=seeds_copy,
        campus_name="State Tech Flagship",
        opeid="00246800",
    )
    assert "246810" in (seeds_copy / "seed_campuses.csv").read_text(encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text("EDUOSS_ENV=demo\nSOURCE_MODE=synthetic\n", encoding="utf-8")
    mod["write_campus_env_settings"](env_file, "ethos", "postgres_ods", 2)
    env_txt = env_file.read_text(encoding="utf-8")
    assert "SOURCE_MODE=campus" in env_txt
    assert "SOURCE_ERP=ethos" in env_txt
    assert "INGESTION_TARGET=postgres_ods" in env_txt
    assert "INGESTION_TIER=2" in env_txt

    checklist_path = tmp_path / "onboarding.json"
    mod["generate_onboarding_checklist"](
        source_erp="ethos",
        ingestion_target="postgres_ods",
        ingestion_tier=2,
        unitid="246810",
        seeds_dir=seeds_copy,
        out_path=checklist_path,
    )
    payload = json.loads(checklist_path.read_text(encoding="utf-8"))
    assert payload["ipeds_unitid"] == "246810"
    assert payload["ingestion_tier"] == 2
    assert any(s["file"] == "seed_campuses.csv" for s in payload["customizable_seeds"])


def test_calendar_milestone_sensor_yields_run_requests_and_skips(tmp_path: Path) -> None:
    from dagster import RunRequest, SkipReason
    from orchestration.definitions import evaluate_calendar_milestones

    db_path = tmp_path / "cal_test.duckdb"
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA main_gold;")
        con.execute(
            """
            CREATE TABLE main_gold.dim_academic_calendar (
                calendar_date DATE,
                career_code VARCHAR,
                term_code VARCHAR,
                is_census_day BOOLEAN,
                is_midterm_day BOOLEAN,
                is_eot_day BOOLEAN
            );
            INSERT INTO main_gold.dim_academic_calendar VALUES
                ('2026-09-04', 'UG', '20263', TRUE, FALSE, FALSE),
                ('2026-09-04', 'GR', '20263', TRUE, FALSE, FALSE),
                ('2026-10-16', 'UG', '20263', FALSE, TRUE, FALSE),
                ('2026-12-18', 'UG', '20263', FALSE, FALSE, TRUE),
                ('2026-09-10', 'UG', '20263', FALSE, FALSE, FALSE);
            """
        )
    finally:
        con.close()

    census_res = evaluate_calendar_milestones(db_path, target_date="2026-09-04")
    assert isinstance(census_res, list) and len(census_res) == 1
    assert isinstance(census_res[0], RunRequest)
    assert census_res[0].run_key == "milestone:census:20263:2026-09-04"
    assert census_res[0].tags["eduoss/careers"] == "GR,UG"

    midterm_res = evaluate_calendar_milestones(db_path, target_date="2026-10-16")
    assert isinstance(midterm_res, list) and midterm_res[0].tags["eduoss/milestone"] == "midterm"

    eot_res = evaluate_calendar_milestones(db_path, target_date="2026-12-18")
    assert isinstance(eot_res, list) and eot_res[0].tags["eduoss/milestone"] == "eot"

    skip_res = evaluate_calendar_milestones(db_path, target_date="2026-09-10")
    assert isinstance(skip_res, SkipReason)

    # Also verify dim_institutional_calendar R2T4 60% cliff + break tag + statutory deadline alerts
    from orchestration.definitions import evaluate_statutory_deadline_alerts

    con2 = duckdb.connect(str(db_path))
    try:
        con2.execute(
            """
            CREATE TABLE main_gold.dim_institutional_calendar (
                calendar_date DATE,
                career_code VARCHAR,
                term_code VARCHAR,
                is_census_day BOOLEAN,
                is_midterm_day BOOLEAN,
                is_eot_day BOOLEAN,
                is_r2t4_60pct_day BOOLEAN,
                is_campus_break_or_closure BOOLEAN
            );
            INSERT INTO main_gold.dim_institutional_calendar VALUES
                ('2026-11-05', 'UG', '20263', FALSE, FALSE, FALSE, TRUE, TRUE);
            CREATE TABLE main_gold.fct_institutional_planning_events (
                event_id VARCHAR,
                event_category VARCHAR,
                event_name VARCHAR,
                event_owner VARCHAR,
                end_date DATE,
                accreditation_ref VARCHAR
            );
            INSERT INTO main_gold.fct_institutional_planning_events VALUES
                ('STAT_IPEDS_FALL', 'STATUTORY_FILING', 'IPEDS Fall Lock', 'IR_Director', DATE '2026-10-15', 'IPEDS_COMP'),
                ('STAT_LATER', 'STATUTORY_FILING', 'IPEDS Winter', 'IR_Director', DATE '2027-02-14', 'IPEDS_GR');
            """
        )
    finally:
        con2.close()

    r2t4_res = evaluate_calendar_milestones(db_path, target_date="2026-11-05")
    assert isinstance(r2t4_res, list) and len(r2t4_res) == 1
    assert r2t4_res[0].tags["eduoss/milestone"] == "r2t4_60pct"
    assert r2t4_res[0].tags["eduoss/campus_break"] == "true"

    alerts = evaluate_statutory_deadline_alerts(db_path, target_date="2026-10-10", within_days=7)
    assert len(alerts) == 1
    assert alerts[0]["event_id"] == "STAT_IPEDS_FALL"
    assert alerts[0]["days_remaining"] == 5


def test_eduoss_env_modes_and_synthetic_campus_non_mixing(tmp_path: Path) -> None:
    val_mod = runpy.run_path(str(REPO_ROOT / "scripts" / "validate_env.py"))
    validate_fn = val_mod["validate_environment"]

    data_dir = tmp_path / "data"
    data_dir.mkdir()

    for mode in ("demo", "sandbox"):
        cfg = validate_fn({"EDUOSS_ENV": mode}, data_dir=data_dir)
        assert cfg.eduoss_env == mode

    for bad_mode in ("dev", "staging"):
        with pytest.raises(ValidationError):
            validate_fn({"EDUOSS_ENV": bad_mode}, data_dir=data_dir)

    with pytest.raises(ValidationError, match="reserved for SOURCE_MODE=synthetic"):
        validate_fn(
            {"EDUOSS_ENV": "demo", "SOURCE_MODE": "campus", "SOURCE_ERP": "banner"},
            data_dir=data_dir,
        )

    prod_base = {
        "EDUOSS_ENV": "production",
        "SOURCE_MODE": "campus",
        "SOURCE_ERP": "banner",
        "SIS_POSTGRES_PASSWORD": "S3cur3_Pg_Prod_Pass_2026!",
        "MINIO_ROOT_PASSWORD": "Prod_Minio_Secret_9988",
        "SUPERSET_SECRET_KEY": "Prod_Superset_Key_9988",
        "SUPERSET_PASSWORD": "Prod_Superset_Adm_9988",
        "SUPERSET_DB_PASSWORD": "Prod_Superset_Db_9988",
        "FRAPPE_PASSWORD": "Prod_Frappe_Adm_9988",
        "OM_DB_PASSWORD": "Prod_OM_Mysql_Pw_9988",
        "TABULARIS_WEB_PROXY_SECRET": "Prod_Tabularis_Proxy_Secret_32chars",
        "TABULARIS_SECRET_KEY": "Prod_Tabularis_Key_9988",
        "BACKUP_GPG_PASSPHRASE": "Prod_Backup_Gpg_Pass_9988",
        "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
        "OIDC_CLIENT_ID": "eduoss-portal",
        "OIDC_CLIENT_SECRET": "Prod_Oidc_Secret_9988",
        "OAUTH2_PROXY_COOKIE_SECRET": "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzXzEyMzQ=",
    }
    assert validate_fn(prod_base, data_dir=data_dir).eduoss_env == "production"

    # Synthetic marker must be rejected when EDUOSS_ENV=production + SOURCE_MODE=campus
    (data_dir / ".synthetic_initialized").write_text('{"source_mode":"synthetic"}\n', encoding="utf-8")
    with pytest.raises(ValidationError, match="Synthetic data marker"):
        validate_fn(prod_base, data_dir=data_dir)
    with pytest.raises(ValidationError, match="Synthetic data marker"):
        validate_fn(
            {"EDUOSS_ENV": "sandbox", "SOURCE_MODE": "campus", "SOURCE_ERP": "banner"},
            data_dir=data_dir,
        )

    # Campus marker must block SOURCE_MODE=synthetic and load_synthetic_sis
    (data_dir / ".synthetic_initialized").unlink()
    (data_dir / ".campus_initialized").write_text('{"source_mode":"campus"}\n', encoding="utf-8")
    with pytest.raises(ValidationError, match="Campus data marker"):
        validate_fn({"EDUOSS_ENV": "demo", "SOURCE_MODE": "synthetic"}, data_dir=data_dir)

    sis_mod = runpy.run_path(str(REPO_ROOT / "01-oltp-olap-and-dba" / "scripts" / "load_synthetic_sis.py"))
    with pytest.raises(RuntimeError, match="campus data marker"):
        sis_mod["assert_not_campus_initialized"](data_dir)


def test_purge_synthetic_data_wipes_artifacts_and_stamps_campus_marker(tmp_path: Path) -> None:
    init_mod = runpy.run_path(str(REPO_ROOT / "scripts" / "init_campus.py"))
    purge_fn = init_mod["purge_synthetic_data"]

    data_dir = tmp_path / "data"
    (data_dir / "bi").mkdir(parents=True)
    (data_dir / "university_lakehouse.duckdb").write_text("synth", encoding="utf-8")
    (data_dir / "bi" / "university_lakehouse_bi.duckdb").write_text("synth_bi", encoding="utf-8")
    (data_dir / ".synthetic_initialized").write_text("{}", encoding="utf-8")
    (data_dir / "keep_notes.txt").write_text("keep", encoding="utf-8")

    # Dry-run leaves synthetic files untouched and does not write .campus_initialized
    dry_res = purge_fn(
        repo_root=tmp_path,
        dry_run=True,
        pg_truncator=lambda _e, d: "dry_run" if d else "purged",
        minio_purger=lambda _e, _d: {"lakehouse-bronze": 3, "lakehouse-silver": 0, "lakehouse-gold": 2},
        frappe_purger=lambda _e, d: {"status": "dry_run" if d else "purged", "deleted": 14},
    )
    assert dry_res["dry_run"] is True
    assert (data_dir / "university_lakehouse.duckdb").exists()
    assert not (data_dir / ".campus_initialized").exists()

    # Live purge clears synthetic files, invokes PG/MinIO/Frappe purgers, and stamps .campus_initialized
    res = purge_fn(
        repo_root=tmp_path,
        dry_run=False,
        pg_truncator=lambda _e, _d: "purged",
        minio_purger=lambda _e, _d: {"lakehouse-bronze": 3, "lakehouse-silver": 0, "lakehouse-gold": 2},
        frappe_purger=lambda _e, _d: {"status": "purged", "deleted": 14},
    )
    assert res["postgres_status"] == "purged"
    assert set(res["duckdb_removed"]) == {
        ".synthetic_initialized",
        "university_lakehouse.duckdb",
        "university_lakehouse_bi.duckdb",
    }
    assert not (data_dir / "university_lakehouse.duckdb").exists()
    assert not (data_dir / "bi" / "university_lakehouse_bi.duckdb").exists()
    assert not (data_dir / ".synthetic_initialized").exists()
    assert (data_dir / "keep_notes.txt").exists()
    assert (data_dir / ".campus_initialized").exists()

    # Idempotent second run
    res2 = purge_fn(
        repo_root=tmp_path,
        dry_run=False,
        pg_truncator=lambda _e, _d: "purged",
        minio_purger=lambda _e, _d: {"lakehouse-bronze": 0, "lakehouse-silver": 0, "lakehouse-gold": 0},
        frappe_purger=lambda _e, _d: {"status": "purged", "deleted": 0},
    )
    assert res2["duckdb_removed"] == []
    assert (data_dir / ".campus_initialized").exists()


def test_gold_marts_to_minio_parquet_uses_arrow_zero_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    import pyarrow.parquet as pq
    from dagster import build_asset_context

    db_path = tmp_path / "lakehouse.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA main_gold")
    for mart in (
        "dim_academic_calendar",
        "mart_census_control_totals",
        "mart_ipeds_retention",
        "mart_course_bottlenecks",
        "mart_net_tuition_aid",
    ):
        con.execute(f"CREATE TABLE main_gold.{mart} AS SELECT '20253' AS term_code, 42 AS headcount")
    con.close()

    stored: dict[str, bytes] = {}

    class _FakeMinio:
        def bucket_exists(self, _bucket: str) -> bool:
            return True

        def make_bucket(self, _bucket: str) -> None:
            return None

        def put_object(self, _bucket: str, obj_name: str, data: io.BytesIO, length: int, **_kw: object) -> None:
            raw = data.read()
            assert len(raw) == length
            stored[obj_name] = raw

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import runtime_secrets

    monkeypatch.setattr(runtime_secrets, "get_minio_client", lambda account_role="admin": _FakeMinio())
    monkeypatch.setenv("DUCKDB_PATH", str(db_path))

    defs_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration" / "orchestration" / "definitions.py"))
    assert "to_arrow_table()" in (
        REPO_ROOT / "02-elt-and-orchestration" / "orchestration" / "definitions.py"
    ).read_text(encoding="utf-8")

    ctx = build_asset_context()
    res = defs_mod["gold_marts_to_minio_parquet"](ctx)
    assert res == "gold_exported"
    assert len(stored) == 5
    tbl = pq.read_table(io.BytesIO(stored["marts/mart_census_control_totals.parquet"]))
    assert tbl.to_pydict() == {"term_code": ["20253"], "headcount": [42]}
