"""Tests for dbt-labs/audit_helper parallel-run shadow reconciliation (#15 / M0.2.5-01)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import duckdb
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DBT_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DBT_BIN = Path(os.sys.executable).with_name("dbt")


def test_audit_helper_package_and_analyses_present() -> None:
    pkgs = yaml.safe_load((DBT_DIR / "packages.yml").read_text(encoding="utf-8"))
    assert any(p.get("package") == "dbt-labs/audit_helper" for p in pkgs.get("packages", []))

    for name in (
        "reconcile_census_control_totals.sql",
        "reconcile_ipeds_retention.sql",
        "reconcile_net_tuition_aid.sql",
    ):
        sql_path = DBT_DIR / "analyses" / name
        assert sql_path.exists(), f"Missing shadow reconciliation analysis {sql_path}"
        assert "audit_helper." in sql_path.read_text(encoding="utf-8")


def test_compare_census_totals_detects_zero_and_nonzero_variance(tmp_path: Path) -> None:
    db_path = tmp_path / "shadow_test.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA main_gold")
    con.execute("CREATE SCHEMA legacy_ods")
    con.execute(
        """
        CREATE TABLE main_gold.mart_census_control_totals AS
        SELECT '20253' AS term_code, 'census' AS snapshot_type, 1 AS snapshot_version,
               TRUE AS is_official_filing, FALSE AS is_restated, 'inv-1' AS invocation_id,
               'CAMP_01' AS student_campus_code, 1200::BIGINT AS unduplicated_headcount,
               16800.00::DECIMAL(18,2) AS total_attempted_credits, 410::BIGINT AS pell_career_records
        UNION ALL
        SELECT '20253', 'census', 1, TRUE, FALSE, 'inv-1', 'CAMP_02', 300::BIGINT, 4100.00::DECIMAL(18,2), 95::BIGINT
        """
    )
    # Matching legacy snapshot (ignoring invocation_id)
    con.execute(
        """
        CREATE TABLE legacy_ods.mart_census_ok AS
        SELECT term_code, snapshot_type, snapshot_version, is_official_filing, is_restated,
               'legacy-inv' AS invocation_id, student_campus_code, unduplicated_headcount,
               total_attempted_credits, pell_career_records
        FROM main_gold.mart_census_control_totals
        """
    )
    # Drifted legacy snapshot (1 headcount mismatch on CAMP_02)
    con.execute(
        """
        CREATE TABLE legacy_ods.mart_census_drift AS
        SELECT term_code, snapshot_type, snapshot_version, is_official_filing, is_restated,
               'legacy-inv' AS invocation_id, student_campus_code,
               CASE WHEN student_campus_code = 'CAMP_02' THEN 299::BIGINT ELSE unduplicated_headcount END AS unduplicated_headcount,
               total_attempted_credits, pell_career_records
        FROM main_gold.mart_census_control_totals
        """
    )
    con.close()

    env = {**os.environ, "DUCKDB_PATH": str(db_path)}
    # Verify dbt_packages/audit_helper is available
    if not (DBT_DIR / "dbt_packages" / "audit_helper").exists():
        subprocess.run([str(DBT_BIN), "deps"], cwd=DBT_DIR, env=env, check=True)

    # 1. Exact match passes with zero variance
    ok_res = subprocess.run(
        [
            str(DBT_BIN),
            "run-operation",
            "compare_census_totals",
            "--args",
            '{"legacy_relation": "legacy_ods.mart_census_ok", "fail_on_variance": true}',
        ],
        cwd=DBT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_res.returncode == 0, ok_res.stdout + ok_res.stderr
    assert "PASS: Zero row or column variance" in ok_res.stdout

    # 2. Variance detected cleanly in report mode & fails hard when fail_on_variance=true
    warn_res = subprocess.run(
        [
            str(DBT_BIN),
            "run-operation",
            "compare_census_totals",
            "--args",
            '{"legacy_relation": "legacy_ods.mart_census_drift", "fail_on_variance": false}',
        ],
        cwd=DBT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert warn_res.returncode == 0, warn_res.stdout + warn_res.stderr
    assert "VARIANCE DETECTED" in warn_res.stdout
    assert "col=UNDUPLICATED_HEADCOUNT" in warn_res.stdout and "conflicting=1" in warn_res.stdout

    fail_res = subprocess.run(
        [
            str(DBT_BIN),
            "run-operation",
            "compare_census_totals",
            "--args",
            '{"legacy_relation": "legacy_ods.mart_census_drift", "fail_on_variance": true}',
        ],
        cwd=DBT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_res.returncode != 0
    assert "Shadow reconciliation failed" in (fail_res.stdout + fail_res.stderr)
