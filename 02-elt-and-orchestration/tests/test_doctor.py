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
    (tmp_path / ".env").write_text("EDUOSS_ENV=demo\nSOURCE_MODE=synthetic\n", encoding="utf-8")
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
        env_override={"EDUOSS_ENV": "demo", "SOURCE_MODE": "synthetic"},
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
        env_override={"EDUOSS_ENV": "demo", "SOURCE_MODE": "synthetic"},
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
        om_mod["_validate_om_base_url"]("http://om.university.edu:8585")
    assert om_mod["_validate_om_base_url"]("https://om.university.edu:8585") == "https://om.university.edu:8585/api/v1"

    sync_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/sync_column_governance.py"))

    class _ErrResp:
        ok = False
        status_code = 503

        def raise_for_status(self) -> None:
            raise requests.HTTPError("503 Service Unavailable")

    monkeypatch.setattr(sync_mod["requests"], "get", lambda *_a, **_kw: _ErrResp())
    with _pytest.raises(requests.HTTPError, match="503"):
        sync_mod["_collect_live_openmetadata_tags"]("https://om.university.edu/api/v1", {})


def test_doctor_watch_alert_mode_shadow_tls_jwks_and_disk_saturation(tmp_path: Path) -> None:
    # 1. Caddy internal 12h leaf cert passes; external 2d cert fails; external 10d cert warns
    internal_res = doctor.check_tls_and_jwks_expiry(
        {"EDUOSS_ENV": "demo", "EDUOSS_TLS_MODE": "internal"},
        tls_inspector=lambda _u: (0.5, "CN=localhost"),
    )
    assert internal_res[0].status == doctor.STATUS_PASS

    ext_fail = doctor.check_tls_and_jwks_expiry(
        {"EDUOSS_ENV": "production", "EDUOSS_SECURITY_PROFILE": "standup", "EDUOSS_TLS_MODE": "acme", "OIDC_ISSUER_URL": "https://idp.university.edu"},
        tls_inspector=lambda _u: (2.0, "CN=data.university.edu"),
        jwks_inspector=lambda _i, _v: (True, 2, "https://idp.university.edu/keys"),
    )
    by_name = {c.name: c for c in ext_fail}
    assert by_name["tls_cert_expiry"].status == doctor.STATUS_FAIL
    assert by_name["oidc_jwks"].status == doctor.STATUS_PASS

    ext_warn = doctor.check_tls_and_jwks_expiry(
        {"EDUOSS_ENV": "production", "EDUOSS_SECURITY_PROFILE": "standup", "EDUOSS_TLS_MODE": "acme"},
        tls_inspector=lambda _u: (10.0, "CN=data.university.edu"),
    )
    assert ext_warn[0].status == doctor.STATUS_WARN

    # 2. Disk saturation thresholds & WAL PITR archive enforcement
    sat_fail = doctor.check_wal_and_disk_saturation(
        tmp_path,
        {"EDUOSS_ENV": "production", "EDUOSS_SECURITY_PROFILE": "standup", "EDUOSS_ENABLE_PITR": "true"},
        disk_usage_fn=lambda _p: (1000, 960, 40),
    )
    sat_map = {c.name: c for c in sat_fail}
    assert sat_map["disk_saturation"].status == doctor.STATUS_FAIL
    assert sat_map["wal_archive"].status == doctor.STATUS_FAIL

    # 3. ALERT_MODE=shadow records alert event locally without paging external webhook; ALERT_MODE=live posts
    sample_fail_report: doctor.DoctorReport = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "eduoss_env": "production",
        "source_mode": "campus",
        "alert_mode": "shadow",
        "summary": {"pass": 1, "warn": 0, "fail": 1, "passed": False},
        "checks": [{"category": "host_env", "name": "disk_saturation", "status": "FAIL", "detail": "96% used", "remediation": ""}],
    }
    posted_urls: list[str] = []
    alert_log = tmp_path / "doctor_alerts.jsonl"
    ev_shadow = doctor.emit_doctor_alert(
        sample_fail_report,
        {"ALERT_MODE": "shadow", "DOCTOR_NOTIFICATION_URL": "https://hooks.university.edu/alert"},
        alert_log_path=alert_log,
        http_poster=lambda u, _p: (posted_urls.append(u), 200)[1],
    )
    assert ev_shadow["delivered"] is False and not posted_urls
    ev_live = doctor.emit_doctor_alert(
        sample_fail_report,
        {"ALERT_MODE": "live", "DOCTOR_NOTIFICATION_URL": "https://hooks.university.edu/alert"},
        alert_log_path=alert_log,
        http_poster=lambda u, _p: (posted_urls.append(u), 200)[1],
    )
    assert ev_live["delivered"] is True and posted_urls == ["https://hooks.university.edu/alert"]

    # 4. --watch executes exact bounded soak iterations cleanly
    cycles: list[int] = []

    def _fake_runner() -> doctor.DoctorReport:
        cycles.append(1)
        return {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "eduoss_env": "demo",
            "source_mode": "synthetic",
            "alert_mode": "shadow",
            "summary": {"pass": 1, "warn": 0, "fail": 0, "passed": True},
            "checks": [],
        }

    rc = doctor.run_doctor_watch(interval_s=0.1, iterations=2, runner_fn=_fake_runner, sleep_fn=lambda _s: None)
    assert rc == 0 and len(cycles) == 2


