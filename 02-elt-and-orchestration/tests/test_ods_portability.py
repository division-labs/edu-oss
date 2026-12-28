"""Workflow tests for postgres_ods defaults, ODS DDL separation, lakehouse/external-ODS portability, and non-Postgres reconciliation."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(ELT_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ingestion.connectors.router import (
    ConnectorConfig,
    load_connector_config,
    register_campus_connector,
    reset_campus_connectors,
    route_bronze_ingestion,
)
from scripts.console_provisioners import build_tabularis_connection_specs
from scripts.demo_stack import _stage_a_services, build_demo_env
from scripts.doctor import check_data_and_ferpa
from scripts.eduoss_cli import main as cli_main
from scripts.provision_schema import (
    EduossProvisionConfig,
    load_provision_config,
    provision_to_env_overrides,
)
from scripts.reconcile_engine import run_reconciliation
from scripts.runtime_env import resolve_ods_topology, uses_local_postgres_ods
from scripts.validate_env import validate_environment
from test_sql_sis_connectors import _seed_banner_sqlite


def test_postgres_ods_is_default_across_configs_and_runtime(tmp_path: Path) -> None:
    """Verify default INGESTION_TARGET is postgres_ods across env, dbt, Compose, and provisioning."""
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "INGESTION_TARGET=postgres_ods" in env_example

    dbt_proj = yaml.safe_load((ELT_ROOT / "university_analytics" / "dbt_project.yml").read_text(encoding="utf-8"))
    assert dbt_proj["vars"]["ingestion_target"] == "postgres_ods"

    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert compose["x-service-urls"]["INGESTION_TARGET"] == "${INGESTION_TARGET:-postgres_ods}"

    # Verify sis-postgres and sis-pgbouncer live under the modular 'ods' profile with zero hard locks on Dagster/Tabularis.
    assert compose["services"]["sis-postgres"]["profiles"] == ["ods"]
    assert compose["services"]["sis-pgbouncer"]["profiles"] == ["ods"]
    for svc in ("dagster-webserver", "dagster-daemon", "tabularis", "tabularis-analyst"):
        deps = compose["services"][svc].get("depends_on") or {}
        assert "sis-postgres" not in deps and "sis-pgbouncer" not in deps, f"{svc} must not hard-depend on local ODS"

    campus_cfg = load_provision_config(REPO_ROOT / "deploy" / "provision.campus.example.json")
    assert all(s.ingestion_target == "postgres_ods" for s in campus_cfg.systems)

    conn_cfg = load_connector_config({"SOURCE_MODE": "campus", "SOURCE_ERP": "banner"})
    assert conn_cfg.ingestion_target == "postgres_ods"

    rt_cfg = validate_environment(
        {"EDUOSS_ENV": "sandbox", "SOURCE_MODE": "campus", "SOURCE_ERP": "banner"},
        data_dir=tmp_path,
    )
    assert rt_cfg.ingestion_target == "postgres_ods"
    assert rt_cfg.uses_local_ods is True


def test_ods_topologies_lakehouse_optout_external_postgres_and_per_source_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify local Postgres ODS, external Central-IT Postgres ODS, lakehouse-only, and per-source mixed routing."""
    # 1. Lakehouse-only campus topology skips local Postgres/PgBouncer cleanly.
    lh_env = {"SOURCE_MODE": "campus", "SOURCE_ERP": "banner", "INGESTION_TARGET": "lakehouse"}
    lh_topo = resolve_ods_topology(lh_env)
    assert lh_topo["mode"] == "lakehouse_only"
    assert uses_local_postgres_ods(lh_env) is False
    assert "sis-postgres" not in _stage_a_services(("admin", "ml"), mem_gib=12.0, include_local_ods=False)

    # Production standup with INGESTION_TARGET=lakehouse does NOT require local SIS_POSTGRES_PASSWORD.
    standup_lh = validate_environment(
        {
            "EDUOSS_ENV": "production",
            "EDUOSS_SECURITY_PROFILE": "standup",
            "SOURCE_MODE": "campus",
            "SOURCE_ERP": "banner",
            "INGESTION_TARGET": "lakehouse",
            "MINIO_ROOT_PASSWORD": "StrongMinioPassword!2026",
            "SUPERSET_SECRET_KEY": "StrongSupersetKey!2026",
            "SUPERSET_PASSWORD": "StrongSupersetPassword!2026",
            "SUPERSET_DB_PASSWORD": "StrongSupersetDbPass!2026",
            "FRAPPE_PASSWORD": "StrongFrappePassword!2026",
            "OM_DB_PASSWORD": "StrongOpenMetaDbPass!2026",
            "TABULARIS_WEB_PROXY_SECRET": "StrongTabularisProxySecret!2026",
            "TABULARIS_SECRET_KEY": "StrongTabularisKey!2026",
            "BACKUP_GPG_PASSPHRASE": "StrongBackupGpgPhrase!2026",
            "OIDC_ISSUER_URL": "https://idp.university.edu/realms/eduoss",
            "OIDC_CLIENT_ID": "eduoss-prod",
            "OIDC_CLIENT_SECRET": "StrongOidcClientSecret!2026",
            "OAUTH2_PROXY_COOKIE_SECRET": "1234567890abcdef1234567890abcdef",
        },
        data_dir=tmp_path,
    )
    assert standup_lh.uses_local_ods is False

    # Tabularis specs in lakehouse mode contain DuckDB BI + Analyst connections and zero dead Postgres entries.
    tab_lh = build_tabularis_connection_specs(
        "admin", pg_db="unused", include_postgres=False, include_pgbouncer=False
    )
    assert all(spec["params"]["driver"] == "duckdb" for spec in tab_lh)

    # Doctor skips local PostgreSQL RLS check cleanly in lakehouse opt-out mode.
    doc_checks = check_data_and_ferpa(
        tmp_path,
        {**lh_env, "EDUOSS_ENV": "sandbox"},
        bronze_validator=lambda: type("R", (), {"passed": True, "checked_tables": 1})(),
    )
    pg_chk = next(c for c in doc_checks if c.name == "postgres_rls_and_roles")
    assert pg_chk.status == "PASS" and "lakehouse_only" in pg_chk.detail

    # 2. External Central-IT PostgreSQL ODS omits local 'ods' Compose profile.
    ext_env = {
        "SOURCE_MODE": "campus",
        "SOURCE_ERP": "banner",
        "INGESTION_TARGET": "postgres_ods",
        "ODS_POSTGRES_HOST": "ods-pg.central-it.university.edu",
    }
    ext_topo = resolve_ods_topology(ext_env)
    assert ext_topo["mode"] == "external_postgres_ods"
    assert uses_local_postgres_ods(ext_env) is False
    demo_ext = build_demo_env({}, extra_profiles=("ods", "admin"), config_overrides=ext_env)
    assert "ods" not in demo_ext["COMPOSE_PROFILES"].split(",")

    # 3. Declarative provision config with all-lakehouse systems omits 'ods' profile and emits per-source JSON.
    prov_lh = EduossProvisionConfig.model_validate(
        {
            "mode": "sandbox",
            "source_mode": "campus",
            "runtime": {"profiles": ["ods", "admin"]},
            "campuses": [
                {
                    "campus_code": "MAIN",
                    "campus_name": "Main Campus",
                    "ipeds_unitid": "100001",
                    "opeid": "00100100",
                    "is_main_campus": True,
                }
            ],
            "systems": [
                {
                    "system_id": "banner-sis",
                    "system_role": "sis_erp",
                    "vendor": "banner",
                    "ingestion_target": "lakehouse",
                    "secret_ref": "BANNER_DB_PASSWORD",
                }
            ],
        }
    )
    prov_env = provision_to_env_overrides(prov_lh)
    assert "ods" not in prov_env["COMPOSE_PROFILES"].split(",")
    assert json.loads(prov_env["EDUOSS_SOURCE_TARGETS_JSON"]) == {"banner": "lakehouse"}

    # 4. Per-source mixed routing: ERP opts out to lakehouse while Canvas targets postgres_ods.
    mixed_cfg = load_connector_config(
        {
            "SOURCE_MODE": "campus",
            "SOURCE_ERP": "banner",
            "INGESTION_TARGET": "postgres_ods",
            "INGESTION_TIER": "3",
            "BANNER_INGESTION_TARGET": "lakehouse",
            "CANVAS_INGESTION_TARGET": "postgres_ods",
            "DUCKDB_PATH": str(tmp_path / "mixed.duckdb"),
        }
    )
    assert mixed_cfg.target_for_source("banner") == "lakehouse"
    assert mixed_cfg.target_for_source("canvas") == "postgres_ods"

    seen: list[tuple[str, str]] = []
    synced: list[tuple[str, list[str]]] = []
    try:
        register_campus_connector(
            "banner",
            lambda c: seen.append(("banner", c.ingestion_target)) or {"tables": ["spriden"], "ods_synced": False},
        )
        monkeypatch.setenv("CANVAS_BASE_URL", "https://canvas.university.edu/api/v1")
        monkeypatch.delenv("SLATE_QUERY_URL", raising=False)
        monkeypatch.delenv("NSC_BUCKET_URL", raising=False)
        monkeypatch.delenv("POWERFAIDS_BUCKET_URL", raising=False)
        monkeypatch.setattr(
            "ingestion.connectors.rest_external.run_canvas_connector",
            lambda c: seen.append(("canvas", c.ingestion_target)) or {"tables": ["canvas_enrollments"]},
        )
        monkeypatch.setattr(
            "ingestion.connectors.router.sync_postgres_ods_to_duckdb",
            lambda ods_schema, duckdb_path, tables=None: synced.append((ods_schema, list(tables or []))) or list(tables or []),
        )
        res = route_bronze_ingestion(mixed_cfg)
        assert res.ingestion_target == "lakehouse"
        assert seen == [("banner", "lakehouse"), ("canvas", "postgres_ods")]
        assert synced == [("raw_external", ["canvas_enrollments"])]
    finally:
        reset_campus_connectors()


def test_init_ods_or_demo_script_separates_production_ods_from_synthetic_ddl(tmp_path: Path) -> None:
    """Execute deploy/postgres/init-ods-or-demo.sh and prove production/campus never loads init_sis_oltp.sql."""
    script_path = REPO_ROOT / "deploy" / "postgres" / "init-ods-or-demo.sh"
    assert script_path.is_file()

    log_file = tmp_path / "psql_calls.log"
    fake_psql = tmp_path / "fake_psql.sh"
    fake_psql.write_text(
        f'#!/usr/bin/env bash\necho "$@" >> "{log_file}"\n',
        encoding="utf-8",
    )
    fake_psql.chmod(fake_psql.stat().st_mode | stat.S_IXUSR)

    base_env = {
        **os.environ,
        "EDUOSS_SQL_DIR": str(REPO_ROOT / "01-oltp-olap-and-dba" / "sql"),
        "PSQL_BIN": str(fake_psql),
        "POSTGRES_USER": "sis_admin",
        "POSTGRES_DB": "eduoss_ods",
    }

    # 1. Production campus ODS loads ONLY init_postgres_ods.sql (zero synthetic sis_* tables).
    log_file.unlink(missing_ok=True)
    res_prod = subprocess.run(
        ["bash", str(script_path)],
        env={**base_env, "SOURCE_MODE": "campus", "EDUOSS_ENV": "production"},
        capture_output=True,
        text=True,
        check=True,
    )
    prod_calls = log_file.read_text(encoding="utf-8")
    assert "init_postgres_ods.sql" in prod_calls
    assert "init_sis_oltp.sql" not in prod_calls
    assert "Skipping synthetic init_sis_oltp.sql" in res_prod.stdout

    # 2. Synthetic demo loads BOTH init_postgres_ods.sql and init_sis_oltp.sql.
    log_file.unlink(missing_ok=True)
    subprocess.run(
        ["bash", str(script_path)],
        env={**base_env, "SOURCE_MODE": "synthetic", "EDUOSS_ENV": "demo"},
        capture_output=True,
        text=True,
        check=True,
    )
    demo_calls = log_file.read_text(encoding="utf-8")
    assert "init_postgres_ods.sql" in demo_calls
    assert "init_sis_oltp.sql" in demo_calls


def test_non_postgres_sqlalchemy_baseline_and_reporting_ods_transport_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise real SQLAlchemy baseline reconciliation (LEGACY_SQL_URI) and non-Postgres ODS transport parity."""
    # 1. Real Banner extraction from SQLite (simulating SQL Server/Oracle reporting ODS) into DuckDB lakehouse.
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    reporting_ods = tmp_path / "campus_reporting_ods.sqlite"
    lakehouse_db = tmp_path / "campus_lakehouse.duckdb"
    _seed_banner_sqlite(reporting_ods)

    ods_uri = f"sqlite:///{reporting_ods}"
    monkeypatch.setenv("CAMPUS_SQL_URI", ods_uri)
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=lakehouse_db,
    )
    route_bronze_ingestion(cfg)

    # Seed Gold mart in DuckDB and matching legacy reporting mart in the non-Postgres SQL reporting DB.
    dcon = duckdb.connect(str(lakehouse_db))
    dcon.execute("CREATE SCHEMA IF NOT EXISTS main_gold")
    dcon.execute(
        """
        CREATE TABLE main_gold.mart_census_control_totals AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, FALSE AS is_restated, 'inv-new' AS invocation_id,
               'CAMP_01' AS student_campus_code, 1200::BIGINT AS unduplicated_headcount,
               16800.00::DECIMAL(18,2) AS total_attempted_credits, 410::BIGINT AS pell_career_records
        """
    )
    dcon.close()

    scon = sqlite3.connect(reporting_ods)
    scon.executescript(
        """
        CREATE TABLE mart_census_control_totals (
            term_code TEXT, snapshot_type TEXT, snapshot_version INTEGER,
            is_official_filing INTEGER, is_restated INTEGER, invocation_id TEXT,
            student_campus_code TEXT, unduplicated_headcount INTEGER,
            total_attempted_credits REAL, pell_career_records INTEGER
        );
        INSERT INTO mart_census_control_totals VALUES
            ('20253', 'census', 1, 1, 0, 'legacy-inv', 'CAMP_01', 1200, 16800.004, 410);
        """
    )
    scon.commit()
    scon.close()

    # 2. Full reconciliation via real CLI entry point (`eduoss_cli.py reconcile --legacy-sql-uri ... --strict`)
    monkeypatch.setenv("SOURCE_MODE", "campus")
    monkeypatch.setenv("SOURCE_ERP", "banner")
    monkeypatch.setenv("INGESTION_TARGET", "lakehouse")
    monkeypatch.setenv("INGESTION_TIER", "1")
    monkeypatch.setenv("DUCKDB_PATH", str(lakehouse_db))
    out_dir = tmp_path / "reconcile_out"

    rep_ok = run_reconciliation(
        duckdb_path=lakehouse_db,
        legacy_sql_uri=ods_uri,
        marts=("mart_census_control_totals",),
        strict=True,
        export_dir=out_dir,
        connector_cfg=cfg,
    )
    assert rep_ok.overall_status == "PASS"
    assert rep_ok.baseline_mode == "legacy_sql_uri"
    assert rep_ok.transport_parity.backend == "sql_reporting_ods"
    assert rep_ok.transport_parity.status == "PASS"
    assert rep_ok.transport_parity.checked_tables > 0

    # Verify CLI invocation succeeds with exit code 0 for matching non-Postgres baseline.
    rc_ok = cli_main(
        [
            "reconcile",
            "--legacy-sql-uri",
            ods_uri,
            "--marts",
            "mart_census_control_totals",
            "--strict",
        ]
    )
    assert rc_ok == 0

    # 3. Introduce real upstream drift (extra row in extracted STVTERM + headcount mismatch in legacy mart) and verify FAIL.
    scon = sqlite3.connect(reporting_ods)
    scon.execute(
        "INSERT INTO STVTERM VALUES ('202610', 'Spring 2026', '2026-01-12', '2026-05-08', '2025', 'SP', '2025-09-01T00:00:00')"
    )
    scon.execute("UPDATE mart_census_control_totals SET unduplicated_headcount = 1195")
    scon.commit()
    scon.close()

    rep_drift = run_reconciliation(
        duckdb_path=lakehouse_db,
        legacy_sql_uri=ods_uri,
        marts=("mart_census_control_totals",),
        strict=True,
        export_dir=out_dir,
        connector_cfg=cfg,
    )
    assert rep_drift.overall_status == "FAIL"
    assert "unduplicated_headcount" in rep_drift.mart_results[0].differing_columns
    assert rep_drift.transport_parity.status == "FAIL"
    assert any("stvterm" in m.lower() for m in rep_drift.transport_parity.mismatches)
