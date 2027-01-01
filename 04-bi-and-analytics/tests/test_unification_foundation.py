"""Behavioral & architectural invariants for shared SQLite, HTTP, DuckDB, and typing primitives."""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path
from typing import cast

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.core.clients import (
    EgressBlockedError,
    create_http_session,
    open_duckdb,
    resolve_analytics_duckdb_path,
    resolve_ca_bundle,
)
from eduoss.core.sqlite import (
    CheckpointMode,
    SynchronousMode,
    backup_sqlite_online,
    checkpoint_sqlite,
    open_sqlite,
    registered_sqlite_stores,
)

_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore")


def test_sqlite_store_wal_readonly_checkpoint_and_atomic_online_backup(tmp_path: Path) -> None:
    """Verify uniform WAL pragmas, `:ro` mount safety, registry discovery, and atomic backup."""
    db_path = tmp_path / "console_state.db"
    con = open_sqlite(db_path, store_name="test_unification_store")
    try:
        mode = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        fk = int(con.execute("PRAGMA foreign_keys").fetchone()[0])
        busy = int(con.execute("PRAGMA busy_timeout").fetchone()[0])
        assert mode == "wal"
        assert fk == 1
        assert busy == 5000

        con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
        con.execute("INSERT INTO items (id, label) VALUES (1, 'alpha')")
        con.commit()
    finally:
        con.close()

    assert registered_sqlite_stores().get("test_unification_store") == db_path.resolve()

    # Read-only mode must work cleanly without mutating the store and reject writes.
    ro_con = open_sqlite(db_path, read_only=True)
    try:
        row = ro_con.execute("SELECT label FROM items WHERE id = 1").fetchone()
        assert row is not None and row["label"] == "alpha"
        with pytest.raises(sqlite3.OperationalError):
            ro_con.execute("INSERT INTO items (id, label) VALUES (2, 'blocked')")
    finally:
        ro_con.close()

    busy_frames, _log_frames, _ckpt_frames = checkpoint_sqlite(db_path, mode="TRUNCATE")
    assert busy_frames == 0

    backup_path = tmp_path / "backups" / "console_state.bak.db"
    written = backup_sqlite_online(db_path, backup_path)
    assert written == backup_path and backup_path.is_file()
    bak_con = open_sqlite(backup_path, read_only=True)
    try:
        row = bak_con.execute("SELECT label FROM items WHERE id = 1").fetchone()
        assert row is not None and row["label"] == "alpha"
    finally:
        bak_con.close()


def test_service_clients_http_egress_guard_pki_and_duckdb_readonly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify HTTP egress allowlist guard, campus PKI CA resolution, and DuckDB `:ro` tier access."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/etc/ssl/campus-ca.pem")
    assert resolve_ca_bundle() == "/etc/ssl/campus-ca.pem"
    assert resolve_ca_bundle(False) is False

    session = create_http_session(
        default_timeout=(2.0, 5.0),
        allowed_hosts=("internal.campus.local",),
        headers={"X-EduOSS-Client": "unification-test"},
    )
    assert session.verify == "/etc/ssl/campus-ca.pem"
    assert session.headers["X-EduOSS-Client"] == "unification-test"
    with pytest.raises(EgressBlockedError):
        session.get("https://unauthorized.example.org/data")

    # Verify tier path resolution honors container/K8s env overrides and defaults cleanly.
    env_map = {
        "EDUOSS_BI_DUCKDB_PATH": str(tmp_path / "custom_bi.duckdb"),
        "EDUOSS_ANALYST_DUCKDB_PATH": str(tmp_path / "custom_analyst.duckdb"),
        "EDUOSS_DUCKDB_PATH": str(tmp_path / "custom_wh.duckdb"),
    }
    assert resolve_analytics_duckdb_path("bi", repo_root=tmp_path, env=env_map) == tmp_path / "custom_bi.duckdb"
    assert resolve_analytics_duckdb_path("analyst", repo_root=tmp_path, env=env_map) == tmp_path / "custom_analyst.duckdb"
    assert resolve_analytics_duckdb_path("warehouse", repo_root=tmp_path, env=env_map) == tmp_path / "custom_wh.duckdb"

    # Verify open_duckdb defaults to read_only=True and blocks mutations.
    sample_db = tmp_path / "sample.duckdb"
    w_con = duckdb.connect(str(sample_db))
    w_con.execute("CREATE TABLE metrics (k VARCHAR, v DOUBLE)")
    w_con.execute("INSERT INTO metrics VALUES ('retention', 0.84)")
    w_con.close()

    with open_duckdb(sample_db, memory_limit="256MB") as r_con:
        row = r_con.execute("SELECT v FROM metrics WHERE k = 'retention'").fetchone()
        assert row is not None and abs(float(row[0]) - 0.84) < 1e-9
        with pytest.raises(duckdb.InvalidInputException):
            r_con.execute("INSERT INTO metrics VALUES ('mutated', 0.1)")

    # Reject malformed / injected memory_limit strings at the boundary.
    with pytest.raises(ValueError, match="Invalid DuckDB memory_limit"):
        with open_duckdb(sample_db, memory_limit="256MB'; DROP TABLE metrics;--"):
            pass


def test_sqlite_store_rejects_invalid_pragma_inputs(tmp_path: Path) -> None:
    """Reject runtime injection into SQLite PRAGMA parameters."""
    db_path = tmp_path / "strict.db"
    open_sqlite(db_path).close()
    bad_sync = cast(SynchronousMode, "NORMAL; DROP TABLE x")
    with pytest.raises(ValueError, match="Invalid SQLite synchronous mode"):
        open_sqlite(db_path, synchronous=bad_sync)
    bad_mode = cast(CheckpointMode, "TRUNCATE; VACUUM")
    with pytest.raises(ValueError, match="Invalid SQLite WAL checkpoint mode"):
        checkpoint_sqlite(db_path, mode=bad_mode)


def test_zero_type_ignore_in_non_test_python_modules() -> None:
    """Enforce zero `# type: ignore` suppressions across all non-test production Python modules."""
    offenders: list[str] = []
    for py_file in sorted(REPO_ROOT.rglob("*.py")):
        parts = set(py_file.parts)
        if ".venv" in parts or ".git" in parts or "tests" in parts or "dbt_packages" in parts:
            continue
        if py_file.name.startswith("test_"):
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _TYPE_IGNORE_RE.search(line):
                offenders.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert offenders == [], "Unexpected `# type: ignore` in production modules:\n" + "\n".join(offenders)


def test_eduoss_package_layout_and_zero_legacy_scripts_imports() -> None:
    """Ensure all core modules live in `eduoss/` with zero legacy `scripts.*` imports."""
    assert not (REPO_ROOT / "scripts").exists(), "Legacy root scripts/ directory should remain removed"
    assert (REPO_ROOT / "eduoss" / "__main__.py").is_file()
    assert (REPO_ROOT / "eduoss" / "cli.py").is_file()
    legacy_rx = re.compile(
        r"(?:^\s*(?:from|import)\s+scripts\b|(?:REPO_ROOT|repo_root|_FILE_ROOT|parents\[\d+\])\s*/\s*[\"']scripts[\"'])",
        re.M,
    )
    offenders: list[str] = []
    for py_file in sorted(REPO_ROOT.rglob("*.py")):
        parts = set(py_file.parts)
        if ".venv" in parts or ".git" in parts or "tests" in parts or "dbt_packages" in parts:
            continue
        if py_file.name.startswith("test_"):
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        if legacy_rx.search(text):
            offenders.append(str(py_file.relative_to(REPO_ROOT)))
    assert offenders == [], f"Legacy scripts/ imports remaining in production modules: {offenders}"


def test_single_source_of_truth_for_sqlite_duckdb_http_and_internal_urls() -> None:
    """Enforce centralized SQLite, DuckDB, pooled HTTP, and internal service endpoint resolution."""
    from eduoss.core.urls import resolve_internal_service_url

    assert resolve_internal_service_url("superset", env={}) == "http://127.0.0.1:8088"
    assert resolve_internal_service_url("frappe", env={"FRAPPE_URL": "http://frappe-frontend:8080/"}) == "http://frappe-frontend:8080"
    assert resolve_internal_service_url("openmetadata_api", env={"OPENMETADATA_HOST": "http://openmetadata-server:8585"}) == "http://openmetadata-server:8585/api/v1"

    sqlite_offenders: list[str] = []
    duckdb_offenders: list[str] = []
    http_offenders: list[str] = []
    raw_http_rx = re.compile(r"\brequests\.(?:get|post|put|patch|delete)\(")

    for py_file in sorted(REPO_ROOT.rglob("*.py")):
        parts = set(py_file.parts)
        if ".venv" in parts or ".git" in parts or "tests" in parts or "dbt_packages" in parts:
            continue
        if py_file.name.startswith("test_"):
            continue
        rel = str(py_file.relative_to(REPO_ROOT))
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        if "sqlite3.connect(" in text and rel != "eduoss/core/sqlite.py":
            sqlite_offenders.append(rel)
        if "duckdb.connect(" in text and rel != "eduoss/core/clients.py":
            duckdb_offenders.append(rel)
        if rel not in {"eduoss/core/clients.py", "eduoss/verify/live_seams.py", "eduoss/cli.py"}:
            for line in text.splitlines():
                stripped = line.lstrip()
                if stripped.startswith(("#", '"', "'")) or "mailpit:8025" in line:
                    continue
                if raw_http_rx.search(line):
                    http_offenders.append(f"{rel}: {stripped}")
                    break

    assert sqlite_offenders == [], f"Raw sqlite3.connect outside eduoss/core/sqlite.py: {sqlite_offenders}"
    assert duckdb_offenders == [], f"Raw duckdb.connect outside eduoss/core/clients.py: {duckdb_offenders}"
    assert http_offenders == [], "Raw requests.<verb> calls outside eduoss/core/clients.py:\n" + "\n".join(http_offenders)


def test_dynamic_quarantine_discovery_steward_routing_and_doctor_bi_perimeter(tmp_path: Path) -> None:
    """Verify dynamic quarantine discovery, GovernanceManifest SQL steward routing, and doctor BI perimeter."""
    from ai_assistant import web_app
    from eduoss.contracts.governance import discover_quarantine_tables
    from eduoss.core.clients import open_duckdb
    from eduoss.ops.doctor import _resolve_restricted_bi_models

    q_db = tmp_path / "quarantine_test.duckdb"
    with open_duckdb(q_db, read_only=False) as con:
        con.execute("CREATE SCHEMA main_quarantine; CREATE SCHEMA main_silver;")
        con.execute("CREATE TABLE main_quarantine.quarantine_unmapped_programs AS SELECT 1 AS id")
        con.execute("CREATE TABLE main_quarantine.quarantine_custom_campus_codes AS SELECT 1 AS id")
        con.execute("CREATE TABLE main_silver.quarantine_unmapped_cip_codes AS SELECT 1 AS id")
        con.execute("CREATE TABLE main_silver.int_normal_table AS SELECT 1 AS id")
        found = discover_quarantine_tables(con)

    assert found == [
        ("main_quarantine", "quarantine_custom_campus_codes"),
        ("main_quarantine", "quarantine_unmapped_programs"),
        ("main_silver", "quarantine_unmapped_cip_codes"),
    ]

    restricted = _resolve_restricted_bi_models(REPO_ROOT)
    assert "main_gold.mart_acts_cohort_extract" in restricted
    assert "main_gold.fct_survey_responses" in restricted
    assert "main_semantic.sem_enrollment_kpis" not in restricted

    steward_ntr, _ = web_app._resolve_steward_for_sql("SELECT * FROM main_gold.mart_net_tuition_aid")
    assert steward_ntr == "CFO_Budget"
    steward_dfw, q_dfw = web_app._resolve_steward_for_sql("SELECT * FROM main_gold.mart_course_bottlenecks")
    assert steward_dfw == "Provost_Academic_Affairs" and q_dfw == "ir-steward-curriculum"
    steward_cen, q_cen = web_app._resolve_steward_for_sql("SELECT * FROM main_gold.mart_census_control_totals")
    assert steward_cen == "University_Registrar" and q_cen == "ir-steward-registrar"
    steward_unknown, q_unknown = web_app._resolve_steward_for_sql("SELECT 1 FROM main_gold.unregistered_custom_table")
    assert steward_unknown == "admin" and q_unknown == "admin"
