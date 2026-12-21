r"""Offline & live-compatible tests for read-only `make doctor` diagnostic (#92 / M0.2.5-06)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import doctor


def _make_clean_bi_duckdb(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA main_semantic")
    con.execute("CREATE SCHEMA main_gold")
    con.execute("CREATE TABLE main_semantic.sem_enrollment_kpis AS SELECT 1 AS ok")
    con.execute("CREATE TABLE main_gold.mart_census_control_totals AS SELECT 1 AS ok")
    con.close()


def test_doctor_passes_cleanly_and_makes_zero_mutations(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("EDUOSS_ENV=dev\nSOURCE_MODE=synthetic\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    bi_db = tmp_path / "data" / "university_lakehouse_bi.duckdb"
    _make_clean_bi_duckdb(bi_db)

    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir()
    (deploy_dir / "docker-compose.prod.yml").write_text(
        "services:\n  caddy:\n    ports: ['80:80', '443:443']\n  eduai:\n    image: x\n",
        encoding="utf-8",
    )

    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))

    report = doctor.run_doctor(
        repo_root=tmp_path,
        env_override={"EDUOSS_ENV": "dev", "SOURCE_MODE": "synthetic"},
        cmd_runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="Docker Compose version v2.29.0\n", stderr=""),
        pg_inspector=lambda _e: ([("ir_analyst_user", False, False), ("dean_eng_user", False, False)], 4),
        http_getter=lambda _u, _v: 200,
        backup_inspector=lambda _e: (True, True, datetime.now(UTC) - timedelta(hours=3)),
    )
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))

    assert before == after, "make doctor must remain strictly read-only"
    assert report["summary"]["passed"] is True
    assert report["summary"]["fail"] == 0
    assert report["summary"]["warn"] == 0
    assert any(c["name"] == "eduai_audit_chain" and c["status"] == "PASS" for c in report["checks"])

    # Verify eduai_audit_chain detects tampered audit log even when Postgres is healthy
    exports_dir = tmp_path / "data" / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    (exports_dir / "ai_query_audit.jsonl").write_text(
        json.dumps({"role": "provost_user", "prev_sha256": "GENESIS", "entry_sha256": "tampered"}) + "\n",
        encoding="utf-8",
    )
    tampered_report = doctor.run_doctor(
        repo_root=tmp_path,
        env_override={"EDUOSS_ENV": "dev", "SOURCE_MODE": "synthetic"},
        cmd_runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="Docker Compose version v2.29.0\n", stderr=""),
        pg_inspector=lambda _e: ([("ir_analyst_user", False, False)], 4),
        http_getter=lambda _u, _v: 200,
        backup_inspector=lambda _e: (True, True, datetime.now(UTC) - timedelta(hours=3)),
    )
    assert any(c["name"] == "eduai_audit_chain" and c["status"] == "FAIL" for c in tampered_report["checks"])


def test_doctor_fails_on_bi_leak_bypassrls_and_synthetic_campus_mix(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("EDUOSS_ENV=production\nSOURCE_MODE=campus\nSOURCE_ERP=banner\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / ".synthetic_initialized").write_text("{}", encoding="utf-8")
    bi_db = data_dir / "university_lakehouse_bi.duckdb"
    con = duckdb.connect(str(bi_db))
    con.execute("CREATE SCHEMA main_gold")
    con.execute("CREATE TABLE main_gold.mart_acts_cohort_extract AS SELECT 1 AS ssn")
    con.close()

    report = doctor.run_doctor(
        repo_root=tmp_path,
        env_override={"EDUOSS_ENV": "production", "SOURCE_MODE": "campus", "SOURCE_ERP": "banner"},
        cmd_runner=lambda cmd: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="down"),
        pg_inspector=lambda _e: ([("ir_analyst_user", False, True)], 0),
        bronze_validator=lambda: type("R", (), {"passed": False, "checked_tables": 0})(),
        http_getter=lambda _u, _v: None,
        backup_inspector=lambda _e: (False, False, None),
    )

    assert report["summary"]["passed"] is False
    failed_names = {c["name"] for c in report["checks"] if c["status"] == "FAIL"}
    assert {
        "docker_compose",
        "env_preflight",
        "campus_synthetic_hygiene",
        "bi_duckdb_isolation",
        "bronze_schema_contract",
        "postgres_rls_and_roles",
        "caddy_ingress",
        "backup_readiness",
    }.issubset(failed_names)


def test_doctor_cli_json_against_live_workspace() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "doctor.py"), "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.stdout, f"doctor --json produced empty stdout; stderr={proc.stderr}"
    payload = json.loads(proc.stdout)
    assert "summary" in payload and "checks" in payload
    assert isinstance(payload["checks"], list) and len(payload["checks"]) >= 8
