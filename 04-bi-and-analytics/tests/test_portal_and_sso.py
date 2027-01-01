"""Platform Portal, Caddy path/subdomain routing, Dex demo auth, OIDC/MFA, SSO bridges, and Tabularis/IDE routes."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT, load_web_app as _load_web_app, http_headers as _http_headers

def test_frappe_oidc_payload_builder() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/configure_oidc.py"))
    payload = mod["build_frappe_oidc_payload"](
        "https://sso.university.edu/realms/eduoss",
        "eduoss-frappe",
        "Prod_Oidc_Secret_9988",
        discovered_endpoints={
            "authorization_endpoint": "https://login.microsoftonline.com/tenant/oauth2/v2.0/authorize",
            "token_endpoint": "https://login.microsoftonline.com/tenant/oauth2/v2.0/token",
            "userinfo_endpoint": "https://graph.microsoft.com/oidc/userinfo",
        },
    )
    assert payload["doctype"] == "Social Login Key"
    assert payload["authorize_url"] == "https://login.microsoftonline.com/tenant/oauth2/v2.0/authorize"
    assert payload["access_token_url"] == "https://login.microsoftonline.com/tenant/oauth2/v2.0/token"
    assert "groups" in str(payload["auth_url_data"])
    assert '"response_type": "code"' in str(payload["auth_url_data"])
    assert mod["map_oidc_groups_to_frappe_roles"](["eduoss-ir-analyst"]) == ["Agent Manager", "Agent"]
    assert mod["map_oidc_groups_to_frappe_roles"](["eduoss-provost"]) == ["HD Customer"]

    dex_payload = mod["build_frappe_oidc_payload"](
        "https://localhost/dex",
        "eduoss-portal",
        "demo_secret",
        internal_dex_url="http://dex:5556/dex",
    )
    assert dex_payload["authorize_url"] == "https://localhost/dex/auth"
    assert dex_payload["access_token_url"] == "http://dex:5556/dex/token"
    assert dex_payload["api_endpoint"] == "http://dex:5556/dex/userinfo"


def test_vscode_sql_hardening_and_vscodium_ide_profile(tmp_path: Path) -> None:
    import runpy

    import yaml

    # 1. Local .vscode/settings.json stays clean (no plaintext passwords or legacy SQL client creds)
    vscode_text = (REPO_ROOT / ".vscode/settings.json").read_text(encoding="utf-8")
    assert "test_analyst_pw" not in vscode_text
    assert "test_eng_pw" not in vscode_text
    vscode_cfg = json.loads(vscode_text)
    assert "sqltools.connections" not in vscode_cfg
    assert "duckdb.databases" not in vscode_cfg

    # 2. VSCodium (Code - OSS) builds via deploy/vscodium.Dockerfile for dbt/SQLFluff/Ruff/Python
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    ide_svc = compose["services"]["vscodium"]
    assert ide_svc["profiles"] == ["ide"]
    assert ide_svc["build"]["dockerfile"] == "deploy/vscodium.Dockerfile"
    assert not ide_svc.get("ports")
    vols = [str(v) for v in ide_svc["volumes"]]
    assert any("../data/bi:/app/data/bi:ro" in v for v in vols)
    assert not any("university_lakehouse.duckdb" in v for v in vols)

    ide_dockerfile = (REPO_ROOT / "deploy/vscodium.Dockerfile").read_text(encoding="utf-8")
    assert "VSCodium/vscodium/releases/download" in ide_dockerfile
    assert "sha256sum -c -" in ide_dockerfile
    assert "sqlfluff.vscode-sqlfluff" in ide_dockerfile
    assert "chuckjonas.duckdb" not in ide_dockerfile
    assert "rjmacarthy.twinny" in ide_dockerfile
    assert "configure_runtime.py" in ide_dockerfile

    ide_settings = json.loads((REPO_ROOT / "deploy/vscodium/settings.json").read_text(encoding="utf-8"))
    assert ide_settings["sqlfluff.linter.run"] == "onSave"
    assert ide_settings["twinny.secretShield"] == "always"
    assert ide_settings["twinny.chatToolsFetch"] is False
    assert ide_settings["twinny.providerStorageLocation"] == "file"
    assert "**/exports/**" in ide_settings["twinny.embeddingIgnoredGlobs"]
    assert ide_settings["workbench.secondarySideBar.defaultVisibility"] == "visible"
    assert "configure_runtime.py --patch-extensions" in ide_dockerfile
    assert "COPY deploy/vscodium/templates /opt/eduoss-vscodium/templates" in ide_dockerfile
    assert "COPY deploy/vscodium/WORKSPACE_AGENTS.md /home/eduoss/workspace/AGENTS.md" in ide_dockerfile
    assert "COPY eduoss/core/schema_discovery.py /opt/eduoss-vscodium/eduoss/core/schema_discovery.py" in ide_dockerfile
    assert "COPY eduoss/ops/ide_schema_mcp.py /opt/eduoss-vscodium/eduoss/ops/ide_schema_mcp.py" in ide_dockerfile
    assert "secondarySidebar" in (REPO_ROOT / "deploy/vscodium/configure_runtime.py").read_text(encoding="utf-8")

    root_agents = (REPO_ROOT / "deploy/vscodium/WORKSPACE_AGENTS.md").read_text(encoding="utf-8")
    assert len(root_agents) <= 8000
    assert "Never write back to campus ERPs" in root_agents
    assert "Do not add aggregate small-cell suppression" in root_agents
    assert "from eduoss.core" not in root_agents
    for sub_agents_rel in (
        "workspace/AGENTS.md",
        "04-bi-and-analytics/ml/AGENTS.md",
        "02-elt-and-orchestration/university_analytics/AGENTS.md",
    ):
        sub_txt = (REPO_ROOT / sub_agents_rel).read_text(encoding="utf-8")
        assert 0 < len(sub_txt) <= 4000
        assert "from eduoss.core" not in sub_txt

    # 3. Workbench onboarding helper reads .vscode/extensions.json and seeds ~/.pgpass (0600) idempotently
    wb_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/vscode_workbench.py"))
    recs = wb_mod["load_recommended_extensions"]()
    assert "bastienboutonnet.vscode-dbt" in recs
    assert "chuckjonas.duckdb" not in recs
    pgpass_file = tmp_path / ".pgpass"
    res1 = wb_mod["ensure_pgpass_entries"](pgpass_file)
    assert res1["added_users"] == ["ir_analyst_user", "dean_eng_user"]
    assert (pgpass_file.stat().st_mode & 0o777) == 0o600
    res2 = wb_mod["ensure_pgpass_entries"](pgpass_file)
    assert res2["added_users"] == []
    summary = wb_mod["setup_workbench"](dry_run=True, soft=True, skip_extensions=True, skip_pgpass=True)
    assert summary["installed_extensions"] == []


def test_tabularis_web_sql_portal_security_and_caddy_route() -> None:
    import yaml

    prod_compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert "whodb" not in prod_compose["services"]
    assert "whodb_data" not in prod_compose.get("volumes", {})

    # Admin gets full Tabularis DBM (tabularis); Analyst gets managed-only limited Tabularis (tabularis-analyst)
    tab_prod = prod_compose["services"]["tabularis"]
    assert tab_prod["profiles"] == ["admin"]
    assert tab_prod["build"]["dockerfile"] == "deploy/tabularis.Dockerfile"
    assert not tab_prod.get("ports")
    assert tab_prod["environment"]["TABULARIS_AUTH"] == "proxy"
    assert tab_prod["environment"]["TABULARIS_ALLOW_HIGH_RISK"] == "true"
    assert "--base-path" in tab_prod["command"] and "/dba/" in tab_prod["command"]
    assert "managed-only" not in tab_prod["command"]
    tab_vols = [str(v) for v in tab_prod["volumes"]]
    assert any("../data/bi:/ro-data:ro" in v for v in tab_vols)
    assert not any("university_lakehouse.duckdb" in v for v in tab_vols)

    tab_analyst = prod_compose["services"]["tabularis-analyst"]
    assert tab_analyst["profiles"] == ["admin"]
    assert tab_analyst["build"]["dockerfile"] == "deploy/tabularis.Dockerfile"
    assert not tab_analyst.get("ports")
    assert tab_analyst["environment"]["TABULARIS_AUTH"] == "proxy"
    assert "TABULARIS_ANALYST_ALLOW_HIGH_RISK:-false" in str(tab_analyst["environment"]["TABULARIS_ALLOW_HIGH_RISK"])
    assert "--base-path" in tab_analyst["command"] and "/dba/" in tab_analyst["command"]
    assert "sis-postgres" not in tab_analyst.get("depends_on", {})

    tab_dockerfile = (REPO_ROOT / "deploy/tabularis.Dockerfile").read_text(encoding="utf-8")
    assert "ghcr.io/tabularisdb/tabularis@sha256:" in tab_dockerfile
    assert "tabularis-postgresql-plugin" in tab_dockerfile
    assert "tabularis-duckdb-plugin" in tab_dockerfile

    tab_sync = (REPO_ROOT / "deploy/tabularis-sync-duckdb.sh").read_text(encoding="utf-8")
    assert "/ro-data/*.duckdb" in tab_sync
    assert "main_gold" not in tab_sync
    assert "main_semantic" not in tab_sync

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "whodb" not in caddy
    assert "handle /mlflow*" in caddy
    assert "handle_path /dba/*" in caddy
    assert "reverse_proxy tabularis:8080" in caddy
    assert "reverse_proxy tabularis-analyst:8080" in caddy
    assert "X-Tabularis-Proxy-Secret" in caddy


def test_demo_auth_dex_profile_config_roles_and_production_guard() -> None:
    import runpy

    import yaml
    from pydantic import ValidationError

    # 1. Compose config: dex sits behind --profile demo-auth with immutable digest and zero host ports
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    dex_svc = compose["services"]["dex"]
    assert dex_svc["profiles"] == ["demo-auth"]
    assert "@sha256:" in dex_svc["image"]
    assert not dex_svc.get("ports")
    assert "dex_data" in compose.get("volumes", {})
    assert any("/srv/dex/web/templates/password.html" in str(v) for v in dex_svc["volumes"])
    dex_login_html = (REPO_ROOT / "deploy/dex/templates/password.html").read_text(encoding="utf-8")
    for persona_email in ("provost_user@eduoss.local", "dean_eng_user@eduoss.local", "ir_analyst@eduoss.local", "admin@eduoss.local"):
        assert persona_email in dex_login_html
    assert "Demo presets" in dex_login_html

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "handle /dex/*" in caddy
    assert "reverse_proxy dex:5556" in caddy

    # 2. Dex template defines expected OIDC clients and 4 demo personas with bcrypt hashes
    dex_tmpl = yaml.safe_load((REPO_ROOT / "deploy/dex/config.yaml.tmpl").read_text(encoding="utf-8"))
    assert dex_tmpl["enablePasswordDB"] is True
    client_ids = {c["id"] for c in dex_tmpl["staticClients"]}
    assert "__OIDC_CLIENT_ID__" in client_ids and "eduoss-superset" in client_ids
    passwords_by_user = {u["username"]: u for u in dex_tmpl["staticPasswords"]}
    assert set(passwords_by_user) == {"provost_user", "dean_eng_user", "ir_analyst", "admin"}
    for uname, rec in passwords_by_user.items():
        assert str(rec["hash"]).startswith("$2b$"), f"{uname} password must use bcrypt hash"
        assert str(rec["email"]).endswith("@eduoss.local")

    # 3. validate_env.py rejects demo-auth / Dex issuer in production, allows in demo/dev
    val_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/validate_env.py"))
    validate_fn = val_mod["validate_environment"]
    base_prod = {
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
    assert validate_fn(base_prod).eduoss_env == "production"

    with pytest.raises(ValidationError, match="demo-auth"):
        validate_fn({**base_prod, "COMPOSE_PROFILES": "admin,demo-auth"})

    with pytest.raises(ValidationError, match="demo-auth"):
        validate_fn({**base_prod, "EDUOSS_DEMO_AUTH": "true"})

    with pytest.raises(ValidationError, match="Dex"):
        validate_fn({**base_prod, "OIDC_ISSUER_URL": "https://demo.university.edu/dex"})

    demo_cfg = validate_fn({"EDUOSS_ENV": "demo", "COMPOSE_PROFILES": "demo-auth", "OIDC_ISSUER_URL": "https://localhost/dex"})
    assert demo_cfg.eduoss_env == "demo" and demo_cfg.demo_auth_enabled is True

    # 4. EduAI resolves Dex email / preferred_username assertions while giving OIDC groups precedence
    web_app = _load_web_app()

    class FakeReq(web_app.AssistantHandler):
        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = _http_headers(headers)

    assert FakeReq({"X-Auth-Request-Email": "dean_eng_user@eduoss.local"})._resolve_role() == "dean_eng_user"
    assert FakeReq({"X-Auth-Request-Preferred-Username": "ir_analyst"})._resolve_role() == "ir_analyst_user"
    assert FakeReq({"X-Auth-Request-Email": "admin@eduoss.local"})._resolve_role() == "admin"
    assert FakeReq({"X-Auth-Request-Groups": "eduoss-admin"})._resolve_role() == "admin"
    assert (
        FakeReq(
            {
                "X-Auth-Request-Groups": "eduoss-provost",
                "X-Auth-Request-Email": "dean_eng_user@eduoss.local",
            }
        )._resolve_role()
        == "provost_user"
    )


def test_landing_portal_and_subdomain_caddyfile(monkeypatch: pytest.MonkeyPatch) -> None:
    from urllib.parse import urlparse

    web_app = _load_web_app()

    # 1. Portal greys out unauthorized console cards per role, highlights active persona, and hides Demo cards in production
    monkeypatch.setenv("EDUOSS_ENV", "demo")
    admin_html = web_app.render_portal_html(role="admin", eduoss_env="demo")
    analyst_html = web_app.render_portal_html(role="ir_analyst_user", eduoss_env="demo")
    provost_html = web_app.render_portal_html(role="provost_user", eduoss_env="demo")
    dean_html = web_app.render_portal_html(role="dean_eng_user", eduoss_env="demo")

    admin_hrefs = set(re.findall(r'href="([^"]+)"', admin_html))
    analyst_hrefs = set(re.findall(r'href="([^"]+)"', analyst_html))
    provost_hrefs = set(re.findall(r'href="([^"]+)"', provost_html))
    dean_hrefs = set(re.findall(r'href="([^"]+)"', dean_html))

    all_paths = {
        "/eduai/",
        "/superset/",
        "/sso/frappe",
        "/sso/frappe?rd=/kanban/",
        "/sso/frappe?rd=/hub/",
        "/sso/openmetadata",
        "/cookbook/",
        "/dagster/",
        "/dba/",
        "/ide/?folder=/home/eduoss/workspace",
        "/mlflow/",
        "/sso/minio",
    }
    analyst_paths = all_paths - {"/sso/minio"}
    assert all_paths.issubset(admin_hrefs)
    assert analyst_paths.issubset(analyst_hrefs)
    assert "/sso/minio" not in analyst_hrefs and "/minio/" not in analyst_hrefs
    assert analyst_html.count('aria-disabled="true"') == 1
    assert "/sql/" not in admin_hrefs and "WhoDB" not in admin_html
    assert {"/eduai/", "/superset/", "/sso/frappe", "/sso/openmetadata", "/cookbook/"}.issubset(provost_hrefs)
    assert provost_hrefs.isdisjoint(
        {
            "/sso/frappe?rd=/kanban/",
            "/sso/frappe?rd=/hub/",
            "/kanban/",
            "/hub/",
            "/dagster/",
            "/dba/",
            "/ide/?folder=/home/eduoss/workspace",
            "/mlflow/",
            "/sso/minio",
            "/minio/",
        }
    )
    assert {"/eduai/", "/superset/", "/sso/frappe", "/cookbook/"}.issubset(dean_hrefs)
    assert dean_html.count('aria-disabled="true"') == 8
    assert dean_hrefs.isdisjoint(
        {
            "/sso/frappe?rd=/kanban/",
            "/sso/frappe?rd=/hub/",
            "/kanban/",
            "/hub/",
            "/sso/openmetadata",
            "/governance/",
            "/dagster/",
            "/dba/",
            "/ide/?folder=/home/eduoss/workspace",
            "/mlflow/",
            "/sso/minio",
            "/minio/",
        }
    )
    assert 'aria-disabled="true"' not in admin_html
    assert provost_html.count('aria-disabled="true"') == 7
    assert "/oauth2/sign_out" in dean_html
    assert "Role-Scoped Evaluation Accounts" not in dean_html

    # MLflow gates cleanly when EDUOSS_ML_ENABLED=false and auto-probes when EDUOSS_ML_ENABLED=auto
    monkeypatch.setenv("EDUOSS_ML_ENABLED", "false")
    ml_off_html = web_app.render_portal_html(role="admin", eduoss_env="demo")
    assert 'href="/mlflow/"' not in ml_off_html
    assert "Profile: ml" in ml_off_html

    class _OkResp:
        status_code = 200

    from eduoss.core.clients import get_http_session

    monkeypatch.setattr(web_app, "_MLFLOW_HEALTH_CACHE", (0.0, False))
    monkeypatch.setattr(get_http_session(), "get", lambda *_a, **_kw: _OkResp())
    monkeypatch.setenv("EDUOSS_ML_ENABLED", "auto")
    ml_auto_analyst = web_app.render_portal_html(role="ir_analyst_user", eduoss_env="demo")
    assert 'href="/mlflow/"' in ml_auto_analyst
    assert "dagster-theme" in ml_auto_analyst
    assert "_mlflow_dark_mode_toggle_enabled" in ml_auto_analyst
    assert "databricks-dark-mode-pref" in ml_auto_analyst
    assert '"dark-mode"' in ml_auto_analyst and '"off"' in ml_auto_analyst
    monkeypatch.delenv("EDUOSS_ML_ENABLED", raising=False)

    prod_html = web_app.render_portal_html(role="provost_user", eduoss_env="production")
    assert "/kanban/" not in prod_html
    assert "Triage%20Board" not in prod_html and "Triage%20Board" not in admin_html
    assert "/helpdesk" in prod_html and "/governance/" in prod_html
    assert "Role-Scoped Evaluation Accounts" not in prod_html
    assert "provost_user@eduoss.local" not in prod_html
    assert (
        "Frappe Helpdesk" in admin_html
        and "Frappe Kanban" in admin_html
        and "Frappe Hub" in admin_html
        and "EduOSS Cookbook" in admin_html
    )

    # 2. Subdomain Portal renders https://<svc>.<domain>/ links
    sub_html = web_app.render_portal_html(
        role="ir_analyst_user",
        eduoss_env="production",
        domain="analytics.stateu.edu",
        subdomain_mode=True,
    )
    sub_parsed = {(urlparse(h).scheme, urlparse(h).hostname) for h in re.findall(r'href="([^"]+)"', sub_html)}
    for sub in ("eduai", "superset", "helpdesk", "governance", "cookbook", "dagster", "dba", "ide", "mlflow"):
        assert ("https", f"{sub}.analytics.stateu.edu") in sub_parsed
    assert ("https", "sql.analytics.stateu.edu") not in sub_parsed

    # Rejects malformed domain injection in X-Eduoss-Domain (falls back to localhost relative paths)
    bad_html = web_app.render_portal_html(
        role="provost_user",
        eduoss_env="production",
        domain="evil.example/path?x=1",
        subdomain_mode=True,
    )
    bad_hrefs = set(re.findall(r'href="([^"]+)"', bad_html))
    assert all(urlparse(h).scheme == "" and urlparse(h).hostname is None for h in bad_hrefs)

    # 3. EduAI frontend uses relative api/ URLs so subpath /eduai/ works identically to /
    assert 'fetch("/api/' not in web_app.HTML_PAGE
    assert 'fetch("api/history")' in web_app.HTML_PAGE
    assert 'fetch("api/ask"' in web_app.HTML_PAGE
    assert 'fetch("api/escalate"' in web_app.HTML_PAGE

    # 4. GET /portal via HTTP handler returns portal HTML with exact href set
    captured: dict[str, object] = {}

    class PortalReq(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/portal?from=root"
            self.headers = _http_headers(
                {
                    "X-Auth-Request-Email": "dean_eng_user@eduoss.local",
                    "X-Eduoss-Portal-Mode": "subdomains",
                    "X-Eduoss-Domain": "demo.eduoss.org",
                }
            )

        def _send_bytes(self, res_body: bytes, content_type: str, status: int = 200) -> None:
            captured["status"] = status
            captured["body"] = res_body.decode("utf-8")

    PortalReq().do_GET()
    assert captured["status"] == 200
    portal_hosts = {
        (urlparse(h).scheme, urlparse(h).hostname)
        for h in re.findall(r'href="([^"]+)"', str(captured["body"]))
    }
    assert ("https", "superset.demo.eduoss.org") in portal_hosts
    assert "dean_eng_user" in str(captured["body"])

    # 5. Subdomain Caddyfile enforces edge header stripping and forward_auth on every vhost
    sub_caddy = (REPO_ROOT / "deploy/Caddyfile.subdomains").read_text(encoding="utf-8")
    assert "import eduoss_edge_strip" in sub_caddy
    assert "import eduoss_forward_auth" in sub_caddy
    for host_prefix in ("eduai.", "superset.", "helpdesk.", "governance.", "cookbook.", "dagster.", "dba.", "ide.", "mlflow.", "auth."):
        assert host_prefix in sub_caddy
    assert "sql." not in sub_caddy

    main_caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "rewrite * /portal" in main_caddy
    assert "redir * /eduai/ 308" in main_caddy
    assert "default_sni {$EDUOSS_DOMAIN:127.0.0.1}" in main_caddy
    assert "handle @superset_routes" in main_caddy
    assert "reverse_proxy tabularis:8080" in main_caddy
    assert "reverse_proxy tabularis-analyst:8080" in main_caddy
    assert "header_up X-Tabularis-User {http.request.header.X-Auth-Request-Email}" in main_caddy
    assert "header_up X-Tabularis-Tenant {http.request.header.X-Auth-Request-Groups}" in main_caddy
    assert "header_up X-Tabularis-User ir_analyst@eduoss.local" not in main_caddy
    assert "*localhost/superset*" not in main_caddy
    assert "import require_ops dagster" in main_caddy and "import require_governance gov_prefix" in main_caddy

    # 6. /sso/frappe sanitizes CRLF and external redirect targets before Location header
    class SsoFrappeReq(web_app.AssistantHandler):
        def __init__(self, path: str) -> None:
            self.path = path
            self.headers = _http_headers({"X-Auth-Request-Email": "admin@eduoss.local"})
            self.sent_headers: list[tuple[str, str]] = []
            self.status_code = 0

        def send_response(self, code: int, message: str | None = None) -> None:
            self.status_code = code

        def send_header(self, keyword: str, value: str) -> None:
            self.sent_headers.append((keyword, value))

        def end_headers(self) -> None:
            return

    from unittest.mock import patch

    fake_res = type("FakeRes", (), {"ok": True})()
    fake_sess = type("FakeSess", (), {"cookies": [type("C", (), {"name": "sid", "value": "abc"})()], "post": lambda *a, **kw: fake_res})()
    with patch.object(web_app.requests, "Session", return_value=fake_sess):
        ok_req = SsoFrappeReq("/sso/frappe?rd=/app/eduoss-hub")
        ok_req.do_GET()
        assert dict(ok_req.sent_headers)["Location"] == "/app/eduoss-hub"

        crlf_req = SsoFrappeReq("/sso/frappe?rd=/helpdesk%0d%0aSet-Cookie:%20evil=1")
        crlf_req.do_GET()
        assert dict(crlf_req.sent_headers)["Location"] == "/helpdesk"

        ext_req = SsoFrappeReq("/sso/frappe?rd=//evil.example.com/phish")
        ext_req.do_GET()
        assert dict(ext_req.sent_headers)["Location"] == "/helpdesk"


def test_m051_01_oidc_mfa_session_revocation_and_break_glass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Verify #139 OIDC SSO, MFA acr/amr enforcement, Redis session store, OpenMetadata authorizer & break-glass."""
    import base64
    import runpy

    import yaml
    from pydantic import ValidationError

    # 1. oauth2-proxy v7.15.6 digest + Redis session store + MFA acr_values + optional keycloak idp-mfa profile
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    o2p = compose["services"]["oauth2-proxy"]
    assert "v7.15.6@sha256:" in o2p["image"]
    assert o2p["environment"]["OAUTH2_PROXY_SESSION_STORE_TYPE"].endswith("redis}")
    assert "superset-redis:6379/3" in o2p["environment"]["OAUTH2_PROXY_REDIS_CONNECTION_URL"]
    assert "OAUTH2_PROXY_ACR_VALUES" in o2p["environment"]
    assert "OAUTH2_PROXY_BACKEND_LOGOUT_URL" in o2p["environment"]
    assert "keycloak" in compose["services"] and compose["services"]["keycloak"]["profiles"] == ["idp-mfa"]
    assert (REPO_ROOT / "deploy/keycloak/eduoss-realm.json").is_file()

    # 2. OpenMetadata 1.5.10 full DefaultAuthorizer + JwtFilter + OIDC discovery env vars & bot token login
    om_env = compose["services"]["openmetadata-server"]["environment"]
    assert "DefaultAuthorizer" in om_env["AUTHORIZER_CLASS_NAME"]
    assert "JwtFilter" in om_env["AUTHORIZER_REQUEST_FILTER"]
    assert "OIDC_DISCOVERY_URI" in om_env
    assert "AUTHORIZER_PRINCIPAL_DOMAIN" in om_env
    om_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    tok_file = tmp_path / "om_bot_jwt"
    tok_file.write_text("bot-jwt-token-abc\n", encoding="utf-8")
    monkeypatch.setenv("OM_BOT_JWT_TOKEN_FILE", str(tok_file))
    assert om_mod["_resolve_om_bot_token"]() == "bot-jwt-token-abc"
    assert om_mod["om_login"]()["Authorization"] == "Bearer bot-jwt-token-abc"
    monkeypatch.delenv("OM_BOT_JWT_TOKEN_FILE", raising=False)
    monkeypatch.setenv("OM_AUTH_PROVIDER", "customOidc")
    with pytest.raises(RuntimeError, match="OM_BOT_JWT_TOKEN"):
        om_mod["om_login"]()

    # 3. EduAI verify_mfa_claims fails closed in standup without acr/amr & passes with verified JWT amr=["mfa"]
    web_app = _load_web_app()
    ok_demo, _ = web_app.verify_mfa_claims(_http_headers({}), require_mfa=False)
    assert ok_demo is True
    ok_missing, _ = web_app.verify_mfa_claims(_http_headers({}), require_mfa=True)
    assert ok_missing is False
    hdr_b64 = base64.urlsafe_b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    pay_b64 = base64.urlsafe_b64encode(b'{"sub":"u1","amr":["pwd","mfa"]}').decode().rstrip("=")
    ok_jwt, _ = web_app.verify_mfa_claims(
        _http_headers({"Authorization": f"Bearer {hdr_b64}.{pay_b64}.sig"}),
        require_mfa=True,
    )
    assert ok_jwt is True

    # Standup disables /sso/frappe & /sso/openmetadata password bridges with 404
    monkeypatch.setenv("EDUOSS_ENV", "demo")
    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "standup")
    monkeypatch.setenv("EDUOSS_REQUIRE_MFA", "true")
    captured_sso: list[int] = []

    class _StandupSsoReq(web_app.AssistantHandler):
        def __init__(self, path: str) -> None:
            self.path = path
            self.headers = _http_headers(
                {
                    "X-Auth-Request-Email": "admin@eduoss.local",
                    "Authorization": f"Bearer {hdr_b64}.{pay_b64}.sig",
                }
            )

        def _send_bytes(self, _data: bytes, _ctype: str, status: int = 200, **_kw: object) -> None:
            captured_sso.append(int(status))

    _StandupSsoReq("/sso/frappe").do_GET()
    _StandupSsoReq("/sso/openmetadata").do_GET()
    assert captured_sso == [404, 404]

    # Standup refuses X-Eduoss-Role header & DEFAULT_ROLE fallback when OIDC headers are absent
    spoof_req = _StandupSsoReq("/api/history")
    spoof_req.headers = _http_headers(
        {"X-Eduoss-Role": "admin", "Authorization": f"Bearer {hdr_b64}.{pay_b64}.sig"}
    )
    assert spoof_req._resolve_role() == ""
    spoof_req.do_GET()
    assert captured_sso[-1] == 403

    # Demo /sso/openmetadata refuses admin token minting for non-admin roles
    monkeypatch.setenv("EDUOSS_ENV", "demo")
    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "demo")
    monkeypatch.setenv("EDUOSS_REQUIRE_MFA", "false")
    om_non_admin_headers: list[tuple[str, str]] = []

    class _DemoOmReq(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/sso/openmetadata"
            self.headers = _http_headers({"X-Auth-Request-Email": "provost_user@eduoss.local"})

        def send_response(self, _code: int, _msg: str | None = None) -> None:
            return

        def send_header(self, k: str, v: str) -> None:
            om_non_admin_headers.append((k, v))

        def end_headers(self) -> None:
            return

    _DemoOmReq().do_GET()
    assert dict(om_non_admin_headers).get("Location") == "/signin"

    # 4. validate_env.py & provision_schema.py enforce cookie-secret byte length and standup constraints
    val_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/validate_env.py"))
    bad_cookie_env = {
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
        "OAUTH2_PROXY_COOKIE_SECRET": "not_16_24_32_bytes_secret",
    }
    with pytest.raises(ValidationError, match="OAUTH2_PROXY_COOKIE_SECRET"):
        val_mod["validate_environment"](bad_cookie_env)

    prov_mod = runpy.run_path(str(REPO_ROOT / "eduoss/contracts/provision.py"))
    with pytest.raises(ValidationError, match="allowed_email_domains"):
        prov_mod["EduossProvisionConfig"](
            mode="sandbox",
            security_profile="standup",
            runtime={"profiles": ["admin", "ide"]},
        )

    # 5. doctor.py check_oidc_and_mfa & break_glass.py audited emergency session
    doc_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/doctor.py"))
    mfa_checks = doc_mod["check_oidc_and_mfa"](
        {
            "EDUOSS_ENV": "production",
            "EDUOSS_SECURITY_PROFILE": "standup",
            "EDUOSS_REQUIRE_MFA": "true",
            "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
            "OIDC_ALLOWED_DOMAINS": "university.edu",
        },
        http_getter=lambda _url, _v: 200,
    )
    assert all(c.status == "PASS" for c in mfa_checks)

    bg_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/break_glass.py"))
    bg_audit = tmp_path / "break_glass.jsonl"
    bg_tok = tmp_path / "bg_tok.json"
    bg_res = bg_mod["issue_break_glass_session"](
        reason="Campus Entra ID outage recovery",
        ttl_minutes=15,
        audit_path=bg_audit,
        token_out_path=bg_tok,
    )
    assert bg_res["token_sha256"] and bg_audit.is_file() and bg_tok.is_file()


def test_caddy_routes_superset_and_openmetadata_apis_by_path_not_referer() -> None:
    r"""Superset and OpenMetadata share /api/v1, so routing must not depend on which page issued the request."""

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "header Referer" not in caddy and "header_regexp Referer" not in caddy
    match = re.search(r"@superset_api \{\s+path_regexp (\S+)\s+not path (\S+)", caddy)
    assert match is not None
    api_re, om_exception = re.compile(match.group(1)), match.group(2).rstrip("*")

    def _is_superset(path: str) -> bool:
        return bool(api_re.search(path)) and not path.startswith(om_exception)

    for path in ("/api/v1/dataset/", "/api/v1/database/1/schemas/", "/api/v1/chart/data", "/api/v1/dashboard/1", "/api/v1/tag/"):
        assert _is_superset(path), path
    for path in ("/api/v1/databases", "/api/v1/charts/name/x", "/api/v1/dashboards", "/api/v1/dashboard/datamodels", "/api/v1/tags", "/api/v1/users"):
        assert not _is_superset(path), path


def test_cross_app_flows_escalation_public_urls_mail_demo_and_intake_sensor(tmp_path: Path) -> None:
    """Verify #259: EduAI escalation public URLs, ML dataset registration, mail-demo default & Frappe intake sensor."""
    import runpy

    web_src = (REPO_ROOT / "04-bi-and-analytics/ai_assistant/web_app.py").read_text(encoding="utf-8")
    assert "OPENMETADATA_PUBLIC_URL" in web_src
    assert "OpenMetadata: {OPENMETADATA_PUBLIC_URL}/ | Frappe Helpdesk: {FRAPPE_PUBLIC_URL}" in web_src
    assert 'resolve_service_url("governance", "/governance/", context="ticket")' in web_src
    assert "render_ticket_brief_html" in web_src

    bs_src = (REPO_ROOT / "04-bi-and-analytics/superset/dashboard_specs.py").read_text(encoding="utf-8")
    assert "for fq_tbl in sorted(exported_bi_tables):" in bs_src
    assert 'if sch in ("main_gold", "main_semantic") and tbl not in datasets:' in bs_src

    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/stack.py"))
    assert "mail-demo" in demo_mod["DEMO_PROFILES"]

    seed_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    for field in (
        "custom_instrument_code",
        "custom_irb_approval_number",
        "custom_proposed_start_date",
        "custom_proposed_end_date",
    ):
        assert field in seed_src

    def_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration/orchestration/definitions.py"))
    eval_fn = def_mod["evaluate_intake_governance"]
    tickets = [
        {
            "name": "HD-1001",
            "subject": "Student transcript export",
            "description": "Please send GPA roster attached as roster.csv",
            "status": "Open",
            "ticket_type": "Ad-Hoc Data Request",
        },
        {
            "name": "HD-1002",
            "subject": "Spring Campus Climate Survey",
            "description": "Requesting survey distribution",
            "status": "Open",
            "ticket_type": "Campus Human-Subjects Survey",
            "custom_instrument_code": "CAMPUS_CLIMATE",
            "custom_proposed_start_date": "2026-03-01",
            "custom_proposed_end_date": "2026-03-20",
        },
    ]
    out = eval_fn(
        tickets,
        attachments_by_ticket={"HD-1001": ["roster.csv"]},
        existing_comments_by_ticket={},
        duckdb_path=tmp_path / "missing.duckdb",
    )
    assert any(c["ticket_name"] == "HD-1001" and "[FERPA / GLBA INTAKE NOTICE]" in c["content"] for c in out)
    # Idempotent: once notice already exists, no duplicate comment is emitted
    out_dedup = eval_fn(
        tickets[:1],
        attachments_by_ticket={"HD-1001": ["roster.csv"]},
        existing_comments_by_ticket={"HD-1001": ["[FERPA / GLBA INTAKE NOTICE] already posted"]},
        duckdb_path=tmp_path / "missing.duckdb",
    )
    assert out_dedup == []


def test_caddy_healthchecks_avoid_ssl_client_zombie_leak() -> None:
    """Verify #203 Caddy containers enable init: true and avoid BusyBox wget https:// ssl_client zombie leaks."""
    import yaml

    prod = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    caddy = prod["services"]["caddy"]
    assert caddy.get("init") is True
    caddy_hc = " ".join(str(x) for x in caddy["healthcheck"]["test"])
    assert "https://" not in caddy_hc
    assert "nc -z 127.0.0.1 443" in caddy_hc
    assert "http://127.0.0.1:2019/config/" in caddy_hc


def test_unified_sso_bridges_frappe_fallback_and_minio_admin_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify sso_auth.handle_sso_bridge Frappe Administrator fallback, MinIO Admin-only cookie, and prod fail-closed."""

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant"))
    import sso_auth

    class _FakeCookie:
        def __init__(self, name: str, value: str) -> None:
            self.name = name
            self.value = value

    class _FakeResp:
        def __init__(self, ok: bool) -> None:
            self.ok = ok

    class _FakeHandler:
        def __init__(self, path: str, *, standup: bool = False) -> None:
            self.path = path
            self._standup = standup
            self.status: int | None = None
            self.headers_out: list[tuple[str, str]] = []
            self.body: bytes = b""

        def _is_standup_mode(self) -> bool:
            return self._standup

        def _send_bytes(
            self,
            body: bytes,
            content_type: str,
            status: int = 200,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.status = int(status)
            self.body = body
            if extra_headers:
                for k, v in extra_headers.items():
                    self.headers_out.append((k, v))

        def send_response(self, code: int, message: str | None = None) -> None:
            self.status = int(code)

        def send_header(self, keyword: str, value: str) -> None:
            self.headers_out.append((keyword, value))

        def end_headers(self) -> None:
            return None

    # 1. Frappe admin bridge falls back from admin@eduoss.local (401) -> Administrator (200) & preserves /hub/
    frappe_attempts: list[str] = []

    class _FrappeSession:
        def __init__(self) -> None:
            self.cookies: list[_FakeCookie] = []

        def post(self, url: str, data: dict[str, str] | None = None, json: dict[str, str] | None = None, timeout: int = 10) -> _FakeResp:
            if data is not None:
                usr = data["usr"]
                frappe_attempts.append(usr)
                if usr == "Administrator":
                    self.cookies = [_FakeCookie("sid", "abc123")]
                    return _FakeResp(True)
                return _FakeResp(False)
            self.cookies = [_FakeCookie("token", "minio-tok-xyz")]
            return _FakeResp(True)

    monkeypatch.setenv("EDUOSS_ENV", "demo")
    monkeypatch.setattr(sso_auth.requests, "Session", _FrappeSession)
    ctx = sso_auth.SsoBridgeContext(
        eduoss_env="demo",
        frappe_url="http://frappe-frontend:8080",
        openmetadata_url="http://openmetadata-server:8585",
        minio_console_url="http://minio:9001",
    )

    h_hub = _FakeHandler("/sso/frappe?rd=/hub/")
    assert sso_auth.handle_sso_bridge(h_hub, ctx, "/sso/frappe", "admin") is True
    assert frappe_attempts == ["admin@eduoss.local", "Administrator"]
    assert h_hub.status == 302
    assert ("Location", "/hub/") in h_hub.headers_out
    assert any(k == "Set-Cookie" and "sid=abc123" in v for k, v in h_hub.headers_out)

    # 2. MinIO bridge forwards token cookie & seeds Light mode for Admin, blocks Analyst (403), fails closed (404)
    h_minio_ok = _FakeHandler("/sso/minio")
    assert sso_auth.handle_sso_bridge(h_minio_ok, ctx, "/sso/minio", "admin") is True
    assert h_minio_ok.status == 200
    minio_html = h_minio_ok.body.decode("utf-8")
    assert 'window.localStorage.setItem("dark-mode", "off")' in minio_html
    assert 'window.location.replace("/minio/")' in minio_html
    assert any(k == "Set-Cookie" and "token=minio-tok-xyz" in v and "HttpOnly" in v for k, v in h_minio_ok.headers_out)
    assert ("Cache-Control", "no-store") in h_minio_ok.headers_out

    h_minio_forbid = _FakeHandler("/sso/minio")
    assert sso_auth.handle_sso_bridge(h_minio_forbid, ctx, "/sso/minio", "ir_analyst_user") is True
    assert h_minio_forbid.status == 403

    h_standup = _FakeHandler("/sso/minio", standup=True)
    assert sso_auth.handle_sso_bridge(h_standup, ctx, "/sso/minio", "admin") is True
    assert h_standup.status == 404

    # 3. check_frappe_seeded requires team, Kanban board, AND EduOSS Hub Workspace (not just HD Team)
    import eduoss.ops.provisioners as cp

    class _ProbeSess:
        def __init__(self, missing: set[str]) -> None:
            self._missing = missing

        def post(self, url: str, data: dict[str, str] | None = None, timeout: int = 10) -> _FakeResp:
            return _FakeResp(True)

        def get(self, url: str, timeout: int = 10) -> _FakeResp:
            return _FakeResp(not any(m in url for m in self._missing))

    monkeypatch.setattr("requests.Session", lambda: _ProbeSess({"Workspace/EduOSS Hub"}))
    assert cp.check_frappe_seeded() is False
    monkeypatch.setattr("requests.Session", lambda: _ProbeSess(set()))
    assert cp.check_frappe_seeded() is True

    # 4. Shared service_clients login_superset + login_openmetadata fallback
    import eduoss.core.clients as sc

    class _JsonResp:
        def __init__(self, ok: bool, payload: dict[str, object]) -> None:
            self.ok = ok
            self._payload = payload

        def raise_for_status(self) -> None:
            if not self.ok:
                raise RuntimeError("http error")

        def json(self) -> dict[str, object]:
            return self._payload

    class _SvcSess:
        def __init__(self) -> None:
            self.om_emails: list[str] = []

        def post(self, url: str, json: dict[str, object] | None = None, timeout: int = 10) -> _JsonResp:
            if "/api/v1/security/login" in url:
                return _JsonResp(True, {"access_token": "sup-jwt-1"})
            assert json is not None
            em = str(json["email"])
            self.om_emails.append(em)
            if em == "admin@eduoss.local":
                return _JsonResp(True, {"accessToken": "om-jwt-1", "refreshToken": "om-ref-1"})
            return _JsonResp(False, {})

    svc_sess = _SvcSess()
    assert sc.login_superset("http://superset:8088", "admin", "pw", session=svc_sess) == "sup-jwt-1"  # type: ignore[arg-type]
    om_tok = sc.login_openmetadata("http://openmetadata-server:8585", "pw", session=svc_sess)  # type: ignore[arg-type]
    assert om_tok["accessToken"] == "om-jwt-1"
    assert svc_sess.om_emails == ["admin@open-metadata.org", "admin@localhost", "admin@eduoss.local"]


def test_portal_unified_matte_health_dot_and_seconds_clock(tmp_path: Path) -> None:
    """Verify single matte health dot (ok/warn/error), concise tooltips, and seconds-precision clock/refresh."""
    from datetime import UTC, datetime

    from ai_assistant.portal_ui import render_portal_html
    from eduoss.governance.statutory_vault import (
        evaluate_platform_health,
        format_campus_clock,
        format_portal_refresh_line,
    )

    now = datetime(2026, 12, 30, 15, 10, 42, tzinfo=UTC)  # 10:10:42 EST
    no_alerts = tmp_path / "no_alerts.jsonl"

    # 1. Green (healthy) when fresh within 26h, zero quarantined, and no Dagster failure
    fresh_status: dict[str, object] = {
        "refreshed_at_utc": "2026-12-30T14:31:04+00:00",
        "refreshed_display": "Dec 30, 14:31 UTC",
        "active_term_label": "20261",
        "snapshot_version": 1,
        "reconciliation_status": "Unverified Baseline",
        "quarantine_count": 0,
    }
    ok_res = evaluate_platform_health(fresh_status, eduoss_env="demo", failure_alerts_path=no_alerts, now_utc=now)
    assert ok_res == {"state": "ok", "tooltip": "Healthy · <1h ago"}

    # 2. Amber (attention) for quarantined rows, 26-48h staleness, delay note, or non-prod variance
    assert evaluate_platform_health(
        {**fresh_status, "quarantine_count": 3}, failure_alerts_path=no_alerts, now_utc=now
    ) == {"state": "warn", "tooltip": "Attention · 3 quarantined"}
    assert evaluate_platform_health(
        {**fresh_status, "refreshed_at_utc": "2026-12-29T10:00:00+00:00"},
        failure_alerts_path=no_alerts,
        now_utc=now,
    ) == {"state": "warn", "tooltip": "Attention · Refresh 29h ago"}
    assert evaluate_platform_health(
        {**fresh_status, "delay_note": "Overnight refresh delayed"},
        failure_alerts_path=no_alerts,
        now_utc=now,
    ) == {"state": "warn", "tooltip": "Attention · Refresh delayed"}
    assert evaluate_platform_health(
        {**fresh_status, "reconciliation_status": "Variance Detected"},
        eduoss_env="sandbox",
        failure_alerts_path=no_alerts,
        now_utc=now,
    ) == {"state": "warn", "tooltip": "Attention · Variance detected"}

    # 3. Red (incident) for >48h stale, open failure ticket, prod variance, missing status, or Dagster failure
    assert evaluate_platform_health(None, failure_alerts_path=no_alerts, now_utc=now) == {
        "state": "error",
        "tooltip": "Incident · Status unavailable",
    }
    assert evaluate_platform_health(
        {**fresh_status, "open_failure_ticket_id": "HD-900"},
        failure_alerts_path=no_alerts,
        now_utc=now,
    ) == {"state": "error", "tooltip": "Incident · Open ticket #HD-900"}
    assert evaluate_platform_health(
        {**fresh_status, "refreshed_at_utc": "2026-12-28T10:00:00+00:00"},
        failure_alerts_path=no_alerts,
        now_utc=now,
    ) == {"state": "error", "tooltip": "Incident · Refresh >48h stale"}
    assert evaluate_platform_health(
        {**fresh_status, "reconciliation_status": "Variance Detected"},
        eduoss_env="production",
        failure_alerts_path=no_alerts,
        now_utc=now,
    ) == {"state": "error", "tooltip": "Incident · Variance detected"}

    alerts_file = tmp_path / "dagster_failure_alerts.jsonl"
    alerts_file.write_text('{"timestamp_utc":"2026-12-30T14:45:00+00:00","job":"eduoss_daily_elt_job"}\n', encoding="utf-8")
    assert evaluate_platform_health(fresh_status, failure_alerts_path=alerts_file, now_utc=now) == {
        "state": "error",
        "tooltip": "Incident · Dagster failure (24h)",
    }

    # 4. Both refresh line and clock carry HH:MM:SS TZ in campus timezone
    assert format_campus_clock("America/New_York", now_utc=now) == "10:10:42 EST"
    assert (
        format_portal_refresh_line(fresh_status, tz_name="America/New_York", now_utc=now)
        == "Refreshed 09:31:04 EST · Term 20261 · 0 Quarantined"
    )
    assert (
        format_portal_refresh_line(
            {**fresh_status, "active_term_label": "Fall 2026", "quarantine_count": 3},
            tz_name="America/New_York",
            now_utc=now,
        )
        == "Refreshed 09:31:04 EST · Fall 2026 · 3 Quarantined"
    )

    # 5. Portal HTML renders unified top bar with role-aware quiet links and live 15s polling hook
    cal_stub: dict[str, object] = {
        "calendar_date": "2026-12-30",
        "fiscal_quarter_label": "FY27 Q2",
        "calendar_quarter_label": "CY26 Q4",
        "planning_cycle_code": "FY27",
        "active_events": [],
        "upcoming_events": [],
        "cooldown_instruments": [],
        "conflict_alerts": [],
    }
    admin_portal = render_portal_html(
        role="admin",
        eduoss_env="demo",
        calendar_provider=lambda: cal_stub,
        platform_status_provider=lambda: fresh_status,
        ml_enabled_override=True,
    )
    analyst_portal = render_portal_html(
        role="ir_analyst_user",
        eduoss_env="demo",
        calendar_provider=lambda: cal_stub,
        platform_status_provider=lambda: fresh_status,
        ml_enabled_override=True,
    )
    provost_portal = render_portal_html(
        role="provost_user",
        eduoss_env="demo",
        calendar_provider=lambda: cal_stub,
        platform_status_provider=lambda: fresh_status,
        ml_enabled_override=True,
    )
    assert "status-dot" not in admin_portal
    assert 'data-status-api="/eduai/api/platform-status"' in admin_portal
    assert 'id="edu-portal-clock"' in admin_portal
    assert 'class="edu-health-dot edu-health-dot-' in admin_portal
    assert "font-variant-numeric: tabular-nums;" in admin_portal
    assert "topbar-link" not in admin_portal
    for rendered in (admin_portal, analyst_portal, provost_portal):
        assert '<span class="perimeter-meta">OIDC &middot; L1/L2 Perimeter</span>' in rendered
        assert '<span class="freshness-line" id="edu-freshness-line"' in rendered

    # 6. build_platform_status_from_lakehouse resolves human term label & sums all quarantine tables
    import duckdb

    from eduoss.governance.statutory_vault import build_platform_status_from_lakehouse

    db_file = tmp_path / "lakehouse.duckdb"
    con = duckdb.connect(str(db_file))
    try:
        con.execute("CREATE SCHEMA main_gold; CREATE SCHEMA main_quarantine; CREATE SCHEMA main_silver;")
        con.execute("CREATE TABLE main_gold.mart_census_control_totals (term_code VARCHAR);")
        con.execute("INSERT INTO main_gold.mart_census_control_totals VALUES ('20261');")
        con.execute("CREATE TABLE main_gold.dim_academic_calendar (term_code VARCHAR, term_season_name VARCHAR, calendar_year INTEGER);")
        con.execute("INSERT INTO main_gold.dim_academic_calendar VALUES ('20261', 'SPRING', 2025), ('20261', 'SPRING', 2026);")
        con.execute("CREATE TABLE main_quarantine.quarantine_unmapped_programs (id INT);")
        con.execute("INSERT INTO main_quarantine.quarantine_unmapped_programs VALUES (1), (2);")
        con.execute("CREATE TABLE main_quarantine.quarantine_orphan_aid (id INT);")
        con.execute("INSERT INTO main_quarantine.quarantine_orphan_aid VALUES (3);")
    finally:
        con.close()
    derived = build_platform_status_from_lakehouse(db_file, reconcile_report_path=tmp_path / "none.json")
    assert derived.active_term_code == "20261"
    assert derived.active_term_label == "Spring 2026"
    assert derived.quarantine_count == 3
