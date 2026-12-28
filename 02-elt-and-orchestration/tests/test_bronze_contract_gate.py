"""Tests for canonical Bronze entity contracts, typed tier shims, probe, and scaffolder."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import pytest
from dagster import build_asset_context

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_ROOT / "university_analytics"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(ELT_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dbt_test_utils import run_dbt
from ingestion.bronze_contract_gate import (
    _extract_source_columns_from_sql,
    probe_upstream_sources,
    scaffold_adapter_files,
    validate_bronze_schema_contract,
)
from ingestion.connectors import ConnectorConfig, build_dbt_cli_args, route_bronze_ingestion
from ingestion.contract_registry import (
    load_canonical_entities,
    sync_or_check_dbt_macro,
    to_pyarrow_schema,
)
from test_sql_sis_connectors import _seed_banner_sqlite


def test_canonical_entities_registry_and_macro_parity() -> None:
    """Verify canonical_entities.yaml schema, DuckDB casts, PyArrow conversion, and macro parity."""
    reg = load_canonical_entities()
    t1 = reg.entities_for_tier(1, schema_name="raw_sis")
    t2 = reg.entities_for_tier(2, schema_name="raw_sis")
    t3 = reg.entities_for_tier(3, schema_name="raw_sis")
    assert len(t1) > 0
    assert set(t1) < set(t2) < set(t3)
    assert reg.get_entity("crm_prospects_apps") is not None
    assert reg.get_entity("historical_student_term_snapshots") is not None

    # Generated dbt empty-relation macro must stay in sync with contracts/canonical_entities.yaml.
    assert sync_or_check_dbt_macro(check_only=True) is True

    # Every canonical SQL type must cast cleanly inside DuckDB, and PyArrow conversion must succeed.
    con = duckdb.connect(":memory:")
    try:
        for name, spec in reg.entities.items():
            pa_schema = to_pyarrow_schema(name, registry=reg)
            assert len(pa_schema) == len(spec.columns)
            for col in spec.columns:
                con.execute(f"SELECT CAST(NULL AS {col.sql_type}) AS {col.name}")
    finally:
        con.close()


def test_sql_parse_warning_surfaced_and_external_source_extracted() -> None:
    """Verify AST ParseError logs warnings instead of silent failure and parses external_source()."""
    refs = _extract_source_columns_from_sql(
        "select guid, sis_person_id from {{ external_source('crm_prospects_apps') }}"
    )
    assert ("raw_external", "crm_prospects_apps") in refs
    assert refs[("raw_external", "crm_prospects_apps")] == {"guid", "sis_person_id"}

    warns: list[str] = []
    bad_refs = _extract_source_columns_from_sql(
        "select (unclosed from {{ source('raw_sis', 'sis_person_identity') }}",
        model_label="broken_model.sql",
        warnings=warns,
    )
    assert ("raw_sis", "sis_person_identity") in bad_refs
    assert len(warns) == 1
    assert "broken_model.sql" in warns[0]


def test_tier1_campus_dbt_run_succeeds_without_tier3_external_or_housing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Tier 1 Banner build succeeds with no raw_external.crm_prospects_apps or ref_residence_halls."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    banner_sqlite = tmp_path / "banner_t1.sqlite"
    banner_duckdb = tmp_path / "banner_t1.duckdb"
    _seed_banner_sqlite(banner_sqlite)

    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{banner_sqlite}")
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=banner_duckdb,
    )
    route_bronze_ingestion(cfg)

    report = validate_bronze_schema_contract(cfg, fail_on_error=True)
    assert report.passed is True

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: tier1_test
  outputs:
    tier1_test:
      type: duckdb
      path: "{banner_duckdb}"
      threads: 2
""",
        encoding="utf-8",
    )

    dbt_vars = json.dumps(
        {"source_mode": "campus", "source_erp": "banner", "ingestion_target": "lakehouse", "ingestion_tier": 1}
    )
    ok_seed, seed_out = run_dbt(
        ["seed", "--profiles-dir", str(profiles_dir), "--vars", dbt_vars],
        dbt_dir=DBT_DIR,
        work_dir=tmp_path,
    )
    assert ok_seed, seed_out

    # Ensure build_dbt_cli_args tier-1 selectors (+mart_census_control_totals -> int_student_identity_resolved)
    # and even +mart_ipeds_ic_institutional (which uses sis_source('ref_residence_halls')) run cleanly.
    cli_args = build_dbt_cli_args(cfg)
    assert cli_args[0] == "build"
    ok_run, run_out = run_dbt(
        [
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "+mart_census_control_totals",
            "+mart_ipeds_ic_institutional",
            "--vars",
            dbt_vars,
        ],
        dbt_dir=DBT_DIR,
        work_dir=tmp_path,
    )
    assert ok_run, f"Tier-1 campus dbt run failed:\n{run_out}"

    con = duckdb.connect(str(banner_duckdb), read_only=True)
    try:
        cnt = con.execute("SELECT COUNT(*) FROM main_silver.int_student_identity_resolved;").fetchone()
        assert cnt is not None and cnt[0] == 2
        ic_cnt = con.execute("SELECT COUNT(*) FROM main_gold.mart_ipeds_ic_institutional;").fetchone()
        assert ic_cnt is not None and ic_cnt[0] >= 1
    finally:
        con.close()


def test_probe_upstream_sources_and_scaffold_adapter(tmp_path: Path) -> None:
    """Verify read-only upstream probing (CSV & SQLite) and starter adapter scaffolding."""
    # 1. CSV probe detects present vs missing tables/columns cleanly.
    csv_dir = tmp_path / "csv_drop"
    csv_dir.mkdir()
    (csv_dir / "terms.csv").write_text("term_code,term_season_code,academic_year\n20253,FA,2025\n", encoding="utf-8")

    csv_cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="csv",
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=tmp_path / "unused.duckdb",
    )
    csv_probe = probe_upstream_sources(csv_cfg, csv_dir=csv_dir)
    assert csv_probe.probe_backend == "csv"
    assert csv_probe.passed is False
    terms_probe = next((t for t in csv_probe.tables if t.source_name == "terms"), None)
    assert terms_probe is not None and terms_probe.status == "MISSING_COLUMNS"
    assert "term_code" in terms_probe.present_columns
    assert "term_seq" in terms_probe.missing_columns
    assert any(t.status == "MISSING_TABLE" for t in csv_probe.tables)

    # 2. SQL probe via SQLite reflects Banner tables cleanly.
    banner_sqlite = tmp_path / "probe_banner.sqlite"
    _seed_banner_sqlite(banner_sqlite)
    sql_cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=tmp_path / "unused2.duckdb",
    )
    sql_probe = probe_upstream_sources(sql_cfg, sql_uri=f"sqlite:///{banner_sqlite}")
    assert sql_probe.probe_backend == "sql"
    assert sql_probe.coverage_pct > 90.0

    # 3. Adapter scaffolder emits SQLFluff-clean views, sources.yml, and crosswalk CSV skeletons.
    from ingestion.contract_registry import load_canonical_entities

    expected_t1_views = len(load_canonical_entities().entities_for_tier(1, schema_name="raw_sis"))
    out_root, written = scaffold_adapter_files("workday_custom", out_dir=tmp_path / "scaffold", ingestion_tier=1)
    assert (out_root / "models" / "raw_workday_custom_adapter" / "sources.yml").is_file()
    assert (out_root / "models" / "raw_workday_custom_adapter" / "workday_custom__sis_person_identity.sql").is_file()
    assert (out_root / "seeds" / "seed_campuses.csv").is_file()
    # 1 sources.yml + 4 crosswalk seed CSVs + 1 adapter SQL view per Tier-1 entity.
    assert len(written) == expected_t1_views + 5


def test_all_adapters_and_staging_models_parse_with_nonempty_contracts(tmp_path: Path) -> None:
    """Verify every staging and ERP adapter SQL model parses cleanly with non-empty column contracts."""
    from ingestion.bronze_contract_gate import _collect_expected_contracts

    for mode, erp in (
        ("synthetic", "synthetic"),
        ("campus", "banner"),
        ("campus", "peoplesoft"),
        ("campus", "jenzabar"),
        ("campus", "csv"),
    ):
        warns: list[str] = []
        cfg = ConnectorConfig(
            source_mode=mode,
            source_erp=erp,
            ingestion_target="lakehouse",
            ingestion_tier=3,
            duckdb_path=tmp_path / f"{erp}.duckdb",
        )
        contracts, _ = _collect_expected_contracts(cfg, warnings=warns)
        assert not warns, f"AST parse warnings for {mode}/{erp}: {warns}"
        assert len(contracts) > 0
        empty_cols = [tbl for tbl, (_, cols) in contracts.items() if not cols]
        assert not empty_cols, f"Zero columns extracted for {mode}/{erp}: {empty_cols}"


def test_dagster_gold_ml_and_statutory_assets_skip_missing_higher_tier_marts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Dagster Gold/ML/statutory export assets skip cleanly when only Tier-1 marts exist."""
    from orchestration.definitions import (
        gold_marts_to_minio_parquet,
        ml_gateway_dfw_scoring,
        phase6_statutory_and_sem_exports,
    )

    duckdb_file = tmp_path / "tier1_dagster.duckdb"
    con = duckdb.connect(str(duckdb_file))
    con.execute("CREATE SCHEMA main_gold")
    con.execute("CREATE TABLE main_gold.dim_academic_calendar AS SELECT '20253' AS term_code")
    con.close()

    class FakeMinio:
        def __init__(self) -> None:
            self.objects: list[str] = []

        def bucket_exists(self, bucket: str) -> bool:
            return True

        def make_bucket(self, bucket: str) -> None:
            return None

        def put_object(self, bucket: str, name: str, data: object, **kwargs: object) -> None:
            self.objects.append(f"{bucket}/{name}")

        def fput_object(self, bucket: str, name: str, file_path: str) -> None:
            self.objects.append(f"{bucket}/{name}")

    fake_minio = FakeMinio()
    monkeypatch.setenv("DUCKDB_PATH", str(duckdb_file))
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    monkeypatch.setattr("runtime_secrets.get_minio_client", lambda *a, **kw: fake_minio)
    monkeypatch.setattr("orchestration.metadata_drift_profiler.main", lambda: tmp_path / "drift.json")
    (tmp_path / "drift.json").write_text("{}", encoding="utf-8")

    ctx = build_asset_context()
    assert gold_marts_to_minio_parquet(ctx) == "gold_exported"
    assert ml_gateway_dfw_scoring(ctx) == "ml_skipped:missing_tier2_mart"
    assert phase6_statutory_and_sem_exports(ctx) == "phase6_archived:0"
    assert fake_minio.objects == [
        "lakehouse-gold/marts/dim_academic_calendar.parquet",
        "lakehouse-gold/compliance/drift.json",
    ]
