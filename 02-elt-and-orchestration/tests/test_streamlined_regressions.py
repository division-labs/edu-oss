r"""Non-trivial regression tests for Safari VSCodium webview, Arrow dlt, OM single-pass profiling, Cookbook cache, and parallel boot."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import runpy
import subprocess
import sys
import threading
from pathlib import Path
from typing import Self

import duckdb
import pyarrow as pa
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_vscodium_safari_webview_patch_and_caddy_nocache(tmp_path: Path) -> None:
    r"""Verify patch_webview.py updates CSP, unregisters stale SWs, rewrites remote-fs, and recomputes SHA-256."""
    (tmp_path / "out" / "vs" / "code" / "browser" / "workbench").mkdir(parents=True)
    (tmp_path / "out" / "vs" / "workbench" / "contrib" / "webview" / "browser" / "pre").mkdir(parents=True)

    (tmp_path / "product.json").write_text(json.dumps({"nameShort": "VSCodium"}), encoding="utf-8")
    old_tpl = (
        "https://{{uuid}}.vscode-cdn.net/insider/"
        "ef65ac1ba57f57f2a3961bfe94aa20481caca4c6/out/vs/workbench/contrib/webview/browser/pre/"
    )
    (tmp_path / "out" / "server-main.js").write_text(
        'if(i==="/vscode-remote-resource"){let s=o.searchParams.getAll("path");if(s.length!==1)return ar(e,n,400,"Bad request.");let a=s[0],l;}',
        encoding="utf-8",
    )
    (tmp_path / "out" / "vs" / "code" / "browser" / "workbench" / "workbench.js").write_text(
        f'const t="{old_tpl}";_webviewContentOrigin(e){{let t=A.parse(this.webviewContentEndpoint(e));return t.scheme+"://"+t.authority.toLowerCase()}}\nconst __import = (x) => import(x);',
        encoding="utf-8",
    )
    pre_idx = tmp_path / "out" / "vs" / "workbench" / "contrib" / "webview" / "browser" / "pre" / "index.html"
    pre_idx.write_text(
        """<!DOCTYPE html><html><head>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-OLDHASH=' 'self'; frame-src 'self'; style-src 'unsafe-inline';">
</head><body><script type="module">
const disableServiceWorker = searchParams.has('disableServiceWorker');
const text = data.contents;
if (hostname === parentOriginHash || hostname.startsWith(parentOriginHash + '.')) { return start(parentOrigin); }
</script></body></html>""",
        encoding="utf-8",
    )

    pw_mod = runpy.run_path(str(REPO_ROOT / "deploy" / "vscodium" / "patch_webview.py"))
    pw_mod["main"](vscodium_root=tmp_path)

    patched_html = pre_idx.read_text(encoding="utf-8")
    assert "style-src 'unsafe-inline' 'self';" in patched_html
    assert "navigator.serviceWorker.getRegistrations()" in patched_html
    assert "sha256-OLDHASH=" not in patched_html

    # Independently verify the CSP sha256 matches the exact patched inline script body
    script_body = patched_html.split('<script type="module">', 1)[1].split("</script>", 1)[0]
    expected_b64 = base64.b64encode(hashlib.sha256(script_body.encode("utf-8")).digest()).decode("ascii")
    assert f"sha256-{expected_b64}" in patched_html

    assert '/remote-fs/' in (tmp_path / "out" / "server-main.js").read_text(encoding="utf-8")
    wb_out = (tmp_path / "out" / "vs" / "code" / "browser" / "workbench" / "workbench.js").read_text(encoding="utf-8")
    assert old_tpl not in wb_out and "/remote-fs" in wb_out

    for caddy_rel in ("deploy/Caddyfile", "deploy/Caddyfile.subdomains"):
        caddy_txt = (REPO_ROOT / caddy_rel).read_text(encoding="utf-8")
        assert "vscodium:8080" in caddy_txt and 'header_down Cache-Control "no-cache"' in caddy_txt
        assert "import /etc/caddy/demo-ca/*.caddy" in caddy_txt
    assert (REPO_ROOT / "deploy" / "docker-compose.demo-tls.yml").is_file()
    vsc_df = (REPO_ROOT / "deploy" / "vscodium.Dockerfile").read_text(encoding="utf-8")
    assert ".noConfigDebugAdapterEndpoints" in vsc_df
    assert '"--disable-workspace-trust"' in vsc_df
    compose_txt = (REPO_ROOT / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "--disable-workspace-trust" in compose_txt

    import os

    from cryptography import x509

    import eduoss.ops.stack as ds

    tls_dir = tmp_path / "demo-tls"
    ca1 = ds.ensure_demo_local_ca(tls_dir)
    cert1 = ca1["cert"].read_bytes()
    assert ca1["key"].is_file() and (os.name == "nt" or (ca1["key"].stat().st_mode & 0o777) == 0o600)
    parsed = x509.load_pem_x509_certificate(cert1)
    bc = parsed.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert bc.ca is True and (bc.path_length is None or bc.path_length >= 1)
    assert "cert /etc/caddy/demo-ca/root.crt" in ca1["caddy"].read_text(encoding="utf-8")

    # Re-calling preserves persistent Root CA unless rotate=True
    assert ds.ensure_demo_local_ca(tls_dir)["cert"].read_bytes() == cert1
    ca2 = ds.ensure_demo_local_ca(tls_dir, rotate=True)
    assert ca2["cert"].read_bytes() != cert1

    # Scoped Keychain cleanup deletes only superseded EduOSS Demo Local Authority certs
    fake_kc = tmp_path / "login.keychain-db"
    fake_kc.write_text("stub", encoding="utf-8")
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    other_key = ec.generate_private_key(ec.SECP256R1())
    now_dt = datetime.now(UTC)
    other_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Other Corporate CA")])
    other_cert = (
        x509.CertificateBuilder()
        .subject_name(other_name)
        .issuer_name(other_name)
        .public_key(other_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now_dt - timedelta(minutes=5))
        .not_valid_after(now_dt + timedelta(days=30))
        .sign(other_key, hashes.SHA256())
    )
    stale_fp = parsed.fingerprint(hashes.SHA256()).hex().upper()
    active_fp = x509.load_pem_x509_certificate(ca2["cert"].read_bytes()).fingerprint(hashes.SHA256()).hex().upper()
    combined_pem = (
        cert1.decode("utf-8")
        + ca2["cert"].read_text(encoding="utf-8")
        + other_cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
    )

    # Demo TLS overlay activates strictly for demo + demo security_profile + internal + loopback
    assert ds._demo_tls_overlay_files(
        REPO_ROOT,
        {
            "EDUOSS_ENV": "demo",
            "EDUOSS_SECURITY_PROFILE": "demo",
            "EDUOSS_TLS_MODE": "internal",
            "EDUOSS_DOMAIN": "localhost",
            "EDUOSS_DEMO_TLS_DIR": str(tls_dir),
        },
        dry_run=True,
    ) == ("deploy/docker-compose.demo-tls.yml",)
    for non_demo_env in (
        {"EDUOSS_ENV": "sandbox", "EDUOSS_SECURITY_PROFILE": "demo", "EDUOSS_TLS_MODE": "internal", "EDUOSS_DOMAIN": "localhost"},
        {"EDUOSS_ENV": "production", "EDUOSS_SECURITY_PROFILE": "standup", "EDUOSS_TLS_MODE": "internal", "EDUOSS_DOMAIN": "localhost"},
        {"EDUOSS_ENV": "demo", "EDUOSS_SECURITY_PROFILE": "demo", "EDUOSS_TLS_MODE": "acme", "EDUOSS_DOMAIN": "localhost"},
        {"EDUOSS_ENV": "demo", "EDUOSS_SECURITY_PROFILE": "demo", "EDUOSS_TLS_MODE": "internal", "EDUOSS_DOMAIN": "demo.university.edu"},
    ):
        assert ds._demo_tls_overlay_files(REPO_ROOT, non_demo_env, dry_run=True) == ()

    monkeypatch_calls: list[list[str]] = []
    orig_sys = ds.platform.system
    orig_exp = ds.export_caddy_root_ca
    orig_run = ds.subprocess.run
    try:
        ds.platform.system = lambda: "Darwin"  # type: ignore[assignment]
        ds.export_caddy_root_ca = lambda **_kw: {  # type: ignore[assignment]
            "exported": True,
            "ca_cert_path": str(tmp_path / "ca.crt"),
        }
        (tmp_path / "ca.crt").write_text("dummy", encoding="utf-8")

        def _fake_verify(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
            monkeypatch_calls.append(cmd)
            if cmd[1] == "find-certificate":
                return subprocess.CompletedProcess(cmd, 0, combined_pem, "")
            if cmd[1] == "delete-certificate":
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[1] == "add-trusted-cert":
                assert "-d" not in cmd and "login.keychain-db" in cmd[5]
                return subprocess.CompletedProcess(cmd, 0, "", "")
            # Fail initial verify-cert, pass after add-trusted-cert
            verify_calls = [c for c in monkeypatch_calls if c[1] == "verify-cert"]
            rc = 0 if len(verify_calls) >= 2 else 1
            return subprocess.CompletedProcess(cmd, rc, "", "" if rc == 0 else "CSSMERR_TP_NOT_TRUSTED")

        ds.subprocess.run = _fake_verify  # type: ignore[assignment]
        deleted_fps = ds._cleanup_stale_macos_demo_ca_certs(keep_cert=ca2["cert"], login_keychain=fake_kc)
        assert deleted_fps == [stale_fp] and active_fp not in deleted_fps
        monkeypatch_calls.clear()
        trusted, hint = ds._ensure_macos_login_keychain_trust(ca2["cert"])
        assert trusted is True and hint is None
        assert any(c[1] == "add-trusted-cert" for c in monkeypatch_calls)
    finally:
        ds.platform.system = orig_sys  # type: ignore[assignment]
        ds.export_caddy_root_ca = orig_exp  # type: ignore[assignment]
        ds.subprocess.run = orig_run  # type: ignore[assignment]


def test_openmetadata_single_pass_duckdb_profile_equivalence() -> None:
    """Assert single-pass DuckDB profiling matches legacy per-column SQL across edge cases and pools HTTP."""
    om_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance" / "scripts" / "load_openmetadata_governance.py"))
    compute_fn = om_mod["compute_duckdb_table_profile"]

    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE SCHEMA main_gold")
        con.execute(
            """
            CREATE TABLE main_gold.mart_sample (
                id BIGINT,
                campus VARCHAR,
                all_null VARCHAR,
                score DOUBLE
            );
            INSERT INTO main_gold.mart_sample VALUES
                (1, 'CAMP_01', NULL, 3.5),
                (2, 'CAMP_01', NULL, NULL),
                (3, 'CAMP_02', NULL, 4.0),
                (4, NULL, NULL, 3.5);
            CREATE TABLE main_gold.mart_empty (id BIGINT, note VARCHAR);
            CREATE TABLE main_gold.mart_struct (id BIGINT, meta STRUCT(k VARCHAR));
            INSERT INTO main_gold.mart_struct VALUES (1, {'k': 'v'});
            """
        )
        cols = ["id", "campus", "all_null", "score"]
        row_cnt, profs = compute_fn(con, "main_gold", "mart_sample", cols, 1700000000000)
        assert row_cnt == 4
        by_name = {p["name"]: p for p in profs}
        for cname in cols:
            nulls, dist = con.execute(
                f'SELECT SUM(CASE WHEN "{cname}" IS NULL THEN 1 ELSE 0 END), COUNT(DISTINCT "{cname}") FROM main_gold.mart_sample'
            ).fetchone()
            assert by_name[cname]["valuesCount"] == 4
            assert by_name[cname]["nullCount"] == int(nulls)
            assert by_name[cname]["distinctCount"] == int(dist)
            assert math.isclose(
                float(by_name[cname]["nullProportion"]),
                round(int(nulls) / 4, 4),
                rel_tol=1e-9,
                abs_tol=1e-12,
            )

        empty_cnt, empty_profs = compute_fn(con, "main_gold", "mart_empty", ["id", "note"], 1700000000000)
        assert empty_cnt == 0
        assert all(
            math.isclose(float(p["nullProportion"]), 0.0, rel_tol=1e-9, abs_tol=1e-12)
            and p["distinctCount"] == 0
            for p in empty_profs
        )

        # Fallback path handles non-simple STRUCT columns without crashing
        st_cnt, st_profs = compute_fn(con, "main_gold", "mart_struct", ["id", "meta"], 1700000000000)
        assert st_cnt == 1 and len(st_profs) == 2
    finally:
        con.close()

    sess = om_mod["_OM_SESSION"]
    assert "https://" in sess.adapters and "http://" in sess.adapters


def test_dlt_sis_bronze_arrow_copy_type_preservation_and_duckdb_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Exercise extract_table_arrow with real pyarrow.csv + dlt DuckDB load preserving leading zeros & TIME."""
    monkeypatch.setenv("NORMALIZE__PARQUET_NORMALIZER__ADD_DLT_LOAD_ID", "true")
    monkeypatch.setenv("NORMALIZE__PARQUET_NORMALIZER__ADD_DLT_ID", "true")
    elt_dir = str(REPO_ROOT / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    import dlt
    from dlt.destinations.impl.duckdb.configuration import DuckDbCredentials
    from ingestion.dlt_sis_bronze import _PG_TO_PA, SIS_TABLES, extract_table_arrow

    assert "sis_application_events" in SIS_TABLES

    csv_payload = (
        b"term_code,ceeb_code,is_active,start_time,gpa,updated_at\n"
        b"20253,003037,t,08:30:00,3.750,2026-01-10 12:00:00+00\n"
        b'20261,"\\N",f,13:45:00,\\N,2026-01-11 12:00:00+00\n'
        b"20262,\\N,f,14:00:00,\\N,2026-01-12 12:00:00+00\n"
    )

    class _FakeCursor:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def copy_expert(self, sql: str, file_obj: io.BufferedRandom) -> None:
            assert 'COPY (SELECT * FROM "sis_test_tbl") TO STDOUT' in sql
            file_obj.write(csv_payload)

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    col_types = {
        "term_code": _PG_TO_PA["character varying"],
        "ceeb_code": _PG_TO_PA["character varying"],
        "is_active": _PG_TO_PA["boolean"],
        "start_time": _PG_TO_PA["time without time zone"],
        "gpa": _PG_TO_PA["numeric"],
        "updated_at": _PG_TO_PA["timestamp with time zone"],
    }
    batches = list(extract_table_arrow("sis_test_tbl", _FakeConn(), col_types))  # type: ignore[arg-type]
    assert len(batches) == 1
    tbl = pa.Table.from_batches(batches)
    assert tbl.schema.field("term_code").type == pa.string()
    assert tbl.schema.field("ceeb_code").type == pa.string()
    assert tbl.schema.field("start_time").type == pa.time64("us")
    assert tbl["ceeb_code"].to_pylist() == ["003037", "\\N", None]

    duck_path = tmp_path / "arrow_test.duckdb"
    pipe = dlt.pipeline(
        pipeline_name="arrow_unit_pipe",
        destination=dlt.destinations.duckdb(DuckDbCredentials(str(duck_path))),
        dataset_name="raw_sis",
    )
    pipe.run(
        [dlt.resource(iter([tbl]), name="sis_test_tbl", write_disposition="replace")],
        loader_file_format="parquet",
    )
    con = duckdb.connect(str(duck_path), read_only=True)
    try:
        desc = {r[0]: r[1] for r in con.execute("DESCRIBE raw_sis.sis_test_tbl").fetchall()}
        assert desc["term_code"] == "VARCHAR"
        assert desc["ceeb_code"] == "VARCHAR"
        assert desc["start_time"] == "TIME"
        assert "_dlt_load_id" in desc and "_dlt_id" in desc
        loads_cnt = con.execute("SELECT COUNT(*) FROM raw_sis._dlt_loads WHERE status = 0").fetchone()[0]
        assert loads_cnt >= 1
        rows = con.execute("SELECT term_code, ceeb_code, is_active FROM raw_sis.sis_test_tbl ORDER BY term_code").fetchall()
        assert rows == [("20253", "003037", True), ("20261", "\\N", False), ("20262", None, False)]
    finally:
        con.close()


def test_cookbook_build_hash_cache_hit_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Assert build_cookbook_site skips zensical on unchanged inputs and rebuilds on edit/URL change."""
    tick_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if tick_dir not in sys.path:
        sys.path.insert(0, tick_dir)
    from cookbook_builder.site import build_cookbook_site

    cb_dir = tmp_path / "work"
    site_dir = cb_dir / "site"
    src_dir = tmp_path / "docs_src"
    src_dir.mkdir(parents=True)
    (src_dir / "index.md").write_text("# v1\n", encoding="utf-8")

    build_calls = 0

    def _write_pages() -> int:
        (cb_dir / "docs").mkdir(parents=True, exist_ok=True)
        return 1

    def _fake_subproc(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal build_calls
        build_calls += 1
        stage = cb_dir / "site_stage"
        stage.mkdir(parents=True, exist_ok=True)
        (stage / "index.html").write_text(f"build-{build_calls}", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_subproc)
    urls = {"COOKBOOK_URL": "https://localhost/cookbook"}

    assert build_cookbook_site(write_pages_fn=_write_pages, cookbook_dir=cb_dir, site_dir=site_dir, cookbook_source_dir=src_dir, repo_root=tmp_path, urls=urls) is True
    assert build_calls == 1 and (site_dir / ".build_hash").is_file()

    # Unchanged inputs -> cache hit
    assert build_cookbook_site(write_pages_fn=_write_pages, cookbook_dir=cb_dir, site_dir=site_dir, cookbook_source_dir=src_dir, repo_root=tmp_path, urls=urls) is False
    assert build_calls == 1

    # Editing source Markdown invalidates hash
    (src_dir / "index.md").write_text("# v2\n", encoding="utf-8")
    assert build_cookbook_site(write_pages_fn=_write_pages, cookbook_dir=cb_dir, site_dir=site_dir, cookbook_source_dir=src_dir, repo_root=tmp_path, urls=urls) is True
    assert build_calls == 2

    # Force rebuild bypasses cache
    assert build_cookbook_site(write_pages_fn=_write_pages, cookbook_dir=cb_dir, site_dir=site_dir, cookbook_source_dir=src_dir, repo_root=tmp_path, urls=urls, force=True) is True
    assert build_calls == 3


def test_demo_stack_stage_overlap_and_parallel_bootstrap_barrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify <10GiB Stage A isolation, >=10GiB overlap, and concurrent _bootstrap_consoles error propagation."""
    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "stack.py"))
    stage_fn = demo_mod["_stage_a_services"]

    low_ram = stage_fn(("demo-auth", "admin", "ide", "ml"), mem_gib=8.0)
    assert low_ram == ["sis-postgres", "minio", "dagster-webserver"]

    high_ram = stage_fn(("demo-auth", "admin", "ide", "ml"), mem_gib=12.0)
    assert {"sis-postgres", "minio", "dagster-webserver", "frappe-create-site", "openmetadata-elasticsearch", "superset-db", "mlflow-db"} <= set(high_ram)

    no_ml = stage_fn(("demo-auth", "admin", "ide"), mem_gib=12.0)
    assert "mlflow-db" not in no_ml

    # Prove all 4 bootstrappers execute concurrently (barrier would deadlock if sequential!)
    barrier = threading.Barrier(4, timeout=3.0)
    boot_fn = demo_mod["_bootstrap_consoles"]
    g = boot_fn.__globals__

    def _ok_sup(*_a: object, **_kw: object) -> None:
        barrier.wait()

    def _ok_om(*_a: object, **_kw: object) -> None:
        barrier.wait()

    def _ok_fr(*_a: object, **_kw: object) -> None:
        barrier.wait()

    def _fail_tab(*_a: object, **_kw: object) -> None:
        barrier.wait()
        raise RuntimeError("tabularis-sync-boom")

    with monkeypatch.context() as mp:
        mp.setitem(g, "_bootstrap_superset", _ok_sup)
        mp.setitem(g, "_bootstrap_openmetadata", _ok_om)
        mp.setitem(g, "_bootstrap_frappe", _ok_fr)
        mp.setitem(g, "_bootstrap_tabularis", _fail_tab)
        mp.setitem(g, "_bootstrap_ml", lambda *_a, **_kw: False)
        mp.setitem(g, "_docker_exec", lambda *_a, **_kw: subprocess.CompletedProcess([], 0))
        with pytest.raises(RuntimeError, match="tabularis-sync-boom"):
            boot_fn(tmp_path, {}, False, None)


def test_remote_validation_skips_local_compose_and_works_without_psycopg2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Remote verification targets must ignore client-local Compose stacks and import doctor without psycopg2."""
    import sys

    monkeypatch.setitem(sys.modules, "psycopg2", None)
    import importlib
    import eduoss.ops.doctor as doc_mod

    doc_mod = importlib.reload(doc_mod)
    assert doc_mod._psycopg2 is None
    assert doc_mod.check_backup_readiness({"EDUOSS_ENV": "demo"})

    import eduoss.verify.diamond_e2e as vd
    import eduoss.verify.redteam as sr
    from eduoss.core.env import detect_active_compose_project, is_remote_target

    assert is_remote_target("https://center-node.local") is True
    assert is_remote_target("https://localhost") is False
    assert vd._is_remote_target("https://center-node.local") is True
    assert (
        detect_active_compose_project(
            cmd_runner=lambda _c: subprocess.CompletedProcess([], 0, stdout="eduoss_demo-dagster-webserver-1\n"),
            target_base_url="https://center-node.local",
        )
        is None
    )
    assert (
        detect_active_compose_project(
            cmd_runner=lambda _c: subprocess.CompletedProcess([], 0, stdout="eduoss_demo-dagster-webserver-1\n"),
            target_base_url="https://localhost",
        )
        == "eduoss_demo"
    )
    assert callable(sr.main)


def test_console_provisioners_lakehouse_check_and_tabularis_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify check_lakehouse_complete and sync_tabularis_instance against real DuckDB & RPC state."""
    from eduoss.ops.provisioners import check_lakehouse_complete, sync_tabularis_instance

    db = tmp_path / "lh.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA raw_sis; CREATE TABLE raw_sis.sis_financial_aid_events AS SELECT 1 AS id;")
    con.execute("CREATE SCHEMA raw_external; CREATE TABLE raw_external.nsc_student_tracker AS SELECT 1 AS id;")
    con.execute("CREATE SCHEMA main_gold; CREATE TABLE main_gold.mart_cds_enrollment_admissions AS SELECT 1 AS id;")
    con.close()
    assert check_lakehouse_complete(str(db)) is False

    con2 = duckdb.connect(str(db))
    con2.execute("CREATE SCHEMA main_semantic; CREATE TABLE main_semantic.sem_enrollment_kpis AS SELECT 1 AS id;")
    con2.close()
    assert check_lakehouse_complete(str(db)) is True

    calls: list[tuple[str, str, dict[str, object] | None]] = []

    class _Resp:
        def __init__(self, payload: dict[str, object], ok: bool = True) -> None:
            self._payload = payload
            self.ok = ok

        def raise_for_status(self) -> None:
            assert self.ok

        def json(self) -> dict[str, object]:
            return self._payload

    class _FakeSession:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}
            self.cookies: list[object] = []

        def get(self, url: str, **_kw: object) -> _Resp:
            calls.append(("GET", url, None))
            return _Resp({"csrfToken": "tok-1"})

        def post(self, url: str, json: dict[str, object] | None = None, **_kw: object) -> _Resp:
            calls.append(("POST", url, json))
            if url.endswith("get_connections_with_groups"):
                return _Resp(
                    {
                        "data": {
                            "connections": [
                                {"id": "old-1", "name": "Stale"},
                                {"id": "provisioned-1", "name": "Keep", "params": {"read_only": False}},
                                {"id": "drift-1", "name": "DuckRO", "params": {"read_only": True}},
                                {"id": "match-1", "name": "PgRO", "params": {"read_only": True}},
                            ]
                        }
                    }
                )
            if url.endswith("get_config"):
                return _Resp({"data": {"theme": "", "followSystemTheme": True}})
            return _Resp({"ok": True})

    sync_tabularis_instance(
        "http://tabularis:8080",
        "admin@eduoss.local",
        [
            {"name": "Keep", "params": {"driver": "duckdb", "read_only": False}},
            {"name": "DuckRO", "params": {"driver": "duckdb", "read_only": False}},
            {"name": "PgRO", "params": {"driver": "postgresql", "read_only": True}},
        ],
        base_url="https://localhost",
        proxy_secret="secret",
        session_factory=_FakeSession,
    )
    deleted_ids = [p["id"] for m, u, p in calls if m == "POST" and u.endswith("delete_connection")]
    saved_names = [p["name"] for m, u, p in calls if m == "POST" and u.endswith("save_connection")]
    saved_cfgs = [p["config"] for m, u, p in calls if m == "POST" and u.endswith("save_config")]
    assert set(deleted_ids) == {"old-1", "provisioned-1", "drift-1"}
    assert saved_names == ["Keep", "DuckRO"]
    assert saved_cfgs == [{"theme": "tabularis-light", "followSystemTheme": False}]

    import requests
    import yaml

    import eduoss.ops.provisioners as cp

    assert cp._PROBE_TIMEOUT_S >= 30
    seen_timeouts: list[object] = []

    def _timeout_post(*_a: object, **kw: object) -> object:
        seen_timeouts.append(kw.get("timeout"))
        raise requests.ReadTimeout("cold start")

    class _TimeoutSession:
        def post(self, *a: object, **kw: object) -> object:
            return _timeout_post(*a, **kw)

    monkeypatch.setattr(cp.get_http_session(), "post", _timeout_post)
    monkeypatch.setattr(requests, "Session", _TimeoutSession)
    assert cp.check_superset_ready() is False
    assert cp.check_openmetadata_ready() is False
    assert cp.check_frappe_seeded() is False
    assert seen_timeouts == [cp._PROBE_TIMEOUT_S, cp._PROBE_TIMEOUT_S, cp._PROBE_TIMEOUT_S]

    dbt_proj = yaml.safe_load(
        (REPO_ROOT / "02-elt-and-orchestration/university_analytics/dbt_project.yml").read_text(encoding="utf-8")
    )
    seed_cfg = dbt_proj["seeds"]["university_analytics"]
    assert "fulltime_credit_threshold" in seed_cfg["seed_fte_rules"]["+column_types"]
    assert set(seed_cfg["seed_term_calendar_overrides"]["+column_types"]) == {
        "term_code",
        "career_code",
        "census_date",
        "midterm_date",
    }


def test_render_accreditation_matrix_without_git_and_readonly_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Evidence-as-Code rendering survives missing git and read-only repo paths."""
    import importlib

    fed_dir = str(REPO_ROOT / "06-federal-reporting-accreditation-plan")
    if fed_dir not in sys.path:
        sys.path.insert(0, fed_dir)
    ram = importlib.import_module("dbt_marts.render_accreditation_matrix")

    manifest_p = tmp_path / "manifest.json"
    results_p = tmp_path / "run_results.json"
    manifest_p.write_text(
        json.dumps(
            {
                "nodes": {
                    "model.university_analytics.mart_ipeds_retention": {
                        "name": "mart_ipeds_retention",
                        "meta": {"accreditation_standards": ["IPEDS_EF"], "domain_owner": "IR_Director", "ferpa_tier": "T2_Deidentified_Suppressed"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    results_p.write_text(
        json.dumps(
            {
                "metadata": {"invocation_id": "inv-1", "generated_at": "2027-01-01T00:00:00Z"},
                "results": [{"unique_id": "model.university_analytics.mart_ipeds_retention", "status": "success"}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("EDUOSS_IMAGE_TAG", "0.6.0")

    def _missing_git(*_a: object, **_kw: object) -> object:
        raise FileNotFoundError(2, "No such file or directory", "git")

    import eduoss.core.env as env_mod

    monkeypatch.setattr(env_mod.subprocess, "run", _missing_git)

    unwritable_out = tmp_path / "ro_parent" / "Accreditation-Evidence-Matrix.md"
    fallback_dir = tmp_path / "exports"
    written = ram.main(
        out_path=unwritable_out,
        manifest_path=manifest_p,
        run_results_path=results_p,
        fallback_export_dir=fallback_dir,
    )
    assert written == fallback_dir / "Accreditation-Evidence-Matrix.md"
    txt = written.read_text(encoding="utf-8")
    assert "Git Commit: `0.6.0`" in txt and "mart_ipeds_retention" in txt

    assets_src = (REPO_ROOT / "02-elt-and-orchestration" / "orchestration" / "assets_elt.py").read_text(encoding="utf-8")
    sensors_src = (REPO_ROOT / "02-elt-and-orchestration" / "orchestration" / "sensors.py").read_text(encoding="utf-8")
    assert "runpy" not in assets_src and "runpy" not in sensors_src
    assert "sync_openmetadata_governance([])" in assets_src


def test_backup_rollback_batched_inspect_and_dry_run_skips_docker(tmp_path: Path) -> None:
    r"""Verify collect_runtime_fingerprint batches image inspect and dry_run checkpoint avoids Docker CLI."""
    from eduoss.ops.backup_rollback import capture_upgrade_checkpoint, collect_runtime_fingerprint

    seen_cmds: list[list[str]] = []

    def _runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(cmd)
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="eduoss_demo-eduai-1=ghcr.io/division-labs/eduoss-app:0.4.0\n"
                "eduoss_demo-dagster-webserver-1=ghcr.io/division-labs/eduoss-app:0.4.0\n"
                "eduoss_demo-cookbook-1=ghcr.io/division-labs/eduoss-cookbook:0.4.0\n",
                stderr="",
            )
        if cmd[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="ghcr.io/division-labs/eduoss-app@sha256:aaa\nghcr.io/division-labs/eduoss-cookbook@sha256:bbb\n",
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    fp = collect_runtime_fingerprint(repo_root=tmp_path, cmd_runner=_runner)
    inspect_cmds = [c for c in seen_cmds if c[:3] == ["docker", "image", "inspect"]]
    assert len(inspect_cmds) == 1  # single batched inspect for 2 unique images across 3 containers
    assert fp["service_digests"]["eduoss_demo-eduai-1"] == "ghcr.io/division-labs/eduoss-app@sha256:aaa"
    assert fp["service_digests"]["eduoss_demo-dagster-webserver-1"] == "ghcr.io/division-labs/eduoss-app@sha256:aaa"
    assert fp["service_digests"]["eduoss_demo-cookbook-1"] == "ghcr.io/division-labs/eduoss-cookbook@sha256:bbb"

    # dry_run=True without cmd_runner skips live docker CLI calls completely
    seen_cmds.clear()
    dry_ckpt = capture_upgrade_checkpoint(repo_root=tmp_path, dry_run=True)
    assert dry_ckpt["dry_run"] is True and not seen_cmds


def test_demo_reset_cleans_stale_dlt_staging_and_duckdb(tmp_path: Path) -> None:
    """Verify _clean_demo_data_artifacts clears all regenerable data/ state (including data/cookbook) while preserving docs/cookbook."""
    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "stack.py"))
    d_dir = tmp_path / "data"
    (d_dir / ".dlt-staging" / "pipelines").mkdir(parents=True)
    (d_dir / ".dlt-staging" / "pipelines" / "stale.json").write_text("{}", encoding="utf-8")
    (d_dir / ".tmp").mkdir(parents=True)
    (d_dir / "bi").mkdir(parents=True)
    (d_dir / "bi" / "university_lakehouse_bi.duckdb").write_text("stale_bi", encoding="utf-8")
    (d_dir / "audit").mkdir(parents=True)
    (d_dir / "audit" / "ai_query_audit.jsonl").write_text("{}", encoding="utf-8")
    (d_dir / "university_lakehouse.duckdb").write_text("stale", encoding="utf-8")
    (d_dir / ".synthetic_initialized").write_text("stale", encoding="utf-8")
    (d_dir / "cookbook").mkdir(parents=True)
    (d_dir / "cookbook" / "stale.html").write_text("stale", encoding="utf-8")
    (tmp_path / "docs" / "cookbook").mkdir(parents=True)
    (tmp_path / "docs" / "cookbook" / "index.md").write_text("keep", encoding="utf-8")
    demo_mod["_clean_demo_data_artifacts"](tmp_path)
    assert not (d_dir / ".dlt-staging").exists()
    assert not (d_dir / ".tmp").exists()
    assert not (d_dir / "bi").exists()
    assert not (d_dir / "audit").exists()
    assert not (d_dir / "cookbook").exists()
    assert not (d_dir / "university_lakehouse.duckdb").exists()
    assert not (d_dir / ".synthetic_initialized").exists()
    assert (tmp_path / "docs" / "cookbook" / "index.md").is_file()


def test_tabularis_capabilities_guard_and_demo_tls_probe_uses_base_url() -> None:
    """Verify TabularisCapabilities rejects analyst OLTP write and demo_up probes base_url over strict TLS."""
    from eduoss.ops.provisioners import TabularisCapabilities, build_tabularis_connection_specs

    adm = build_tabularis_connection_specs("admin", pg_db="sis_oltp", pg_pw="pw")
    ana = build_tabularis_connection_specs("analyst", pg_db="sis_oltp")
    assert len(adm) == 4 and adm[0]["params"]["host"] == "sis-postgres"
    assert len(ana) == 3 and all(s["params"].get("host") != "sis-postgres" for s in ana)
    assert ana[0]["params"]["read_only"] is True
    assert ana[1]["params"]["read_only"] is False
    assert ana[2]["params"]["database"].endswith("university_lakehouse_analyst.duckdb")

    with pytest.raises(ValueError, match="never enable direct OLTP write"):
        build_tabularis_connection_specs(
            "analyst",
            pg_db="sis_oltp",
            capabilities=TabularisCapabilities(allow_oltp_write=True),
        )

    demo_src = (REPO_ROOT / "eduoss" / "ops" / "stack.py").read_text(encoding="utf-8")
    assert 'f"{base_url}/caddy-healthz"' in demo_src
    assert 'f"{base_url}/dex/.well-known/openid-configuration"' in demo_src
    assert "https://127.0.0.1/caddy-healthz" not in demo_src


def test_makefile_streamlined_grammar_and_distclean_safety(tmp_path: Path) -> None:
    """Verify streamlined Makefile sections, 7 GHCR images, complete runtime cleanup, and safe distclean dry-run."""
    from eduoss.cli import clean_runtime_data, cmd_clean, cmd_distclean

    mk = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    for img in (
        "eduoss-app",
        "eduoss-bootstrap",
        "eduoss-superset",
        "eduoss-cookbook",
        "eduoss-mlflow",
        "eduoss-tabularis",
        "eduoss-vscodium",
    ):
        assert img in mk
    assert "distclean:" in mk and "##@ Turnkey Lifecycle & Cleanup" in mk
    assert "pinned 10-seam" not in mk

    # Verify clean_runtime_data clears all regenerable data/ state (including data/cookbook) and nested .dagster
    for rel in (
        "data/bi/bi.duckdb",
        "data/analyst/anl.duckdb",
        "data/cookbook/site/index.html",
        "data/audit/ai.jsonl",
        "data/exports/ml/out.parquet",
        "data/university_lakehouse.duckdb",
        "02-elt-and-orchestration/.dagster/state",
        "02-elt-and-orchestration/data/tmp",
        "logs/app.log",
    ):
        fp = tmp_path / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text("x", encoding="utf-8")
    clean_runtime_data(tmp_path)
    assert not (tmp_path / "data" / "analyst").exists()
    assert not (tmp_path / "data" / "cookbook").exists()
    assert not (tmp_path / "data" / "university_lakehouse.duckdb").exists()
    assert not (tmp_path / "02-elt-and-orchestration" / ".dagster").exists()

    # Verify cmd_clean clears data/cookbook and __pycache__ outside .venv without removing .venv files
    (tmp_path / "data" / "cookbook" / "site").mkdir(parents=True)
    (tmp_path / "data" / "cookbook" / "site" / "index.html").write_text("stale", encoding="utf-8")
    (tmp_path / "pkg" / "__pycache__").mkdir(parents=True)
    (tmp_path / "pkg" / "__pycache__" / "a.pyc").write_bytes(b"1")
    (tmp_path / ".venv" / "lib" / "__pycache__").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "__pycache__" / "keep.pyc").write_bytes(b"1")
    assert cmd_clean(tmp_path) == 0
    assert not (tmp_path / "data" / "cookbook").exists()
    assert not (tmp_path / "pkg" / "__pycache__").exists()
    assert (tmp_path / ".venv" / "lib" / "__pycache__" / "keep.pyc").is_file()

    # Verify cmd_distclean(confirm=False) is a non-destructive dry run
    keep = tmp_path / "untracked.txt"
    keep.write_text("keep", encoding="utf-8")
    assert cmd_distclean(tmp_path, confirm=False) == 0
    assert keep.is_file()


def test_bootstrap_rollover_layers_and_dev_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Verify 3-layer production rollover gating, EDUOSS_BLUEPRINT_DIR overrides, and ephemeral bootstrap dev mount."""
    from eduoss.ops.provisioners import should_skip_synthetic_sis
    from eduoss.core.env import resolve_blueprint_path

    monkeypatch.delenv("EDUOSS_ENV", raising=False)
    monkeypatch.delenv("EDUOSS_SECURITY_PROFILE", raising=False)
    monkeypatch.delenv("SOURCE_MODE", raising=False)
    assert should_skip_synthetic_sis(tmp_path) is False

    monkeypatch.setenv("EDUOSS_ENV", "production")
    assert should_skip_synthetic_sis(tmp_path) is True

    monkeypatch.setenv("EDUOSS_ENV", "demo")
    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "standup")
    assert should_skip_synthetic_sis(tmp_path) is True

    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "demo")
    monkeypatch.setenv("SOURCE_MODE", "campus")
    assert should_skip_synthetic_sis(tmp_path) is True

    monkeypatch.setenv("SOURCE_MODE", "synthetic")
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / ".campus_initialized").write_text("ok", encoding="utf-8")
    assert should_skip_synthetic_sis(tmp_path) is True

    override_dir = tmp_path / "campus-overrides"
    override_file = override_dir / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml"
    override_file.parent.mkdir(parents=True, exist_ok=True)
    override_file.write_text("terms: []\n", encoding="utf-8")
    monkeypatch.setenv("EDUOSS_BLUEPRINT_DIR", str(override_dir))
    assert resolve_blueprint_path("03-data-governance/glossary/higher_ed_business_glossary.yaml", tmp_path) == override_file.resolve()
    assert resolve_blueprint_path("03-data-governance/glossary/missing.yaml", tmp_path) == (
        tmp_path / "03-data-governance/glossary/missing.yaml"
    )
    # Path traversal outside EDUOSS_BLUEPRINT_DIR falls back to repo root
    assert resolve_blueprint_path("../outside.yaml", tmp_path) == tmp_path / "../outside.yaml"

    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "stack.py"))
    assert demo_mod["_bootstrap_compose_files"](REPO_ROOT, dev_mount=False) == ()
    assert demo_mod["_bootstrap_compose_files"](REPO_ROOT, dev_mount=True) == ("deploy/docker-compose.dev.yml",)


def test_remote_testing_cli_host_binding_ca_fingerprint_and_ollama_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify --host remote binding, CA SHA-256 fingerprint, thin remote-qa bootstrap, and verify_remote gates."""
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from eduoss.ops import transition_standup as ts
    from eduoss.verify import remote as vr

    # 1. verify_remote rejects plaintext http:// and normalizes https:// origins
    with pytest.raises(ValueError, match="https://"):
        vr.validate_remote_base_url("http://demo.university.edu")
    assert vr.validate_remote_base_url("https://demo.university.edu/") == "https://demo.university.edu"

    # 2. Ollama external port check skips loopback, passes when remote :11434 is blocked, fails when reachable
    assert vr.check_remote_ollama_blocked("https://localhost")["passed"] is True

    import requests

    def _conn_refused(*_a: object, **_kw: object) -> object:
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(vr.get_http_session(), "get", _conn_refused)
    assert vr.check_remote_ollama_blocked("https://demo.university.edu")["passed"] is True

    class _ExposedResp:
        status_code = 200

    monkeypatch.setattr(vr.get_http_session(), "get", lambda *_a, **_kw: _ExposedResp())
    exposed = vr.check_remote_ollama_blocked("https://demo.university.edu")
    assert exposed["passed"] is False and "SECURITY FAIL" in str(exposed["detail"])

    # 3. Remote command suite enforces --strict-tls on browser E2E
    cmds = dict(vr.build_remote_suite_commands(python_bin="py", base_url="https://demo.university.edu", mode="standup", browser="msedge"))
    assert "--strict-tls" in cmds["portal_browser_e2e"]
    assert "eduoss.verify.diamond_e2e" in cmds["diamond_e2e"]
    assert "eduoss.verify.redteam" in cmds["security_redteam"]

    # 4. export_caddy_root_ca computes colon-separated SHA-256 fingerprint for out-of-band client verification
    key = ec.generate_private_key(ec.SECP256R1())
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "EduOSS Test Root CA")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    out_crt = tmp_path / "root.crt"
    out_crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    seen_srcs: list[str] = []

    def _fake_docker_cp(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        seen_srcs.append(cmd[2])
        # Simulate local demo-tls mount where /data/caddy/pki/.../root.crt is absent and /etc/caddy/demo-ca/root.crt exists
        if cmd[2].endswith("/etc/caddy/demo-ca/root.crt"):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 1, "", "No such file")

    monkeypatch.setattr(ts.subprocess, "run", _fake_docker_cp)
    exported = ts.export_caddy_root_ca(repo_root=tmp_path, out_path=out_crt)
    assert exported["exported"] is True
    assert len(seen_srcs) == 2 and seen_srcs[1].endswith("/etc/caddy/demo-ca/root.crt")
    fp = str(exported["sha256_fingerprint"])
    assert len(fp.split(":")) == 32

    # 4b. run_remote_verification records structured failure when --ca-cert path does not exist (no uncaught OSError)
    def _missing_ca_bundle(*_a: object, **_kw: object) -> object:
        raise OSError("Could not find a suitable TLS CA certificate bundle")

    monkeypatch.setattr(vr.get_http_session(), "get", _missing_ca_bundle)
    missing_ca = vr.run_remote_verification(
        base_url="https://localhost",
        ca_cert=str(tmp_path / "does-not-exist.crt"),
        skip_browser=True,
    )
    assert missing_ca["passed"] is False
    assert missing_ca["steps"][0]["check"] == "strict_https_healthz"
    assert missing_ca["steps"][0]["passed"] is False

    # 4c. verify_remote accepts --mode auto (default Makefile DIAMOND_MODE) and resolves demo vs standup
    monkeypatch.setenv("EDUOSS_ENV", "demo")
    monkeypatch.delenv("EDUOSS_SECURITY_PROFILE", raising=False)
    assert vr.resolve_remote_mode("auto") == "demo"
    monkeypatch.setenv("EDUOSS_ENV", "production")
    assert vr.resolve_remote_mode("auto") == "standup"
    monkeypatch.setenv("EDUOSS_ENV", "demo")
    assert vr.resolve_remote_mode("standup") == "standup"

    # 4d. verify_remote expands ~ in --ca-cert and resolve_local_ca_verify never uses loopback demo CA for remote hosts
    from eduoss.core.env import resolve_local_ca_verify

    expanded = vr.normalize_ca_cert_path("~/Downloads/eduoss-caddy-root-ca.crt")
    assert expanded is not None and not expanded.startswith("~") and expanded.endswith("eduoss-caddy-root-ca.crt")

    fake_home = tmp_path / "home"
    loopback_ca = fake_home / ".eduoss" / "demo-tls" / "root.crt"
    loopback_ca.parent.mkdir(parents=True)
    loopback_ca.write_text("loopback-ca", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    assert resolve_local_ca_verify(tmp_path, {"EDUOSS_DOMAIN": "localhost"}) == str(loopback_ca)
    assert resolve_local_ca_verify(tmp_path, {"EDUOSS_DOMAIN": "demo.university.edu"}) is True
    remote_exported = tmp_path / "data" / "exports" / "eduoss-caddy-root-ca.crt"
    remote_exported.parent.mkdir(parents=True)
    remote_exported.write_text("remote-ca", encoding="utf-8")
    assert resolve_local_ca_verify(tmp_path, {"EDUOSS_DOMAIN": "demo.university.edu"}) == str(remote_exported)

    # 4e. pyproject.toml remote-qa extra includes all transitive deps required by verify-remote suites
    import tomllib

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    remote_qa_deps = " ".join(pyproject["project"]["optional-dependencies"]["remote-qa"]).lower()
    for pkg in ("requests", "cryptography", "playwright", "pydantic", "pyyaml", "python-dotenv", "sqlglot", "duckdb", "minio"):
        assert pkg in remote_qa_deps

    # 5. demo_up --host binds EDUOSS_DOMAIN and portal_url cleanly in dry-run
    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "stack.py"))
    (tmp_path / ".env").write_text("EDUOSS_DOMAIN=localhost\n", encoding="utf-8")
    plan = demo_mod["demo_up"](repo_root=tmp_path, host="demo.university.edu", open_browser=False, dry_run=True)
    assert plan["portal_url"] == "https://demo.university.edu/"


def test_m290_governance_manifest_superset_decomposition_and_caddy_snippets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Verify #290 single governance manifest loader, Superset package split, and Caddy RBAC snippet consolidation."""
    import importlib

    from eduoss.contracts.governance import load_governance_manifest

    # 1. Governance manifest unifies schema.yml, glossary, column catalog, blueprint overrides & 3-tier PII separation
    gov = load_governance_manifest(repo_root=REPO_ROOT, prefer_manifest=False)
    assert gov.manifest_loaded is False
    assert "main_semantic.sem_enrollment_kpis" in gov.get_bi_eligible_models()
    assert "main_gold.mart_acts_cohort_extract" not in gov.get_bi_eligible_models()
    allowed_ai, restricted_ai = gov.get_ai_sensitivity_catalog()
    assert "main_semantic.sem_enrollment_kpis" in allowed_ai
    assert "mart_acts_cohort_extract" in restricted_ai
    assert "student_campus_code" in gov.column_descriptions
    assert len(gov.glossary_terms) >= 15 and gov.glossary_tag_map

    # Direct PII blocked from exiting models while pseudonymous join keys & geospatial quasi-identifiers stay allowed
    assert {"legal_first_name", "ssn_hash", "university_id", "birth_date"} <= gov.direct_pii_columns
    assert "student_key" not in gov.direct_pii_columns and "person_key" not in gov.direct_pii_columns
    assert "home_county_fips" in gov.quasi_identifier_columns and "home_county_fips" not in gov.direct_pii_columns

    # Blueprint override via EDUOSS_BLUEPRINT_DIR flows through load_governance_manifest()
    bp = tmp_path / "bp"
    custom_cat = bp / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"
    custom_cat.parent.mkdir(parents=True)
    custom_cat.write_text(
        "version: '1.0'\ncolumns:\n  custom_direct_id:\n    description: Custom PII\n    regimes:\n      - pii\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EDUOSS_BLUEPRINT_DIR", str(bp))
    gov_override = load_governance_manifest(repo_root=REPO_ROOT, prefer_manifest=False)
    assert "custom_direct_id" in gov_override.direct_pii_columns
    monkeypatch.delenv("EDUOSS_BLUEPRINT_DIR", raising=False)

    # 2. Superset package decomposition: thin CLI + clean submodules
    bi_root = str(REPO_ROOT / "04-bi-and-analytics")
    if bi_root not in sys.path:
        sys.path.insert(0, bi_root)
    boot_lines = (REPO_ROOT / "04-bi-and-analytics/superset/bootstrap_superset.py").read_text(encoding="utf-8").splitlines()
    assert len(boot_lines) < 120 and any("--snapshot-only" in ln for ln in boot_lines)
    for mod_name in ("superset.duckdb_snapshots", "superset.client", "superset.dashboard_specs", "superset.rbac"):
        importlib.import_module(mod_name)
    specs_mod = importlib.import_module("superset.dashboard_specs")
    for fn_name in (
        "register_certified_datasets",
        "build_tab1_enrollment_charts",
        "build_tab2_retention_charts",
        "build_tab3_bottlenecks_charts",
        "build_tab4_net_tuition_charts",
        "build_tab5_admissions_grad_charts",
        "build_tab6_planning_refresh_charts",
        "build_dashboard_position_json",
        "provision_certified_dashboard",
    ):
        assert hasattr(specs_mod, fn_name), f"Missing {fn_name} in superset.dashboard_specs"

    # 3. Caddy RBAC snippets are single-source in both Caddyfiles and delegate to standalone authz-pdp:8503 (#293)
    for cname in ("deploy/Caddyfile", "deploy/Caddyfile.subdomains"):
        ctxt = (REPO_ROOT / cname).read_text(encoding="utf-8")
        for snippet in ("(eduoss_edge_strip)", "(eduoss_pdp_auth)", "(require_admin)", "(require_ops)", "(require_ide)", "(require_governance)", "(eduoss_tabularis_headers)"):
            assert snippet in ctxt, f"{snippet} missing from {cname}"
        assert ctxt.count("forward_auth authz-pdp:8503") == 1, f"Duplicate authz-pdp forward_auth in {cname}"
        assert ctxt.count("import eduoss_pdp_auth console:dagster:read") == 1, f"Duplicate ops PDP guard in {cname}"
        assert ctxt.count("import eduoss_pdp_auth console:governance:read") == 1, f"Duplicate gov PDP guard in {cname}"
        assert ctxt.count("import eduoss_pdp_auth console:vscodium:read") == 1, f"Duplicate ide PDP guard in {cname}"
