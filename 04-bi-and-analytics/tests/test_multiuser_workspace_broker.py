"""Tests for Multi-user Workspace Broker, office/home isolation, and per-user EduAI/Tabularis."""

from __future__ import annotations

import json
import socket
import stat
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.ops.minio_iam import build_office_iam_policy
from eduoss.contracts.provision import (
    EduossProvisionConfig,
    OfficeWorkspaceSpec,
    UserQuotaConfig,
    provision_to_env_overrides,
)
from eduoss.ops.workspace_broker import (
    BrokerConfig,
    DockerSocketProxyClient,
    MountSource,
    WorkspaceManager,
    _sanitize_header_pair,
    _sanitize_request_target,
    create_broker_server,
    derive_user_slug,
    resolve_runtime_topology,
    validate_allowed_image,
)


class _FakeDockerProxy:
    """In-memory mock of DockerSocketProxyClient for deterministic multi-user lifecycle tests."""

    def __init__(self, self_inspect: dict[str, Any] | None = None) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.specs: dict[str, dict[str, Any]] = {}
        self.stopped: list[str] = []
        self.removed: list[str] = []
        self.self_inspect = self_inspect

    def inspect_container(self, name: str) -> dict[str, Any] | None:
        if name == socket.gethostname() and self.self_inspect is not None:
            return self.self_inspect
        return self.containers.get(name)

    def create_container(self, name: str, spec: dict[str, Any]) -> str:
        self.specs[name] = spec
        self.containers[name] = {
            "Id": f"cid-{name}",
            "State": {"Running": False},
            "Config": {"Labels": dict(spec.get("Labels") or {})},
        }
        return f"cid-{name}"

    def start_container(self, name: str) -> None:
        self.containers[name]["State"]["Running"] = True

    def stop_container(self, name: str, timeout_s: int = 10) -> None:
        self.stopped.append(name)
        if name in self.containers:
            self.containers[name]["State"]["Running"] = False

    def remove_container(self, name: str, force: bool = True) -> None:
        self.removed.append(name)
        self.containers.pop(name, None)


def _sample_broker_cfg(tmp_path: Path) -> BrokerConfig:
    return BrokerConfig(
        docker_host="tcp://docker-socket-proxy:2375",
        vscodium_image="ghcr.io/division-labs/eduoss-vscodium:0.5.0",
        tabularis_image="ghcr.io/division-labs/eduoss-tabularis:0.5.0",
        internal_network="eduoss_demo_eduoss_data_internal",
        users_root=tmp_path / "users",
        offices_root=tmp_path / "offices",
        bi_data_root=tmp_path / "bi_data",
        users_mount=MountSource(mount_type="volume", source="eduoss_demo_workspace_users"),
        offices_mount=MountSource(mount_type="volume", source="eduoss_demo_workspace_offices"),
        bi_data_mount=MountSource(mount_type="bind", source="/host/project/data/bi"),
        offices=(
            OfficeWorkspaceSpec(
                office_id="institutional-research",
                display_name="Institutional Research",
                oidc_groups=["ir-analysts"],
                shared_quota_gb=50.0,
                minio_prefix="offices/institutional-research/",
                pgbouncer_role="role_ir_analyst",
            ),
            OfficeWorkspaceSpec(
                office_id="engineering-dean",
                display_name="College of Engineering",
                oidc_groups=["eng-deans"],
                shared_quota_gb=25.0,
                minio_prefix="offices/engineering-dean/",
                pgbouncer_role="role_dean_engineering",
            ),
        ),
        quotas=UserQuotaConfig(
            max_cpu=1.5,
            max_memory_gb=2.0,
            pids_limit=192,
            private_storage_gb=15.0,
            idle_timeout_minutes=30,
        ),
        tabularis_proxy_secret="test-proxy-secret-at-least-32-bytes-long",
        office_minio_creds=(("institutional-research", "office-ir-ak", "office-ir-sk"),),
    )


def test_provision_schema_offices_quotas_and_multiuser_upstreams() -> None:
    cfg = EduossProvisionConfig.model_validate(
        {
            "mode": "sandbox",
            "runtime": {"profiles": ["admin", "ide", "multiuser"]},
            "offices": [
                {
                    "office_id": "ir-office",
                    "oidc_groups": ["IR-Analysts"],
                    "shared_quota_gb": 40.0,
                    "pgbouncer_role": "role_ir_analyst",
                }
            ],
            "user_quotas": {
                "max_cpu": 2.0,
                "max_memory_gb": 4.0,
                "pids_limit": 256,
                "private_storage_gb": 20.0,
                "idle_timeout_minutes": 60,
            },
        }
    )
    env = provision_to_env_overrides(cfg)
    assert env["EDUOSS_IDE_UPSTREAM"] == "workspace-broker:8090"
    assert env["EDUOSS_DBA_ADMIN_UPSTREAM"] == "workspace-broker:8091"
    assert env["EDUOSS_DBA_ANALYST_UPSTREAM"] == "workspace-broker:8091"
    assert "ir\\-analysts" in env["EDUOSS_IDE_GROUP_REGEX"].lower()
    assert env["EDUOSS_USER_MAX_CPU"] == "2.0"
    assert env["EDUOSS_USER_MAX_MEMORY_GB"] == "4.0"
    assert env["EDUOSS_USER_IDLE_TIMEOUT_MINUTES"] == "60"
    parsed = json.loads(env["EDUOSS_OFFICES_JSON"])
    assert len(parsed) == 1 and parsed[0]["minio_prefix"] == "offices/ir-office/"

    # Single-user profile keeps routing directly to vscodium:8080 and shared tabularis
    single_cfg = EduossProvisionConfig.model_validate({"mode": "demo", "runtime": {"profiles": ["demo-auth", "ide"]}})
    single_env = provision_to_env_overrides(single_cfg)
    assert single_env["EDUOSS_IDE_UPSTREAM"] == "vscodium:8080"
    assert single_env["EDUOSS_DBA_ADMIN_UPSTREAM"] == "tabularis:8080"
    assert single_env["EDUOSS_DBA_ANALYST_UPSTREAM"] == "tabularis-analyst:8080"

    # Reject duplicate office_id and unsafe minio_prefix traversal
    with pytest.raises(ValueError, match="unique"):
        EduossProvisionConfig.model_validate(
            {
                "offices": [
                    {"office_id": "dup-office", "oidc_groups": ["g1"]},
                    {"office_id": "dup-office", "oidc_groups": ["g2"]},
                ]
            }
        )
    with pytest.raises(ValueError, match="traversal"):
        OfficeWorkspaceSpec(office_id="bad", oidc_groups=["g1"], minio_prefix="../secrets/")


def test_runtime_mount_introspection_and_office_minio_policy(tmp_path: Path) -> None:
    cfg = _sample_broker_cfg(tmp_path)
    fake_self = {
        "Mounts": [
            {"Type": "volume", "Name": "custom_proj_workspace_users", "Destination": str(cfg.users_root)},
            {"Type": "volume", "Name": "custom_proj_workspace_offices", "Destination": str(cfg.offices_root)},
            {"Type": "bind", "Source": "/Users/test/EduOSS/data/bi", "Destination": str(cfg.bi_data_root)},
        ],
        "NetworkSettings": {"Networks": {"custom_proj_eduoss_data_internal": {}, "custom_proj_eduoss_socket_proxy": {}}},
    }
    resolved = resolve_runtime_topology(cfg, _FakeDockerProxy(self_inspect=fake_self))  # type: ignore[arg-type]
    assert resolved.users_mount == MountSource("volume", "custom_proj_workspace_users")
    assert resolved.offices_mount == MountSource("volume", "custom_proj_workspace_offices")
    assert resolved.bi_data_mount == MountSource("bind", "/Users/test/EduOSS/data/bi")
    assert resolved.internal_network == "custom_proj_eduoss_data_internal"

    policy = build_office_iam_policy("institutional-research", "offices/institutional-research/")
    stmt_dump = json.dumps(policy)
    assert "offices/institutional-research/*" in stmt_dump
    assert "arn:aws:s3:::lakehouse-gold/*" in stmt_dump


def test_two_analysts_isolated_ide_tabularis_office_rbac_quotas_and_idle_reap(tmp_path: Path) -> None:
    cfg = _sample_broker_cfg(tmp_path)
    docker = _FakeDockerProxy()
    provisioned_calls: list[tuple[str, str, bool, tuple[str, ...]]] = []
    mgr = WorkspaceManager(
        cfg,
        docker_client=docker,  # type: ignore[arg-type]
        readiness_probe=lambda _h, _p, _t, _k=None: True,
        tabularis_provisioner=lambda cname, em, adm, offs: provisioned_calls.append(
            (cname, em, adm, tuple(o.office_id for o in offs))
        ),
    )

    with pytest.raises(ValueError, match="Blocked disallowed workspace image"):
        validate_allowed_image("alpine:latest", cfg.vscodium_image, "eduoss-vscodium")
    with pytest.raises(ValueError, match="Direct /var/run/docker.sock"):
        DockerSocketProxyClient("unix:///var/run/docker.sock")

    # Spawn isolated IDE and Tabularis containers for two concurrent analysts
    t0 = 1000.0
    alice_ide = mgr.ensure_workspace(email="Alice@University.edu", groups=("ir-analysts",), kind="ide", now_mono=t0)
    bob_ide = mgr.ensure_workspace(email="Bob@University.edu", groups=("ir-analysts", "eng-deans"), kind="ide", now_mono=t0)
    alice_tab = mgr.ensure_workspace(email="Alice@University.edu", groups=("ir-analysts",), kind="tabularis", now_mono=t0)
    bob_tab = mgr.ensure_workspace(email="Bob@University.edu", groups=("ir-analysts", "eng-deans"), kind="tabularis", now_mono=t0)

    assert alice_ide.uid != bob_ide.uid
    assert alice_ide.container_name != bob_ide.container_name
    assert alice_tab.container_name != bob_tab.container_name
    assert len(provisioned_calls) == 2
    assert alice_ide.office_ids == ("institutional-research",)
    assert bob_ide.office_ids == ("institutional-research", "engineering-dean")

    # Verify 0700 isolated IDE & Tabularis subtrees and 02770 shared office dir on disk
    alice_ide_dir = cfg.users_root / alice_ide.uid / "ide"
    bob_ide_dir = cfg.users_root / bob_ide.uid / "ide"
    alice_tab_dir = cfg.users_root / alice_tab.uid / "tabularis"
    assert stat.S_IMODE(alice_ide_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(alice_tab_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((cfg.offices_root / "institutional-research").stat().st_mode) == 0o2770
    (alice_ide_dir / "projects" / "alice_secret.py").write_text("x = 1\n", encoding="utf-8")
    assert not (bob_ide_dir / "projects" / "alice_secret.py").exists()

    # Verify native VolumeOptions.Subpath mounts, CIS hardening, office MinIO key, and non-admin Tabularis lock
    alice_ide_spec = docker.specs[alice_ide.container_name]
    bob_ide_spec = docker.specs[bob_ide.container_name]
    alice_tab_spec = docker.specs[alice_tab.container_name]

    hc = alice_ide_spec["HostConfig"]
    assert alice_ide_spec["User"] == "1000:1000"
    assert hc["Privileged"] is False and hc["ReadonlyRootfs"] is True
    assert hc["CapDrop"] == ["ALL"] and hc["CapAdd"] == []
    assert "no-new-privileges:true" in hc["SecurityOpt"]
    assert hc["NanoCpus"] == 1_500_000_000 and hc["Memory"] == 2 * 1024**3 and hc["PidsLimit"] == 192
    assert "/home/eduoss/.twinny" in hc["Tmpfs"]

    alice_mounts = {m["Target"]: m for m in hc["Mounts"]}
    bob_mounts = {m["Target"]: m for m in bob_ide_spec["HostConfig"]["Mounts"]}
    assert alice_mounts["/app/data/bi"] == {"Type": "bind", "Source": "/host/project/data/bi", "Target": "/app/data/bi", "ReadOnly": True}
    assert alice_mounts["/home/eduoss/workspace/projects"]["VolumeOptions"]["Subpath"] == f"{alice_ide.uid}/ide/projects"
    assert alice_mounts["/home/eduoss/workspace/exports"]["VolumeOptions"]["Subpath"] == f"{alice_ide.uid}/tabularis/exports"
    assert "/home/eduoss/workspace/offices/institutional-research" in alice_mounts
    assert "/home/eduoss/workspace/offices/engineering-dean" not in alice_mounts
    assert "/home/eduoss/workspace/offices/engineering-dean" in bob_mounts
    assert "AWS_ACCESS_KEY_ID=office-ir-ak" in alice_ide_spec["Env"]
    assert not any("MINIO_ROOT_" in e for e in alice_ide_spec["Env"])
    assert any(e.startswith("OLLAMA_HOST=http://caddy:11434") for e in alice_ide_spec["Env"])
    assert any(e.startswith("EDUOSS_IDE_OLLAMA_HOST=") for e in alice_ide_spec["Env"])
    assert any(e.startswith("EDUOSS_IDE_OLLAMA_MODEL=") for e in alice_ide_spec["Env"])
    assert any(e.startswith("EDUOSS_RAG_EMBED_MODEL=") for e in alice_ide_spec["Env"])
    assert any(e.startswith("EDUOSS_ENABLE_AI=") for e in alice_ide_spec["Env"])

    tab_mounts = {m["Target"]: m for m in alice_tab_spec["HostConfig"]["Mounts"]}
    assert alice_tab_spec["User"] == "10001:10001"
    assert tab_mounts["/data"]["VolumeOptions"]["Subpath"] == f"{alice_tab.uid}/tabularis/data"
    assert tab_mounts["/ro-data"] == {"Type": "bind", "Source": "/host/project/data/bi", "Target": "/ro-data", "ReadOnly": True}
    assert "TABULARIS_ALLOW_HIGH_RISK=false" in alice_tab_spec["Env"]
    assert "--connection-mode" in alice_tab_spec["Cmd"] and "managed-only" in alice_tab_spec["Cmd"]
    assert any(e.startswith("TABULARIS_PROVISIONING_TOKEN=") for e in alice_tab_spec["Env"])

    # Admin Tabularis containers enable high-risk admin tools & standalone connections;
    # analyst_allow_high_risk=True isolates per-user L2 DuckDB without exposing DBA Postgres credentials
    admin_tab = mgr.ensure_workspace(email="Admin1@University.edu", groups=("eduoss-admin",), kind="tabularis", now_mono=t0)
    admin_tab_spec = docker.specs[admin_tab.container_name]
    assert "TABULARIS_ALLOW_HIGH_RISK=true" in admin_tab_spec["Env"]
    assert "--connection-mode" not in admin_tab_spec["Cmd"]

    demo_cfg = BrokerConfig(**{**cfg.__dict__, "analyst_allow_high_risk": True})
    demo_mgr = WorkspaceManager(demo_cfg, docker_client=docker, readiness_probe=lambda *_a: True, tabularis_provisioner=lambda *_a: None)  # type: ignore[arg-type]
    demo_tab = demo_mgr.ensure_workspace(email="AnalystDemo@University.edu", groups=("ir-analysts",), kind="tabularis", now_mono=t0)
    demo_tab_spec = docker.specs[demo_tab.container_name]
    assert "TABULARIS_ALLOW_HIGH_RISK=true" in demo_tab_spec["Env"]
    assert "--connection-mode" not in demo_tab_spec["Cmd"]

    # Unauthorized user is rejected fail-closed
    with pytest.raises(PermissionError, match="Forbidden"):
        mgr.ensure_workspace(email="guest@external.org", groups=("public-visitor",), kind="ide", now_mono=t0)

    # Storage quota check fails closed when private dir exceeds limit
    tight_cfg = BrokerConfig(**{**cfg.__dict__, "quotas": UserQuotaConfig(private_storage_gb=1.0)})
    tight_mgr = WorkspaceManager(tight_cfg, docker_client=docker, readiness_probe=lambda *_a: True)  # type: ignore[arg-type]
    big_file = alice_ide_dir / "projects" / "huge.bin"
    with big_file.open("wb") as fh:
        fh.seek(1024**3 + 1024)
        fh.write(b"\0")
    with pytest.raises(OverflowError, match="quota exceeded"):
        tight_mgr.ensure_workspace(email="Alice@University.edu", groups=("ir-analysts",), kind="ide", now_mono=t0)
    big_file.unlink()

    # Idle reaper removes Alice's idle containers while keeping active Bob & preserving Alice's files
    mgr.touch_workspace(bob_ide.key, now_mono=t0 + 1700.0)
    mgr.touch_workspace(bob_tab.key, now_mono=t0 + 1700.0)
    reaped = mgr.reap_idle_workspaces(now_mono=t0 + 1850.0)
    assert set(reaped) == {alice_ide.container_name, alice_tab.container_name, admin_tab.container_name}
    assert (alice_ide_dir / "projects" / "alice_secret.py").is_file()


def test_workspace_broker_dual_http_and_websocket_proxy_roundtrip(tmp_path: Path) -> None:
    cfg = _sample_broker_cfg(tmp_path)
    docker = _FakeDockerProxy()

    class _UpstreamHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.headers.get("Upgrade", "").lower() == "websocket":
                self.connection.sendall(
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: websocket\r\n"
                    b"Connection: Upgrade\r\n\r\n"
                )
                msg = self.connection.recv(1024)
                if msg:
                    self.connection.sendall(b"echo:" + msg)
                return
            payload = json.dumps(
                {
                    "path": self.path,
                    "host": self.headers.get("Host", ""),
                    "user": self.headers.get("X-Tabularis-User", ""),
                    "tenant": self.headers.get("X-Tabularis-Tenant", ""),
                }
            ).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    upstream_srv = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
    up_port = upstream_srv.server_address[1]
    threading.Thread(target=upstream_srv.serve_forever, daemon=True).start()

    class _LocalManager(WorkspaceManager):
        def ensure_workspace(self, *, email: str, groups: tuple[str, ...], kind: Any = "ide", now_mono: float | None = None):
            sess = super().ensure_workspace(email=email, groups=groups, kind=kind, now_mono=now_mono)
            sess.upstream_host = "127.0.0.1"
            sess.upstream_port = up_port
            return sess

    mgr = _LocalManager(
        cfg,
        docker_client=docker,  # type: ignore[arg-type]
        readiness_probe=lambda *_a: True,
        tabularis_provisioner=lambda *_a: None,
    )
    ide_srv = create_broker_server("127.0.0.1", 0, mgr, workspace_kind="ide")
    tab_srv = create_broker_server("127.0.0.1", 0, mgr, workspace_kind="tabularis")
    ide_port = ide_srv.server_address[1]
    tab_port = tab_srv.server_address[1]
    threading.Thread(target=ide_srv.serve_forever, daemon=True).start()
    threading.Thread(target=tab_srv.serve_forever, daemon=True).start()

    try:
        ide_base = f"http://127.0.0.1:{ide_port}"
        tab_base = f"http://127.0.0.1:{tab_port}"
        assert requests.get(f"{ide_base}/healthz", timeout=3).status_code == 200
        assert requests.get(f"{tab_base}/healthz", timeout=3).status_code == 200
        assert requests.get(f"{ide_base}/ide/", timeout=3).status_code == 401
        assert (
            requests.get(
                f"{ide_base}/ide/",
                headers={"X-Auth-Request-Email": "visitor@univ.edu", "X-Auth-Request-Groups": "students"},
                timeout=3,
            ).status_code
            == 403
        )

        # Authenticated /api/workspaces/me, /api/workspaces/resolve (Caddy forward_auth), and Tabularis HTTP proxy
        me_resp = requests.get(
            f"{ide_base}/api/workspaces/me",
            headers={"X-Auth-Request-Email": "alice@univ.edu", "X-Auth-Request-Groups": "ir-analysts"},
            timeout=3,
        )
        assert me_resp.status_code == 200
        alice_uid = derive_user_slug("alice@univ.edu")
        assert me_resp.json()["tabularis_container"] == f"eduoss-tabularis-{alice_uid}"

        res_ide = requests.get(
            f"{ide_base}/api/workspaces/resolve?kind=ide",
            headers={"X-Auth-Request-Email": "alice@univ.edu", "X-Auth-Request-Groups": "ir-analysts"},
            timeout=3,
        )
        assert res_ide.status_code == 200
        assert res_ide.headers["X-Eduoss-Workspace-Upstream"] == f"127.0.0.1:{up_port}"
        assert res_ide.json()["uid"] == alice_uid

        res_tab = requests.get(
            f"{ide_base}/api/workspaces/resolve?kind=tabularis",
            headers={"X-Auth-Request-Email": "alice@univ.edu", "X-Auth-Request-Groups": "ir-analysts"},
            timeout=3,
        )
        assert res_tab.status_code == 200
        assert res_tab.headers["X-Eduoss-Workspace-Upstream"] == f"127.0.0.1:{up_port}"
        assert res_tab.json()["kind"] == "tabularis"

        tab_resp = requests.get(
            f"{tab_base}/api/v1/session",
            headers={
                "Host": "localhost",
                "X-Auth-Request-Email": "alice@univ.edu",
                "X-Auth-Request-Groups": "ir-analysts",
                "X-Tabularis-User": "alice@univ.edu",
                "X-Tabularis-Tenant": "ir-analysts",
            },
            timeout=3,
        )
        assert tab_resp.status_code == 200
        assert tab_resp.json() == {
            "path": "/api/v1/session",
            "host": "localhost",
            "user": "alice@univ.edu",
            "tenant": "ir-analysts",
        }

        # Live WebSocket upgrade bidirectional tunnel through IDE broker
        with socket.create_connection(("127.0.0.1", ide_port), timeout=5) as sock:
            sock.sendall(
                b"GET /ide/ws HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Upgrade: websocket\r\n"
                b"Connection: Upgrade\r\n"
                b"X-Auth-Request-Email: alice@univ.edu\r\n"
                b"X-Auth-Request-Groups: ir-analysts\r\n\r\n"
            )
            handshake = sock.recv(1024)
            assert b"101 Switching Protocols" in handshake
            sock.sendall(b"ping-notebook-kernel")
            reply = sock.recv(1024)
            assert reply == b"echo:ping-notebook-kernel"
    finally:
        ide_srv.shutdown()
        ide_srv.server_close()
        tab_srv.shutdown()
        tab_srv.server_close()
        upstream_srv.shutdown()
        upstream_srv.server_close()


def test_eduai_per_user_history_and_job_queue_isolation_and_caddy_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    ai_dir = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
    if ai_dir not in sys.path:
        sys.path.insert(0, ai_dir)
    import audit_ledger
    import web_app

    ledger = tmp_path / "ui_ledger.jsonl"
    audit = tmp_path / "audit.jsonl"
    lock = threading.Lock()

    # Two analysts sharing the exact same RBAC role ("ir_analyst_user") have isolated histories
    audit_ledger.append_ledger(
        {"timestamp_utc": "2026-01-01T00:00:00+00:00", "role": "ir_analyst_user", "user_email": "bob@univ.edu", "question": "Bob Q1", "sql": "SELECT 1", "row_count": 1, "status": "ok"},
        ledger_path=ledger,
        audit_path=audit,
        lock=lock,
        default_role="provost_user",
        max_bytes=10_000_000,
        retention_days=30,
        max_archives=5,
    )
    for idx in range(25):
        audit_ledger.append_ledger(
            {"timestamp_utc": f"2026-01-01T00:00:{idx:02d}+00:00", "role": "ir_analyst_user", "user_email": "alice@univ.edu", "question": f"Alice Q{idx}", "sql": "SELECT 1", "row_count": 1, "status": "ok"},
            ledger_path=ledger,
            audit_path=audit,
            lock=lock,
            default_role="provost_user",
            max_bytes=10_000_000,
            retention_days=30,
            max_archives=5,
        )

    alice_hist = web_app._read_ledger(limit=20, role="ir_analyst_user", user_email="alice@univ.edu", ledger_path=ledger)
    bob_hist = web_app._read_ledger(limit=20, role="ir_analyst_user", user_email="bob@univ.edu", ledger_path=ledger)
    assert len(alice_hist) == 20 and all(e["user_email"] == "alice@univ.edu" for e in alice_hist)
    assert len(bob_hist) == 1 and bob_hist[0]["question"] == "Bob Q1"

    # Job queue enforces (user_email, role) ownership even when two users share the same role
    jq = web_app.EduAIJobQueue(
        max_queue=4,
        max_workers=1,
        runner=lambda q, r: {"sql": "SELECT 1", "row_count": 1, "rows": [[1]], "columns": ["x"], "question": q, "role": r},
        ledger_path=ledger,
        audit_path=audit,
    )
    try:
        ok, enq = jq.enqueue(role="ir_analyst_user", question="Alice live job", user_email="alice@univ.edu")
        assert ok
        jid = str(enq["job_id"])
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st, body = jq.get_job(jid, caller_role="ir_analyst_user", caller_email="alice@univ.edu")
            if st == HTTPStatus.OK and body["status"] == "completed":
                break
            time.sleep(0.05)
        st_alice, body_alice = jq.get_job(jid, caller_role="ir_analyst_user", caller_email="alice@univ.edu")
        st_bob, _body_bob = jq.get_job(jid, caller_role="ir_analyst_user", caller_email="bob@univ.edu")
        assert st_alice == HTTPStatus.OK and body_alice["status"] == "completed"
        assert st_bob == HTTPStatus.FORBIDDEN
    finally:
        jq.shutdown()

    # Verify both Caddyfiles route multiuser /ide/* and /dba/* via Caddy forward_auth + dynamic reverse_proxy,
    # strip X-Eduoss-Workspace-Upstream at edge, and delegate RBAC checks to authz-pdp:8503 (#293)
    for cname in ("deploy/Caddyfile", "deploy/Caddyfile.subdomains"):
        ctext = (REPO_ROOT / cname).read_text(encoding="utf-8")
        assert "request_header -X-Eduoss-Workspace-Upstream" in ctext
        assert "forward_auth {$EDUOSS_WORKSPACE_BROKER_UPSTREAM:workspace-broker:8090}" in ctext
        assert "reverse_proxy {http.request.header.X-Eduoss-Workspace-Upstream}" in ctext
        assert "forward_auth authz-pdp:8503" in ctext
        assert "uri /internal/authz?perm={args[0]}" in ctext
        assert "header_up X-Auth-Request-Email {http.request.header.X-Auth-Request-Email}" in ctext
        assert "header_up X-Tabularis-Tenant {http.request.header.X-Auth-Request-Groups}" in ctext

    # Verify custom campus OIDC groups map across EduAI, Superset, and Frappe for multi-admin/multi-user logins
    monkeypatch.setenv("OIDC_ROLE_MAPPING_JSON", json.dumps({"admin": ["IR-Platform-Admins"], "ir_analyst": ["IR-Analysts"]}))
    assert web_app._load_oidc_group_role_map()["ir-platform-admins"] == "admin"
    assert web_app._load_oidc_group_role_map()["ir-analysts"] == "ir_analyst_user"

    import importlib.util

    frappe_spec = importlib.util.spec_from_file_location(
        "configure_oidc_mod",
        REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "configure_oidc.py",
    )
    assert frappe_spec is not None and frappe_spec.loader is not None
    frappe_mod = importlib.util.module_from_spec(frappe_spec)
    frappe_spec.loader.exec_module(frappe_mod)
    assert frappe_mod.map_oidc_groups_to_frappe_roles(["IR-Platform-Admins"]) == ["System Manager", "Agent Manager", "Agent"]

    sup_spec = importlib.util.spec_from_file_location(
        "superset_cfg_mod",
        REPO_ROOT / "04-bi-and-analytics" / "superset" / "superset_config.py",
    )
    assert sup_spec is not None and sup_spec.loader is not None
    sup_mod = importlib.util.module_from_spec(sup_spec)
    sup_spec.loader.exec_module(sup_mod)
    assert sup_mod._load_role_mapping()["IR-Platform-Admins"] == ["Admin"]


def test_http_response_splitting_defense_and_ai_load_throttling_drr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    # 1. Shared RFC 9110 header, X-Request-ID, and dynamic Connection hop-by-hop sanitization
    from eduoss.core.http_security import parse_connection_hop_headers, sanitize_request_id

    assert _sanitize_header_pair("X-Test", "ok\r\nSet-Cookie: evil=1") == ("X-Test", "okSet-Cookie: evil=1")
    assert _sanitize_header_pair("Bad Header Name", "val") is None
    assert parse_connection_hop_headers({"Connection": "keep-alive, X-Custom-Hop"}) >= {"keep-alive", "x-custom-hop"}
    assert sanitize_request_id("req-abc_123") == "req-abc_123"
    assert "\r" not in sanitize_request_id("bad\r\nSet-Cookie: evil=1")
    with pytest.raises(ValueError, match="control character"):
        _sanitize_request_target("GET", "/ide/\r\nInjected: 1")

    # 2. AiRuntimeConfig single_residency default & pinned_warm RAM gate + Caddy 64KB cap
    default_cfg = EduossProvisionConfig.model_validate({"mode": "demo"})
    default_env = provision_to_env_overrides(default_cfg)
    assert default_env["EDUOSS_AI_RESIDENCY_POLICY"] == "single_residency"
    assert default_env["OLLAMA_MAX_LOADED_MODELS"] == "1"
    assert default_env["OLLAMA_NUM_PARALLEL"] == "1"
    assert default_env["OLLAMA_KEEP_ALIVE"] == "0"

    with pytest.raises(ValueError, match="pinned_warm"):
        EduossProvisionConfig.model_validate(
            {"runtime": {"memory_gb": 16.0, "ai": {"residency_policy": "pinned_warm", "min_ram_for_pinned_gb": 48.0}}}
        )
    warm_cfg = EduossProvisionConfig.model_validate(
        {"runtime": {"memory_gb": 64.0, "ai": {"residency_policy": "pinned_warm", "max_loaded_models": 2, "num_parallel": 4, "keep_alive": "15m"}}}
    )
    warm_env = provision_to_env_overrides(warm_cfg)
    assert warm_env["OLLAMA_MAX_LOADED_MODELS"] == "2" and warm_env["OLLAMA_NUM_PARALLEL"] == "4"

    # Hardware-bounded configurable AI coder + FIFO/DRR responder pool sizing
    from eduoss.contracts.provision import recommend_ai_runtime_limits

    assert recommend_ai_runtime_limits(16.0)["recommended_residency"] == "single_residency"
    assert recommend_ai_runtime_limits(64.0)["recommended_residency"] == "pinned_warm"
    with pytest.raises(ValueError, match="Concurrent AI slots"):
        EduossProvisionConfig.model_validate(
            {
                "runtime": {
                    "memory_gb": 16.0,
                    "ai": {
                        "ide_ollama_host": "http://ollama-coder:11435",
                        "ide_num_parallel": 4,
                        "responder_max_workers": 2,
                    },
                }
            }
        )
    scaled_cfg = EduossProvisionConfig.model_validate(
        {
            "runtime": {
                "memory_gb": 128.0,
                "ai": {
                    "residency_policy": "pinned_warm",
                    "max_loaded_models": 2,
                    "num_parallel": 2,
                    "responder_max_workers": 2,
                    "ide_ollama_host": "http://ollama-coder:11435",
                    "ide_ollama_model": "qwen3-coder:30b",
                    "ide_num_parallel": 4,
                },
            }
        }
    )
    scaled_env = provision_to_env_overrides(scaled_cfg)
    assert scaled_env["EDUOSS_AI_MAX_WORKERS"] == "2"
    assert scaled_env["EDUOSS_IDE_OLLAMA_HOST"] == "http://ollama-coder:11435"
    assert scaled_env["EDUOSS_IDE_OLLAMA_MODEL"] == "qwen3-coder:30b"
    assert scaled_env["EDUOSS_IDE_OLLAMA_NUM_PARALLEL"] == "4"
    assert scaled_env["EDUOSS_ENABLE_AI"] == "true"

    for cname in ("deploy/Caddyfile", "deploy/Caddyfile.subdomains"):
        assert "max_size 64KB" in (REPO_ROOT / cname).read_text(encoding="utf-8")

    # 3. EduAIJobQueue DRR fairness, deduplication, swap-aware Decider batch, throttling, cancellation, and 503 breaker
    ai_dir = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
    if ai_dir not in sys.path:
        sys.path.insert(0, ai_dir)
    import web_app

    ledger = tmp_path / "ui_ledger.jsonl"
    audit = tmp_path / "audit.jsonl"
    gate = threading.Event()
    order: list[str] = []
    decider_calls: list[str] = []

    def _gated_runner(q: str, r: str) -> dict[str, object]:
        if q == "hold":
            gate.wait(timeout=3.0)
        order.append(q)
        return {"sql": "SELECT 1", "row_count": 1, "rows": [[1]], "columns": ["x"], "question": q, "role": r}

    monkeypatch.setenv("EDUOSS_AI_RESIDENCY_POLICY", "single_residency")
    jq = web_app.EduAIJobQueue(
        max_queue=16,
        max_workers=1,
        runner=_gated_runner,
        ledger_path=ledger,
        audit_path=audit,
        max_concurrent_per_user=4,
        rpm_per_user=5,
        daily_budget_per_user=10,
        decider_batch_runner=lambda q, _r: (decider_calls.append(q), {"allowed": True})[1],
    )
    try:
        # Hold worker on first job so we can test DRR interleaving, dedup, and cancellation deterministically
        ok0, j0 = jq.enqueue(role="ir_analyst_user", question="hold", user_email="holder@univ.edu")
        assert ok0
        time.sleep(0.05)

        ok1, ja1 = jq.enqueue(role="ir_analyst_user", question="alice-1", user_email="alice@univ.edu")
        ok2, ja2 = jq.enqueue(role="ir_analyst_user", question="alice-2", user_email="alice@univ.edu")
        ok3, jb1 = jq.enqueue(role="ir_analyst_user", question="bob-1", user_email="bob@univ.edu")
        ok_dup, j_dup = jq.enqueue(role="ir_analyst_user", question="  ALICE-1 ", user_email="alice@univ.edu")
        assert ok1 and ok2 and ok3 and ok_dup
        assert j_dup["job_id"] == ja1["job_id"] and j_dup["deduplicated"] is True

        # Cancel alice-2 before release; Bob should run immediately after alice-1
        st_c, body_c = jq.cancel_job(str(ja2["job_id"]), caller_role="ir_analyst_user", caller_email="alice@univ.edu")
        assert st_c == HTTPStatus.OK and body_c["status"] == "cancelled"

        gate.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(order) < 3:
            time.sleep(0.05)
        assert order == ["hold", "alice-1", "bob-1"]
        assert "alice-1" in decider_calls and "bob-1" in decider_calls

        # Enforce concurrent & RPM limits with HTTP 429
        rpm_q = web_app.EduAIJobQueue(
            max_queue=10,
            max_workers=1,
            runner=lambda q, r: {"sql": "SELECT 1", "row_count": 1},
            ledger_path=ledger,
            audit_path=audit,
            max_concurrent_per_user=10,
            rpm_per_user=2,
            daily_budget_per_user=10,
        )
        try:
            assert rpm_q.enqueue(role="provost_user", question="q1", user_email="p@univ.edu")[0]
            assert rpm_q.enqueue(role="provost_user", question="q2", user_email="p@univ.edu")[0]
            ok_r, rej_r = rpm_q.enqueue(role="provost_user", question="q3", user_email="p@univ.edu")
            assert not ok_r and rej_r["http_status"] == 429
        finally:
            rpm_q.shutdown()
    finally:
        gate.set()
        jq.shutdown()


def test_vscodium_twinny_runtime_wires_ollama_safely_and_respects_kill_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify VSCodium Twinny configuration derives Ollama endpoints from EduOSS URLs with zero-egress guards."""
    import io

    from eduoss.core import urls as core_urls
    from eduoss.core.env import load_python_module
    from eduoss.core.urls import resolve_installed_ollama_model, resolve_ollama_endpoint_parts

    assert resolve_ollama_endpoint_parts(env={}) == ("http", "127.0.0.1", 11434, False)
    assert resolve_ollama_endpoint_parts(env={"OLLAMA_HOST": "http://caddy:11434"}) == ("http", "caddy", 11434, False)
    assert resolve_ollama_endpoint_parts(env={"OLLAMA_BASE_URL": "https://gpu.university.edu:8443"}) == (
        "https",
        "gpu.university.edu",
        8443,
        True,
    )
    assert resolve_ollama_endpoint_parts(env={"OLLAMA_HOST": "http://0.0.0.0:11434"}) == ("http", "127.0.0.1", 11434, False)

    # Verify live /api/tags tag matching resolves canonical gemma4:26b to installed tag
    fake_tags = json.dumps(
        {
            "models": [
                {"name": "gemma4:26b-a4b-it-q8_0", "size": 25_000_000_000},
                {"name": "embeddinggemma-2:740m-mxfp8", "size": 800_000_000},
            ]
        }
    ).encode("utf-8")

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(core_urls, "urlopen", lambda *_a, **_kw: _FakeResp(fake_tags))
    assert resolve_installed_ollama_model("gemma4:26b", "http://caddy:11434", prefer_mlx=False) == "gemma4:26b-a4b-it-q8_0"
    assert (
        resolve_installed_ollama_model("embeddinggemma-2:740m-mxfp8", "http://caddy:11434", include_embedding=True)
        == "embeddinggemma-2:740m-mxfp8"
    )
    monkeypatch.undo()

    mod = load_python_module("_eduoss_vsc_cfg", REPO_ROOT / "deploy" / "vscodium" / "configure_runtime.py")
    machine_cfg = tmp_path / "Machine" / "settings.json"
    machine_cfg.parent.mkdir(parents=True, exist_ok=True)
    seed_settings = json.loads((REPO_ROOT / "deploy" / "vscodium" / "settings.json").read_text(encoding="utf-8"))
    seed_settings["twinny.chatToolsMcpServers"] = {"custom-mcp": {"command": "echo", "args": ["ok"]}}
    machine_cfg.write_text(json.dumps(seed_settings), encoding="utf-8")
    user_dir = tmp_path / "User"
    templates_dir = tmp_path / ".twinny" / "templates"
    providers_file = user_dir / "globalStorage" / "rjmacarthy.twinny" / "twinny-providers.json"
    providers_file.parent.mkdir(parents=True, exist_ok=True)
    providers_file.write_text(json.dumps({"custom-local": {"id": "custom-local", "type": "chat"}}), encoding="utf-8")

    res = mod.configure_vscodium_runtime(
        machine_settings_path=machine_cfg,
        user_data_dir=user_dir,
        templates_dir=templates_dir,
        env={
            "OLLAMA_HOST": "http://caddy:11434",
            "OLLAMA_MODEL": "gemma4:26b",
            "EDUOSS_RAG_EMBED_MODEL": "embeddinggemma-2:740m-mxfp8",
            "EDUOSS_ENABLE_AI": "true",
        },
    )
    assert res["ai_enabled"] is True
    assert res["ollama_endpoint"] == "http://caddy:11434"
    assert (templates_dir / "system.hbs").is_file()
    assert (templates_dir / "review.hbs").is_file()
    assert "small-cell suppression" in (templates_dir / "system.hbs").read_text(encoding="utf-8")
    assert "{{{code}}}" in (templates_dir / "review.hbs").read_text(encoding="utf-8")
    assert set(res["seeded_templates"]) == {str(templates_dir / "system.hbs"), str(templates_dir / "review.hbs")}

    # Custom user edits to seeded Twinny templates are preserved across runtime reconfigures
    (templates_dir / "system.hbs").write_text("custom campus system prompt", encoding="utf-8")
    cfg_out = json.loads(machine_cfg.read_text(encoding="utf-8"))
    assert cfg_out["twinny.enabled"] is True
    assert cfg_out["twinny.ollamaHostname"] == "caddy"
    assert cfg_out["twinny.ollamaApiPort"] == 11434
    assert cfg_out["twinny.ollamaUseTls"] is False
    assert cfg_out["twinny.secretShield"] == "always"
    assert cfg_out["twinny.chatToolsFetch"] is False
    assert cfg_out["twinny.autoSuggestEnabled"] is False
    assert res["schema_discovery_mode"] == "mcp_single"
    assert set(res["mcp_servers"]) == {"custom-mcp", "eduoss-schema"}
    mcp_cfg = cfg_out["twinny.chatToolsMcpServers"]
    assert mcp_cfg["custom-mcp"] == {"command": "echo", "args": ["ok"]}
    assert mcp_cfg["eduoss-schema"]["args"] == ["-m", "eduoss.ops.ide_schema_mcp", "--mode", "single"]

    prov_out = json.loads(providers_file.read_text(encoding="utf-8"))
    assert "custom-local" in prov_out
    by_type = {v["type"]: v for k, v in prov_out.items() if str(k).startswith("eduoss-ollama-")}
    assert by_type["chat"]["modelName"] == "gemma4:26b"
    assert by_type["chat"]["apiHostname"] == "caddy"
    assert by_type["chat"]["apiPath"] == "/v1"
    assert by_type["embedding"]["modelName"] == "embeddinggemma-2:740m-mxfp8"
    assert by_type["embedding"]["apiPath"] == "/api/embed"
    assert "fim" not in by_type

    # Dedicated IDE coder pool overrides (EDUOSS_IDE_OLLAMA_HOST / EDUOSS_IDE_OLLAMA_MODEL)
    assert resolve_ollama_endpoint_parts(
        env={"OLLAMA_HOST": "http://caddy:11434", "EDUOSS_IDE_OLLAMA_HOST": "http://ollama-coder:11435"},
        prefer_ide_override=True,
    ) == ("http", "ollama-coder", 11435, False)

    # Enabling FIM model + IDE coder override + disabling AI kill switch updates runtime cleanly
    res_fim = mod.configure_vscodium_runtime(
        machine_settings_path=machine_cfg,
        user_data_dir=user_dir,
        templates_dir=templates_dir,
        env={
            "OLLAMA_HOST": "https://ollama.campus.edu",
            "EDUOSS_IDE_OLLAMA_HOST": "http://ollama-coder:11435",
            "EDUOSS_IDE_OLLAMA_MODEL": "qwen3-coder:30b",
            "EDUOSS_IDE_FIM_MODEL": "qwen2.5-coder:1.5b-base",
        },
    )
    assert res_fim["seeded_templates"] == []
    assert (templates_dir / "system.hbs").read_text(encoding="utf-8") == "custom campus system prompt"
    assert res_fim["ollama_endpoint"] == "http://ollama-coder:11435"
    assert json.loads(machine_cfg.read_text(encoding="utf-8"))["twinny.autoSuggestEnabled"] is True
    fim_provs = json.loads(providers_file.read_text(encoding="utf-8"))
    fim_by_type = {v["type"]: v for k, v in fim_provs.items() if str(k).startswith("eduoss-ollama-")}
    assert fim_by_type["chat"]["modelName"] == "qwen3-coder:30b"
    assert fim_by_type["chat"]["apiHostname"] == "ollama-coder"
    assert fim_by_type["chat"]["id"] != by_type["chat"]["id"]
    assert fim_by_type["fim"]["fimTemplate"] == "automatic"

    res_off = mod.configure_vscodium_runtime(
        machine_settings_path=machine_cfg,
        user_data_dir=user_dir,
        templates_dir=tmp_path / "disabled_twinny" / "templates",
        env={"EDUOSS_ENABLE_AI": "false"},
    )
    assert res_off["ai_enabled"] is False
    assert res_off["seeded_templates"] == []
    assert not (tmp_path / "disabled_twinny" / "templates").exists()
    assert res_off["schema_discovery_mode"] == "off"
    assert res_off["mcp_servers"] == ["custom-mcp"]
    assert "eduoss-schema" not in json.loads(machine_cfg.read_text(encoding="utf-8"))["twinny.chatToolsMcpServers"]
    assert json.loads(machine_cfg.read_text(encoding="utf-8"))["twinny.enabled"] is False
    assert list(json.loads(providers_file.read_text(encoding="utf-8")).keys()) == ["custom-local"]
    assert stat.S_IMODE(providers_file.stat().st_mode) == 0o600

    ext_dir = tmp_path / "exts" / "rjmacarthy.twinny-4.3.28-linux-arm64"
    ext_dir.mkdir(parents=True)
    manifest = ext_dir / "package.json"
    manifest.write_text(
        json.dumps({"contributes": {"viewsContainers": {"activitybar": [{"id": "twinny-sidebar-view"}]}}}),
        encoding="utf-8",
    )
    patched = mod.patch_extension_layouts(tmp_path / "exts")
    assert patched == [str(manifest)]
    vc = json.loads(manifest.read_text(encoding="utf-8"))["contributes"]["viewsContainers"]
    assert "activitybar" not in vc and vc["secondarySidebar"][0]["id"] == "twinny-sidebar-view"
