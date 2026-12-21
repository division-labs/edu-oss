"""Dry-run fixture & dbt staging integration tests for dlt rest_api and filesystem connectors (Issue #10)."""

from __future__ import annotations

import base64
import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_ROOT / "university_analytics"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(ELT_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dbt_test_utils import run_dbt
from ingestion.connectors import (
    ConnectorConfig,
    reset_campus_connectors,
    route_bronze_ingestion,
    run_canvas_connector,
    run_nsc_filesystem_connector,
    run_powerfaids_filesystem_connector,
    run_slate_connector,
)


@pytest.fixture(autouse=True)
def _clean_env_and_connectors() -> object:
    reset_campus_connectors()
    yield
    reset_campus_connectors()


def _start_fixture_server() -> tuple[ThreadingHTTPServer, str, list[tuple[str, str]]]:
    requests_seen: list[tuple[str, str]] = []
    canvas_enr = json.loads((FIXTURES_DIR / "canvas_enrollments.json").read_text(encoding="utf-8"))
    canvas_sub = (FIXTURES_DIR / "canvas_submissions.json").read_text(encoding="utf-8").encode("utf-8")
    slate_json = (FIXTURES_DIR / "slate_query_applicants.json").read_text(encoding="utf-8").encode("utf-8")
    workday_json = (FIXTURES_DIR / "workday_raas_students.json").read_text(encoding="utf-8").encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_GET(self) -> None:
            auth = self.headers.get("Authorization", "")
            requests_seen.append((self.path, auth))
            path_only = self.path.split("?", 1)[0]

            if path_only == "/api/v1/accounts/1/enrollments":
                assert auth == "Bearer test-canvas-token"
                if "page=2" in self.path:
                    payload = json.dumps([canvas_enr[1]]).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                port = self.server.server_port
                payload = json.dumps([canvas_enr[0]]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header(
                    "Link",
                    f'<http://127.0.0.1:{port}/api/v1/accounts/1/enrollments?page=2>; rel="next"',
                )
                self.end_headers()
                self.wfile.write(payload)
                return

            if path_only == "/api/v1/courses/1/students/submissions":
                assert auth == "Bearer test-canvas-token"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(canvas_sub)
                return

            if path_only == "/slate/query":
                expected = "Basic " + base64.b64encode(b"slate_svc:slate_pw").decode("ascii")
                assert auth == expected
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(slate_json)
                return

            if path_only == "/raas/students":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(workday_json)
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}", requests_seen


def test_rest_api_and_filesystem_external_connectors_feed_dbt_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    duckdb_file = tmp_path / "ext_lakehouse.duckdb"
    server, base_url, seen = _start_fixture_server()
    try:
        cfg = ConnectorConfig(
            source_mode="campus",
            source_erp="banner",
            ingestion_target="lakehouse",
            ingestion_tier=3,
            duckdb_path=duckdb_file,
        )
        # 1. Canvas LMS REST v1 (Bearer + Link header pagination)
        res_canvas = run_canvas_connector(
            cfg,
            base_url=f"{base_url}/api/v1",
            token="test-canvas-token",
        )
        assert res_canvas["tables"] == ["canvas_enrollments", "canvas_submissions"]
        assert any("page=2" in p for p, _ in seen)

        # 2. Technolutions Slate Query Web Service (Basic auth + row selector)
        monkeypatch.setenv("SLATE_USERNAME", "slate_svc")
        monkeypatch.setenv("SLATE_PASSWORD", "slate_pw")
        res_slate = run_slate_connector(cfg, query_url=f"{base_url}/slate/query")
        assert res_slate["tables"] == ["crm_prospects_apps"]

        # 3. NSC StudentTracker 3.0 & PowerFAIDS / COD CSV drop zones
        nsc_dir = tmp_path / "nsc"
        nsc_dir.mkdir()
        shutil.copy(FIXTURES_DIR / "nsc_studenttracker_return.csv", nsc_dir / "st3_return.csv")
        res_nsc = run_nsc_filesystem_connector(cfg, bucket_url=str(nsc_dir))
        assert res_nsc["tables"] == ["nsc_student_tracker"]

        fa_dir = tmp_path / "powerfaids"
        fa_dir.mkdir()
        shutil.copy(FIXTURES_DIR / "powerfaids_cod_awards.csv", fa_dir / "cod_awards.csv")
        res_fa = run_powerfaids_filesystem_connector(cfg, bucket_url=str(fa_dir))
        assert res_fa["tables"] == ["powerfaids_cod_awards"]
    finally:
        server.shutdown()
        server.server_close()

    # Verify raw_external tables and run dbt external staging views
    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: ext_test
  outputs:
    ext_test:
      type: duckdb
      path: "{duckdb_file}"
      threads: 2
""",
        encoding="utf-8",
    )
    ok_run, run_out = run_dbt(
        [
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "stg_crm__prospects_apps",
            "stg_lms__activity",
            "stg_nsc__outcomes",
        ],
        dbt_dir=DBT_DIR,
        work_dir=tmp_path,
    )
    assert ok_run, f"dbt run failed:\n{run_out}"

    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        crm_cnt = con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_crm__prospects_apps;").fetchone()[0]
        lms_rows = con.execute(
            "SELECT university_id, current_grade, late_assignments FROM main_silver_staging.stg_lms__activity ORDER BY university_id;"
        ).fetchall()
        nsc_rows = con.execute(
            "SELECT university_id, is_external_graduate, external_cip_code_6 FROM main_silver_staging.stg_nsc__outcomes ORDER BY university_id;"
        ).fetchall()
        pf_cnt = con.execute("SELECT COUNT(*) FROM raw_external.powerfaids_cod_awards;").fetchone()[0]
        assert crm_cnt == 1
        assert lms_rows == [("U000101", "A", 0), ("U000102", "B", 1)]
        assert nsc_rows == [("U000101", False, None), ("U000102", True, "11.0701")]
        assert pf_cnt == 2
    finally:
        con.close()


def test_csv_and_workday_raas_router_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    duckdb_file = tmp_path / "csv_lakehouse.duckdb"
    csv_dir = tmp_path / "populi_csv"
    csv_dir.mkdir()
    (csv_dir / "terms.csv").write_text(
        "term_code,term_season_code,academic_year,academic_year_label,aid_year,aid_year_label,term_seq,major_term_seq\n"
        "202530,FA,2025,2025-2026,2025,2025-2026,202530,202530\n",
        encoding="utf-8",
    )

    server, base_url, _ = _start_fixture_server()
    try:
        monkeypatch.setenv("WORKDAY_RAAS_BASE_URL", base_url)
        monkeypatch.setenv("WORKDAY_RAAS_RESOURCES", "students=raas/students")
        monkeypatch.setenv("CAMPUS_CSV_DIR", str(csv_dir))
        monkeypatch.setenv("NSC_BUCKET_URL", str(tmp_path / "nsc_drop"))
        (tmp_path / "nsc_drop").mkdir()
        shutil.copy(FIXTURES_DIR / "nsc_studenttracker_return.csv", tmp_path / "nsc_drop" / "nsc.csv")

        cfg = ConnectorConfig(
            source_mode="campus",
            source_erp="csv",
            ingestion_target="lakehouse",
            ingestion_tier=3,
            duckdb_path=duckdb_file,
        )
        res = route_bronze_ingestion(cfg)
        assert "students" in res.tables_loaded
        assert "terms" in res.tables_loaded
        assert res.details.get("external_tables") == ["nsc_student_tracker"]
    finally:
        server.shutdown()
        server.server_close()

    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        uid = con.execute("SELECT university_id FROM raw_csv.students;").fetchone()[0]
        term = con.execute("SELECT term_code FROM raw_csv.terms;").fetchone()[0]
        nsc = con.execute("SELECT COUNT(*) FROM raw_external.nsc_student_tracker;").fetchone()[0]
        assert uid == "W000301"
        assert str(term) == "202530"
        assert nsc == 2
    finally:
        con.close()


def test_slate_rest_config_splits_query_params_from_path() -> None:
    from ingestion.connectors.rest_external import build_slate_rest_config

    cfg = build_slate_rest_config("https://apply.university.edu/manage/query?id=abc123&cmd=service")
    assert cfg["client"]["base_url"] == "https://apply.university.edu/manage/"
    ep = cfg["resources"][0]["endpoint"]
    assert isinstance(ep, dict)
    assert ep["path"] == "query"
    assert ep["params"] == {"id": "abc123", "cmd": "service"}


def test_sftp_credentials_and_filesystem_mock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dlt
    from dlt.common.configuration.specs.sftp_credentials import SFTPCredentials
    from dlt.sources.filesystem import filesystem
    from ingestion.connectors.filesystem_external import _resolve_fs_credentials

    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    monkeypatch.setenv("NSC_SFTP_USERNAME", "nsc_svc")
    monkeypatch.setenv("NSC_SFTP_PASSWORD", "nsc_secret")
    monkeypatch.setenv("NSC_SFTP_PORT", "2222")

    creds = _resolve_fs_credentials("sftp://sftp.studentclearinghouse.org/outbound", prefix="NSC")
    assert isinstance(creds, SFTPCredentials)
    assert creds.sftp_username == "nsc_svc"
    assert creds.sftp_password == "nsc_secret"
    assert creds.sftp_port == 2222

    # Mock `filesystem(...)` in filesystem_external to serve local fixture while verifying SFTPCredentials forwarding
    sftp_mirror = tmp_path / "sftp_mirror"
    sftp_mirror.mkdir()
    shutil.copy(FIXTURES_DIR / "nsc_studenttracker_return.csv", sftp_mirror / "st3_sftp.csv")
    captured_creds: list[object] = []

    def fake_filesystem(**kwargs: object) -> dlt.sources.DltResource:
        captured_creds.append(kwargs.get("credentials"))
        return filesystem(bucket_url=sftp_mirror.resolve().as_uri(), file_glob=str(kwargs["file_glob"]))

    monkeypatch.setattr("ingestion.connectors.filesystem_external.filesystem", fake_filesystem)

    duckdb_file = tmp_path / "sftp_lakehouse.duckdb"
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=duckdb_file,
    )
    res = run_nsc_filesystem_connector(cfg, bucket_url="sftp://sftp.studentclearinghouse.org/outbound")
    assert res["tables"] == ["nsc_student_tracker"]
    assert len(captured_creds) == 1 and isinstance(captured_creds[0], SFTPCredentials)

    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        cnt = con.execute("SELECT COUNT(*) FROM raw_external.nsc_student_tracker;").fetchone()[0]
        assert cnt == 2
    finally:
        con.close()
