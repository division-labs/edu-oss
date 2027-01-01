"""Single source of truth for EduOSS service URL resolution.

Resolves console, ticket, and email links consistently across Caddy path mode,
wildcard subdomain mode, demo SSO bridges, and configurable campus link modes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

LinkContext = Literal["browser", "ticket", "email"]


@dataclass(frozen=True)
class ServiceRouteSpec:
    """Declarative ingress route specification for one EduOSS console/service.

    Attributes:
        subdomain: Subdomain label used under ``EDUOSS_PORTAL_MODE=subdomains``.
        path_prefix: Root path prefix mounted in path mode (for example ``/cookbook``).
        strip_prefix_on_subdomain: Whether Caddy strips ``path_prefix`` in subdomain mode.
        demo_sso_bridge: Optional demo auto-login bridge endpoint (disabled in standup).
    """

    subdomain: str
    path_prefix: str
    strip_prefix_on_subdomain: bool = True
    demo_sso_bridge: str = ""
    internal_env_keys: tuple[str, ...] = ()
    default_internal_url: str = ""


# Canonical per-service ingress specs matching deploy/Caddyfile and deploy/Caddyfile.subdomains.
SERVICE_ROUTES: dict[str, ServiceRouteSpec] = {
    "helpdesk": ServiceRouteSpec("helpdesk", "/helpdesk", strip_prefix_on_subdomain=False, demo_sso_bridge="/sso/frappe", internal_env_keys=("FRAPPE_URL",), default_internal_url="http://127.0.0.1:8089"),
    "kanban": ServiceRouteSpec("helpdesk", "/kanban", strip_prefix_on_subdomain=False, demo_sso_bridge="/sso/frappe", internal_env_keys=("FRAPPE_URL",), default_internal_url="http://127.0.0.1:8089"),
    "hub": ServiceRouteSpec("helpdesk", "/hub", strip_prefix_on_subdomain=False, demo_sso_bridge="/sso/frappe", internal_env_keys=("FRAPPE_URL",), default_internal_url="http://127.0.0.1:8089"),
    "superset": ServiceRouteSpec("superset", "/superset", strip_prefix_on_subdomain=False, internal_env_keys=("SUPERSET_URL",), default_internal_url="http://127.0.0.1:8088"),
    "cookbook": ServiceRouteSpec("cookbook", "/cookbook", internal_env_keys=("COOKBOOK_URL",), default_internal_url="http://127.0.0.1:3080"),
    "dagster": ServiceRouteSpec("dagster", "/dagster", internal_env_keys=("DAGSTER_URL",), default_internal_url="http://127.0.0.1:3000"),
    "governance": ServiceRouteSpec("governance", "/governance", demo_sso_bridge="/sso/openmetadata", internal_env_keys=("OPENMETADATA_HOST",), default_internal_url="http://127.0.0.1:8585"),
    "mlflow": ServiceRouteSpec("mlflow", "/mlflow", internal_env_keys=("MLFLOW_TRACKING_URI",), default_internal_url="http://127.0.0.1:5000"),
    "minio": ServiceRouteSpec("minio", "/minio", demo_sso_bridge="/sso/minio", internal_env_keys=("MINIO_ENDPOINT",), default_internal_url="http://127.0.0.1:9000"),
    "dba": ServiceRouteSpec("dba", "/dba"),
    "ide": ServiceRouteSpec("ide", "/ide"),
    "eduai": ServiceRouteSpec("eduai", "/eduai", internal_env_keys=("EDUAI_URL",), default_internal_url="http://127.0.0.1:8502"),
    "projects": ServiceRouteSpec("projects", "/projects"),
    "settings": ServiceRouteSpec("settings", "/settings"),
    "ollama": ServiceRouteSpec("", "", internal_env_keys=("OLLAMA_BASE_URL", "OLLAMA_HOST"), default_internal_url="http://127.0.0.1:11434"),
    "mailpit": ServiceRouteSpec("", "/mail", internal_env_keys=("MAILPIT_URL",), default_internal_url="http://127.0.0.1:8025/mail"),
}

# Semantic caller aliases mapped to their canonical SERVICE_ROUTES key.
_SERVICE_ALIASES: dict[str, str] = {
    "frappe": "helpdesk",
    "frappe_ticket": "helpdesk",
    "cookbook_page": "cookbook",
    "openmetadata": "governance",
    "statutory_vault": "minio",
    "storage": "minio",
}


def resolve_internal_service_url(
    service: str,
    *,
    env: dict[str, str] | None = None,
) -> str:
    """Resolve an internal service base URL from `SERVICE_ROUTES` env keys and default endpoint.

    Args:
        service: Canonical service route key or alias (e.g., `frappe`, `dagster`, `openmetadata_api`).
        env: Optional environment mapping overriding `os.environ`.

    Returns:
        Normalized internal service base URL with no trailing slash.
    """
    # Select environment source and normalize the requested service key.
    src = os.environ if env is None else env
    key = service.strip().lower()
    # Special-case OpenMetadata's `/api/v1` base URL derived from `governance`.
    if key == "openmetadata_api":
        explicit = (src.get("OPENMETADATA_API_URL") or "").strip()
        # Honor direct API override before deriving `/api/v1` from `governance`.
        if explicit:
            return explicit.rstrip("/")
        return f"{resolve_internal_service_url('governance', env=env)}/api/v1"
    # Special-case local EduAI loopback port resolution.
    if key == "eduai":
        explicit = (src.get("EDUAI_URL") or "").strip()
        if explicit:
            return explicit.rstrip("/")
        # Fall back to configured `IR_AI_PORT` (default 8502) on loopback.
        port = (src.get("IR_AI_PORT") or "8502").strip() or "8502"
        return f"http://127.0.0.1:{port}"
    # Look up the route specification and reject unknown internal service keys.
    spec = _resolve_canonical_spec(key)
    if spec is None or not spec.default_internal_url:
        raise KeyError(f"Unknown internal service endpoint key: {service!r}")
    # Prefer explicit environment overrides in declared priority order before using the default.
    for ek in spec.internal_env_keys:
        val = (src.get(ek) or "").strip()
        # Return the first non-empty env override without trailing slash.
        if val:
            return val.rstrip("/")
    return spec.default_internal_url.rstrip("/")


def _root_origin(origin: str) -> str:
    """Return bare ``scheme://netloc`` from an origin or public URL.

    Args:
        origin: Full origin or service URL string.

    Returns:
        Bare ``scheme://netloc`` string, or empty string if unparseable.
    """
    # Parse scheme and host while discarding any trailing service subpath.
    parts = urlsplit(origin.strip())
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def _resolve_canonical_spec(service: str) -> ServiceRouteSpec | None:
    """Look up the canonical route spec for a service name or alias.

    Args:
        service: Service key or alias (case-insensitive).

    Returns:
        Matching ``ServiceRouteSpec``, or ``None`` if unregistered.
    """
    # Normalize caller key and fold aliases before checking SERVICE_ROUTES.
    key = service.strip().lower()
    canonical = _SERVICE_ALIASES.get(key, key)
    return SERVICE_ROUTES.get(canonical)


def _want_absolute(context: LinkContext, base_domain: str, link_mode: str | None) -> bool:
    """Determine whether path-mode links should include an absolute HTTPS origin.

    Args:
        context: Target rendering context (``browser``, ``ticket``, or ``email``).
        base_domain: Configured ``EDUOSS_DOMAIN`` value.
        link_mode: Optional explicit override for ``EDUOSS_LINK_MODE``.

    Returns:
        ``True`` when an absolute ``https://<domain>`` origin should be prepended.
    """
    # Outbound emails always require absolute links; browser console nav stays root-relative.
    if context == "email":
        return True
    if context == "browser":
        return False
    # Ticket/portable contexts follow EDUOSS_LINK_MODE (auto defaults to absolute on campus domains).
    mode = (link_mode if link_mode is not None else os.getenv("EDUOSS_LINK_MODE", "auto")).strip().lower()
    if mode == "absolute":
        return True
    # Honor explicit relative override for reverse-proxy or LAN deployments.
    if mode == "relative":
        return False
    # Keep loopback demos relative under auto mode so LAN browsers never hit https://localhost.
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
    """Resolve an EduOSS service URL across path, subdomain, demo SSO, ticket, and email contexts.

    Args:
        service: Canonical service key or alias (for example ``superset`` or ``governance``).
        raw_path_or_url: Root-relative path or pre-resolved absolute URL.
        context: Link context (``browser``, ``ticket``, or ``email``).
        link_mode: Optional override for ``EDUOSS_LINK_MODE`` (``auto``, ``absolute``, ``relative``).
        fallback_origin: Optional explicit origin for standalone local/test servers.
        subdomain_mode: Optional override for ``EDUOSS_PORTAL_MODE == "subdomains"``.
        domain: Optional override for ``EDUOSS_DOMAIN``.
        use_demo_sso: Optional override controlling demo ``/sso/*`` bridge rewrites.

    Returns:
        Resolved browser, ticket, or email URL string.
    """
    # Return empty, relative non-root, or already-absolute URLs untouched.
    candidate = (raw_path_or_url or "").strip()
    if not candidate or candidate.startswith(("http://", "https://")) or not candidate.startswith("/"):
        return candidate

    # Resolve canonical spec and check whether wildcard subdomain routing is active.
    spec = _resolve_canonical_spec(service)
    # Honor explicit override or EDUOSS_PORTAL_MODE=subdomains.
    sub_on = (
        os.getenv("EDUOSS_PORTAL_MODE", "path").strip().lower() == "subdomains"
        if subdomain_mode is None
        else subdomain_mode
    )
    # Read target campus hostname (defaults to localhost in demo mode).
    base_domain = (domain if domain is not None else os.getenv("EDUOSS_DOMAIN", "localhost")).strip()
    if sub_on and spec and base_domain not in {"", "localhost", "127.0.0.1"}:
        # Strip path prefix only for upstreams mounted at subdomain root in Caddyfile.subdomains.
        if spec.strip_prefix_on_subdomain and spec.path_prefix and candidate.startswith(spec.path_prefix):
            suffix = candidate[len(spec.path_prefix) :]
        else:
            suffix = candidate
        # Guarantee a leading slash before building the cross-subdomain HTTPS URL.
        if not suffix.startswith("/"):
            suffix = f"/{suffix}"
        return f"https://{spec.subdomain}.{base_domain}{suffix}"

    # Evaluate demo SSO eligibility (strictly disabled under standup/production profiles).
    active_env = os.getenv("EDUOSS_ENV", "demo").strip().lower() or "demo"
    sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else "demo").strip().lower()
    demo_sso_on = (active_env == "demo" and sec_prof != "standup") if use_demo_sso is None else use_demo_sso
    bridge = spec.demo_sso_bridge if spec else ""
    # Compute optional root origin for standalone loopback ports or absolute ticket/email links.
    origin = fallback_origin.rstrip("/")
    is_standalone_loopback_port = origin.startswith(("http://127.0.0.1:", "http://localhost:"))
    want_abs = _want_absolute(context, base_domain, link_mode)
    root = _root_origin(origin) if origin else (f"https://{base_domain or 'localhost'}" if want_abs else "")

    # Preserve already-bridged /sso/* paths without double wrapping.
    if candidate.startswith("/sso/"):
        return f"{root}{candidate}" if root else candidate

    # Route demo clicks through the auto-login bridge when enabled and not on standalone loopback.
    if demo_sso_on and bridge and not is_standalone_loopback_port:
        if bridge == "/sso/frappe" and candidate.rstrip("/") == "/helpdesk":
            bridged = bridge
        # Preserve Frappe deep-link target via `?rd=` when bridging to a ticket or board.
        elif bridge == "/sso/frappe":
            bridged = f"{bridge}?rd={candidate}"
        else:
            bridged = bridge
        return f"{root}{bridged}" if root else bridged

    # Prepend explicit fallback origin while avoiding duplicated service prefixes.
    if origin:
        prefix = spec.path_prefix if spec else ""
        if prefix and origin.endswith(prefix) and candidate.startswith(prefix):
            return f"{origin}{candidate[len(prefix):]}"
        # No overlapping prefix; join fallback origin and candidate path directly.
        return f"{origin}{candidate}"
    # Prepend campus HTTPS origin for absolute ticket/email contexts; otherwise keep root-relative.
    if want_abs and root:
        return f"{root}{candidate}"
    return candidate
