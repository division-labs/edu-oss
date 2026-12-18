"""Dry-run EEDM fixture & dbt staging integration tests for Ellucian Ethos (Issue #59)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_ROOT / "university_analytics"
FIXTURE_FILE = Path(__file__).resolve().parent / "fixtures" / "ethos_eedm_bundle.json"
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

from ingestion.connectors import (
    ETHOS_RESOURCE_SPECS,
    ConnectorConfig,
    get_ethos_resource_specs,
    reset_campus_connectors,
    route_bronze_ingestion,
    run_ethos_connector,
)


@pytest.fixture(autouse=True)
def _clean_connectors() -> object:
    reset_campus_connectors()
    yield
    reset_campus_connectors()


def _start_ethos_mock_server() -> tuple[ThreadingHTTPServer, str, dict[str, list[str]]]:
    bundle: dict[str, list[dict[str, object]]] = json.loads(
        FIXTURE_FILE.read_text(encoding="utf-8")
    )
    accept_headers_seen: dict[str, list[str]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            if self.path == "/auth":
                assert self.headers.get("Authorization") == "Bearer test-ethos-api-key"
                token = b"eyJ.mock.ethos.jwt"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(token)
                return
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            assert self.headers.get("Authorization") == "Bearer eyJ.mock.ethos.jwt"
            parsed = urlparse(self.path)
            endpoint = parsed.path.lstrip("/")
            if endpoint not in bundle:
                self.send_response(404)
                self.end_headers()
                return

            accept_headers_seen.setdefault(endpoint, []).append(
                self.headers.get("Accept", "")
            )
            qs = parse_qs(parsed.query)
            offset = int(qs.get("offset", ["0"])[0])
            limit = int(qs.get("limit", ["500"])[0])
            rows = bundle[endpoint][offset : offset + limit]
            payload = json.dumps(rows).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}", accept_headers_seen


def test_ethos_resource_specs_tiers_and_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    t1 = get_ethos_resource_specs(ingestion_tier=1)
    t2 = get_ethos_resource_specs(ingestion_tier=2)
    t3 = get_ethos_resource_specs(ingestion_tier=3)
    assert len(t1) < len(t2) < len(t3)
    assert len(t3) == len(ETHOS_RESOURCE_SPECS)

    monkeypatch.setenv("ETHOS_RESOURCES", "persons,academic-periods")
    filtered = get_ethos_resource_specs(ingestion_tier=3)
    assert [s.table_name for s in filtered] == ["persons", "academic_periods"]


def test_ethos_connector_banner_colleague_parity_and_dbt_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    duckdb_file = tmp_path / "ethos_lakehouse.duckdb"
    server, base_url, accept_seen = _start_ethos_mock_server()
    try:
        monkeypatch.setenv("ETHOS_BASE_URL", base_url)
        monkeypatch.setenv("ETHOS_API_KEY", "test-ethos-api-key")
        # Force 2-page offset pagination on persons (2 rows total)
        monkeypatch.setenv("ETHOS_PAGE_LIMIT", "1")
        cfg = ConnectorConfig(
            source_mode="campus",
            source_erp="ethos",
            ingestion_target="lakehouse",
            ingestion_tier=3,
            duckdb_path=duckdb_file,
        )
        res = route_bronze_ingestion(cfg)
    finally:
        server.shutdown()
        server.server_close()

    assert res.raw_schema == "raw_ethos"
    assert len(res.tables_loaded) == len(ETHOS_RESOURCE_SPECS)
    assert accept_seen["api/persons"][0] == "application/vnd.hedtech.integration.v12+json"
    # Page 1 (offset=0), Page 2 (offset=1), Page 3 (offset=2 -> empty stop)
    assert len(accept_seen["api/persons"]) == 3

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: ethos_test
  outputs:
    ethos_test:
      type: duckdb
      path: "{duckdb_file}"
      threads: 2
""",
        encoding="utf-8",
    )
    dbt_bin = shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt"
    vars_json = json.dumps({"source_mode": "campus", "source_erp": "ethos", "ingestion_tier": 3})
    seed_proc = subprocess.run(
        [dbt_bin, "seed", "--profiles-dir", str(profiles_dir), "--select", "seed_charge_codes", "seed_term_calendar_overrides", "--vars", vars_json],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert seed_proc.returncode == 0, f"dbt seed failed:\n{seed_proc.stdout}\n{seed_proc.stderr}"
    proc = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "models/adapters/ethos",
            "models/staging/stg_sis__*",
            "stg_finance__gl_transactions",
            "stg_space__section_meetings",
            "stg_housing__assignments",
            "stg_advancement__giving",
            "stg_outcomes__alumni",
            "--vars",
            vars_json,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"dbt run failed:\n{proc.stdout}\n{proc.stderr}"

    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        students = con.execute(
            "SELECT university_id, source_system_code, ipeds_race_ethnicity_code "
            "FROM main_silver_staging.stg_sis__students ORDER BY university_id;"
        ).fetchall()
        assert students == [("B000101", "BANNER", 7), ("C000201", "COLLEAGUE", 4)]

        enr = con.execute(
            "SELECT subject_code, course_number, final_grade, counts_as_enrolled "
            "FROM main_silver_staging.stg_sis__enrollments;"
        ).fetchall()
        assert enr == [("CSCI", "101", "A", True)]

        comp = con.execute(
            "SELECT award_term_code, program_code, plan_code "
            "FROM main_silver_staging.stg_sis__completions;"
        ).fetchall()
        assert comp == [("202530", "BS-CSCI", "CSCI")]

        adm = con.execute(
            "SELECT decision_code, is_admitted, is_matriculated "
            "FROM main_silver_staging.stg_sis__admissions;"
        ).fetchall()
        assert adm == [("ADMT", True, True)]

        aid = con.execute(
            "SELECT fund_code, is_pell_grant, disbursed_amount, sai_index "
            "FROM main_silver_staging.stg_sis__financial_aid;"
        ).fetchall()
        assert aid == [("PELL25", True, 7395.0, 1500)]

        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__faculty_appointments;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__transfer_credits;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__student_holds;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__student_charges;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__student_payments;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_space__section_meetings;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_housing__assignments;").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_advancement__giving;").fetchone()[0] == 1
    finally:
        con.close()


def test_ethos_offset_paginator_multi_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OffsetPaginator fetches across multiple pages when total > ETHOS_PAGE_LIMIT."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    monkeypatch.setenv("ETHOS_PAGE_LIMIT", "1")
    offsets_seen: list[str] = []
    pages = [
        [{"id": "p1", "code": "202510", "title": "Spring 2025", "startOn": "2025-01-13", "endOn": "2025-05-09", "category": {"type": "term"}}],
        [{"id": "p2", "code": "202530", "title": "Fall 2025", "startOn": "2025-08-25", "endOn": "2025-12-12", "category": {"type": "term"}}],
        [],
    ]

    class PagedHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            offset = int(qs.get("offset", ["0"])[0])
            offsets_seen.append(str(offset))
            payload = pages[offset] if offset < len(pages) else []
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), PagedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    duckdb_file = tmp_path / "ethos_paged.duckdb"
    try:
        cfg = ConnectorConfig(
            source_mode="campus",
            source_erp="ethos",
            ingestion_target="lakehouse",
            ingestion_tier=1,
            duckdb_path=duckdb_file,
        )
        run_ethos_connector(
            cfg,
            base_url=f"http://127.0.0.1:{server.server_port}",
            bearer_token="test-jwt",
            configured_resources=["academic_periods"],
        )
    finally:
        server.shutdown()
        server.server_close()

    assert offsets_seen[:3] == ["0", "1", "2"]
    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        codes = [
            r[0]
            for r in con.execute("SELECT code FROM raw_ethos.academic_periods ORDER BY code;").fetchall()
        ]
        assert codes == ["202510", "202530"]
    finally:
        con.close()
