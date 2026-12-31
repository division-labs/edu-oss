"""Shared HTTP session, DuckDB access, and REST auth clients for EduOSS services."""

from __future__ import annotations

import base64
import contextlib
import os
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from scripts.runtime_env import resolve_duckdb_path

if TYPE_CHECKING:
    import duckdb

DuckDbTier = Literal["warehouse", "bi", "analyst"]
HttpTimeout = float | tuple[float, float]
_MEMORY_LIMIT_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:B|KB|MB|GB|TB|KiB|MiB|GiB|TiB|%)$", re.IGNORECASE)
_ALLOWED_HTTP_SCHEMES: frozenset[str] = frozenset({"http", "https"})

OPENMETADATA_DEFAULT_ADMIN_EMAILS: tuple[str, ...] = (
    "admin@open-metadata.org",
    "admin@localhost",
    "admin@eduoss.local",
)


class EgressBlockedError(PermissionError):
    """Raised when an outbound HTTP request targets a host outside the configured egress allowlist."""


class _GuardedTimeoutHTTPAdapter(HTTPAdapter):
    """HTTPAdapter injecting default connect/read timeouts and optional egress-host allowlist checks."""

    def __init__(
        self,
        *,
        default_timeout: HttpTimeout = (5.0, 30.0),
        allowed_hosts: Collection[str] | None = None,
        max_retries: Retry | int = 0,
        pool_connections: int = 10,
        pool_maxsize: int = 20,
    ) -> None:
        self._default_timeout = default_timeout
        self._allowed_hosts = (
            frozenset(h.strip().lower() for h in allowed_hosts if h and h.strip())
            if allowed_hosts is not None
            else None
        )
        super().__init__(
            pool_connections=pool_connections,
            pool_maxsize=pool_maxsize,
            max_retries=max_retries,
        )

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float, float] | tuple[float, None] | None = None,
        verify: bool | str = True,
        cert: str | tuple[str, str] | None = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        if self._allowed_hosts is not None:
            parsed = urlparse(request.url or "")
            scheme = (parsed.scheme or "").strip().lower()
            host = (parsed.hostname or "").strip().lower()
            if scheme not in _ALLOWED_HTTP_SCHEMES or host not in self._allowed_hosts:
                raise EgressBlockedError(
                    f"Blocked HTTP request to {scheme}://{host!r}; not in configured egress allowlist."
                )
        effective_timeout = self._default_timeout if timeout is None else timeout
        proxy_dict = dict(proxies) if proxies is not None else None
        return super().send(
            request,
            stream=stream,
            timeout=effective_timeout,
            verify=verify,
            cert=cert,
            proxies=proxy_dict,
        )


def resolve_ca_bundle(explicit_verify: bool | str | None = None) -> bool | str:
    """Resolve TLS verification setting honoring explicit overrides and campus PKI CA bundle env vars."""
    if explicit_verify is not None:
        return explicit_verify
    for env_key in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
        raw = os.getenv(env_key, "").strip()
        if raw:
            return raw
    return True


def create_http_session(
    *,
    retries: int = 2,
    backoff_factor: float = 0.3,
    status_forcelist: Sequence[int] = (502, 503, 504),
    pool_connections: int = 10,
    pool_maxsize: int = 20,
    default_timeout: HttpTimeout = (5.0, 30.0),
    verify: bool | str | None = None,
    allowed_hosts: Collection[str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> requests.Session:
    """Create a pooled `requests.Session` with default timeouts, bounded retries, PKI CA resolution, and optional egress guard."""
    session = requests.Session()
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        backoff_factor=backoff_factor,
        status_forcelist=tuple(status_forcelist),
        allowed_methods=frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}),
        raise_on_status=False,
    )
    adapter = _GuardedTimeoutHTTPAdapter(
        default_timeout=default_timeout,
        allowed_hosts=allowed_hosts,
        max_retries=retry,
        pool_connections=pool_connections,
        pool_maxsize=pool_maxsize,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.verify = resolve_ca_bundle(verify)
    if headers:
        session.headers.update(dict(headers))
    return session


def resolve_analytics_duckdb_path(
    tier: DuckDbTier = "warehouse",
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the canonical DuckDB file path for `warehouse`, `bi`, or `analyst` across Compose/K8s/local topologies."""
    src = os.environ if env is None else env
    root = Path(__file__).resolve().parents[1] if repo_root is None else repo_root
    if tier == "bi":
        override = (src.get("EDUOSS_BI_DUCKDB_PATH") or "").strip()
        return Path(override) if override else root / "data" / "bi" / "university_lakehouse_bi.duckdb"
    if tier == "analyst":
        override = (src.get("EDUOSS_ANALYST_DUCKDB_PATH") or "").strip()
        return Path(override) if override else root / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
    override = (src.get("EDUOSS_DUCKDB_PATH") or src.get("DUCKDB_PATH") or "").strip()
    return Path(override) if override else resolve_duckdb_path(root)


@contextlib.contextmanager
def open_duckdb(
    db_path: Path | str | None = None,
    *,
    tier: DuckDbTier = "warehouse",
    read_only: bool = True,
    memory_limit: str | None = None,
    repo_root: Path | None = None,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a DuckDB connection defaulting to `read_only=True` to preserve the Dagster single-writer contract."""
    import duckdb

    target = resolve_analytics_duckdb_path(tier, repo_root=repo_root) if db_path is None else Path(db_path)
    if read_only and str(target) != ":memory:" and not target.exists():
        raise FileNotFoundError(f"DuckDB database not found: {target}")
    con = duckdb.connect(str(target), read_only=read_only)
    try:
        if memory_limit:
            clean_limit = memory_limit.strip()
            if not _MEMORY_LIMIT_RE.fullmatch(clean_limit):
                raise ValueError(f"Invalid DuckDB memory_limit specification: {memory_limit!r}")
            con.execute(f"SET memory_limit = '{clean_limit}'")
        yield con
    finally:
        con.close()


def login_superset(
    base_url: str,
    username: str,
    password: str,
    *,
    session: requests.Session | None = None,
    timeout: int = 30,
    raise_for_status: bool = False,
) -> str:
    """Authenticate to Apache Superset `/api/v1/security/login` and return the JWT access token."""
    post = session.post if session is not None else requests.post
    resp = post(
        f"{base_url.rstrip('/')}/api/v1/security/login",
        json={
            "username": username,
            "password": password,
            "provider": "db",
            "refresh": True,
        },
        timeout=timeout,
    )
    if raise_for_status:
        resp.raise_for_status()
    elif not resp.ok:
        return ""
    return str(resp.json().get("access_token") or "")


def login_openmetadata(
    base_url: str,
    password: str,
    *,
    emails: Sequence[str] = OPENMETADATA_DEFAULT_ADMIN_EMAILS,
    session: requests.Session | None = None,
    timeout: int = 10,
) -> dict[str, object]:
    """Authenticate to OpenMetadata `/api/v1/users/login` across candidate admin emails."""
    post = session.post if session is not None else requests.post
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    candidates = list(dict.fromkeys(e.strip() for e in emails if e and e.strip()))
    for email in candidates:
        resp = post(
            f"{base_url.rstrip('/')}/api/v1/users/login",
            json={"email": email, "password": pw_b64},
            timeout=timeout,
        )
        if resp.ok:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("accessToken"):
                return dict(payload)
    return {}
