"""Single source of truth for EduOSS service URL resolution across path, subdomain, demo SSO, ticket, and email contexts."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

LinkContext = Literal["browser", "ticket", "email"]


@dataclass(frozen=True)
class ServiceRouteSpec:
    """Declarative ingress route specification for one EduOSS console/service."""

    subdomain: str
    path_prefix: str
    strip_prefix_on_subdomain: bool = True
    demo_sso_bridge: str = ""


SERVICE_ROUTES: dict[str, ServiceRouteSpec] = {
    "helpdesk": ServiceRouteSpec("helpdesk", "/helpdesk", strip_prefix_on_subdomain=False, demo_sso_bridge="/sso/frappe"),
    "kanban": ServiceRouteSpec("helpdesk", "/kanban", strip_prefix_on_subdomain=False, demo_sso_bridge="/sso/frappe"),
    "hub": ServiceRouteSpec("helpdesk", "/hub", strip_prefix_on_subdomain=False, demo_sso_bridge="/sso/frappe"),
    "superset": ServiceRouteSpec("superset", "/superset", strip_prefix_on_subdomain=False),
    "cookbook": ServiceRouteSpec("cookbook", "/cookbook"),
    "dagster": ServiceRouteSpec("dagster", "/dagster"),
    "governance": ServiceRouteSpec("governance", "/governance", demo_sso_bridge="/sso/openmetadata"),
    "mlflow": ServiceRouteSpec("mlflow", "/mlflow"),
    "minio": ServiceRouteSpec("minio", "/minio", demo_sso_bridge="/sso/minio"),
    "dba": ServiceRouteSpec("dba", "/dba"),
    "ide": ServiceRouteSpec("ide", "/ide"),
    "eduai": ServiceRouteSpec("eduai", "/eduai"),
    "projects": ServiceRouteSpec("projects", "/projects"),
    "settings": ServiceRouteSpec("settings", "/settings"),
}

_SERVICE_ALIASES: dict[str, str] = {
    "frappe_ticket": "helpdesk",
    "cookbook_page": "cookbook",
    "openmetadata": "governance",
    "statutory_vault": "minio",
    "storage": "minio",
}


def _root_origin(origin: str) -> str:
    """Return bare `scheme://netloc` from an origin or public URL (stripping any service subpath)."""
    parts = urlsplit(origin.strip())
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def _resolve_canonical_spec(service: str) -> ServiceRouteSpec | None:
    key = service.strip().lower()
    canonical = _SERVICE_ALIASES.get(key, key)
    return SERVICE_ROUTES.get(canonical)


def _want_absolute(context: LinkContext, base_domain: str, link_mode: str | None) -> bool:
    if context == "email":
        return True
    if context == "browser":
        return False
    mode = (link_mode if link_mode is not None else os.getenv("EDUOSS_LINK_MODE", "auto")).strip().lower()
    if mode == "absolute":
        return True
    if mode == "relative":
        return False
    return base_domain not in {"", "localhost", "127.0.0.1"}


def resolve_service_url(
    service: str,
    raw_path_or_url: str,
    *,
    context: LinkContext = "browser",
    link_mode: str | None = None,
    fallback_origin: str = "",
    subdomain_mode: bool | None = None,
    domain: str | None = None,
    use_demo_sso: bool | None = None,
) -> str:
    """Resolve an EduOSS service URL across path, subdomain, demo SSO, ticket, and email contexts."""
    candidate = (raw_path_or_url or "").strip()
    if not candidate or candidate.startswith(("http://", "https://")) or not candidate.startswith("/"):
        return candidate

    spec = _resolve_canonical_spec(service)
    sub_on = (
        os.getenv("EDUOSS_PORTAL_MODE", "path").strip().lower() == "subdomains"
        if subdomain_mode is None
        else subdomain_mode
    )
    base_domain = (domain if domain is not None else os.getenv("EDUOSS_DOMAIN", "localhost")).strip()
    if sub_on and spec and base_domain not in {"", "localhost", "127.0.0.1"}:
        if spec.strip_prefix_on_subdomain and spec.path_prefix and candidate.startswith(spec.path_prefix):
            suffix = candidate[len(spec.path_prefix) :]
        else:
            suffix = candidate
        if not suffix.startswith("/"):
            suffix = f"/{suffix}"
        return f"https://{spec.subdomain}.{base_domain}{suffix}"

    active_env = os.getenv("EDUOSS_ENV", "demo").strip().lower() or "demo"
    sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else "demo").strip().lower()
    demo_sso_on = (active_env == "demo" and sec_prof != "standup") if use_demo_sso is None else use_demo_sso
    bridge = spec.demo_sso_bridge if spec else ""
    origin = fallback_origin.rstrip("/")
    is_standalone_loopback_port = origin.startswith(("http://127.0.0.1:", "http://localhost:"))
    want_abs = _want_absolute(context, base_domain, link_mode)
    root = _root_origin(origin) if origin else (f"https://{base_domain or 'localhost'}" if want_abs else "")

    if candidate.startswith("/sso/"):
        return f"{root}{candidate}" if root else candidate

    if demo_sso_on and bridge and not is_standalone_loopback_port:
        if bridge == "/sso/frappe" and candidate.rstrip("/") == "/helpdesk":
            bridged = bridge
        elif bridge == "/sso/frappe":
            bridged = f"{bridge}?rd={candidate}"
        else:
            bridged = bridge
        return f"{root}{bridged}" if root else bridged

    if origin:
        prefix = spec.path_prefix if spec else ""
        if prefix and origin.endswith(prefix) and candidate.startswith(prefix):
            return f"{origin}{candidate[len(prefix):]}"
        return f"{origin}{candidate}"
    if want_abs and root:
        return f"{root}{candidate}"
    return candidate
