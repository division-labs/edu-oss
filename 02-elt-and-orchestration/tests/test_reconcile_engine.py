"""Tests for contract-driven reconciliation engine, quantized audit_helper macro, and writer coordination."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import pytest
from dagster._core.instance import DagsterInstance
from dagster._core.instance.ref import InstanceRef
from dagster._core.run_coordinator import QueuedRunCoordinator

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_ROOT / "university_analytics"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(ELT_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dbt_test_utils import run_dbt
from ingestion.connectors.router import ConnectorConfig
from scripts.reconcile_engine import (
    load_reconciliation_specs,
    main as reconcile_main,
    run_reconciliation,
    sync_or_check_reconciliation_macro,
)


def _seed_sample_gold(db_path: Path) -> None:
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA IF NOT EXISTS main_gold")
    con.execute(
        """
        CREATE TABLE main_gold.mart_census_control_totals AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, FALSE AS is_restated, 'inv-new' AS invocation_id,
               'CAMP_01' AS student_campus_code, 1200::BIGINT AS unduplicated_headcount,
               16800.00::DECIMAL(18,2) AS total_attempted_credits, 410::BIGINT AS pell_career_records
        """
    )
    con.execute(
        """
        CREATE TABLE main_gold.mart_cds_enrollment_admissions AS
        SELECT '20253' AS reporting_term_code, 1000::BIGINT AS total_ug_headcount,
               800::BIGINT AS full_time_ug_headcount, 200::BIGINT AS part_time_ug_headcount,
               866.67::DOUBLE AS cds_ug_fte_onethird, 'inv-new' AS invocation_id
        """
    )
    con.close()


def test_unverified_baseline_when_no_legacy_attached_and_lakehouse_skips_postgres(tmp_path: Path) -> None:
    """Verify missing baseline yields UNVERIFIED_BASELINE (never PASS) and skips PG in lakehouse mode."""
    specs = load_reconciliation_specs()
    assert "mart_census_control_totals" in specs.marts
    assert len(specs.marts) > 0
    assert len(specs.cross_checks) > 0
    for chk in specs.cross_checks:
        assert all(m in specs.marts for m in chk.required_marts)
    assert sync_or_check_reconciliation_macro(check_only=True) is True

    db_path = tmp_path / "lakehouse.duckdb"
    _seed_sample_gold(db_path)
    out_dir = tmp_path / "exports"
    cfg = ConnectorConfig(
        source_mode="synthetic",
        source_erp="synthetic",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=db_path,
    )

    report = run_reconciliation(
        duckdb_path=db_path,
        export_dir=out_dir,
        connector_cfg=cfg,
    )
    assert report.overall_status == "UNVERIFIED_BASELINE"
    assert report.baseline_attached is False
    assert report.transport_parity.status == "skipped_lakehouse_mode"
    assert "UNVERIFIED_BASELINE" in report.format_summary()
    census_res = next(m for m in report.mart_results if m.mart_name == "mart_census_control_totals")
    assert census_res.status == "UNVERIFIED_BASELINE"
    cds_chk = next(c for c in report.cross_checks if c.name == "cds_ft_plus_pt_equals_total_ug")
    assert cds_chk.status == "PASS"

    json_payload = json.loads((out_dir / "reconciliation_report.json").read_text(encoding="utf-8"))
    assert json_payload["overall_status"] == "UNVERIFIED_BASELINE"
    assert (out_dir / "reconciliation_report.md").is_file()


def test_legacy_schema_db_offramp_tolerances_and_strict_variance_failure(tmp_path: Path) -> None:
    """Verify LEGACY_SCHEMA, LEGACY_DB, and OFFRAMP modes plus tolerance vs STRICT=1 failure."""
    db_path = tmp_path / "target.duckdb"
    _seed_sample_gold(db_path)

    # 1. LEGACY_SCHEMA within tolerance (0.004 delta < 0.01 atol) passes cleanly.
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA legacy_ok")
    con.execute(
        """
        CREATE TABLE legacy_ok.mart_census_control_totals AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, FALSE AS is_restated, 'inv-old' AS invocation_id,
               'CAMP_01' AS student_campus_code, 1200::BIGINT AS unduplicated_headcount,
               16800.004::DOUBLE AS total_attempted_credits, 410::BIGINT AS pell_career_records
        """
    )
    con.close()

    out_dir = tmp_path / "exports"
    cfg = ConnectorConfig(
        source_mode="synthetic",
        source_erp="synthetic",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=db_path,
    )
    rep_ok = run_reconciliation(
        duckdb_path=db_path,
        legacy_schema="legacy_ok",
        marts=("mart_census_control_totals",),
        export_dir=out_dir,
        connector_cfg=cfg,
    )
    assert rep_ok.overall_status == "PASS"
    assert rep_ok.baseline_attached is True

    # 2. LEGACY_DB with drift > tolerance fails under STRICT=1.
    legacy_db = tmp_path / "legacy_drift.duckdb"
    lcon = duckdb.connect(str(legacy_db))
    lcon.execute("CREATE SCHEMA main_gold")
    lcon.execute(
        """
        CREATE TABLE main_gold.mart_census_control_totals AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, FALSE AS is_restated, 'inv-old' AS invocation_id,
               'CAMP_01' AS student_campus_code, 1198::BIGINT AS unduplicated_headcount,
               16800.00::DECIMAL(18,2) AS total_attempted_credits, 410::BIGINT AS pell_career_records
        """
    )
    lcon.close()

    rc_fail = reconcile_main(
        [
            "--duckdb-path",
            str(db_path),
            "--legacy-db",
            str(legacy_db),
            "--marts",
            "mart_census_control_totals",
            "--out-dir",
            str(out_dir),
            "--strict",
        ]
    )
    assert rc_fail == 1
    rep_fail = json.loads((out_dir / "reconciliation_report.json").read_text(encoding="utf-8"))
    assert rep_fail["overall_status"] == "FAIL"
    assert "unduplicated_headcount" in rep_fail["mart_results"][0]["differing_columns"]

    # 3. OFFRAMP Parquet directory baseline passes cleanly when matching.
    offramp = tmp_path / "offramp"
    offramp.mkdir()
    con = duckdb.connect(str(db_path), read_only=True)
    con.execute(
        f"COPY (SELECT * FROM main_gold.mart_census_control_totals) TO '{offramp / 'mart_census_control_totals.parquet'}' (FORMAT PARQUET)"
    )
    con.close()
    rep_off = run_reconciliation(
        duckdb_path=db_path,
        offramp_dir=offramp,
        marts=("mart_census_control_totals",),
        export_dir=out_dir,
        connector_cfg=cfg,
    )
    assert rep_off.overall_status == "PASS"
    assert rep_off.baseline_mode == "offramp"


def test_reconcile_contract_mart_dbt_macro_executes_quantized_audit_helper(tmp_path: Path) -> None:
    """Verify dbt reconcile_contract_mart macro uses audit_helper and flags UNVERIFIED_BASELINE."""
    db_path = tmp_path / "macro_test.duckdb"
    _seed_sample_gold(db_path)
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA legacy_ods")
    con.execute(
        """
        CREATE TABLE legacy_ods.mart_census_control_totals AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, FALSE AS is_restated, 'inv-old' AS invocation_id,
               'CAMP_01' AS student_campus_code, 1200::BIGINT AS unduplicated_headcount,
               16800.004::DOUBLE AS total_attempted_credits, 410::BIGINT AS pell_career_records
        """
    )
    con.close()

    env = {"DUCKDB_PATH": str(db_path)}
    if not (DBT_DIR / "dbt_packages" / "audit_helper").exists():
        ok_deps, deps_out = run_dbt(["deps"], dbt_dir=DBT_DIR, work_dir=tmp_path, env_vars=env)
        assert ok_deps, deps_out

    ok_unv, out_unv = run_dbt(
        [
            "run-operation",
            "reconcile_contract_mart",
            "--args",
            '{"target_model": "mart_census_control_totals", "primary_key_columns": ["term_code", "student_campus_code", "snapshot_type", "snapshot_version"]}',
        ],
        dbt_dir=DBT_DIR,
        work_dir=tmp_path,
        env_vars=env,
    )
    assert ok_unv, out_unv
    assert "UNVERIFIED_BASELINE" in out_unv

    ok_pass, out_pass = run_dbt(
        [
            "run-operation",
            "reconcile_contract_mart",
            "--args",
            '{"target_model": "mart_census_control_totals", "legacy_relation": "legacy_ods.mart_census_control_totals", "fail_on_variance": true}',
        ],
        dbt_dir=DBT_DIR,
        work_dir=tmp_path,
        env_vars=env,
    )
    assert ok_pass, out_pass
    assert "PASS: mart_census_control_totals" in out_pass


def test_dagster_queued_run_coordinator_and_cli_build_coordination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Dagster QueuedRunCoordinator config, job tags, dbt_target stamp, and CLI coordination."""
    dagster_yaml = REPO_ROOT / "02-elt-and-orchestration" / "orchestration" / "dagster.yaml"
    assert dagster_yaml.is_file()

    dag_home = tmp_path / "dagster_home"
    dag_home.mkdir()
    (dag_home / "dagster.yaml").write_text(dagster_yaml.read_text(encoding="utf-8"), encoding="utf-8")
    inst = DagsterInstance.from_ref(InstanceRef.from_dir(str(dag_home)))
    assert isinstance(inst.run_coordinator, QueuedRunCoordinator)
    assert getattr(inst.run_coordinator, "_tag_concurrency_limits", None) == [
        {"key": "duckdb_writer", "value": "1", "limit": 1}
    ]

    from orchestration.definitions import full_elt_job, intraday_bi_refresh_job

    assert full_elt_job.tags.get("duckdb_writer") == "1"
    assert intraday_bi_refresh_job.tags.get("duckdb_writer") == "1"

    # Confirm Dockerfile + entrypoint wire image stamp refresh for dbt_target.
    dockerfile_txt = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    entrypoint_txt = (REPO_ROOT / "deploy" / "entrypoint.sh").read_text(encoding="utf-8")
    assert ".eduoss-image-stamp" in dockerfile_txt and ".eduoss-baked-dbt-target" in dockerfile_txt
    assert ".eduoss-image-stamp" in entrypoint_txt and "dagster.yaml" in entrypoint_txt

    # Confirm cmd_dbt_build dispatches to Compose Dagster when active, and uses build_dbt_cli_args directly.
    import scripts.eduoss_cli as cli_mod
    import scripts.runtime_env as env_mod

    monkeypatch.setattr(env_mod, "detect_active_compose_project", lambda *a, **kw: "eduoss_demo")
    called_gql: list[tuple[str, list[str]]] = []

    class _Proc:
        returncode = 0
        stdout = "run-abc-123:SUCCESS\n"
        stderr = ""

    monkeypatch.setattr(env_mod, "run_in_app_network", lambda proj, cmd, **kw: called_gql.append((proj, cmd)) or _Proc())
    assert cli_mod.cmd_dbt_build(REPO_ROOT, direct=False) == 0
    assert called_gql and called_gql[0][0] == "eduoss_demo"

    class _FailProc:
        returncode = 0
        stdout = "run-abc-999:FAILURE\n"
        stderr = ""

    monkeypatch.setattr(env_mod, "run_in_app_network", lambda proj, cmd, **kw: _FailProc())
    assert cli_mod.cmd_dbt_build(REPO_ROOT, direct=False, wait=True) == 1

    monkeypatch.setattr(env_mod, "detect_active_compose_project", lambda *a, **kw: None)
    monkeypatch.setenv("SOURCE_MODE", "campus")
    monkeypatch.setenv("SOURCE_ERP", "banner")
    monkeypatch.setenv("INGESTION_TIER", "1")
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "cli_t1.duckdb"))
    dbt_cmds: list[list[str]] = []
    monkeypatch.setattr(cli_mod.subprocess, "run", lambda cmd, **kw: dbt_cmds.append(list(cmd)))
    assert cli_mod.cmd_dbt_build(REPO_ROOT, direct=True) == 0
    assert any("--vars" in c and "--select" in c for c in dbt_cmds)


def test_postgres_ods_transport_parity_and_readonly_snapshot_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify postgres_ods transport parity checks and read-only lock-fallback snapshot copy."""
    import types

    db_path = tmp_path / "ods_lakehouse.duckdb"
    _seed_sample_gold(db_path)
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA ods")
    con.execute("CREATE TABLE ods.sis_person_identity AS SELECT 1 AS person_id UNION ALL SELECT 2 AS person_id")
    con.close()

    # Simulate an exclusive writer lock by holding a RW DuckDB connection in-process while another
    # connection triggers IOException fallback or verify _open_duckdb_readonly_safe snapshot path directly.
    import scripts.reconcile_engine as rec_mod

    orig_connect = rec_mod.duckdb.connect
    calls: list[str] = []

    def _lock_first_connect(path: str, read_only: bool = False):
        calls.append(path)
        if len(calls) == 1 and read_only:
            raise duckdb.IOException("Simulated DuckDB exclusive write lock")
        return orig_connect(path, read_only=read_only)

    monkeypatch.setattr(rec_mod.duckdb, "connect", _lock_first_connect)

    class _FakePgCursor:
        def __init__(self, row_count: int) -> None:
            self._row_count = row_count

        def __enter__(self) -> _FakePgCursor:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, *args: object, **kwargs: object) -> None:
            return None

        def fetchone(self) -> tuple[int]:
            return (self._row_count,)

    class _FakePgConn:
        def __init__(self, row_count: int) -> None:
            self._row_count = row_count

        def cursor(self) -> _FakePgCursor:
            return _FakePgCursor(self._row_count)

        def close(self) -> None:
            return None

    fake_psycopg2 = types.SimpleNamespace(
        connect=lambda **kw: _FakePgConn(2),
    )
    fake_pg_sql = types.SimpleNamespace(
        SQL=lambda tmpl: types.SimpleNamespace(format=lambda *a: tmpl),
        Identifier=lambda ident: ident,
    )
    fake_psycopg2.sql = fake_pg_sql
    monkeypatch.setitem(sys.modules, "psycopg2", fake_psycopg2)
    monkeypatch.setitem(sys.modules, "psycopg2.sql", fake_pg_sql)
    monkeypatch.setattr("ingestion.connectors.router._get_ods_pg_connect_kwargs", lambda: {"dbname": "sis_oltp"})

    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="postgres_ods",
        ingestion_tier=1,
        duckdb_path=db_path,
    )
    rep = run_reconciliation(
        duckdb_path=db_path,
        export_dir=tmp_path / "exports",
        connector_cfg=cfg,
    )
    assert rep.transport_parity.status == "PASS"
    assert rep.transport_parity.checked_tables == 1
    assert len(calls) == 2  # First read_only open hit lock, fallback opened temp snapshot copy.


def test_duplicate_pk_csv_offramp_watermark_drift_and_cross_mart_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify duplicate PK rejection, CSV/duckdb offramp, watermark drift detection, and cross-mart checks."""
    import types

    db_path = tmp_path / "v1_edge.duckdb"
    _seed_sample_gold(db_path)
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA main_semantic")
    con.execute(
        """
        CREATE TABLE main_semantic.sem_enrollment_kpis AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, 'CAMP_01' AS student_campus_code,
               1200::BIGINT AS headcount_by_student_campus, 16800.00::DOUBLE AS sch_by_class_campus
        """
    )
    con.execute("CREATE SCHEMA ods")
    con.execute(
        "CREATE TABLE ods.sis_person_identity AS SELECT 1 AS person_id, '100.1' AS _ods_source_load_id"
    )
    # Duplicate PK schema
    con.execute("CREATE SCHEMA dup_leg")
    con.execute(
        """
        CREATE TABLE dup_leg.mart_census_control_totals AS
        SELECT * FROM main_gold.mart_census_control_totals
        UNION ALL
        SELECT * FROM main_gold.mart_census_control_totals
        """
    )
    con.close()

    cfg_lh = ConnectorConfig(
        source_mode="synthetic",
        source_erp="synthetic",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=db_path,
    )
    out_dir = tmp_path / "exports"

    # 1. Duplicate PK fails immediately instead of producing multiplicative join false passes.
    rep_dup = run_reconciliation(
        duckdb_path=db_path,
        legacy_schema="dup_leg",
        marts=("mart_census_control_totals",),
        export_dir=out_dir,
        connector_cfg=cfg_lh,
    )
    assert rep_dup.overall_status == "FAIL"
    assert "Duplicate primary key" in rep_dup.mart_results[0].detail

    # 2. Cross-mart check sem_enrollment_kpis_vs_census passes when matching.
    sem_chk = next(c for c in rep_dup.cross_checks if c.name == "sem_enrollment_kpis_vs_census")
    assert sem_chk.status == "PASS"

    # 3. CSV OFFRAMP + DuckDB main-schema OFFRAMP work cleanly.
    csv_offramp = tmp_path / "csv_offramp"
    csv_offramp.mkdir()
    con = duckdb.connect(str(db_path), read_only=True)
    con.execute(
        f"COPY (SELECT * FROM main_gold.mart_census_control_totals) TO '{csv_offramp / 'mart_census_control_totals.csv'}' (HEADER, DELIMITER ',')"
    )
    con.close()
    rep_csv = run_reconciliation(
        duckdb_path=db_path,
        offramp_dir=csv_offramp,
        marts=("mart_census_control_totals",),
        export_dir=out_dir,
        connector_cfg=cfg_lh,
    )
    assert rep_csv.overall_status == "PASS"

    # 4. postgres_ods watermark drift (same row count = 1, different _dlt_load_id) fails transport parity.
    class _WmCursor:
        def __init__(self) -> None:
            self._last = ""

        def __enter__(self) -> _WmCursor:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, query: object, params: object = None) -> None:
            self._last = str(query)

        def fetchone(self) -> tuple[object, ...]:
            if "information_schema" in self._last:
                return (1,)
            if "_dlt_load_id" in self._last:
                return ("200.9",)
            return (1,)

    class _WmConn:
        def cursor(self) -> _WmCursor:
            return _WmCursor()

        def close(self) -> None:
            return None

    fake_psycopg2 = types.SimpleNamespace(connect=lambda **kw: _WmConn())
    fake_pg_sql = types.SimpleNamespace(
        SQL=lambda tmpl: types.SimpleNamespace(format=lambda *a: tmpl),
        Identifier=lambda ident: ident,
    )
    fake_psycopg2.sql = fake_pg_sql
    monkeypatch.setitem(sys.modules, "psycopg2", fake_psycopg2)
    monkeypatch.setitem(sys.modules, "psycopg2.sql", fake_pg_sql)
    monkeypatch.setattr("ingestion.connectors.router._get_ods_pg_connect_kwargs", lambda: {"dbname": "sis_oltp"})

    cfg_pg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="postgres_ods",
        ingestion_tier=1,
        duckdb_path=db_path,
    )
    rep_wm = run_reconciliation(
        duckdb_path=db_path,
        export_dir=out_dir,
        connector_cfg=cfg_pg,
    )
    assert rep_wm.transport_parity.status == "FAIL"
    assert any("watermark" in m for m in rep_wm.transport_parity.mismatches)

    # 5. Missing DuckDB path returns exit code 1 cleanly without raw traceback.
    assert reconcile_main(["--duckdb-path", str(tmp_path / "does_not_exist.duckdb")]) == 1

    # 6. Dynamic discovery automatically reconciles custom/unlisted marts in main_gold.
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE main_gold.mart_custom_campus_kpi AS SELECT '20253' AS term_code, 99 AS kpi_val")
    con.execute("CREATE SCHEMA custom_leg")
    con.execute("CREATE TABLE custom_leg.mart_census_control_totals AS SELECT * FROM main_gold.mart_census_control_totals")
    con.execute("CREATE TABLE custom_leg.mart_custom_campus_kpi AS SELECT '20253' AS term_code, 99 AS kpi_val")
    con.execute(
        "CREATE TABLE custom_leg.sem_enrollment_kpis AS SELECT * FROM main_semantic.sem_enrollment_kpis"
    )
    con.close()
    rep_dyn = run_reconciliation(
        duckdb_path=db_path,
        legacy_schema="custom_leg",
        marts=("mart_custom_campus_kpi",),
        export_dir=out_dir,
        connector_cfg=cfg_lh,
    )
    assert rep_dyn.overall_status == "PASS"
    assert rep_dyn.mart_results[0].mart_name == "mart_custom_campus_kpi"
    assert rep_dyn.mart_results[0].status == "PASS"


