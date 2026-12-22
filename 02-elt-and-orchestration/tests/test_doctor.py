r"""Offline & live-compatible tests for read-only `make doctor` diagnostic (#92 / M0.2.5-06)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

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
    (tmp_path / "data" / "bi").mkdir(parents=True)
    bi_db = tmp_path / "data" / "bi" / "university_lakehouse_bi.duckdb"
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
    audit_dir = tmp_path / "data" / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    (audit_dir / "ai_query_audit.jsonl").write_text(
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
    (data_dir / "bi").mkdir(parents=True)
    (data_dir / ".synthetic_initialized").write_text("{}", encoding="utf-8")
    bi_db = data_dir / "bi" / "university_lakehouse_bi.duckdb"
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


def test_doctor_fails_when_bootstrap_superset_allowlist_cannot_load(tmp_path: Path) -> None:
    """Verify #220 doctor never reports PASS on bi_duckdb_isolation when bootstrap_superset.py breaks."""
    (tmp_path / ".env").write_text("EDUOSS_ENV=production\nSOURCE_MODE=campus\nSOURCE_ERP=banner\n", encoding="utf-8")
    (tmp_path / "data" / "bi").mkdir(parents=True)
    _make_clean_bi_duckdb(tmp_path / "data" / "bi" / "university_lakehouse_bi.duckdb")
    bs_dir = tmp_path / "04-bi-and-analytics" / "superset"
    bs_dir.mkdir(parents=True)
    (bs_dir / "bootstrap_superset.py").write_text("def broken(:\n", encoding="utf-8")

    report = doctor.run_doctor(
        repo_root=tmp_path,
        env_override={"EDUOSS_ENV": "production", "SOURCE_MODE": "campus", "SOURCE_ERP": "banner"},
        cmd_runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="Docker Compose version v2.29.0\n", stderr=""),
        pg_inspector=lambda _e: ([("ir_analyst_user", False, False)], 4),
        bronze_validator=lambda: type("R", (), {"passed": True, "checked_tables": 1})(),
        http_getter=lambda _u, _v: 200,
        backup_inspector=lambda _e: (True, True, datetime.now(UTC) - timedelta(hours=3)),
    )
    iso_checks = [c for c in report["checks"] if c["name"] == "bi_duckdb_isolation"]
    assert len(iso_checks) == 1
    assert iso_checks[0]["status"] == "FAIL"


def test_audit_drift_profiler_quoting_nan_and_sync_partial_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify #220 drift profiler identifier quoting + NaN guard, OpenMetadata URL TLS check, and partial HTTP raise."""
    import runpy

    import requests

    db_path = tmp_path / "drift.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA main_gold")
    con.execute('CREATE TABLE main_gold.mart_sample ("term_code" VARCHAR, "weird col" DOUBLE)')
    con.executemany(
        'INSERT INTO main_gold.mart_sample VALUES (?, ?)',
        [
            ("20241", 10.0),
            ("20242", 10.2),
            ("20243", float("nan")),
            ("20251", 10.0),
            ("20252", float("inf")),
            ("20253", 10.1),
        ],
    )
    con.close()

    dp_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration/orchestration/metadata_drift_profiler.py"))
    assert dp_mod["_modified_z_score"](float("nan"), [10.0, 10.1, 10.2]) is None
    assert dp_mod["_modified_z_score"](10.1, [10.0, float("nan"), 10.1, float("inf"), 10.2]) == 0.0
    res = dp_mod["profile_gold_and_semantic_drift"](duckdb_path=db_path)
    assert res["tables_profiled"] == 1
    assert res["anomaly_count"] == 0

    om_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    import pytest as _pytest

    with _pytest.raises(ValueError, match="plaintext HTTP"):
        om_mod["_validate_om_base_url"]("http://om.campus.edu:8585")
    assert om_mod["_validate_om_base_url"]("https://om.campus.edu:8585") == "https://om.campus.edu:8585/api/v1"

    sync_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/sync_column_governance.py"))

    class _ErrResp:
        ok = False
        status_code = 503

        def raise_for_status(self) -> None:
            raise requests.HTTPError("503 Service Unavailable")

    monkeypatch.setattr(sync_mod["requests"], "get", lambda *_a, **_kw: _ErrResp())
    with _pytest.raises(requests.HTTPError, match="503"):
        sync_mod["_collect_live_openmetadata_tags"]("https://om.campus.edu/api/v1", {})

