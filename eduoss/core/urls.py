"""Single source of truth for EduOSS service URL resolution.

Resolves console, ticket, and email links consistently across Caddy path mode,
wildcard subdomain mode, demo SSO bridges, and configurable campus link modes.
"""

from __future__ import annotations

import json
import os
import platform
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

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
    env: Mapping[str, str] | None = None,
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


def resolve_ollama_endpoint_parts(
    *,
    env: Mapping[str, str] | None = None,
    prefer_ide_override: bool = False,
) -> tuple[str, str, int, bool]:
    """Parse active Ollama URL into ``(protocol, hostname, port, use_tls)``.

    Args:
        env: Optional environment mapping overriding ``os.environ``.
        prefer_ide_override: Whether ``EDUOSS_IDE_OLLAMA_HOST`` takes precedence.

    Returns:
        Tuple ``(protocol, hostname, port, use_tls)``.
    """
    # Check optional IDE coder pool override before falling back to shared OLLAMA_HOST.
    src = os.environ if env is None else env
    ide_override = str(src.get("EDUOSS_IDE_OLLAMA_HOST") or "").strip() if prefer_ide_override else ""
    raw = ide_override or resolve_internal_service_url("ollama", env=src)
    candidate = raw if "://" in raw else f"http://{raw}"
    # Parse scheme, host, and port while normalizing wildcard 0.0.0.0 bind addresses.
    parsed = urlsplit(candidate)
    protocol = "https" if parsed.scheme.lower() == "https" else "http"
    hostname = (parsed.hostname or "127.0.0.1").strip() or "127.0.0.1"
    # Replace wildcard listen address with loopback and default port by scheme.
    if hostname == "0.0.0.0":
        hostname = "127.0.0.1"
    port = parsed.port if parsed.port is not None else (443 if protocol == "https" else 11434)
    return protocol, hostname, int(port), protocol == "https"


def select_installed_ollama_model(
    requested_model: str,
    raw_models: Sequence[Mapping[str, object]],
    *,
    prefer_mlx: bool | None = None,
    include_embedding: bool = False,
) -> str:
    """Select the best matching installed Ollama tag for ``requested_model`` from ``/api/tags`` metadata.

    Args:
        requested_model: Requested model tag (for example ``gemma4:26b``).
        raw_models: Sequence of model descriptor mappings returned by Ollama ``/api/tags``.
        prefer_mlx: Optional override controlling Apple Silicon MLX tag preference.
        include_embedding: Whether to match embedding-only tags instead of excluding them.

    Returns:
        Best matching installed model tag, or ``requested_model`` when unmatched.
    """
    # Filter candidate list to chat/code models unless explicitly resolving an embedding model.
    filtered = [
        m
        for m in raw_models
        if m.get("name") and (include_embedding or "embedding" not in str(m["name"]).lower())
    ]
    # Return requested_model unchanged when no candidate tags remain after filtering.
    installed = [str(m["name"]) for m in filtered]
    if not installed:
        return requested_model

    # Prefer MLX/NVFP4 tags on Apple Silicon when canonical gemma4:26b is requested.
    use_mlx = (
        (platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"})
        if prefer_mlx is None
        else prefer_mlx
    )
    # Match native MLX / NVFP4 variants first on Apple Silicon hosts.
    if not include_embedding and use_mlx and requested_model == "gemma4:26b":
        # Check MLX before NVFP4 for Apple Silicon unified memory bandwidth.
        for mlx_tag in ("gemma4:26b-mlx", "gemma4:26b-nvfp4"):
            if mlx_tag in installed:
                return mlx_tag

    # Return exact installed tag match immediately when present.
    if requested_model in installed:
        return requested_model

    # Select preferred local embedding family when include_embedding is enabled.
    if include_embedding:
        embed_models = [n for n in installed if any(k in n.lower() for k in ("embed", "bge", "minilm"))]
        # Check preferred embedding families in deterministic priority order.
        for pref in ("embeddinggemma", "nomic-embed", "mxbai-embed", "bge"):
            match = next((c for c in embed_models if pref in c.lower()), None)
            if match:
                return match
        # Fall back to first discovered embedding tag or requested_model if none exist.
        return embed_models[0] if embed_models else requested_model

    def _fit_rank(m: Mapping[str, object]) -> tuple[int, int]:
        """Rank candidate tags by avoiding oversized q8/fp16 weights first, then byte size.

        Args:
            m: Raw model descriptor dictionary from Ollama ``/api/tags``.

        Returns:
            Sort key tuple ``(is_heavy_flag, size_bytes)``.
        """
        name = str(m.get("name", "")).lower()
        size_bytes = int(str(m.get("size", 0) or 0))
        # Flag heavy 8-bit/16-bit quantizations or >22GB blobs so compact tags win.
        is_heavy = 1 if ("q8" in name or "bf16" in name or "fp16" in name or size_bytes > 22_000_000_000) else 0
        return (is_heavy, size_bytes)

    # Try compact prefix matches before falling back to heavier tags of the same prefix.
    prefix = requested_model.split("-", maxsplit=1)[0].lower()
    prefix_matches = [m for m in filtered if str(m.get("name", "")).lower().startswith(prefix)]
    compact_prefix = [m for m in prefix_matches if _fit_rank(m)[0] == 0]
    # Prefer compact prefix quantizations over heavy q8/fp16 tags.
    if compact_prefix:
        compact_prefix.sort(key=_fit_rank)
        return str(compact_prefix[0]["name"])
    # Fall back to heaviest prefix match when no compact quantization is present.
    if prefix_matches:
        prefix_matches.sort(key=_fit_rank)
        return str(prefix_matches[0]["name"])

    # Match 26b-a4b or HuggingFace GGUF gemma-4-26b tags when 26b is requested.
    if "26b" in requested_model.lower():
        moe_26b_matches = [
            m
            for m in filtered
            # Match canonical Ollama MoE tag or HuggingFace GGUF model naming.
            if ("26b-a4b" in str(m.get("name", "")).lower() or "gemma-4-26b" in str(m.get("name", "")).lower())
        ]
        # Prefer compact 26B quantizations over q8/fp16 when available.
        compact_moe = [m for m in moe_26b_matches if _fit_rank(m)[0] == 0]
        # Return smallest compact 26B MoE variant before falling back to q8/fp16.
        if compact_moe:
            compact_moe.sort(key=_fit_rank)
            return str(compact_moe[0]["name"])
        # Fall back to heaviest 26B MoE match when only large quantizations exist.
        if moe_26b_matches:
            moe_26b_matches.sort(key=_fit_rank)
            return str(moe_26b_matches[0]["name"])

    # Fall back to any installed tag sharing the same base model family prefix.
    base_family = requested_model.split(":", maxsplit=1)[0].lower()
    family_matches = [m for m in filtered if str(m.get("name", "")).lower().startswith(f"{base_family}:")]
    compact_family = [m for m in family_matches if _fit_rank(m)[0] == 0]
    # Prefer compact family tags before falling back to large quantizations.
    if compact_family:
        compact_family.sort(key=_fit_rank)
        return str(compact_family[0]["name"])
    # Return remaining family match or literal requested_model when offline.
    if family_matches:
        family_matches.sort(key=_fit_rank)
        return str(family_matches[0]["name"])
    return requested_model


def resolve_installed_ollama_model(
    requested_model: str,
    base_url: str,
    *,
    prefer_mlx: bool | None = None,
    include_embedding: bool = False,
    timeout: int = 4,
) -> str:
    """Query ``/api/tags`` on ``base_url`` and resolve an installed Ollama model tag cleanly.

    Args:
        requested_model: Requested model tag (for example ``gemma4:26b``).
        base_url: Internal Ollama ``http://`` or ``https://`` base URL.
        prefer_mlx: Optional override controlling Apple Silicon MLX tag preference.
        include_embedding: Whether to match embedding-only tags.
        timeout: HTTP timeout in seconds for the ``/api/tags`` probe.

    Returns:
        Resolved installed model tag, or ``requested_model`` if unreachable.
    """
    # Validate scheme before querying /api/tags via pure-stdlib urlopen.
    clean_base = base_url.strip().rstrip("/")
    if not clean_base.startswith(("http://", "https://")):
        return requested_model
    try:
        with urlopen(f"{clean_base}/api/tags", timeout=timeout) as resp:  # nosec B310
            payload = json.loads(resp.read().decode("utf-8"))
        # Extract model list safely and delegate tag selection.
        raw_models = payload.get("models", []) if isinstance(payload, dict) else []
        if not isinstance(raw_models, list):
            return requested_model
        # Delegate tag selection to shared select_installed_ollama_model ranking helper.
        return select_installed_ollama_model(
            requested_model,
            raw_models,
            # Pass caller MLX/embedding flags straight through to the shared selector.
            prefer_mlx=prefer_mlx,
            include_embedding=include_embedding,
        )
    # Fall back cleanly to requested_model when Ollama is unreachable.
    except (URLError, OSError, ValueError, TypeError):
        return requested_model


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
