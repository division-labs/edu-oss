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
    """Derive UI capability metadata directly from Pydantic RBAC models and active YAML taxonomy.

    Args:
        store: Active `RbacPolicyStore` supplying the live campus classification taxonomy.

    Returns:
        Dictionary describing available consoles, access tiers, DuckDB layers, workflow gates,
        workspace profiles, and dual-axis classification metadata for the `/settings/` UI.
    """
    # Derive ordered console metadata directly from ConsoleAccessMatrix fields.
    consoles = [
        {"key": k, "label": _CONSOLE_LABELS.get(k, k.replace("_", " ").title())}
        for k in ConsoleAccessMatrix.model_fields
    ]
    # Derive boolean workflow gate definitions (excluding list-valued office/queue scopes).
    workflows = [
        {"key": k, "label": _WORKFLOW_LABELS.get(k, k.replace("_", " ").title())}
        for k in WorkflowGatesMatrix.model_fields
        if k not in {"cookbook_offices", "helpdesk_queues"}
    ]
    # Assemble the full capability catalog dict consumed by the `/settings/` frontend.
    return {
        # Console descriptors and ordinal console access levels.
        "consoles": consoles,
        "console_levels": [
            {"value": "none", "label": "None"},
            {"value": "read", "label": "View"},
            # Write/trigger contributor level and full console admin level.
            {"value": "write_trigger", "label": "Contrib"},
            {"value": "admin", "label": "Admin"},
        ],
        # Authorized DuckDB medallion schemas and bulk-export permission tiers.
        "duckdb_schemas": ["gold", "semantic", "snapshots", "silver", "quarantine"],
        "bulk_export_levels": [
            {"value": "none", "label": "None"},
            {"value": "aggregate_l2", "label": "Aggregate L2"},
            # Unit-record export tier restricted to L3/L4 analytical roles.
            {"value": "unit_record_l3", "label": "Unit Record"},
        ],
        # Workflow gates and selectable compute/storage workspace profiles.
        "workflows": workflows,
        "workspace_options": {
            "tabularis_tier": ["none", "bi_ro", "analyst_ro", "admin_rw"],
            "vscodium_profile": ["none", "analyst_notebooks", "engineer_full"],
            # MinIO S3 IAM policies and EduAI token quota tiers.
            "minio_policy": ["none", "statutory_download", "ml_rw", "admin"],
            "eduai_quota_tier": ["none", "standard", "analyst", "unlimited"],
        },
        # Live campus-configured Sensitivity x Privacy/FERPA classification taxonomy.
        "taxonomy": store.taxonomy.to_dict(),
    }

_GROUP_SPLIT_RE = re.compile(r"[\s,]+")
_MAX_BODY_BYTES = 128 * 1024


def parse_groups_header(raw: str) -> list[str]:
    """Parse comma- or whitespace-delimited `X-Auth-Request-Groups` header into normalized tokens."""
    return [tok.strip().lower() for tok in _GROUP_SPLIT_RE.split(raw or "") if tok.strip()]


def make_pdp_handler(store: RbacPolicyStore) -> type[BaseHTTPRequestHandler]:
    """Build an isolated HTTP handler class bound to `store` (enabling zero-global tests).

    Args:
        store: `RbacPolicyStore` instance backing all PDP authorization checks and `/settings/` APIs.

    Returns:
        Configured `BaseHTTPRequestHandler` subclass ready for `ThreadingHTTPServer`.
    """

    class AuthzPdpHandler(BaseHTTPRequestHandler):
        """HTTP/1.1 handler serving Caddy `/internal/authz` forward-auth and `/settings/` CRUD APIs."""

        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            if os.getenv("EDUOSS_PDP_VERBOSE", "").strip().lower() in {"1", "true", "yes"}:
                super().log_message(format, *args)

        def _caller_identity(self) -> tuple[str, list[str]]:
            """Extract normalized caller email and OIDC group list from forwarded auth headers.

            Returns:
                Tuple of `(normalized_email, normalized_groups)` parsed from `X-Auth-Request-*`.
            """
            # Prefer email header, falling back to username header for minimal IdP configurations.
            email = (
                self.headers.get("X-Auth-Request-Email")
                # Fall back to `X-Auth-Request-User` when email claim is absent.
                or self.headers.get("X-Auth-Request-User")
                or ""
            ).strip().lower()
            # Split comma- or whitespace-delimited OIDC group claims into lowercase tokens.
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
            """Serialize `payload` as canonical UTF-8 JSON and write the HTTP response.

            Args:
                payload: JSON-serializable response mapping.
                status: HTTP status code to emit.
                extra_headers: Optional additional response headers (e.g., `X-Eduoss-*`).
            """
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
            """Write a complete HTTP response with strict no-cache and nosniff security headers.

            Args:
                body: Raw encoded response payload bytes.
                content_type: MIME `Content-Type` header value.
                status: HTTP status code to emit.
                extra_headers: Optional additional HTTP headers to include before ending headers.
            """
            # Emit status line and mandatory content/security headers.
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            # Prevent MIME sniffing and append any caller-supplied PDP headers.
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            # Finalize headers and stream the body bytes to the client socket.
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            """Read and parse a size-bounded JSON object from the HTTP request body.

            Returns:
                Parsed JSON dictionary (empty dict if `Content-Length` is zero).

            Raises:
                ValueError: If the body exceeds `_MAX_BODY_BYTES` or is not a JSON object.
                json.JSONDecodeError: If the body bytes are not valid JSON.
            """
            # Enforce the maximum payload guard before reading bytes from the socket.
            raw_len = int(self.headers.get("Content-Length") or "0")
            if raw_len > _MAX_BODY_BYTES:
                raise ValueError("Request body exceeds maximum allowed size.")
            raw = self.rfile.read(raw_len) if raw_len > 0 else b"{}"
            # Decode UTF-8 payload and require a top-level JSON object.
            parsed = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object.")
            return parsed

        def _require_settings_read(self) -> EffectiveAccess | None:
            """Verify the caller holds `console:settings:read`, emitting HTTP 403 on denial.

            Returns:
                Caller's `EffectiveAccess` when permitted, or `None` after sending HTTP 403.
            """
            # Resolve effective access and evaluate settings read permission fail-closed.
            eff = self._caller_effective()
            ok, reason = check_permission(eff, "console:settings:read")
            if not ok:
                # Deny unauthorized callers with diagnostic reason and principal status.
                self._send_json({"error": reason, "status": eff.status}, HTTPStatus.FORBIDDEN)
                return None
            return eff

        def _require_settings_admin(self) -> EffectiveAccess | None:
            """Verify the caller holds `console:settings:admin`, emitting HTTP 403 on denial.

            Returns:
                Caller's `EffectiveAccess` when permitted, or `None` after sending HTTP 403.
            """
            # Resolve effective access and evaluate settings admin mutation permission.
            eff = self._caller_effective()
            ok, reason = check_permission(eff, "console:settings:admin")
            if not ok:
                # Reject non-admin mutation attempts with HTTP 403 Forbidden.
                self._send_json({"error": reason, "status": eff.status}, HTTPStatus.FORBIDDEN)
                return None
            return eff

        def _build_state_payload(self) -> dict[str, Any]:
            """Assemble the complete `/settings/` control-plane snapshot including audit verification.

            Returns:
                Dictionary containing roles, assignments, overrides, sync status, audit ledger
                telemetry, GitOps lock flags, taxonomy, and UI capability catalog.
            """
            # Verify the tamper-evident hash chain before building the UI snapshot.
            valid_chain, count, chain_msg = verify_rbac_audit_chain(store.audit_path)
            return {
                # Active RBAC policy entities persisted in SQLite.
                "roles": [r.model_dump() for r in store.list_roles()],
                "assignments": [a.model_dump() for a in store.list_assignments()],
                "overrides": [o.model_dump() for o in store.list_overrides()],
                "sync": store.list_sync_status(),
                # Recent audit ledger entries and hash-chain verification results.
                "audit": store.list_audit_entries(limit=100),
                "audit_valid": valid_chain,
                "audit_count": count,
                "audit_detail": chain_msg,
                # Policy mutability flags, live classification taxonomy, and UI catalog.
                "gitops_locked": store.is_gitops_locked(),
                "allow_ui_l4_grant": store.allow_ui_l4_grant(),
                "taxonomy": store.taxonomy.to_dict(),
                "catalog": build_settings_catalog(store),
            }

        def do_GET(self) -> None:
            """Handle health probes, Caddy `/internal/authz` checks, and `/settings/` read routes."""
            # Parse request path and query string parameters.
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            # Unauthenticated liveness probe for container health checks.
            if path == "/healthz":
                self._send_json({"status": "ok", "service": "authz-pdp"})
                return

            # Caddy forward_auth decision endpoint evaluating `?perm=` against caller identity.
            if path == "/internal/authz":
                eff = self._caller_effective()
                perm = (qs.get("perm") or ["authenticated"])[0]
                allowed, reason = check_permission(eff, perm, taxonomy=store.taxonomy)
                # Always attach canonical `X-Eduoss-*` headers for downstream services.
                hdrs = eff.to_headers()
                if allowed:
                    self._send_json({"allowed": True, "role": eff.legacy_role}, HTTPStatus.OK, extra_headers=hdrs)
                else:
                    # Fail closed with HTTP 403 and structured denial reason.
                    self._send_json(
                        {"allowed": False, "error": reason, "status": eff.status},
                        HTTPStatus.FORBIDDEN,
                        # Preserve `X-Eduoss-Status` header even on denied responses.
                        extra_headers=hdrs,
                    )
                return

            # Render the `/settings/` single-page RBAC administration console HTML.
            if path in {"/settings", "/settings/", "/"}:
                eff = self._caller_effective()
                can_read_admin, reason = check_permission(eff, "console:settings:read", taxonomy=store.taxonomy)
                if not can_read_admin:
                    # Block principals without settings read access from loading the UI.
                    self._send_json(
                        {"error": reason, "status": eff.status},
                        HTTPStatus.FORBIDDEN,
                    )
                    return
                # Downgrade UI controls to read-only if locked by GitOps or lacking admin write rights.
                can_write_admin, _ = check_permission(eff, "console:settings:admin", taxonomy=store.taxonomy)
                html_doc = render_settings_html(
                    principal_email=eff.principal_email,
                    principal_roles=list(eff.role_display_names),
                    # Embed initial state payload so the settings UI renders without an extra round-trip.
                    is_admin=True,
                    gitops_locked=store.is_gitops_locked() or (not can_write_admin),
                    allow_ui_l4_grant=store.allow_ui_l4_grant(),
                    # Link back to portal root and hydrate initial control-plane snapshot.
                    portal_href="/",
                    initial_payload=self._build_state_payload(),
                )
                # Serve rendered settings HTML document with UTF-8 content type.
                self._send_bytes(html_doc.encode("utf-8"), "text/html; charset=utf-8", HTTPStatus.OK)
                return

            # JSON state snapshot endpoint for live `/settings/` refreshes.
            if path == "/settings/api/state":
                if self._require_settings_read() is None:
                    return
                # Return freshly verified RBAC snapshot JSON.
                self._send_json(self._build_state_payload())
                return

            # Deterministic `eduoss.provision.json` RBAC fragment export for GitOps PRs.
            if path == "/settings/api/export":
                if self._require_settings_read() is None:
                    return
                # Serialize deterministic `{"rbac": ...}` provisioning fragment.
                self._send_json(store.export_provision_fragment())
                return

            # Effective-access introspection and admin "View As" role preview endpoint.
            if path == "/settings/api/effective":
                eff_caller = self._caller_effective()
                if not eff_caller.is_active:
                    # Deny inactive, paused, or revoked principals from introspecting access.
                    self._send_json({"error": "Access denied", "status": eff_caller.status}, HTTPStatus.FORBIDDEN)
                    return
                # Parse optional target principal email and preview role parameters.
                target_email = (qs.get("email") or [""])[0].strip().lower()
                preview_role = (qs.get("preview_role") or [""])[0].strip().lower() or None
                can_inspect, _ = check_permission(eff_caller, "console:settings:read")
                if (target_email and target_email != eff_caller.principal_email) or preview_role:
                    # Require settings read permission when inspecting another user or previewing a role.
                    if not can_inspect:
                        self._send_json({"error": "Admin/Settings read permission required"}, HTTPStatus.FORBIDDEN)
                        return
                    target_groups = parse_groups_header((qs.get("groups") or [""])[0])
                    # Compute simulated effective permissions for the target principal or preview role.
                    resolved = store.resolve_effective_access(
                        target_email or eff_caller.principal_email,
                        target_groups,
                        preview_role_id=preview_role,
                    )
                    # Return simulated effective permissions dictionary.
                    self._send_json(resolved.to_dict())
                    return
                # Default to returning the authenticated caller's own effective access.
                self._send_json(eff_caller.to_dict())
                return

            # Return 404 for any unmatched GET route.
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            """Handle admin-gated `/settings/api/*` creation, upsert, override, and reconcile routes."""
            # Parse target API route path.
            parsed = urlparse(self.path)
            path = parsed.path

            # Create or update a composable 4-axis RoleDefinition.
            if path == "/settings/api/roles":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # Validate payload via Pydantic and persist through the policy store.
                try:
                    body = self._read_json_body()
                    role = RoleDefinition.model_validate(body)
                    saved = store.upsert_role(role, actor=caller.principal_email)
                except PermissionError as exc:
                    # Surface GitOps lock or UI L4-grant restrictions as HTTP 403.
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    # Return HTTP 400 on schema validation or malformed JSON errors.
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                # Return the persisted role definition.
                self._send_json({"role": saved.model_dump()}, HTTPStatus.OK)
                return

            # Create or update a user/group PrincipalAssignment binding.
            if path == "/settings/api/assignments":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # Validate assignment payload and enforce unknown-role and last-admin guards.
                try:
                    body = self._read_json_body()
                    asgn = PrincipalAssignment.model_validate(body)
                    saved = store.upsert_assignment(asgn, actor=caller.principal_email)
                except PermissionError as exc:
                    # Surface GitOps lock errors as HTTP 403 Forbidden.
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except KeyError as exc:
                    # Unknown referenced `role_id` maps to HTTP 404 Not Found.
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    # Map last-active-Admin lockout protection to HTTP 409 Conflict.
                    status = HTTPStatus.CONFLICT if "last active Admin" in str(exc) else HTTPStatus.BAD_REQUEST
                    self._send_json({"error": str(exc)}, status)
                    return
                # Return the persisted assignment record.
                self._send_json({"assignment": saved.model_dump()}, HTTPStatus.OK)
                return

            # Apply a global Pause or Revoke kill-switch override for a principal.
            if path == "/settings/api/overrides":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # Read override fields and persist via the store's admin-lockout guard.
                try:
                    body = self._read_json_body()
                    ov = store.set_override(
                        principal_id=str(body.get("principal_id") or ""),
                        # Forward status and audit rationale alongside optional pause expiry.
                        status=str(body.get("status") or ""),
                        reason=str(body.get("reason") or ""),
                        # Include optional ISO expiry timestamp and authenticated admin actor.
                        paused_until=str(body.get("paused_until") or ""),
                        actor=caller.principal_email,
                    )
                except PermissionError as exc:
                    # Surface GitOps lock denials as HTTP 403.
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except (ValueError, json.JSONDecodeError) as exc:
                    # Map last-active-Admin lockout protection to HTTP 409 Conflict.
                    status = HTTPStatus.CONFLICT if "last active Admin" in str(exc) else HTTPStatus.BAD_REQUEST
                    self._send_json({"error": str(exc)}, status)
                    return
                # Return the persisted principal override record.
                self._send_json({"override": ov.model_dump()}, HTTPStatus.OK)
                return

            # Trigger downstream adapter policy reconciliation for one or all targets.
            if path == "/settings/api/reconcile":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # Parse optional single target filter and record sync telemetry.
                try:
                    body = self._read_json_body()
                    target = str(body.get("target") or "").strip() or None
                    rows = store.reconcile_downstream(actor=caller.principal_email, target=target)
                except KeyError as exc:
                    # Unknown target adapter name maps to HTTP 404 Not Found.
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except (ValueError, json.JSONDecodeError) as exc:
                    # Return HTTP 400 on malformed reconcile request payloads.
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                # Return updated downstream synchronization rows.
                self._send_json({"sync": rows}, HTTPStatus.OK)
                return

            # Return 404 for any unmatched POST route.
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:
            """Handle admin-gated `/settings/api/*` deletion and principal resume routes."""
            # Parse request path and query string parameters.
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            # Delete a non-system role definition by URL-encoded `role_id`.
            if path.startswith("/settings/api/roles/"):
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # Extract and URL-decode the target role identifier from the path suffix.
                role_id = unquote(path.removeprefix("/settings/api/roles/")).strip()
                # Delegate deletion while mapping lock, missing-role, and system-role errors.
                try:
                    store.delete_role(role_id, actor=caller.principal_email)
                except PermissionError as exc:
                    # Surface GitOps lock denials as HTTP 403 Forbidden.
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except KeyError as exc:
                    # Missing role_id maps to HTTP 404 Not Found.
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except ValueError as exc:
                    # Protected system Admin deletion attempts map to HTTP 409 Conflict.
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                    return
                # Confirm deleted role identifier.
                self._send_json({"deleted": role_id}, HTTPStatus.OK)
                return

            # Delete a specific `(principal_type, principal_id, role_id)` assignment tuple.
            if path == "/settings/api/assignments":
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # Extract composite assignment key from query parameters.
                ptype = (qs.get("principal_type") or [""])[0]
                pid = (qs.get("principal_id") or [""])[0]
                rid = (qs.get("role_id") or [""])[0]
                try:
                    # Remove assignment with GitOps lock and last-admin lockout protection.
                    store.delete_assignment(ptype, pid, rid, actor=caller.principal_email)
                except PermissionError as exc:
                    # Surface GitOps lock denials as HTTP 403 Forbidden.
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                except KeyError as exc:
                    # Missing assignment maps to HTTP 404 Not Found.
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                except ValueError as exc:
                    # Last active Admin lockout protection maps to HTTP 409 Conflict.
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                    return
                # Confirm deleted composite assignment binding.
                self._send_json({"deleted": f"{ptype}:{pid}->{rid}"}, HTTPStatus.OK)
                return

            # Clear a principal's Pause/Revoke override to resume normal role access.
            if path.startswith("/settings/api/overrides/"):
                caller = self._require_settings_admin()
                if caller is None:
                    return
                # URL-decode target principal email from path suffix.
                principal_id = unquote(path.removeprefix("/settings/api/overrides/")).strip()
                # Clear override if mutable; surface GitOps lock as HTTP 403.
                try:
                    store.clear_override(principal_id, actor=caller.principal_email)
                except PermissionError as exc:
                    # Surface GitOps lock denials as HTTP 403 Forbidden.
                    self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                    return
                # Confirm resumed principal identifier.
                self._send_json({"resumed": principal_id}, HTTPStatus.OK)
                return

            # Return 404 for any unmatched DELETE route.
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return AuthzPdpHandler


def run_server(host: str = "0.0.0.0", port: int = 8503) -> None:
    """Start the standalone `authz-pdp` ThreadingHTTPServer with graceful SIGTERM handling.

    Args:
        host: Network interface IP/hostname to bind the HTTP server socket on.
        port: TCP port number to listen on (defaults to `8503`).
    """
    # Initialize the SQLite policy store and bind the multi-threaded HTTP server.
    store = RbacPolicyStore()
    server = ThreadingHTTPServer((host, port), make_pdp_handler(store))

    def _shutdown(_signum: int, _frame: object) -> None:
        server.shutdown()

    # Register POSIX termination handlers so container stop drains in-flight requests cleanly.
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
