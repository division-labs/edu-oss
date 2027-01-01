"""Standalone EduOSS Policy Decision Point (`/internal/authz`) & `/settings/` Control Plane (`:8503`)."""

from __future__ import annotations

import json
import os
import re
import signal
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
_BI_DIR = str(REPO_ROOT / "04-bi-and-analytics")
for _p in (str(REPO_ROOT), _BI_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ai_assistant.settings_ui import render_settings_html
from eduoss.contracts.provision import (
    ConsoleAccessMatrix,
    PrincipalAssignment,
    RoleDefinition,
    WorkflowGatesMatrix,
)
from eduoss.authz.store import (
    EffectiveAccess,
    RbacPolicyStore,
    check_permission,
    verify_rbac_audit_chain,
)

_CONSOLE_LABELS: dict[str, str] = {
    "eduai": "EduAI",
    "superset": "Apache Superset",
    "helpdesk": "Frappe Helpdesk",
    "kanban": "Frappe Kanban",
    "hub": "Frappe Hub",
    "governance": "OpenMetadata",
    "cookbook": "EduOSS Cookbook",
    "dagster": "Dagster OSS",
    "tabularis": "Tabularis DBM",
    "vscodium": "VSCodium IDE",
    "mlflow": "MLflow",
    "minio": "MinIO Storage",
    "projects": "Projects",
    "settings": "Platform Settings",
}

_WORKFLOW_LABELS: dict[str, str] = {
    "statutory_trigger": "Statutory Trigger",
    "statutory_download": "Statutory Download",
    "statutory_approve": "Statutory Approve",
    "restatement_dual_approve": "Dual-Control Restatement",
    "quarantine_resolve": "Quarantine Resolve",
    "ml_promote": "ML Promote",
    "ai_algorithms_sandbox_author": "AI Algorithm Sandbox Author",
    "dbt_deploy": "dbt Deploy",
    "cookbook_publish": "Cookbook Publish",
}


def build_settings_catalog(store: RbacPolicyStore) -> dict[str, Any]:
    """Derive UI capability metadata directly from Pydantic RBAC models and active YAML taxonomy."""
    consoles = [
        {"key": k, "label": _CONSOLE_LABELS.get(k, k.replace("_", " ").title())}
        for k in ConsoleAccessMatrix.model_fields
    ]
    workflows = [
        {"key": k, "label": _WORKFLOW_LABELS.get(k, k.replace("_", " ").title())}
        for k in WorkflowGatesMatrix.model_fields
        if k not in {"cookbook_offices", "helpdesk_queues"}
    ]
    return {
        "consoles": consoles,
        "console_levels": [
            {"value": "none", "label": "None"},
            {"value": "read", "label": "View"},
            {"value": "write_trigger", "label": "Contrib"},
            {"value": "admin", "label": "Admin"},
        ],
        "duckdb_schemas": ["gold", "semantic", "snapshots", "silver", "quarantine"],
        "bulk_export_levels": [
            {"value": "none", "label": "None"},
            {"value": "aggregate_l2", "label": "Aggregate L2"},
            {"value": "unit_record_l3", "label": "Unit Record"},
        ],
        "workflows": workflows,
        "workspace_options": {
            "tabularis_tier": ["none", "bi_ro", "analyst_ro", "admin_rw"],
            "vscodium_profile": ["none", "analyst_notebooks", "engineer_full"],
            "minio_policy": ["none", "statutory_download", "ml_rw", "admin"],
            "eduai_quota_tier": ["none", "standard", "analyst", "unlimited"],
        },
        "taxonomy": store.taxonomy.to_dict(),
    }

_GROUP_SPLIT_RE = re.compile(r"[\s,]+")
_MAX_BODY_BYTES = 128 * 1024


def parse_groups_header(raw: str) -> list[str]:
    """Parse comma- or whitespace-delimited `X-Auth-Request-Groups` header into normalized tokens."""
    return [tok.strip().lower() for tok in _GROUP_SPLIT_RE.split(raw or "") if tok.strip()]


def make_pdp_handler(store: RbacPolicyStore) -> type[BaseHTTPRequestHandler]:
    """Build an isolated HTTP handler class bound to `store` (enabling zero-global tests)."""

    class AuthzPdpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            if os.getenv("EDUOSS_PDP_VERBOSE", "").strip().lower() in {"1", "true", "yes"}:
                super().log_message(format, *args)

        def _caller_identity(self) -> tuple[str, list[str]]:
            email = (
                self.headers.get("X-Auth-Request-Email")
                or self.headers.get("X-Auth-Request-User")
                or ""
            ).strip().lower()
            groups = parse_groups_header(self.headers.get("X-Auth-Request-Groups", ""))
            return email, groups

        def _caller_effective(self) -> EffectiveAccess:
            email, groups = self._caller_identity()
            return store.resolve_effective_access(email, groups)

        def _send_json(
            self,
            payload: dict[str, Any],
            status: int = HTTPStatus.OK,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(payload, sort_keys=True).encode("utf-8")
            self._send_bytes(body, "application/json; charset=utf-8", status, extra_headers=extra_headers)

        def _send_bytes(
            self,
            body: bytes,
            content_type: str,
            status: int = HTTPStatus.OK,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = int(self.headers.get("Content-Length") or "0")
            if raw_len > _MAX_BODY_BYTES:
                raise ValueError("Request body exceeds maximum allowed size.")
            raw = self.rfile.read(raw_len) if raw_len > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object.")
            return parsed

        def _require_settings_read(self) -> EffectiveAccess | None:
            eff = self._caller_effective()
            ok, reason = check_permission(eff, "console:settings:read")
            if not ok:
                self._send_json({"error": reason, "status": eff.status}, HTTPStatus.FORBIDDEN)
                return None
            return eff

        def _require_settings_admin(self) -> EffectiveAccess | None:
            eff = self._caller_effective()
            ok, reason = check_permission(eff, "console:settings:admin")
            if not ok:
                self._send_json({"error": reason, "status": eff.status}, HTTPStatus.FORBIDDEN)
                return None
            return eff

        def _build_state_payload(self) -> dict[str, Any]:
            valid_chain, count, chain_msg = verify_rbac_audit_chain(store.audit_path)
            return {
                "roles": [r.model_dump() for r in store.list_roles()],
                "assignments": [a.model_dump() for a in store.list_assignments()],
                "overrides": [o.model_dump() for o in store.list_overrides()],
                "sync": store.list_sync_status(),
                "audit": store.list_audit_entries(limit=100),
                "audit_valid": valid_chain,
                "audit_count": count,
                "audit_detail": chain_msg,
                "gitops_locked": store.is_gitops_locked(),
                "allow_ui_l4_grant": store.allow_ui_l4_grant(),
                "taxonomy": store.taxonomy.to_dict(),
                "catalog": build_settings_catalog(store),
            }

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/healthz":
                self._send_json({"status": "ok", "service": "authz-pdp"})
                return

            if path == "/internal/authz":
                eff = self._caller_effective()
                perm = (qs.get("perm") or ["authenticated"])[0]
                allowed, reason = check_permission(eff, perm, taxonomy=store.taxonomy)
                hdrs = eff.to_headers()
                if allowed:
                    self._send_json({"allowed": True, "role": eff.legacy_role}, HTTPStatus.OK, extra_headers=hdrs)
                else:
                    self._send_json(
                        {"allowed": False, "error": reason, "status": eff.status},
                        HTTPStatus.FORBIDDEN,
                        extra_headers=hdrs,
                    )
                return

            if path in {"/settings", "/settings/", "/"}:
                eff = self._caller_effective()
                can_read_admin, reason = check_permission(eff, "console:settings:read", taxonomy=store.taxonomy)
                if not can_read_admin:
                    self._send_json(
                        {"error": reason, "status": eff.status},
                        HTTPStatus.FORBIDDEN,
                    )
                    return
                can_write_admin, _ = check_permission(eff, "console:settings:admin", taxonomy=store.taxonomy)
                html_doc = render_settings_html(
                    principal_email=eff.principal_email,
                    principal_roles=list(eff.role_display_names),
                    is_admin=True,
                    gitops_locked=store.is_gitops_locked() or (not can_write_admin),
                    allow_ui_l4_grant=store.allow_ui_l4_grant(),
                    portal_href="/",
                    initial_payload=self._build_state_payload(),
                )
                self._send_bytes(html_doc.encode("utf-8"), "text/html; charset=utf-8", HTTPStatus.OK)
                return

            if path == "/settings/api/state":
                if self._require_settings_read() is None:
                    return
                self._send_json(self._build_state_payload())
                return

            if path == "/settings/api/export":
                if self._require_settings_read() is None:
                    return
                self._send_json(store.export_provision_fragment())
                return

            if path == "/settings/api/effective":
                eff_caller = self._caller_effective()
                if not eff_caller.is_active:
                    self._send_json({"error": "Access denied", "status": eff_caller.status}, HTTPStatus.FORBIDDEN)
                    return
                target_email = (qs.get("email") or [""])[0].strip().lower()
                preview_role = (qs.get("preview_role") or [""])[0].strip().lower() or None
                can_inspect, _ = check_permission(eff_caller, "console:settings:read")
                if (target_email and target_email != eff_caller.principal_email) or preview_role:
                    if not can_inspect:
                        self._send_json({"error": "Admin/Settings read permission required"}, HTTPStatus.FORBIDDEN)
                        return
                    target_groups = parse_groups_header((qs.get("groups") or [""])[0])
                    resolved = store.resolve_effective_access(
                        target_email or eff_caller.principal_email,
                        target_groups,
                        preview_role_id=preview_role,
                    )
                    self._send_json(resolved.to_dict())
                    return
                self._send_json(eff_caller.to_dict())
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/settings/api/roles":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                try:
                    body = self._read_json_body()
                    role = RoleDefinition.model_validate(body)
                    saved = store.upsert_role(role, actor=caller.principal_email)
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"role": saved.model_dump()}, HTTPStatus.OK)
                return

            if path == "/settings/api/assignments":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                try:
                    body = self._read_json_body()
                    asgn = PrincipalAssignment.model_validate(body)
                    saved = store.upsert_assignment(asgn, actor=caller.principal_email)
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    status = HTTPStatus.CONFLICT if "last active Admin" in str(exc) else HTTPStatus.BAD_REQUEST
                    self._send_json({"error": str(exc)}, status)
                    return
                self._send_json({"assignment": saved.model_dump()}, HTTPStatus.OK)
                return

            if path == "/settings/api/overrides":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                try:
                    body = self._read_json_body()
                    ov = store.set_override(
                        principal_id=str(body.get("principal_id") or ""),
                        status=str(body.get("status") or ""),
                        reason=str(body.get("reason") or ""),
                        paused_until=str(body.get("paused_until") or ""),
                        actor=caller.principal_email,
                    )
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except (ValueError, json.JSONDecodeError) as exc:
                    status = HTTPStatus.CONFLICT if "last active Admin" in str(exc) else HTTPStatus.BAD_REQUEST
                    self._send_json({"error": str(exc)}, status)
                    return
                self._send_json({"override": ov.model_dump()}, HTTPStatus.OK)
                return

            if path == "/settings/api/reconcile":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                try:
                    body = self._read_json_body()
                    target = str(body.get("target") or "").strip() or None
                    rows = store.reconcile_downstream(actor=caller.principal_email, target=target)
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"sync": rows}, HTTPStatus.OK)
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path.startswith("/settings/api/roles/"):
                caller = self._require_settings_admin()
                if caller is None:
                    return
                role_id = unquote(path.removeprefix("/settings/api/roles/")).strip()
                try:
                    store.delete_role(role_id, actor=caller.principal_email)
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                    return
                self._send_json({"deleted": role_id}, HTTPStatus.OK)
                return

            if path == "/settings/api/assignments":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                ptype = (qs.get("principal_type") or [""])[0]
                pid = (qs.get("principal_id") or [""])[0]
                rid = (qs.get("role_id") or [""])[0]
                try:
                    store.delete_assignment(ptype, pid, rid, actor=caller.principal_email)
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                    return
                self._send_json({"deleted": f"{ptype}:{pid}->{rid}"}, HTTPStatus.OK)
                return

            if path.startswith("/settings/api/overrides/"):
                caller = self._require_settings_admin()
                if caller is None:
                    return
                principal_id = unquote(path.removeprefix("/settings/api/overrides/")).strip()
                try:
                    store.clear_override(principal_id, actor=caller.principal_email)
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                self._send_json({"resumed": principal_id}, HTTPStatus.OK)
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return AuthzPdpHandler


def run_server(host: str = "0.0.0.0", port: int = 8503) -> None:
    """Start the standalone `authz-pdp` ThreadingHTTPServer with graceful SIGTERM handling."""
    store = RbacPolicyStore()
    server = ThreadingHTTPServer((host, port), make_pdp_handler(store))

    def _shutdown(_signum: int, _frame: object) -> None:
        server.shutdown()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    bind_host = os.getenv("EDUOSS_PDP_HOST", "0.0.0.0")
    bind_port = int(os.getenv("EDUOSS_PDP_PORT", "8503"))
    run_server(host=bind_host, port=bind_port)
