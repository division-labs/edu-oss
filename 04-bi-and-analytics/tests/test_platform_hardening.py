"""Docker Compose hardening, CI least-privilege workflows, secrets/PQC, backups/WORM, and lifecycle configs."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT, load_web_app as _load_web_app, http_headers as _http_headers

def test_prod_compose_has_no_mutable_main_or_latest_tags() -> None:
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    for svc_name, svc in compose.get("services", {}).items():
        img = str(svc.get("image", ""))
        if not img:
            continue
        assert not img.endswith((":main", ":latest")), f"Mutable image tag in prod compose {svc_name}: {img}"


def test_prod_compose_exposes_only_caddy_ingress_ports() -> None:
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services_with_ports = {
        name: svc.get("ports")
        for name, svc in compose.get("services", {}).items()
        if svc.get("ports")
    }
    assert list(services_with_ports.keys()) == ["caddy"], (
        f"Only caddy may bind host ports in zero-trust prod compose; found {services_with_ports}"
    )
    assert services_with_ports["caddy"] == ["80:80", "443:443"]

    caddyfile = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "request_header -X-Eduoss-Role" in caddyfile
    assert "forward_auth oauth2-proxy:4180" in caddyfile
    for route in ("/eduai/*", "/dagster/*", "/superset/*", "/helpdesk/*", "/governance/*", "/cookbook/*", "/ide/*", "/dba/*", "/mlflow*"):
        assert route in caddyfile
    assert "reverse_proxy whodb" not in caddyfile


def test_validate_env_allows_dev_and_blocks_prod_placeholders(tmp_path: Path) -> None:
    import runpy

    import pytest
    from pydantic import ValidationError

    mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    validate_fn = mod["validate_environment"]

    # Demo mode permits .env.example defaults
    demo_default_cfg = validate_fn({"EDUOSS_ENV": "demo"})
    assert demo_default_cfg.eduoss_env == "demo"

    # Legacy dev mode is rejected in favor of demo / sandbox / production
    with pytest.raises(ValidationError):
        validate_fn({"EDUOSS_ENV": "dev"})

    # Production mode rejects placeholder/weak secrets
    with pytest.raises(ValidationError, match="placeholder"):
        validate_fn({"EDUOSS_ENV": "production", "OIDC_ISSUER_URL": "https://idp.edu.test", "OIDC_CLIENT_ID": "eduoss"})

    secret_file = tmp_path / "pg_pw"
    secret_file.write_text("S3cur3_Pg_Prod_Pass_2026!", encoding="utf-8")
    prod_cfg = validate_fn(
        {
            "EDUOSS_ENV": "production",
            "SIS_POSTGRES_PASSWORD_FILE": str(secret_file),
            "MINIO_ROOT_PASSWORD": "Prod_Minio_Secret_9988",
            "SUPERSET_SECRET_KEY": "Prod_Superset_Key_9988",
            "SUPERSET_PASSWORD": "Prod_Superset_Adm_9988",
            "SUPERSET_DB_PASSWORD": "Prod_Superset_Db_9988",
            "FRAPPE_PASSWORD": "Prod_Frappe_Adm_9988",
            "OM_DB_PASSWORD": "Prod_OM_Mysql_Pw_9988",
            "TABULARIS_WEB_PROXY_SECRET": "Prod_Tabularis_Proxy_Secret_32chars",
            "TABULARIS_SECRET_KEY": "Prod_Tabularis_Key_9988",
            "BACKUP_GPG_PASSPHRASE": "Prod_Backup_Gpg_Pass_9988",
            "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
            "OIDC_CLIENT_ID": "eduoss-portal",
            "OIDC_CLIENT_SECRET": "Prod_Oidc_Secret_9988",
            "OAUTH2_PROXY_COOKIE_SECRET": "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzXzEyMzQ=",
        }
    )
    assert prod_cfg.eduoss_env == "production"
    assert prod_cfg.sis_postgres_password == "S3cur3_Pg_Prod_Pass_2026!"


def test_github_workflows_declare_least_privilege_permissions() -> None:
    import yaml

    workflows = sorted((REPO_ROOT / ".github/workflows").glob("*.y*ml"))
    assert workflows, "Expected at least one GitHub Actions workflow under .github/workflows/"
    allowed_write_jobs = {
        ("ghcr_images.yml", "build-and-push"): {"packages"},
        ("release.yml", "publish-github-release"): {"contents"},
    }
    for wf_path in workflows:
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf_perms = wf.get("permissions")
        jobs = wf.get("jobs", {})
        assert jobs, f"{wf_path.name} defines no jobs"
        for job_name, job_cfg in jobs.items():
            effective = job_cfg.get("permissions", wf_perms)
            assert isinstance(effective, dict) and effective, (
                f"{wf_path.name} job '{job_name}' must declare explicit GITHUB_TOKEN permissions"
            )
            assert "write-all" not in effective, (
                f"{wf_path.name} job '{job_name}' must not grant write-all"
            )
            allowed_writes = allowed_write_jobs.get((wf_path.name, job_name), set())
            unexpected_writes = {
                perm for perm, level in effective.items() if level == "write" and perm not in allowed_writes
            }
            assert not unexpected_writes, (
                f"{wf_path.name} job '{job_name}' grants unexpected write permissions: {unexpected_writes}"
            )
            expected_contents = "write" if "contents" in allowed_writes else "read"
            assert effective.get("contents") == expected_contents, (
                f"{wf_path.name} job '{job_name}' expected contents: {expected_contents}, got {effective}"
            )


def test_ghcr_multiarch_workflow_and_prod_image_tag_parity() -> None:
    import yaml

    wf = yaml.safe_load((REPO_ROOT / ".github/workflows/ghcr_images.yml").read_text(encoding="utf-8"))
    matrix = wf["jobs"]["build-and-push"]["strategy"]["matrix"]["include"]
    images = {entry["image"]: entry["dockerfile"] for entry in matrix}
    assert images == {
        "eduoss-app": "deploy/Dockerfile",
        "eduoss-bootstrap": "deploy/bootstrap.Dockerfile",
        "eduoss-superset": "deploy/superset.Dockerfile",
        "eduoss-cookbook": "deploy/cookbook.Dockerfile",
        "eduoss-tabularis": "deploy/tabularis.Dockerfile",
        "eduoss-vscodium": "deploy/vscodium.Dockerfile",
        "eduoss-mlflow": "deploy/mlflow.Dockerfile",
    }
    for image_name, df_rel in images.items():
        df_path = REPO_ROOT / df_rel
        assert df_path.is_file(), f"Missing Dockerfile {df_rel}"
        df_text = df_path.read_text(encoding="utf-8")
        assert "COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/" in df_text, (
            f"{df_rel} missing /usr/share/licenses/edu-oss/ license bundle"
        )
        assert "org.opencontainers.image.licenses=\"Apache-2.0\"" in df_text, (
            f"{df_rel} missing OCI license label"
        )
        assert f'org.opencontainers.image.title="{image_name}"' in df_text, (
            f"{df_rel} missing OCI title label"
        )

    notices_text = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for required_ref in [*images.keys(), "frappe/helpdesk", "mariadb", "psycopg2-binary", "patch_webview.py"]:
        assert required_ref in notices_text, f"THIRD_PARTY_NOTICES.md missing {required_ref}"

    steps = wf["jobs"]["build-and-push"]["steps"]
    build_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    platforms_expr = str(build_step["with"]["platforms"])
    assert "linux/amd64" in platforms_expr and "linux/arm64" in platforms_expr
    assert "sbom" in build_step["with"] and "provenance" in build_step["with"]
    meta_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/metadata-action@"))
    assert "org.opencontainers.image.licenses=Apache-2.0" in str(meta_step["with"].get("labels", ""))
    assert any(str(s.get("uses", "")).startswith("aquasecurity/trivy-action@") and s["with"].get("format") == "spdx-json" for s in steps)
    assert any(str(s.get("uses", "")).startswith("actions/upload-artifact@") for s in steps)

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    expected_image_svcs = {
        "bootstrap": "eduoss-bootstrap",
        "superset": "eduoss-superset",
        "cookbook": "eduoss-cookbook",
        "dagster-webserver": "eduoss-app",
        "dagster-daemon": "eduoss-app",
        "eduai": "eduoss-app",
        "authz-pdp": "eduoss-app",
        "workspace-broker": "eduoss-app",
        "tabularis": "eduoss-tabularis",
        "vscodium": "eduoss-vscodium",
        "mlflow": "eduoss-mlflow",
    }
    release_wf = yaml.safe_load((REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    release_on = release_wf.get("on") or release_wf.get(True) or {}
    active_tag = str(release_on["workflow_dispatch"]["inputs"]["tag"]["default"]).lstrip("v")
    assert active_tag, "release.yml must declare a non-empty default tag"

    for svc_name, repo_name in expected_image_svcs.items():
        img = services[svc_name]["image"]
        assert "EDUOSS_IMAGE_REGISTRY" in img and "EDUOSS_IMAGE_TAG" in img, f"{svc_name} missing GHCR env interpolation"
        assert f"/{repo_name}:" in img
        assert f"EDUOSS_IMAGE_TAG:-{active_tag}" in img, f"{svc_name} default image tag drifted from release.yml ({active_tag})"
        assert "EDUOSS_PULL_POLICY" in str(services[svc_name].get("pull_policy", ""))

    # Guard against stale default image tags across CLI, broker, cloud-init, and Helm outputs.
    assert f"IMAGE_TAG ?= {active_tag}" in (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert f"UPGRADE_TAG ?= {active_tag}" in (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert f'EDUOSS_IMAGE_TAG", "{active_tag}"' in (REPO_ROOT / "scripts/workspace_broker.py").read_text(encoding="utf-8")
    assert f'EDUOSS_IMAGE_TAG", "{active_tag}"' in (REPO_ROOT / "scripts/backup_rollback.py").read_text(encoding="utf-8")
    assert f"EDUOSS_IMAGE_TAG={active_tag}" in (REPO_ROOT / "deploy/cloud-init.yaml").read_text(encoding="utf-8")
    assert f"tag: {active_tag}" in (REPO_ROOT / "deploy/helm/eduoss/values.yaml").read_text(encoding="utf-8")


def test_runtime_secrets_file_and_prod_minio_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "scripts/runtime_secrets.py"))
    pg_pw_file = tmp_path / "pg_pw"
    pg_pw_file.write_text("Tls_Pg_Secret_2026!\n", encoding="utf-8")
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD_FILE", str(pg_pw_file))
    monkeypatch.setenv("EDUOSS_ENV", "production")
    monkeypatch.delenv("SIS_POSTGRES_SSLMODE", raising=False)

    pg_kwargs = mod["get_pg_connect_kwargs"]()
    assert pg_kwargs["password"] == "Tls_Pg_Secret_2026!"
    assert pg_kwargs["sslmode"] == "require"

    # Production refuses to fall back to MINIO_ROOT_USER for scoped service account roles
    monkeypatch.delenv("MINIO_BRONZE_WRITER_ACCESS_KEY", raising=False)
    monkeypatch.delenv("MINIO_BRONZE_WRITER_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="scoped MinIO credentials"):
        mod["get_minio_credentials"]("bronze-writer")

    monkeypatch.setenv("MINIO_BRONZE_WRITER_ACCESS_KEY", "svc-bronze-writer")
    monkeypatch.setenv("MINIO_BRONZE_WRITER_SECRET_KEY", "Svc_Bronze_Secret_2026")
    assert mod["get_minio_credentials"]("bronze-writer") == ("svc-bronze-writer", "Svc_Bronze_Secret_2026")


def test_minio_iam_policies_least_privilege() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "scripts/provision_minio_iam.py"))
    policies = mod["build_iam_policies"]()
    assert set(policies) == {
        "bronze-writer",
        "gold-reader",
        "gold-writer",
        "statutory-reader",
        "backup-writer",
        "ml-pipeline-rw",
    }
    gold_reader_actions = policies["gold-reader"]["Statement"][1]["Action"]
    assert gold_reader_actions == ["s3:GetObject"]
    backup_resources = policies["backup-writer"]["Statement"][1]["Resource"]
    assert backup_resources == ["arn:aws:s3:::lakehouse-backups/*"]


def test_scram_userlist_hashing() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "deploy/pgbouncer/generate_userlist.py"))
    out = mod["render_userlist"]({"sis_admin": "My_Strong_Pg_Secret_2026!"})
    assert out.startswith('"sis_admin" "SCRAM-SHA-256$4096:')
    assert "My_Strong_Pg_Secret_2026!" not in out


def test_compliance_audit_report_summarizes_blocked_pii_and_bi_perimeter(tmp_path: Path) -> None:
    import runpy

    web_app = _load_web_app()

    ledger = tmp_path / "ai_query_ledger.jsonl"
    audit = tmp_path / "ai_query_audit.jsonl"
    web_app._append_ledger({"role": "provost_user", "question": "Fall 2025 headcount", "status": "ok"}, ledger_path=ledger, audit_path=audit)
    web_app._append_ledger({"role": "dean_eng_user", "question": "SSN lookup", "status": "blocked: sensitivity"}, ledger_path=ledger, audit_path=audit)

    mod = runpy.run_path(str(REPO_ROOT / "scripts/compliance_audit_report.py"))
    json_path, md_path, report = mod["generate_compliance_report"](
        out_dir=tmp_path / "out",
        audit_path=audit,
        bi_duckdb_path=tmp_path / "missing_bi.duckdb",
        verification_ledger_path=tmp_path / "verification_ledger.jsonl",
    )
    assert json_path.exists() and md_path.exists()
    assert report["eduai_audit_summary"]["chain_valid"] is True
    assert report["eduai_audit_summary"]["blocked_total"] == 1
    assert report["eduai_audit_summary"]["blocked_by_role"] == {"dean_eng_user": 1}
    assert report["standards_verification_ledger"]["chain_valid"] is True
    assert "Quarterly FERPA & Security Compliance Audit" in md_path.read_text(encoding="utf-8")


def test_prod_compose_volume_backup_and_restore_drill_dry_run(tmp_path: Path) -> None:
    import subprocess

    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    # Stateful DB & Dagster containers must stop cleanly during volume backup
    for stateful in ("sis-postgres", "superset-db", "frappe-mariadb", "openmetadata-mysql", "dagster-webserver", "dagster-daemon"):
        labels = services[stateful].get("labels", [])
        assert "docker-volume-backup.stop-during-backup=true" in labels, (
            f"{stateful} missing stop-during-backup label"
        )

    backup_svc = services["volume-backup"]
    assert "@sha256:" in backup_svc["image"], "volume-backup must use an immutable SHA256 digest"
    assert not backup_svc.get("ports"), "volume-backup must bind zero host ports"
    env = backup_svc["environment"]
    assert env["AWS_ENDPOINT"] == "minio:9000"
    assert env["AWS_ENDPOINT_PROTO"] == "http"
    assert env["AWS_S3_BUCKET_LOOKUP"] == "path"
    assert "lakehouse-backups" in env["AWS_S3_BUCKET_NAME"]
    assert "GPG_PASSPHRASE" in env
    backup_vols = [str(v) for v in backup_svc["volumes"]]
    assert "backup_scratch:/tmp" in backup_vols
    non_scratch = [v for v in backup_vols if v != "backup_scratch:/tmp"]
    assert non_scratch and all(":/backup/" in v and v.endswith(":ro") for v in non_scratch)

    # 2. Restore drill script passes bash syntax check & emits structured dry-run RPO/RTO report
    drill_script = REPO_ROOT / "scripts/restore_drill.sh"
    assert subprocess.run(["bash", "-n", str(drill_script)], check=False).returncode == 0
    report_out = tmp_path / "restore_drill_report.json"
    proc = subprocess.run(
        ["bash", str(drill_script), "--dry-run", "--report", str(report_out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(report_out.read_text(encoding="utf-8"))
    assert report["dry_run"] is True
    assert report["bucket"] == "lakehouse-backups"
    assert report["passed"] is True


def test_prod_compose_persists_opensearch_and_superset_volumes() -> None:
    import yaml

    doc = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    om_vols = doc["services"]["openmetadata-elasticsearch"].get("volumes", [])
    assert any("/usr/share/opensearch/data" in str(v) for v in om_vols), (
        "deploy/docker-compose.prod.yml must persist /usr/share/opensearch/data"
    )
    assert "om_search_data" in doc.get("volumes", {})

    sup_vols = doc["services"]["superset"].get("volumes", [])
    assert any("/app/superset_home" in str(v) for v in sup_vols), (
        "deploy/docker-compose.prod.yml must persist /app/superset_home"
    )
    assert "superset_home" in doc.get("volumes", {})


def test_bootstrap_scripts_skip_demo_data_in_production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy
    from types import SimpleNamespace

    monkeypatch.setenv("EDUOSS_ENV", "production")

    # 1. Superset RBAC keeps EduOSS_* roles & RLS rules but skips hardcoded demo users
    sup_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/rbac.py"))
    sup_posts: list[str] = []

    class FakeSupClient:
        base_url = "http://superset.local"

        class session:
            @staticmethod
            def get(url: str, **kwargs: object) -> SimpleNamespace:
                if "security/roles/?" in url:
                    return SimpleNamespace(
                        ok=True,
                        json=lambda: {"result": [{"id": 1, "name": "Alpha"}, {"id": 2, "name": "Gamma"}]},
                    )
                if "permissions" in url:
                    return SimpleNamespace(ok=True, json=lambda: {"result": [], "count": 0})
                if "rowlevelsecurity" in url:
                    return SimpleNamespace(ok=True, json=lambda: {"result": []})
                return SimpleNamespace(ok=True, json=lambda: {"result": []})

            @staticmethod
            def post(url: str, **kwargs: object) -> SimpleNamespace:
                sup_posts.append(url)
                return SimpleNamespace(ok=True, json=lambda: {"id": 10}, raise_for_status=lambda: None)

            @staticmethod
            def put(url: str, **kwargs: object) -> SimpleNamespace:
                return SimpleNamespace(ok=True, json=lambda: {"id": 10}, raise_for_status=lambda: None)

    summary = sup_mod["ensure_rls_personas"](
        FakeSupClient(),
        {
            "sem_enrollment_kpis": 1,
            "mart_ipeds_retention": 2,
            "mart_course_bottlenecks": 3,
        },
        dash_id=5,
    )
    assert summary["roles"] == 3
    assert summary["rls_rules"] == 2
    assert summary["users"] == 0
    assert not any("security/users" in u for u in sup_posts)
    assert not any("roles/2/permissions" in u for u in sup_posts)

    # 2. OpenMetadata load_persona_users skips demo users in production
    om_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    assert om_mod["load_persona_users"]({}, {"IR_Director": {"id": "1"}}) == {}

    # 3. Frappe Helpdesk bootstrap skips demo users & synthetic tickets but keeps teams/SLA/KB/Kanban
    fr_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py"))
    calls: list[str] = []

    class FakeFrappeClient:
        def __init__(self, *args: object) -> None:
            pass

        def ensure_system_settings_and_light_theme(self) -> None:
            calls.append("system_settings")

        def ensure_persona_users(self) -> list[str]:
            calls.append("ensure_persona_users")
            return ["bad"]

        def ensure_team(self, name: str, members: list[str] | None = None) -> None:
            calls.append(f"team:{name}:{','.join(members or [])}")

        def configure_sla_and_types(self) -> None:
            calls.append("sla_and_types")

        def ensure_article_category(self, name: str) -> str:
            return name

        def ensure_article(
            self,
            title: str,
            md: str,
            cat: str,
            *,
            visibility: str = "Customers",
            **_kwargs: object,
        ) -> str:
            calls.append(f"article:{title}:{visibility}")
            return "1"

        def rebuild_kb_search_index(self) -> None:
            calls.append("rebuild_kb_search_index")

        def ensure_ticket(self, *args: object, **kwargs: object) -> str:
            calls.append("ensure_ticket")
            return "T-1"

        def ensure_saved_reply(self, title: str, msg: str, **_kwargs: object) -> None:
            calls.append(f"reply:{title}")

        def upsert_resource(self, doctype: str, name: str, payload: object) -> None:
            calls.append(f"upsert:{doctype}:{name}")

        def ensure_survey_custom_fields(self) -> None:
            calls.append("survey_custom_fields")

        def ensure_kanban_board(self) -> None:
            calls.append("kanban")

        def ensure_pm_dashboard(self) -> None:
            calls.append("pm_dash")

        def cleanup_upstream_defaults(self, **_kwargs: object) -> None:
            calls.append("cleanup")

    # Run with monkeypatched main globals
    fr_globals = fr_mod["main"].__globals__
    fr_globals["FrappeClient"] = FakeFrappeClient
    fr_globals["main"]()
    assert "ensure_persona_users" not in calls
    assert "ensure_ticket" not in calls
    assert "sla_and_types" in calls
    assert "kanban" in calls
    assert "team:ir-core-analytics:Administrator" in calls


def test_cloud_init_remote_vm_spec_and_bootstrap_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import runpy
    import subprocess

    import yaml

    raw_text = (REPO_ROOT / "deploy/cloud-init.yaml").read_text(encoding="utf-8")
    assert raw_text.startswith("#cloud-config\n")
    assert "change_me_" not in raw_text, "cloud-init must generate random secrets instead of placeholders"

    ci = yaml.safe_load(raw_text)
    assert {"docker.io", "docker-compose-v2", "ufw", "openssl", "make"}.issubset(set(ci["packages"]))
    assert ci["runcmd"] == [["/opt/eduoss/bin/bootstrap-vm.sh"]]

    files = {entry["path"]: entry for entry in ci["write_files"]}
    assert "/etc/eduoss-vm.env" in files
    assert "/opt/eduoss/bin/bootstrap-vm.sh" in files
    boot_script = str(files["/opt/eduoss/bin/bootstrap-vm.sh"]["content"])

    # Syntax-check the embedded bash bootstrap script
    script_path = tmp_path / "bootstrap-vm.sh"
    script_path.write_text(boot_script, encoding="utf-8")
    assert subprocess.run(["bash", "-n", str(script_path)], check=False).returncode == 0

    for expected in (
        "openssl rand -hex 24",
        "openssl rand -base64 32",
        "ufw default deny incoming",
        "11434",
        "OLLAMA_HOST=0.0.0.0:11434",
        "MINIO_BRONZE_WRITER_SECRET_KEY",
        "tailscale0",
        "hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL",
        "EDUOSS_OLLAMA_UPSTREAM",
        "docker-compose.gpu-nvidia.yml",
        "--profile demo-auth",
        "make validate-env",
        "scripts/doctor.py --json",
        "make doctor",
    ):
        assert expected in boot_script
    assert (REPO_ROOT / "docs/IT-PROVISIONING.md").is_file()
    caddy_cfg = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    for sqllab_route in ("/tabstateview*", "/tableschemaview*", "/savedqueryviewapi*"):
        assert sqllab_route in caddy_cfg, f"Superset SQL Lab route {sqllab_route} missing from deploy/Caddyfile"

    # Validate GPU topology resolution: Apple Silicon MLX, host/container NVIDIA, and 2-bit CPU fallback
    rt_mod = runpy.run_path(str(REPO_ROOT / "scripts/runtime_env.py"))
    topo_mac = rt_mod["resolve_ollama_topology"](
        system_name="Darwin",
        machine_arch="arm64",
        host_ollama_probe=lambda: True,
        nvidia_probe=lambda: (False, False),
    )
    assert topo_mac["accel_mode"] == "apple_mlx"
    assert topo_mac["model"] == "gemma4:26b-mlx"
    assert topo_mac["upstream"] == "host.docker.internal:11434"

    topo_cpu = rt_mod["resolve_ollama_topology"](
        system_name="Linux",
        machine_arch="x86_64",
        gpu_profile_requested=True,
        host_ollama_probe=lambda: False,
        nvidia_probe=lambda: (False, False),
    )
    assert topo_cpu["accel_mode"] == "cpu_2bit"
    assert topo_cpu["use_nvidia_overlay"] is False
    assert topo_cpu["model"] == "hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL"
    assert topo_cpu["upstream"] == "ollama:11434"

    topo_nv = rt_mod["resolve_ollama_topology"](
        system_name="Linux",
        machine_arch="x86_64",
        gpu_profile_requested=True,
        host_ollama_probe=lambda: False,
        nvidia_probe=lambda: (True, True),
    )
    assert topo_nv["accel_mode"] == "nvidia_container"
    assert topo_nv["use_nvidia_overlay"] is True
    assert topo_nv["model"] == "gemma4:26b"

    # Validate eduai_engine.resolve_ollama_model prefers MLX on Apple Silicon and matches 2-bit 26B GGUF
    eng_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/eduai_engine.py"))
    from types import SimpleNamespace

    monkeypatch.setattr(
        eng_mod["requests"],
        "get",
        lambda *a, **kw: SimpleNamespace(
            ok=True,
            json=lambda: {
                "models": [
                    {"name": "gemma4:26b-mlx"},
                    {"name": "hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL"},
                ]
            },
        ),
    )
    assert eng_mod["resolve_ollama_model"]("gemma4:26b", prefer_mlx=True) == "gemma4:26b-mlx"
    monkeypatch.setattr(
        eng_mod["requests"],
        "get",
        lambda *a, **kw: SimpleNamespace(
            ok=True,
            json=lambda: {"models": [{"name": "hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL"}]},
        ),
    )
    assert eng_mod["resolve_ollama_model"]("gemma4:26b", prefer_mlx=False) == "hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL"


def test_demo_stack_and_stop_stack_lifecycle_configs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import runpy

    demo_mod = runpy.run_path(str(REPO_ROOT / "scripts/demo_stack.py"))
    stop_mod = runpy.run_path(str(REPO_ROOT / "scripts/stop_stack.py"))

    # 1. build_demo_env enforces turnkey OIDC/proxy/Portal defaults without mutating caller .env
    monkeypatch.delenv("EDUOSS_DOMAIN", raising=False)
    monkeypatch.delenv("COMPOSE_PROFILES", raising=False)
    monkeypatch.delenv("SIS_POSTGRES_HOST", raising=False)
    monkeypatch.delenv("ODS_POSTGRES_HOST", raising=False)
    env = demo_mod["build_demo_env"](
        {
            "SIS_POSTGRES_PASSWORD": "local_pw",
            "SIS_POSTGRES_HOST": "127.0.0.1",
            "ODS_POSTGRES_HOST": "localhost",
        }
    )
    assert env["SIS_POSTGRES_HOST"] == "sis-postgres"
    assert env["ODS_POSTGRES_HOST"] == "sis-postgres"
    remote_pg_env = demo_mod["build_demo_env"]({"SIS_POSTGRES_HOST": "sis.university.edu"})
    assert remote_pg_env["SIS_POSTGRES_HOST"] == "sis.university.edu"
    assert env["EDUOSS_ENV"] == "demo"
    assert env["COMPOSE_PROFILES"] == "ods,demo-auth,admin,ide,mail-demo"
    assert env["OIDC_ISSUER_URL"] == "https://localhost/dex"
    assert env["OAUTH2_PROXY_SKIP_OIDC_DISCOVERY"] == "true"
    assert env["OAUTH2_PROXY_REDEEM_URL"] == "http://dex:5556/dex/token"
    assert env["OAUTH2_PROXY_OIDC_JWKS_URL"] == "http://dex:5556/dex/keys"
    assert env["OAUTH2_PROXY_APPROVAL_PROMPT"] == "auto"
    assert env["OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY"] == "true"

    # 1b. build_demo_env preserves --config campus/sandbox/OIDC overrides instead of clobbering them
    campus_env = demo_mod["build_demo_env"](
        {},
        extra_profiles=("admin", "ide"),
        config_overrides={
            "EDUOSS_ENV": "sandbox",
            "SOURCE_MODE": "campus",
            "SOURCE_ERP": "banner",
            "INGESTION_TARGET": "postgres_ods",
            "INGESTION_TIER": "2",
            "OIDC_ISSUER_URL": "https://login.microsoftonline.com/tenant/v2.0",
        },
    )
    assert campus_env["EDUOSS_ENV"] == "sandbox"
    assert campus_env["SOURCE_MODE"] == "campus"
    assert campus_env["SOURCE_ERP"] == "banner"
    assert campus_env["INGESTION_TARGET"] == "postgres_ods"
    assert campus_env["INGESTION_TIER"] == "2"
    assert campus_env["OIDC_ISSUER_URL"] == "https://login.microsoftonline.com/tenant/v2.0"
    assert campus_env["OAUTH2_PROXY_SKIP_OIDC_DISCOVERY"] == "false"

    # 2. demo_up dry-run defaults to pull-first (--no-build) and supports explicit --build override
    (tmp_path / ".env").write_text("EDUOSS_DOMAIN=demo.university.edu\n", encoding="utf-8")
    plan = demo_mod["demo_up"](repo_root=tmp_path, scale="ci", open_browser=False, dry_run=True)
    assert plan["dry_run"] is True
    assert plan["project"] == "eduoss_demo"
    assert plan["portal_url"] == "https://demo.university.edu/"
    assert plan["build"] is False
    assert plan["pull_policy"] == "missing"
    assert "--no-build" in plan["command"] and "--build" not in plan["command"]
    assert "--profile" in plan["command"] and "demo-auth" in plan["command"] and "admin" in plan["command"] and "ide" in plan["command"]

    plan_build = demo_mod["demo_up"](repo_root=tmp_path, scale="ci", open_browser=False, build=True, dry_run=True)
    assert plan_build["build"] is True
    assert "--build" in plan_build["command"]

    # 2b. _ensure_demo_images pulls missing GHCR images first and only builds custom services still missing
    recorded_cmds: list[list[str]] = []
    pulled_imgs: set[str] = set()

    def _fake_run(cmd: list[str], **kwargs: object) -> object:
        import json as _json
        import subprocess as _sp

        recorded_cmds.append(list(cmd))
        if cmd[:3] == ["docker", "image", "inspect"]:
            img = cmd[3]
            return _sp.CompletedProcess(cmd, 0 if img in pulled_imgs else 1)
        if "config" in cmd and "--format" in cmd:
            payload = {
                "services": {
                    "eduai": {"image": "ghcr.io/division-labs/eduoss-app:0.4.0", "build": {"context": ".."}},
                    "vscodium": {"image": "ghcr.io/division-labs/eduoss-vscodium:0.4.0", "build": {"context": ".."}},
                    "caddy": {"image": "caddy:2.9.1-alpine"},
                }
            }
            return _sp.CompletedProcess(cmd, 0, stdout=_json.dumps(payload), stderr="")
        if "pull" in cmd:
            pulled_imgs.add("ghcr.io/division-labs/eduoss-app:0.4.0")
            pulled_imgs.add("caddy:2.9.1-alpine")
            return _sp.CompletedProcess(cmd, 0)
        return _sp.CompletedProcess(cmd, 0)

    monkeypatch.setattr("subprocess.run", _fake_run)
    demo_mod["_ensure_demo_images"](tmp_path, {"EDUOSS_PULL_POLICY": "missing"}, ("demo-auth",), build=False)
    pull_cmds = [c for c in recorded_cmds if "pull" in c]
    build_cmds = [c for c in recorded_cmds if "build" in c]
    assert len(pull_cmds) == 1 and "--ignore-pull-failures" in pull_cmds[0]
    assert len(build_cmds) == 1 and build_cmds[0][-1] == "vscodium" and "eduai" not in build_cmds[0]

    # 3. stop_stack covers all prod profiles (including demo-auth, admin, ide, gpu) and eduoss_demo
    prod_entries = [entry for entry in stop_mod["COMPOSE_STACKS"] if entry[0] == "deploy/docker-compose.prod.yml"]
    assert len(prod_entries) == 2
    assert {entry[2] for entry in prod_entries} == {None, "eduoss_demo"}
    for _, profiles, _ in prod_entries:
        assert {"demo-auth", "idp-mfa", "mail-demo", "admin", "ide", "ml", "gpu", "decider"}.issubset(set(profiles))

    # 4. Adaptive DuckDB memory limits & Parquet dlt loading prevent exit-137 OOM on constrained Docker VMs
    rec = demo_mod["_recommended_duckdb_mem_limit"]
    assert rec(4.0) == "900MB"
    assert rec(8.0) == "1200MB"
    assert rec(12.0) == "1500MB"
    assert rec(4.0, "2GB") == "2GB"
    sis_bronze_src = (REPO_ROOT / "02-elt-and-orchestration/ingestion/dlt_sis_bronze.py").read_text(encoding="utf-8")
    ext_bronze_src = (REPO_ROOT / "02-elt-and-orchestration/ingestion/dlt_external_sources.py").read_text(encoding="utf-8")
    assert 'loader_file_format="parquet"' in sis_bronze_src
    assert 'loader_file_format="parquet"' in ext_bronze_src
    assert "DuckDbCredentials" in sis_bronze_src and "DuckDbCredentials" in ext_bronze_src

    # 5. Superset Postgres metadata DB, Pillow, and shared dbt_target volume wiring
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["superset-db"]["image"].startswith("postgres:16")
    assert "superset_db_data" in compose["volumes"]
    assert "dbt_target" in compose["volumes"]
    assert "SUPERSET_SQLALCHEMY_DATABASE_URI" in services["superset"]["environment"]
    assert "superset-db" in services["superset"]["depends_on"]
    for dag_svc in ("dagster-webserver", "dagster-daemon"):
        assert any("dbt_target:/app/02-elt-and-orchestration/university_analytics/target" in str(v) for v in services[dag_svc]["volumes"])
    sup_df = (REPO_ROOT / "deploy/superset.Dockerfile").read_text(encoding="utf-8")
    assert "psycopg2-binary" in sup_df and "pillow" in sup_df

    # 6. _seed_demo_if_needed passes PGPASSWORD to every psql docker exec call (scram-sha-256 local auth)
    psql_cmds: list[list[str]] = []

    def _fake_seed_run(cmd: list[str], **kwargs: object) -> object:
        import subprocess as _sp

        if "psql" in cmd:
            psql_cmds.append(list(cmd))
            if "-tAc" in cmd:
                return _sp.CompletedProcess(cmd, 0, stdout="0\n", stderr="")
        return _sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", _fake_seed_run)
    (tmp_path / "01-oltp-olap-and-dba/sql").mkdir(parents=True, exist_ok=True)
    (tmp_path / "01-oltp-olap-and-dba/sql/rls_policies.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "01-oltp-olap-and-dba/sql/rls_dev_test_users.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "01-oltp-olap-and-dba/sql/analyst_rbac_roles.sql").write_text("SELECT 1;", encoding="utf-8")
    seeded = demo_mod["_seed_demo_if_needed"](
        tmp_path,
        {"SIS_POSTGRES_PASSWORD": "scram_test_pw", "SIS_POSTGRES_USER": "sis_admin", "SIS_POSTGRES_DB": "sis_oltp"},
        scale="ci",
    )
    assert seeded is True
    assert len(psql_cmds) == 4
    for pcmd in psql_cmds:
        assert "PGPASSWORD=scram_test_pw" in pcmd, f"Missing PGPASSWORD in psql command: {pcmd}"

    # 7. read_only runtime tmpfs/volumes + offline dbt_packages + OpenMetadata principal/sampleData parity
    assert "/var/lib/mysql-files:mode=1777" in services["openmetadata-mysql"]["tmpfs"]
    assert "om_search_config:/usr/share/opensearch/config" in services["openmetadata-elasticsearch"]["volumes"]
    assert "om_search_config" in compose["volumes"]
    assert "/var/lib/nginx:mode=1777" in services["frappe-frontend"]["tmpfs"]
    assert services["openmetadata-server"]["environment"]["AUTHORIZER_PRINCIPAL_DOMAIN"] == "${OM_PRINCIPAL_DOMAIN:-open-metadata.org}"
    demo_src = (REPO_ROOT / "scripts/demo_stack.py").read_text(encoding="utf-8")
    assert "test -d dbt_packages/dbt_utils || dbt deps" in demo_src
    assert "MINIO_BACKUP_WRITER_ACCESS_KEY" in demo_src
    iam_src = (REPO_ROOT / "scripts/provision_minio_iam.py").read_text(encoding="utf-8")
    assert "MinioAdminException" in iam_src
    om_prof_src = (REPO_ROOT / "03-data-governance/scripts/om_profiler_and_dq.py").read_text(encoding="utf-8")
    assert "keep_idx" in om_prof_src
    assert services["eduai"]["environment"]["COOKBOOK_WORK_DIR"] == "/app/cookbook_work"
    assert "cookbook_work:/app/cookbook_work:rw" in [str(v) for v in services["eduai"]["volumes"]]
    assert "cookbook_site:/app/cookbook_work/site:rw" in [str(v) for v in services["eduai"]["volumes"]]
    app_df = (REPO_ROOT / "deploy/Dockerfile").read_text(encoding="utf-8")
    assert "/app/cookbook_work/site" in app_df


def test_m040_hardening_secrets_sensor_idempotency_e2e_and_upgrade(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import logging
    import runpy

    import duckdb
    from pydantic import ValidationError

    # 1. Production secret parity enforces SUPERSET_DB_PASSWORD, TABULARIS_*, BACKUP_GPG_PASSPHRASE, and MLFLOW_DB_PASSWORD
    val_mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    validate_fn = val_mod["validate_environment"]
    valid_prod = {
        "EDUOSS_ENV": "production",
        "SIS_POSTGRES_PASSWORD": "Prod_Pg_Strong_Pass_2026!",
        "MINIO_ROOT_PASSWORD": "Prod_Minio_Strong_2026!",
        "SUPERSET_SECRET_KEY": "Prod_Superset_Key_2026!",
        "SUPERSET_PASSWORD": "Prod_Superset_Adm_2026!",
        "SUPERSET_DB_PASSWORD": "Prod_Superset_Db_2026!",
        "FRAPPE_PASSWORD": "Prod_Frappe_Adm_2026!",
        "OM_DB_PASSWORD": "Prod_OM_Mysql_Pw_2026!",
        "TABULARIS_WEB_PROXY_SECRET": "Prod_Tabularis_Proxy_Secret_2026!",
        "TABULARIS_SECRET_KEY": "Prod_Tabularis_Key_2026!",
        "BACKUP_GPG_PASSPHRASE": "Prod_Backup_Gpg_Pass_2026!",
        "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
        "OIDC_CLIENT_ID": "eduoss-portal",
        "OIDC_CLIENT_SECRET": "Prod_Oidc_Secret_2026!",
        "OAUTH2_PROXY_COOKIE_SECRET": "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzXzEyMzQ=",
    }
    assert validate_fn(valid_prod).eduoss_env == "production"
    for key in ("SUPERSET_DB_PASSWORD", "TABULARIS_WEB_PROXY_SECRET", "TABULARIS_SECRET_KEY", "BACKUP_GPG_PASSPHRASE"):
        with pytest.raises(ValidationError, match=key):
            validate_fn({**valid_prod, key: "change_me_weak"})
    with pytest.raises(ValidationError, match="MLFLOW_DB_PASSWORD"):
        validate_fn({**valid_prod, "COMPOSE_PROFILES": "admin,ml"})
    assert validate_fn({**valid_prod, "COMPOSE_PROFILES": "admin,ml", "MLFLOW_DB_PASSWORD": "Prod_Mlflow_Db_2026!"}).ml_profile_enabled is True

    # 2. Dagster quarantine triage sensor idempotency via cursor + open Frappe ticket deduplication
    defs_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration/orchestration/definitions.py"))
    eval_triage = defs_mod["evaluate_quarantine_triage"]
    q_db = tmp_path / "quarantine.duckdb"
    con = duckdb.connect(str(q_db))
    con.execute("CREATE SCHEMA main_quarantine")
    con.execute("CREATE TABLE main_quarantine.quarantine_unmapped_programs AS SELECT 1 AS id")
    con.execute("CREATE TABLE main_quarantine.quarantine_orphan_aid AS SELECT 1 AS id WHERE FALSE")
    con.close()

    cursor1, tickets1, _ = eval_triage(q_db, cursor_raw=None, open_subjects=set())
    assert len(tickets1) == 1
    _cursor2, tickets2, _ = eval_triage(q_db, cursor_raw=cursor1, open_subjects=set())
    assert tickets2 == [], "Unchanged quarantine count must not emit duplicate tickets"
    # Even with cleared cursor, existing open Frappe subject prevents duplicate filing
    _, tickets3, _ = eval_triage(q_db, cursor_raw=None, open_subjects={tickets1[0]["subject"]})
    assert tickets3 == []

    # 3. Structured JSON logging helper emits valid JSON lines
    log_mod = runpy.run_path(str(REPO_ROOT / "scripts/structured_log.py"))
    logger = log_mod["get_logger"]("eduoss.test_json", fmt="json", level="INFO")
    log_mod["log_event"](logger, logging.INFO, "probe_event", role="admin")
    rec = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rec["message"] == "probe_event" and rec["role"] == "admin"

    # 4. Playwright E2E plan matrix covers all 4 roles and expected RBAC bounds
    e2e_mod = runpy.run_path(str(REPO_ROOT / "scripts/verify_portal_e2e.py"))
    plan = e2e_mod["build_e2e_plan"]("https://localhost", include_mlflow=True, include_ide=True)
    assert plan["persona_count"] == 4
    by_role = {row["role_id"]: row for row in plan["matrix"]}
    assert "https://localhost/mlflow/" in by_role["ir_analyst"]["allowed_urls"]
    assert "https://localhost/mlflow/" in by_role["provost"]["blocked_urls"]
    assert "https://localhost/mlflow/" in by_role["dean_eng"]["blocked_urls"]
    assert "https://localhost/ide/" in by_role["ir_analyst"]["allowed_urls"]


def test_m051_02_network_split_container_hardening_and_scoped_iam() -> None:
    """Verify #140 eduoss_data_internal split, CIS/NIST controls, zero root broadcast & scoped MinIO/PG IAM."""
    import runpy

    import yaml

    hard_mod = runpy.run_path(str(REPO_ROOT / "scripts/check_container_hardening.py"))
    violations = hard_mod["audit_compose_hardening"](REPO_ROOT)
    assert violations == [], f"Container hardening violations: {violations}"

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    nets = compose["networks"]
    assert nets["eduoss_data_internal"]["internal"] is True
    assert "eduoss_ingress" in nets and "eduoss_egress" in nets
    assert (REPO_ROOT / "deploy/docker-compose.egress.yml").is_file()

    # Internal Caddy Ollama gateway allows internal:true containers to reach Host Metal Ollama safely,
    # and every {$VAR} referenced by Caddyfile/Caddyfile.subdomains must be wired into caddy.environment.
    import tomllib

    caddy_env = compose["services"]["caddy"]["environment"]
    for caddy_rel in ("deploy/Caddyfile", "deploy/Caddyfile.subdomains"):
        ctxt = (REPO_ROOT / caddy_rel).read_text(encoding="utf-8")
        assert "http://:11434" in ctxt and "header_up Host localhost:11434" in ctxt
        referenced_vars = set(re.findall(r"\{\$([A-Za-z0-9_]+)", ctxt))
        missing_caddy_vars = sorted(referenced_vars - set(caddy_env))
        assert not missing_caddy_vars, f"{caddy_rel} references env vars missing from caddy service: {missing_caddy_vars}"

    # Dagster workers use the Linux named volume dlt_staging (not host virtiofs bind-mount) for dlt/tmp scratch.
    assert "dlt_staging" in compose["volumes"]
    for dag_svc in ("dagster-webserver", "dagster-daemon"):
        svc_cfg = compose["services"][dag_svc]
        assert "dlt_staging:/var/lib/eduoss/dlt-staging" in svc_cfg["volumes"]
        assert svc_cfg["environment"]["DLT_DATA_DIR"] == "/var/lib/eduoss/dlt-staging"
        assert svc_cfg["environment"]["TMPDIR"] == "/var/lib/eduoss/dlt-staging/tmp"

    # Inline Python 3.12 Dockerfile package pins must stay synchronized with uv.lock.
    lock_versions: dict[str, set[str]] = {}
    for pkg in tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8")).get("package", []):
        lock_versions.setdefault(str(pkg.get("name", "")).lower(), set()).add(str(pkg.get("version", "")))
    for df_rel in (
        "deploy/Dockerfile",
        "deploy/mlflow.Dockerfile",
        "deploy/cookbook.Dockerfile",
        "deploy/vscodium.Dockerfile",
    ):
        df_txt = (REPO_ROOT / df_rel).read_text(encoding="utf-8")
        pins = re.findall(r"([A-Za-z0-9][A-Za-z0-9_-]*)==([0-9][0-9A-Za-z._-]*)", df_txt)
        assert pins, f"{df_rel} must pin inline pip packages to exact uv.lock versions"
        for pkg_name, pinned_ver in pins:
            norm = pkg_name.lower()
            assert pinned_ver in lock_versions.get(norm, set()), (
                f"{df_rel} pins {pkg_name}=={pinned_ver}, but uv.lock has {sorted(lock_versions.get(norm, set()))}"
            )

    # sis-postgres enforces SCRAM-SHA-256 and interactive roles bound statement_timeout = '30s'
    pg_svc = compose["services"]["sis-postgres"]
    assert "scram-sha-256" in pg_svc["environment"]["POSTGRES_INITDB_ARGS"]
    assert "password_encryption=scram-sha-256" in pg_svc["command"]
    rls_sql = (REPO_ROOT / "01-oltp-olap-and-dba/sql/rls_policies.sql").read_text(encoding="utf-8")
    rls_dev_sql = (REPO_ROOT / "01-oltp-olap-and-dba/sql/rls_dev_test_users.sql").read_text(encoding="utf-8")
    assert "ALTER ROLE role_ir_analyst SET statement_timeout = '30s';" in rls_sql
    assert "FORCE ROW LEVEL SECURITY;" in rls_sql
    assert "WITH PASSWORD" not in rls_sql
    assert "ALTER ROLE dean_eng_user SET statement_timeout = '30s';" in rls_dev_sql

    # Scoped MinIO IAM includes ml-pipeline-rw and statutory-reader, mapped cleanly in runtime_secrets
    iam_mod = runpy.run_path(str(REPO_ROOT / "scripts/provision_minio_iam.py"))
    policies = iam_mod["build_iam_policies"]()
    assert set(policies) == {
        "bronze-writer",
        "gold-reader",
        "gold-writer",
        "statutory-reader",
        "backup-writer",
        "ml-pipeline-rw",
    }
    sec_mod = runpy.run_path(str(REPO_ROOT / "scripts/runtime_secrets.py"))
    assert "ml-pipeline-rw" in sec_mod["MINIO_SERVICE_ACCOUNT_ENV_MAP"]
    assert "statutory-reader" in sec_mod["MINIO_SERVICE_ACCOUNT_ENV_MAP"]

    # demo_stack build_demo_env provisions scoped MinIO service-account defaults
    demo_mod = runpy.run_path(str(REPO_ROOT / "scripts/demo_stack.py"))
    demo_env = demo_mod["build_demo_env"]({})
    assert demo_env["MINIO_ML_PIPELINE_ACCESS_KEY"] == "eduoss-ml-pipeline"
    assert demo_env["MINIO_BACKUP_WRITER_ACCESS_KEY"] == "eduoss-backup-writer"


def test_m051_03_secrets_pqc_cloud_seams_tls_and_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #141 PQC crypto policy, *_FILE strictness, cloud S3 seams, X-Request-ID, /metrics & README tables."""
    import io
    import logging
    import runpy

    import yaml
    from pydantic import ValidationError

    # 1. PQC crypto-agility registry & provision_schema integration
    cp_mod = runpy.run_path(str(REPO_ROOT / "scripts/crypto_policy.py"))
    pol_hyb = cp_mod["resolve_crypto_policy"]("pqc_hybrid")
    assert pol_hyb.min_tls_protocol == "tls1.3"
    assert "X25519MLKEM768" in pol_hyb.tls_curves
    assert pol_hyb.backup_cipher_backend == "age"
    assert pol_hyb.audit_hash_algorithm == "sha384"

    prov_mod = runpy.run_path(str(REPO_ROOT / "scripts/provision_schema.py"))
    cfg = prov_mod["EduossProvisionConfig"](
        mode="sandbox",
        security={"crypto_profile": "pqc_hybrid", "internal_tls_enabled": True, "require_file_secrets": True},
        backup={"s3_endpoint": "https://s3.us-east-1.amazonaws.com", "s3_use_iam_role": True, "sse_mode": "SSE-KMS"},
        observability={"otlp_endpoint": "http://otel-collector:4318"},
    )
    ov = prov_mod["provision_to_env_overrides"](cfg)
    assert ov["EDUOSS_TLS_MIN_PROTOCOL"] == "tls1.3"
    assert "X25519MLKEM768" in ov["EDUOSS_TLS_CURVES"]
    assert ov["EDUOSS_BACKUP_CIPHER_BACKEND"] == "age"
    assert ov["EDUOSS_S3_USE_IAM_ROLE"] == "true"
    assert ov["MINIO_SSE_MODE"] == "SSE-KMS"
    assert ov["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://otel-collector:4318"

    # 2. validate_env enforces EDUOSS_REQUIRE_FILE_SECRETS=true against inline plaintext secrets
    val_mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    sec_keys = (
        "SIS_POSTGRES_PASSWORD",
        "MINIO_ROOT_PASSWORD",
        "SUPERSET_SECRET_KEY",
        "SUPERSET_PASSWORD",
        "SUPERSET_DB_PASSWORD",
        "FRAPPE_PASSWORD",
        "OM_DB_PASSWORD",
        "TABULARIS_WEB_PROXY_SECRET",
        "TABULARIS_SECRET_KEY",
        "BACKUP_GPG_PASSPHRASE",
        "OIDC_CLIENT_SECRET",
        "OAUTH2_PROXY_COOKIE_SECRET",
    )
    file_env: dict[str, str] = {
        "EDUOSS_ENV": "production",
        "EDUOSS_SECURITY_PROFILE": "standup",
        "EDUOSS_REQUIRE_FILE_SECRETS": "true",
        "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
        "OIDC_CLIENT_ID": "eduoss-portal",
    }
    for k in sec_keys:
        fpath = tmp_path / k.lower()
        val = "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzXzEyMzQ=" if k == "OAUTH2_PROXY_COOKIE_SECRET" else f"Strong_{k}_2026!"
        fpath.write_text(val, encoding="utf-8")
        file_env[f"{k}_FILE"] = str(fpath)
    assert val_mod["validate_environment"](file_env).require_file_secrets is True
    with pytest.raises(ValidationError, match="EDUOSS_REQUIRE_FILE_SECRETS=true"):
        val_mod["validate_environment"]({**file_env, "SIS_POSTGRES_PASSWORD": "Inline_Password_2026!"})

    # 3. Cloud S3 / SSE-KMS config & *_FILE overlays
    rs_mod = runpy.run_path(str(REPO_ROOT / "scripts/runtime_secrets.py"))
    monkeypatch.setenv("EDUOSS_S3_ENDPOINT", "https://s3.us-east-1.amazonaws.com")
    monkeypatch.setenv("EDUOSS_S3_USE_IAM_ROLE", "true")
    monkeypatch.setenv("MINIO_SSE_MODE", "SSE-KMS")
    kms_f = tmp_path / "kms_key"
    kms_f.write_text("arn:aws:kms:us-east-1:123456789012:key/abc\n", encoding="utf-8")
    monkeypatch.setenv("KMS_KEY_ID_FILE", str(kms_f))
    s3_cfg = rs_mod["get_s3_client_config"]("gold-writer")
    assert s3_cfg["endpoint"] == "s3.us-east-1.amazonaws.com"
    assert s3_cfg["secure"] is True and s3_cfg["use_iam_role"] is True
    assert s3_cfg["sse_mode"] == "SSE-KMS" and str(s3_cfg["kms_key_id"]).startswith("arn:aws:kms:")

    sec_overlay = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.secrets.yml").read_text(encoding="utf-8"))
    assert sec_overlay["services"]["sis-postgres"]["environment"]["POSTGRES_PASSWORD_FILE"] == "/run/secrets/sis_postgres_password"
    assert sec_overlay["services"]["volume-backup"]["environment"]["GPG_PASSPHRASE_FILE"] == "/run/secrets/backup_gpg_passphrase"
    tls_overlay = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.internal-tls.yml").read_text(encoding="utf-8"))
    assert tls_overlay["services"]["sis-pgbouncer"]["environment"]["SERVER_TLS_SSLMODE"] == "verify-full"

    # 4. X-Request-ID correlation in structured_log & GET /metrics Prometheus exposition
    log_mod = runpy.run_path(str(REPO_ROOT / "scripts/structured_log.py"))
    log_mod["set_request_id"]("req-trace-9988")
    buf = io.StringIO()
    lgr = logging.getLogger("eduoss.reqid_test")
    lgr.handlers.clear()
    lgr.setLevel(logging.INFO)
    h = logging.StreamHandler(buf)
    h.setFormatter(log_mod["_JsonLineFormatter"]())
    lgr.addHandler(h)
    log_mod["log_event"](lgr, logging.INFO, "correlated_probe", role="admin")
    rec = json.loads(buf.getvalue().strip())
    assert rec["request_id"] == "req-trace-9988"
    log_mod["set_request_id"]("")

    web_app = _load_web_app()
    captured_metrics: list[tuple[int, str, dict[str, str]]] = []

    class _MetricsReq(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/metrics"
            self.headers = _http_headers({"X-Request-ID": "trace-metrics-42", "X-Eduoss-Role": "admin"})

        def _send_bytes(
            self,
            body: bytes,
            _ctype: str,
            status: int = 200,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            captured_metrics.append((int(status), body.decode("utf-8"), extra_headers or {}))

    _MetricsReq().do_GET()
    assert captured_metrics[0][0] == 200
    assert "eduoss_ai_queue_depth" in captured_metrics[0][1]
    assert "eduoss_audit_chain_valid" in captured_metrics[0][1]

    # 5. README.md tables contain no bold formatting inside table body rows
    readme_lines = (REPO_ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    in_table = False
    for line_no, line in enumerate(readme_lines, start=1):
        if line.startswith("|") and line.endswith("|"):
            if not in_table:
                in_table = True
                continue  # header row
            if re.match(r"^\|[\s:|-]+\|$", line):
                continue  # separator row
            assert "**" not in line and "__" not in line, f"README.md:{line_no} table body must not bold contents: {line}"
        else:
            in_table = False


def test_m051_04_worm_backups_socket_proxy_pitr_and_atomic_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #142 docker-socket-proxy isolation, full-volume backup coverage, WORM/age/PITR & auto-rollback."""
    import runpy
    import subprocess
    from datetime import UTC, datetime, timedelta

    import duckdb
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    # 1. docker-socket-proxy holds raw docker.sock on isolated eduoss_socket_proxy; volume-backup uses tcp://docker-socket-proxy:2375
    dsp = compose["services"]["docker-socket-proxy"]
    assert dsp["networks"] == ["eduoss_socket_proxy"]
    assert dsp["environment"]["CONTAINERS"] == "1" and dsp["environment"]["POST"] == "1"
    vb = compose["services"]["volume-backup"]
    assert vb["environment"]["DOCKER_HOST"] == "tcp://docker-socket-proxy:2375"
    assert not any("/var/run/docker.sock" in str(v) for v in vb["volumes"])
    for key in ("GPG_PUBLIC_KEY_RING", "AGE_PUBLIC_KEYS", "NOTIFICATION_URLS", "EXEC_LABEL"):
        assert key in vb["environment"]

    # 2. doctor.py fails in standup if latest backup archive > 26 hours old
    doc_mod = runpy.run_path(str(REPO_ROOT / "scripts/doctor.py"))
    stale_res = doc_mod["check_backup_readiness"](
        {"EDUOSS_ENV": "production", "EDUOSS_SECURITY_PROFILE": "standup"},
        backup_inspector=lambda _e: (True, True, datetime.now(UTC) - timedelta(hours=27)),
    )
    assert stale_res[0].status == "FAIL" and "26h SLA" in stale_res[0].detail

    # 3. backup_rollback.py WORM dry-run, heartbeat, hot PITR dry-run, guarded restore-live & simulated failed upgrade auto-rollback
    br_mod = runpy.run_path(str(REPO_ROOT / "scripts/backup_rollback.py"))
    # Verify disk headroom check rejects genuinely low disk and handles macOS APFS purgeable capacity
    with monkeypatch.context() as mp:
        mp.setitem(br_mod["check_disk_headroom"].__globals__, "_available_disk_bytes", lambda _p=REPO_ROOT: (50 * 1024**3, 1000 * 1024**3))
        assert br_mod["check_disk_headroom"](tmp_path)["ok"] is False
        with pytest.raises(RuntimeError, match="Insufficient free disk"):
            br_mod["run_hot_pitr_snapshot"](repo_root=tmp_path, dry_run=False)
    with monkeypatch.context() as mp:
        mp.setattr(br_mod["sys"], "platform", "darwin")
        mp.setattr(br_mod["shutil"], "disk_usage", lambda _p: type("_U", (), {"free": 25 * 1024**3, "total": 1000 * 1024**3})())
        mp.setitem(br_mod["_available_disk_bytes"].__globals__, "_macos_important_available_bytes", lambda _p: 300 * 1024**3)
        assert br_mod["check_disk_headroom"](tmp_path)["ok"] is True
    monkeypatch.setitem(br_mod["check_disk_headroom"].__globals__, "_available_disk_bytes", lambda _p=REPO_ROOT: (400 * 1024**3, 1000 * 1024**3))

    worm_dry = br_mod["configure_backup_worm_and_replication"](worm_days=30, remote_s3_uri="s3://offsite.edu/backups", dry_run=True)
    assert worm_dry["worm_mode"] == "COMPLIANCE" and worm_dry["worm_days"] == 30

    (tmp_path / "data" / "bi").mkdir(parents=True)
    db_file = tmp_path / "data" / "bi" / "university_lakehouse_bi.duckdb"
    con = duckdb.connect(str(db_file))
    con.execute("CREATE TABLE census_snap AS SELECT 'v1' AS version, TRUE AS is_frozen")
    con.close()

    hb = br_mod["record_backup_heartbeat"](repo_root=tmp_path, status="ok", archive_name="test.tar.zst.age", alert_mode="shadow")
    assert hb["alert_mode"] == "shadow" and hb["notified"] is False
    assert (tmp_path / "data/audit/backup_heartbeats/latest.json").is_file()

    pitr_dry = br_mod["run_hot_pitr_snapshot"](repo_root=tmp_path, dry_run=True)
    assert pitr_dry["passed"] is True and "pg_switch_wal" in pitr_dry["steps"]

    pitr_cmds: list[list[str]] = []
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD", "SecretPgPw123!")
    monkeypatch.setenv("FRAPPE_DB_ROOT_PASSWORD", "SecretMariaPw123!")
    pitr_ok = br_mod["run_hot_pitr_snapshot"](
        repo_root=tmp_path,
        out_dir=tmp_path / "pitr_out",
        dry_run=False,
        cmd_runner=lambda cmd: (pitr_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, stdout="0/100\n", stderr="")),
    )
    assert pitr_ok["passed"] is True
    pg_pitr_cmds = [c for c in pitr_cmds if "psql" in c]
    maria_pitr_cmds = [c for c in pitr_cmds if "mariadb-dump" in c]
    assert len(pg_pitr_cmds) == 1 and "PGPASSWORD" in pg_pitr_cmds[0]
    assert len(maria_pitr_cmds) == 1 and "MYSQL_PWD" in maria_pitr_cmds[0]
    assert all("SecretPgPw123!" not in arg and "SecretMariaPw123!" not in arg for cmd in pitr_cmds for arg in cmd)

    # Failed MariaDB dump or unavailable Postgres LSN must fail closed (passed=False)
    pitr_fail = br_mod["run_hot_pitr_snapshot"](
        repo_root=tmp_path,
        out_dir=tmp_path / "pitr_fail",
        dry_run=False,
        cmd_runner=lambda cmd: subprocess.CompletedProcess(cmd, 1 if "mariadb-dump" in cmd else 0, stdout="0/100\n" if "psql" in cmd else "", stderr="err"),
    )
    assert pitr_fail["passed"] is False and pitr_fail["mariadb_dumped"] is False
    assert not (tmp_path / "pitr_fail" / "frappe_mariadb.sql").exists()

    with pytest.raises(PermissionError, match="--confirm"):
        br_mod["restore_live"](repo_root=tmp_path, confirm=False, dry_run=False)
    assert br_mod["restore_live"](repo_root=tmp_path, dry_run=True)["ready"] is True

    # Simulate failed upgrade -> mutates DuckDB after checkpoint -> auto-rollback restores exact pre-upgrade DuckDB!
    def _failing_upgrade_health() -> bool:
        c2 = duckdb.connect(str(db_file))
        c2.execute("DELETE FROM census_snap")
        c2.close()
        return False

    upg = br_mod["deploy_upgrade"](
        repo_root=tmp_path,
        target_tag="0.5.0",
        health_check_fn=_failing_upgrade_health,
        cmd_runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    assert upg["passed"] is False and upg["auto_rolled_back"] is True
    c3 = duckdb.connect(str(db_file), read_only=True)
    row = c3.execute("SELECT version, is_frozen FROM census_snap").fetchone()
    c3.close()
    assert row == ("v1", True)
    assert (tmp_path / "data/exports/rollback_audit.jsonl").is_file()

    # 4. restore_drill.sh supports .age/.gpg dynamically without upfront gpg requirement, fails closed on missing *_FILE, passes bash -n and --dry-run
    rd_script = REPO_ROOT / "scripts/restore_drill.sh"
    assert subprocess.run(["bash", "-n", str(rd_script)], check=False).returncode == 0
    rd_text = rd_script.read_text(encoding="utf-8")
    assert "AGE_KEY_FILE" in rd_text and "PGPASSWORD=" in rd_text
    assert rd_text.index('if [[ "$ARCHIVE_NAME" == *.age ]]') < rd_text.index("command -v gpg")
    assert "BACKUP_GPG_PASSPHRASE_FILE missing or unreadable" in rd_text


def test_cross_platform_windows_support_and_vscodium_mlflow_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import runpy

    import yaml

    # 1. .gitattributes enforces LF on container shell entrypoints & code
    gitattr = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in gitattr
    assert "*.py text eol=lf" in gitattr

    # 2. VSCodium & MLflow hardening fixes
    vsc_df = (REPO_ROOT / "deploy/vscodium.Dockerfile").read_text(encoding="utf-8")
    assert "ipykernel install --prefix /opt/eduoss-venv" in vsc_df and "ipykernel install --user" not in vsc_df
    assert "JUPYTER_PATH=/opt/eduoss-venv/share/jupyter" in vsc_df

    prod = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    vsc_svc = prod["services"]["vscodium"]
    assert "/home/eduoss/.jupyter:mode=1777" in vsc_svc["tmpfs"]
    assert "/home/eduoss/.ipython:mode=1777" in vsc_svc["tmpfs"]
    ml_svc = prod["services"]["mlflow"]
    assert "/home/eduoss:mode=1777" in ml_svc["tmpfs"]
    assert ml_svc["mem_limit"] == "1024m" and ml_svc["pids_limit"] == 256
    assert "--workers" in ml_svc["command"] and "1" in ml_svc["command"]
    assert "--static-prefix" in ml_svc["command"] and "/mlflow" in ml_svc["command"]
    assert "/mlflow/health" in str(ml_svc["healthcheck"]["test"])

    # 3. demo_stack auto-enables `ml` via resolve_profiles on >=10 GiB Docker VM
    demo_mod = runpy.run_path(str(REPO_ROOT / "scripts/demo_stack.py"))
    env_with_ml = demo_mod["build_demo_env"]({}, extra_profiles=("ml",))
    assert env_with_ml["EDUOSS_ML_ENABLED"] == "true"
    env_no_ml = demo_mod["build_demo_env"]({})
    assert env_no_ml["EDUOSS_ML_ENABLED"] == "false"

    # 4. Windows paths & no-crash guards in cross-platform CLI helpers
    for mod_rel in ("scripts/eduoss_cli.py", "scripts/console_ui.py", "scripts/runtime_env.py", "scripts/runtime_secrets.py"):
        src_mod = (REPO_ROOT / mod_rel).read_text(encoding="utf-8")
        assert "from typing import TYPE_CHECKING, NotRequired" not in src_mod
        assert "from typing import Self" not in src_mod or "if TYPE_CHECKING:" in src_mod
    cli_mod = runpy.run_path(str(REPO_ROOT / "scripts/eduoss_cli.py"))
    bg_mod = runpy.run_path(str(REPO_ROOT / "scripts/break_glass.py"))
    with monkeypatch.context() as mp:
        mp.setattr(cli_mod["os"], "name", "nt")
        assert cli_mod["venv_bin_dir"](tmp_path) == tmp_path.joinpath(".venv", "Scripts")
        cert_dir = tmp_path / "certs"
        cli_mod["ensure_internal_tls_certs"](cert_dir)
        assert (cert_dir / "ca.crt").is_file() and (cert_dir / "server.crt").is_file()

        mp.setattr(bg_mod["os"], "name", "nt")
        res = bg_mod["issue_break_glass_session"](
            reason="Windows IdP recovery test",
            audit_path=tmp_path / "audit.jsonl",
            token_out_path=tmp_path / "tok.json",
        )
        assert res["host"] and (tmp_path / "tok.json").is_file()

    pdf_mod = runpy.run_path(str(REPO_ROOT / "scripts/render_pdf.py"))
    assert callable(pdf_mod["find_chromium_executable"])
    portal_src = (REPO_ROOT / "04-bi-and-analytics/ai_assistant/portal_ui.py").read_text(encoding="utf-8")
    assert "%-d" not in portal_src
    site_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/site.py").read_text(encoding="utf-8")
    assert "zensical.exe" in site_src


def test_audit_secrets_compose_rls_and_break_glass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #217 fail-closed *_FILE resolution, Compose/ITSM credential isolation, and break-glass 0600 permissions."""
    import os
    import runpy
    import stat

    import yaml

    rs_mod = runpy.run_path(str(REPO_ROOT / "scripts/runtime_secrets.py"))
    missing_file = tmp_path / "missing_secret"
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD_FILE", str(missing_file))
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD", "fallback_should_not_be_used")
    with pytest.raises(FileNotFoundError):
        rs_mod["get_secret"]("SIS_POSTGRES_PASSWORD", "default_should_not_be_used")

    empty_file = tmp_path / "empty_secret"
    empty_file.write_text("   \n", encoding="utf-8")
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD_FILE", str(empty_file))
    with pytest.raises(ValueError, match="empty"):
        rs_mod["get_secret"]("SIS_POSTGRES_PASSWORD", "default_should_not_be_used")

    monkeypatch.delenv("SIS_POSTGRES_PASSWORD_FILE", raising=False)
    monkeypatch.delenv("SIS_POSTGRES_PASSWORD", raising=False)
    monkeypatch.setenv("EDUOSS_ENV", "production")
    with pytest.raises(RuntimeError, match="SIS_POSTGRES_PASSWORD"):
        rs_mod["get_pg_connect_kwargs"]()

    val_mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    with pytest.raises(ValueError, match="missing or unreadable"):
        val_mod["resolve_secret"]({"SIS_POSTGRES_PASSWORD_FILE": str(missing_file)}, "SIS_POSTGRES_PASSWORD", "fallback")

    userlist_mod = runpy.run_path(str(REPO_ROOT / "deploy/pgbouncer/generate_userlist.py"))
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD_FILE", str(missing_file))
    with pytest.raises(FileNotFoundError):
        userlist_mod["main"]()

    prod_doc = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert "admin" not in str(prod_doc["services"]["frappe-mariadb"]["environment"])
    assert not prod_doc["services"]["frappe-frontend"].get("ports")

    bg_mod = runpy.run_path(str(REPO_ROOT / "scripts/break_glass.py"))
    audit_log = tmp_path / "bg_audit.jsonl"
    tok_file = tmp_path / "bg_token.json"
    bg_mod["issue_break_glass_session"](
        reason="IdP outage recovery drill",
        ttl_minutes=10,
        audit_path=audit_log,
        token_out_path=tok_file,
    )
    if os.name != "nt":
        assert stat.S_IMODE(tok_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(audit_log.stat().st_mode) == 0o600


def test_audit_ferpa_standup_lock_and_audit_ledger_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #219 standup FERPA lock, audit ledger pruning anchor, and corrupt JSON tail rejection."""
    import runpy
    import threading

    eng_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/eduai_engine.py"))
    monkeypatch.setenv("EDUOSS_ENV", "production")
    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "standup")
    monkeypatch.setenv("EDUOSS_FERPA_SUPPRESSION_ENABLED", "false")
    with pytest.raises(ValueError, match="cannot be disabled"):
        eng_mod["get_ferpa_suppression_config"]()

    monkeypatch.setenv("EDUOSS_FERPA_SUPPRESSION_ENABLED", "true")
    monkeypatch.setenv("EDUOSS_FERPA_SUPPRESSION_THRESHOLD", "3")
    with pytest.raises(ValueError, match=">= 10"):
        eng_mod["get_ferpa_suppression_config"]()

    monkeypatch.setenv("EDUOSS_FERPA_SUPPRESSION_THRESHOLD", "10")
    suppressed = eng_mod["_suppress_small_cells"](
        [{"headcount": 4}],
        role="provost_user",
        enabled=False,
        threshold=2,
    )
    assert suppressed == [{"headcount": "Suppressed (n < 10)"}]

    # Audit ledger archive pruning writes a verifiable anchor checkpoint so retained logs remain valid
    led_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/audit_ledger.py"))
    ledger_p = tmp_path / "ledger.jsonl"
    audit_p = tmp_path / "audit.jsonl"
    lock = threading.Lock()
    for i in range(6):
        led_mod["append_ledger"](
            {"role": "provost_user", "question": f"Q{i}", "status": "ok"},
            ledger_path=ledger_p,
            audit_path=audit_p,
            lock=lock,
            default_role="provost_user",
            max_bytes=120,
            retention_days=30,
            max_archives=1,
        )
    ok_pruned, cnt_pruned = led_mod["verify_audit_chain"](audit_p)
    assert ok_pruned is True and cnt_pruned >= 1
    assert (tmp_path / "audit.anchor.json").is_file()

    # Corrupt JSON tail raises instead of silently hashing truncated text
    with audit_p.open("a", encoding="utf-8") as fh:
        fh.write('{"role":"provost_user", "corrupt":\n')
    with pytest.raises(ValueError, match="Corrupt JSON tail"):
        led_mod["last_audit_hash"](audit_p)


def test_phase0_systemic_hardening_caddy_parity_killswitch_crypto_and_hecvat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify #241 Caddyfile parity, EduAI kill switch, crypto_policy ledger, hardening invariants & HECVAT links."""
    import subprocess
    import threading

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from scripts import check_container_hardening as cch
    from scripts import runtime_env

    # 1. Mechanical Caddyfile <-> Caddyfile.subdomains upstream parity (including keycloak:8080)
    c_main = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    c_sub = (REPO_ROOT / "deploy/Caddyfile.subdomains").read_text(encoding="utf-8")
    up_main = set(re.findall(r"reverse_proxy\s+([a-z0-9_-]+:\d+)", c_main))
    up_sub = set(re.findall(r"reverse_proxy\s+([a-z0-9_-]+:\d+)", c_sub))
    assert up_main == up_sub and "keycloak:8080" in up_sub
    assert "protocols h1 h2" in c_main and "protocols h1 h2" in c_sub

    # 2. Container hardening invariants catch volume-backup missing /var/lock tmpfs and OpenSearch heap > 55%
    assert cch.audit_compose_hardening(REPO_ROOT) == []
    bad_doc: dict[str, object] = {
        "networks": {
            "eduoss_ingress": {},
            "eduoss_data_internal": {"internal": True},
            "eduoss_socket_proxy": {"internal": True},
        },
        "services": {
            "volume-backup": {
                "security_opt": ["no-new-privileges:true"],
                "cap_drop": ["ALL"],
                "read_only": True,
                "pids_limit": 128,
                "mem_limit": "512m",
                "tmpfs": ["/tmp:mode=1777"],
                "networks": ["eduoss_data_internal", "eduoss_socket_proxy"],
                "volumes": [f"{v}:/backup/{v}:ro" for v in sorted(cch.REQUIRED_BACKUP_VOLUME_MOUNTS)],
            },
            "openmetadata-elasticsearch": {
                "security_opt": ["no-new-privileges:true"],
                "cap_drop": ["ALL"],
                "read_only": True,
                "pids_limit": 256,
                "mem_limit": "1536m",
                "environment": ["OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g"],
                "networks": ["eduoss_data_internal"],
            },
        },
    }
    bad_viols = cch._audit_compose_doc(bad_doc, label="synthetic")
    assert any("missing writable /var/lock tmpfs" in v for v in bad_viols)
    assert any("exceeds 55% of mem_limit" in v for v in bad_viols)

    # 3. Zero-trust project detector & portal base URL resolver in runtime_env
    proj = runtime_env.detect_active_compose_project(
        cmd_runner=lambda _cmd: subprocess.CompletedProcess(
            ["docker", "ps"], 0, stdout="eduoss_demo-caddy-1\neduoss_demo-dagster-webserver-1\n", stderr=""
        )
    )
    assert proj == "eduoss_demo"
    assert runtime_env.resolve_portal_base_url({"EDUOSS_DOMAIN": "data.university.edu"}) == "https://data.university.edu"

    # 4. EduAI global & per-role incident kill switch (HECVAT 4.1.6 AIGN-02 / AIPL-03 / AIPL-04)
    import importlib.util

    wa_spec = importlib.util.spec_from_file_location("_eduoss_wa_p0", REPO_ROOT / "04-bi-and-analytics/ai_assistant/web_app.py")
    assert wa_spec and wa_spec.loader
    wa_mod = importlib.util.module_from_spec(wa_spec)
    wa_spec.loader.exec_module(wa_mod)
    monkeypatch.setenv("EDUOSS_EDUAI_ENABLED", "false")
    ok_all, msg_all = wa_mod.is_eduai_enabled_for_role("provost_user")
    assert ok_all is False and "EDUOSS_EDUAI_ENABLED=false" in msg_all
    monkeypatch.setenv("EDUOSS_EDUAI_ENABLED", "true")
    monkeypatch.setenv("EDUOSS_EDUAI_DISABLED_ROLES", "dean_eng_user")
    assert wa_mod.is_eduai_enabled_for_role("dean_eng_user")[0] is False
    assert wa_mod.is_eduai_enabled_for_role("provost_user")[0] is True

    # 5. Audit ledger honors EDUOSS_CRYPTO_PROFILE (pqc_hybrid -> sha384) and verifies mixed chains cleanly
    al_spec = importlib.util.spec_from_file_location("_eduoss_al_p0", REPO_ROOT / "04-bi-and-analytics/ai_assistant/audit_ledger.py")
    assert al_spec and al_spec.loader
    al_mod = importlib.util.module_from_spec(al_spec)
    al_spec.loader.exec_module(al_mod)
    audit_p = tmp_path / "ai_query_audit.jsonl"
    ledger_p = tmp_path / "ai_query_ledger.jsonl"
    lock = threading.Lock()
    monkeypatch.setenv("EDUOSS_CRYPTO_PROFILE", "classical_modern")
    al_mod.append_ledger({"role": "provost_user", "question": "Q1"}, ledger_path=ledger_p, audit_path=audit_p, lock=lock, default_role="provost_user", max_bytes=1024 * 1024, retention_days=30, max_archives=5)
    monkeypatch.setenv("EDUOSS_CRYPTO_PROFILE", "pqc_hybrid")
    al_mod.append_ledger({"role": "provost_user", "question": "Q2"}, ledger_path=ledger_p, audit_path=audit_p, lock=lock, default_role="provost_user", max_bytes=1024 * 1024, retention_days=30, max_archives=5)
    recs = [json.loads(ln) for ln in audit_p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(recs[0]["entry_sha256"]) == 64 and len(recs[1]["entry_sha256"]) == 96
    assert al_mod.verify_audit_chain(audit_p) == (True, 2)

    # 6. MLflow Model Registry name wired & HECVAT copyright guardrail + link-only standards catalog present
    ml_src = (REPO_ROOT / "04-bi-and-analytics/ml/gateway_dfw_xgboost.py").read_text(encoding="utf-8")
    assert 'registered_model_name="gateway_dfw_risk_xgboost"' in ml_src
    phase7_readme = (REPO_ROOT / "07-executive-strategy-and-tco/README.md").read_text(encoding="utf-8")
    assert "Official External Templates & Standards" in phase7_readme
    assert "07-executive-strategy-and-tco/*.xlsx" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    hecvat_md = (REPO_ROOT / "07-executive-strategy-and-tco/HECVAT-4-RFP-Rubric.md").read_text(encoding="utf-8")
    assert "One-Line Local-AI Proof" in hecvat_md and "OPEM-01..10" in hecvat_md

    # 7. Dagster dbt assets depend strictly on sis_and_external_bronze and serialize DuckDB writers
    from dagster import AssetKey

    elt_dir = str(REPO_ROOT / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from orchestration import definitions as dag_defs

    assert AssetKey("sis_and_external_bronze") in set(dag_defs.university_analytics_dbt_assets.asset_deps.values().__iter__().__next__()) or any(
        AssetKey("sis_and_external_bronze") in deps for deps in dag_defs.university_analytics_dbt_assets.asset_deps.values()
    )
    assert dag_defs.full_elt_job.executor_def is dag_defs.in_process_executor
    assert dag_defs.intraday_bi_refresh_job.executor_def is dag_defs.in_process_executor

    # 8. Auditable dlt pending-package recovery: logs & drops replace; logs & fails loud on incremental merge
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    class _FakePendingPipeline:
        pipeline_name = "campus_test_pipe"
        dataset_name = "raw_test"
        has_pending_data = True

        def __init__(self) -> None:
            self.dropped = False

        def list_extracted_load_packages(self) -> list[str]:
            return ["1700000001.1"]

        def list_normalized_load_packages(self) -> list[str]:
            return ["1700000001.2"]

        def drop_pending_packages(self) -> None:
            self.dropped = True

    rec_audit = tmp_path / "elt_recovery_audit.jsonl"
    p_rep = _FakePendingPipeline()
    rec = reconcile_pending_dlt_packages(p_rep, write_disposition="replace", audit_path=rec_audit)
    assert rec is not None and rec["action"] == "dropped_orphaned_replace_packages" and p_rep.dropped is True

    p_inc = _FakePendingPipeline()
    monkeypatch.setenv("EDUOSS_DLT_DROP_PENDING_INCREMENTAL", "false")
    with pytest.raises(RuntimeError, match="Pending incremental dlt load package"):
        reconcile_pending_dlt_packages(p_inc, write_disposition="merge", audit_path=rec_audit)
    assert p_inc.dropped is False
    audit_lines = [json.loads(ln) for ln in rec_audit.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [r["action"] for r in audit_lines] == [
        "dropped_orphaned_replace_packages",
        "blocked_pending_incremental_packages",
    ]


def test_doc_to_code_claim_parity() -> None:
    """Verify every `make <target>` in README.md exists in Makefile and every Portal route exists in Caddyfile."""
    import re

    makefile_text = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    defined_targets = set(re.findall(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:", makefile_text, flags=re.M))

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    cited_targets = set(re.findall(r"`make\s+([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\s[^`]*)?`", readme_text))
    missing_targets = sorted(cited_targets - defined_targets)
    assert not missing_targets, f"README.md cites undefined Makefile target(s): {missing_targets}"

    caddy_text = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    for route_prefix in (
        "/eduai",
        "/superset",
        "/sso/",
        "/cookbook",
        "/dagster",
        "/dba",
        "/ide",
        "/mlflow",
        "/projects",
        "/settings",
    ):
        assert route_prefix in caddy_text, f"Portal route prefix {route_prefix!r} missing from deploy/Caddyfile"

