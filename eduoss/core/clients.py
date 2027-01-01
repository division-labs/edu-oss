"""Shared HTTP session, DuckDB access, and REST auth clients for EduOSS services."""

from __future__ import annotations

import base64
import contextlib
import os
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from eduoss.contracts.api import MlflowChampionModelRecord, MlflowExperimentSpec
from eduoss.contracts.governance import resolve_classification_tags, resolve_domain_owner
from eduoss.core.env import resolve_duckdb_path, resolve_mlflow_tracking_uri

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
        """Initialize guarded HTTP adapter with default timeouts and optional host allowlist.

        Args:
            default_timeout: Default `(connect, read)` or total timeout applied when omitted.
            allowed_hosts: Optional allowlist of normalized hostnames permitted for egress.
            max_retries: `urllib3.Retry` policy or retry count.
            pool_connections: Number of urllib3 connection pools to cache.
            pool_maxsize: Maximum pooled connections retained per host.
        """
        # Store default request timeout and normalize optional egress host allowlist.
        self._default_timeout = default_timeout
        self._allowed_hosts = (
            frozenset(h.strip().lower() for h in allowed_hosts if h and h.strip())
            # Leave allowlist unrestricted (`None`) when no host collection is supplied.
            if allowed_hosts is not None
            else None
        )
        # Delegate connection pool and retry configuration to base HTTPAdapter.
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
        """Send an HTTP request after enforcing egress allowlist and default timeout bounds.

        Args:
            request: Prepared `requests.PreparedRequest` to transmit.
            stream: Whether to stream the response body.
            timeout: Optional per-call timeout overriding `self._default_timeout`.
            verify: TLS certificate verification boolean or CA bundle path.
            cert: Optional client TLS certificate path or `(cert, key)` tuple.
            proxies: Optional proxy mapping passed through to `HTTPAdapter.send`.

        Returns:
            `requests.Response` returned by the underlying transport adapter.
        """
        # Enforce strict scheme + hostname allowlist before opening outbound sockets.
        if self._allowed_hosts is not None:
            parsed = urlparse(request.url or "")
            scheme = (parsed.scheme or "").strip().lower()
            host = (parsed.hostname or "").strip().lower()
            # Reject disallowed schemes or non-allowlisted destinations immediately.
            if scheme not in _ALLOWED_HTTP_SCHEMES or host not in self._allowed_hosts:
                raise EgressBlockedError(
                    f"Blocked HTTP request to {scheme}://{host!r}; not in configured egress allowlist."
                )
        # Apply default timeout when caller omitted one and normalize proxy mapping.
        effective_timeout = self._default_timeout if timeout is None else timeout
        proxy_dict = dict(proxies) if proxies is not None else None
        # Dispatch guarded request via `HTTPAdapter.send`.
        return super().send(
            request,
            stream=stream,
            # Pass resolved timeout, TLS verification, client cert, and proxy settings.
            timeout=effective_timeout,
            verify=verify,
            cert=cert,
            proxies=proxy_dict,
        )


def resolve_ca_bundle(explicit_verify: bool | str | None = None) -> bool | str:
    """Resolve TLS verification setting honoring explicit overrides and campus PKI CA bundle env vars.

    Args:
        explicit_verify: Optional caller-supplied `verify` boolean or CA bundle path.

    Returns:
        Boolean or CA bundle path passed to `requests.Session.verify`.
    """
    # Honor explicit caller override before inspecting ambient environment variables.
    if explicit_verify is not None:
        return explicit_verify
    # Check standard `REQUESTS_CA_BUNDLE` and `SSL_CERT_FILE` overrides in priority order.
    for env_key in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
        raw = os.getenv(env_key, "").strip()
        if raw:
            return raw
    # Fall back to system CA verification enabled by default.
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
    """Create a pooled `requests.Session` with default timeouts, retries, PKI CA, and egress guard.

    Args:
        retries: Maximum retry attempts on transient connection/5xx errors.
        backoff_factor: Exponential backoff multiplier between retries.
        status_forcelist: HTTP status codes triggering idempotent retries.
        pool_connections: Number of urllib3 connection pools to retain.
        pool_maxsize: Maximum pooled connections per host.
        default_timeout: Default `(connect, read)` or scalar timeout in seconds.
        verify: Optional explicit TLS verification boolean or CA bundle path.
        allowed_hosts: Optional egress-allowlist hostnames enforced by `_GuardedTimeoutHTTPAdapter`.
        headers: Optional default headers attached to the created session.

    Returns:
        Configured `requests.Session` instance.
    """
    # Configure idempotent retry policy for transient gateway/upstream failures.
    session = requests.Session()
    retry = Retry(
        total=retries,
        connect=retries,
        # Retry read errors and 502/503/504 statuses only on safe/idempotent HTTP verbs.
        read=retries,
        backoff_factor=backoff_factor,
        status_forcelist=tuple(status_forcelist),
        # Restrict automatic retries to idempotent methods to avoid duplicate mutations.
        allowed_methods=frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}),
        raise_on_status=False,
    )
    # Build shared timeout/egress-guarded adapter and mount on both HTTP and HTTPS.
    adapter = _GuardedTimeoutHTTPAdapter(
        default_timeout=default_timeout,
        allowed_hosts=allowed_hosts,
        # Forward bounded retry policy and urllib3 connection pool dimensions.
        max_retries=retry,
        pool_connections=pool_connections,
        pool_maxsize=pool_maxsize,
    )
    if hasattr(session, "mount"):
        # Attach adapter to http:// and https:// prefixes and bind CA verification + headers.
        session.mount("http://", adapter)
        session.mount("https://", adapter)
    session.verify = resolve_ca_bundle(verify)
    # Apply optional default session headers when provided.
    if headers:
        session.headers.update(dict(headers))
    return session


_DEFAULT_HTTP_SESSION: requests.Session | None = None


def get_http_session() -> requests.Session:
    """Return a shared pooled `requests.Session` configured with timeouts, retries, and PKI CA bundle.

    Returns:
        Singleton `requests.Session` lazily initialized via `create_http_session()`.
    """
    # Lazily instantiate the process-wide pooled HTTP session once.
    global _DEFAULT_HTTP_SESSION
    if _DEFAULT_HTTP_SESSION is None:
        _DEFAULT_HTTP_SESSION = create_http_session()
    return _DEFAULT_HTTP_SESSION


def resolve_analytics_duckdb_path(
    tier: DuckDbTier = "warehouse",
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve canonical DuckDB file path for `warehouse`, `bi`, or `analyst` tiers.

    Args:
        tier: Target DuckDB storage tier (`warehouse`, `bi`, or `analyst`).
        repo_root: Optional repository root directory overriding parent lookup.
        env: Optional environment mapping overriding `os.environ`.

    Returns:
        Resolved `Path` to the selected DuckDB database file.
    """
    # Resolve environment mapping and fallback repository root directory.
    src = os.environ if env is None else env
    root = Path(__file__).resolve().parents[2] if repo_root is None else repo_root
    if tier == "bi":
        # Honor explicit BI DuckDB path override before falling back to `data/bi/`.
        override = (src.get("EDUOSS_BI_DUCKDB_PATH") or "").strip()
        return Path(override) if override else root / "data" / "bi" / "university_lakehouse_bi.duckdb"
    if tier == "analyst":
        # Honor explicit Analyst DuckDB path override before falling back to `data/analyst/`.
        override = (src.get("EDUOSS_ANALYST_DUCKDB_PATH") or "").strip()
        return Path(override) if override else root / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
    # Fall back to the main warehouse DuckDB path resolution helper.
    override = (src.get("EDUOSS_DUCKDB_PATH") or src.get("DUCKDB_PATH") or "").strip()
    return Path(override) if override else resolve_duckdb_path(root)


def connect_duckdb(
    db_path: Path | str | None = None,
    *,
    tier: DuckDbTier = "warehouse",
    read_only: bool = True,
    memory_limit: str | None = None,
    threads: int | None = None,
    repo_root: Path | None = None,
) -> duckdb.DuckDBPyConnection:
    """Open and return a DuckDB connection defaulting to `read_only=True` (sole `duckdb.connect` site).

    Args:
        db_path: Explicit DuckDB path or `":memory:"`, or `None` to resolve from `tier`.
        tier: Storage tier (`warehouse`, `bi`, or `analyst`) when `db_path` is omitted.
        read_only: Whether to open on-disk databases in read-only mode (default `True`).
        memory_limit: Optional DuckDB memory limit (e.g., `2GB`) validated before applying.
        threads: Optional positive worker thread count override.
        repo_root: Optional repository root directory for tier path resolution.

    Returns:
        Open `duckdb.DuckDBPyConnection` configured with any requested limits.
    """
    import duckdb

    # Handle ephemeral in-memory connections separately from file-backed lakehouse databases.
    is_memory = str(db_path) == ":memory:"
    if is_memory:
        con = duckdb.connect(":memory:")
    else:
        # Resolve on-disk database path and fail fast when a read-only file is missing.
        target = resolve_analytics_duckdb_path(tier, repo_root=repo_root) if db_path is None else Path(db_path)
        if read_only and not target.exists():
            raise FileNotFoundError(f"DuckDB database not found: {target}")
        # Validate optional memory limit and thread count into a DuckDB config dictionary.
        config: dict[str, str | bool | int | float | list[str]] = {}
        if memory_limit:
            # Verify memory limit syntax before passing to DuckDB config.
            clean_limit = memory_limit.strip()
            if not _MEMORY_LIMIT_RE.fullmatch(clean_limit):
                raise ValueError(f"Invalid DuckDB memory_limit specification: {memory_limit!r}")
            config["memory_limit"] = clean_limit
        # Enforce strictly positive thread counts before forwarding to DuckDB.
        if threads is not None:
            if int(threads) <= 0:
                raise ValueError(f"Invalid DuckDB threads specification: {threads!r}")
            config["threads"] = int(threads)
        # Open the file-backed connection with or without explicit runtime config overrides.
        if config:
            con = duckdb.connect(str(target), read_only=read_only, config=config)
        else:
            con = duckdb.connect(str(target), read_only=read_only)
    # Apply validated memory limits via SQL PRAGMA/SET for in-memory connections.
    if is_memory and memory_limit:
        clean_limit = memory_limit.strip()
        # Close the connection cleanly before raising on malformed memory limits.
        if not _MEMORY_LIMIT_RE.fullmatch(clean_limit):
            con.close()
            raise ValueError(f"Invalid DuckDB memory_limit specification: {memory_limit!r}")
        # Apply the validated memory limit on the open `:memory:` connection.
        con.execute(f"SET memory_limit = '{clean_limit}'")
    return con


@contextlib.contextmanager
def open_duckdb(
    db_path: Path | str | None = None,
    *,
    tier: DuckDbTier = "warehouse",
    read_only: bool = True,
    memory_limit: str | None = None,
    threads: int | None = None,
    repo_root: Path | None = None,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a DuckDB connection defaulting to `read_only=True` for single-writer safety.

    Args:
        db_path: Optional explicit DuckDB path overriding tier resolution.
        tier: DuckDB tier (`warehouse`, `bi`, or `analyst`) when `db_path` is omitted.
        read_only: Whether to open DuckDB in read-only mode (default `True`).
        memory_limit: Optional DuckDB memory limit (e.g. `2GB`) validated against regex.
        repo_root: Optional repository root directory.

    Yields:
        Open `duckdb.DuckDBPyConnection` closed automatically on context exit.
    """
    # Delegate connection construction to the canonical DuckDB connector.
    con = connect_duckdb(
        db_path,
        # Forward tier, read-only mode, and resource caps consistently.
        tier=tier,
        read_only=read_only,
        memory_limit=memory_limit,
        # Pass optional thread limit and repo root through cleanly.
        threads=threads,
        repo_root=repo_root,
    )
    try:
        yield con
    finally:
        # Always close DuckDB connection to release file locks cleanly.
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
    """Authenticate to Apache Superset ``/api/v1/security/login`` and return the JWT access token.

    Args:
        base_url: Superset HTTP base URL.
        username: Database auth username.
        password: Database auth password.
        session: Optional ``requests.Session`` to receive session cookies.
        timeout: Request timeout in seconds.
        raise_for_status: When ``True``, raise ``HTTPError`` on non-2xx responses.

    Returns:
        Bearer JWT access token string, or empty string when login fails and ``raise_for_status`` is ``False``.
    """
    # Use caller-supplied session when provided so Superset CSRF cookies stay bound.
    sess = session if session is not None else get_http_session()
    # Submit DB-provider credentials with refresh token enabled.
    resp = sess.post(
        f"{base_url.rstrip('/')}/api/v1/security/login",
        # Include `provider="db"` and `refresh=True` per Superset REST v1 login schema.
        json={
            "username": username,
            "password": password,
            "provider": "db",
            # Request refresh token alongside the short-lived Bearer access token.
            "refresh": True,
        },
        timeout=timeout,
    )
    # Propagate HTTP errors only when caller explicitly opts into strict mode.
    if raise_for_status:
        resp.raise_for_status()
    elif not resp.ok:
        return ""
    # Extract and normalize the JWT access token from the JSON envelope.
    return str(resp.json().get("access_token") or "")


def login_openmetadata(
    base_url: str,
    password: str,
    *,
    emails: Sequence[str] = OPENMETADATA_DEFAULT_ADMIN_EMAILS,
    session: requests.Session | None = None,
    timeout: int = 10,
) -> dict[str, object]:
    """Authenticate to OpenMetadata ``/api/v1/users/login`` across candidate admin emails.

    Args:
        base_url: OpenMetadata API base URL.
        password: Plaintext password (base64-encoded per OpenMetadata login spec).
        emails: Ordered candidate admin email addresses to try.
        session: Optional ``requests.Session`` for connection reuse.
        timeout: Request timeout in seconds.

    Returns:
        Parsed JSON token dictionary containing ``accessToken`` on success, or empty dict on failure.
    """
    # Encode password as ASCII base64 per OpenMetadata v1 basic-login contract.
    sess = session if session is not None else get_http_session()
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    # Deduplicate candidate emails while preserving caller priority order.
    candidates = list(dict.fromkeys(e.strip() for e in emails if e and e.strip()))
    for email in candidates:
        # Attempt OpenMetadata basic-auth login with the base64-encoded password.
        resp = sess.post(
            f"{base_url.rstrip('/')}/api/v1/users/login",
            json={"email": email, "password": pw_b64},
            timeout=timeout,
        )
        # Return immediately on the first candidate email that yields a JWT access token.
        if resp.ok:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("accessToken"):
                return dict(payload)
    # Return empty dict when no candidate admin account authenticated successfully.
    return {}


def resolve_reachable_mlflow_uri(
    tracking_uri: str | None = None,
    *,
    session: requests.Session | None = None,
    timeout: float = 1.5,
    allow_local_store: bool = True,
) -> str | None:
    """Resolve `MLFLOW_TRACKING_URI` and return the reachable tracking URI.

    Args:
        tracking_uri: Optional explicit MLflow tracking URI override.
        session: Optional `requests.Session` for HTTP `/health` probing.
        timeout: HTTP probe timeout in seconds.
        allow_local_store: Whether `sqlite:` and `file:` stores are accepted as reachable.

    Returns:
        Reachable MLflow tracking URI string, or `None` if unreachable.
    """
    # Normalize configured tracking URI and accept local SQLite/file stores when permitted.
    uri = resolve_mlflow_tracking_uri(tracking_uri).rstrip("/")
    if not uri:
        return None
    # Handle SQLite or local file-store URIs directly without HTTP health probing.
    if uri.startswith(("sqlite:", "file:")):
        if not allow_local_store:
            return None
        # Enable MLflow file-store opt-in env flag when probing local `file:` URIs.
        if uri.startswith("file:"):
            os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
        return uri
    # Reject non-HTTP/HTTPS URIs that are not supported remote MLflow tracking endpoints.
    if not uri.startswith(("http://", "https://")):
        return None

    # Probe both direct root and `/mlflow` subpath variants against `/health`.
    candidates = [uri] if uri.endswith("/mlflow") else [uri, f"{uri}/mlflow"]
    sess = create_http_session(retries=0, default_timeout=(timeout, timeout)) if session is None else session
    try:
        # Return first candidate URI whose `/health` endpoint answers HTTP 2xx.
        for cand in candidates:
            try:
                resp = sess.get(f"{cand}/health", timeout=timeout)
                # Return candidate URI immediately upon HTTP 2xx health confirmation.
                if 200 <= resp.status_code < 300:
                    return cand
            # Continue probing remaining candidate URLs on transient HTTP errors.
            except requests.RequestException:
                continue
        return None
    finally:
        # Close internally created HTTP session without disturbing caller-supplied sessions.
        if session is None:
            sess.close()


def probe_mlflow_health(
    tracking_uri: str,
    *,
    session: requests.Session | None = None,
    timeout: float = 1.5,
) -> bool:
    """Return True when an MLflow tracking URI is reachable (strict 2xx `/health`, or local store).

    Args:
        tracking_uri: MLflow tracking URI to probe.
        session: Optional `requests.Session` for connection reuse.
        timeout: Probe timeout in seconds.

    Returns:
        True when `resolve_reachable_mlflow_uri` returns a reachable URI.
    """
    return resolve_reachable_mlflow_uri(tracking_uri, session=session, timeout=timeout) is not None


def _extract_mlflow_kv_list(items: object) -> dict[str, str]:
    """Normalize MLflow REST `{key, value}` tag/param list entries into a flat dictionary.

    Args:
        items: Raw JSON value expected to be a list of `{key, value}` mappings.

    Returns:
        Flat string-keyed dictionary mapping each tag/param key to its string value.
    """
    # Return empty map if MLflow omitted or returned a non-list metadata field.
    out: dict[str, str] = {}
    if not isinstance(items, list):
        return out
    # Collect every dict entry containing a non-null `key` field.
    for entry in items:
        if isinstance(entry, dict) and entry.get("key") is not None:
            out[str(entry["key"])] = str(entry.get("value", ""))
    return out


def discover_mlflow_champion_models_rest(
    tracking_uri: str,
    *,
    mlflow_public_url: str,
    session: requests.Session | None = None,
    timeout: float = 5.0,
) -> list[MlflowChampionModelRecord]:
    """Discover `@champion` MLflow 3.x models via REST API without requiring the `mlflow` SDK.

    Args:
        tracking_uri: Reachable HTTP/HTTPS MLflow tracking URI.
        mlflow_public_url: Public UI base URL used to construct model detail `source_url` links.
        session: Optional `requests.Session` for connection reuse.
        timeout: Per-request HTTP timeout in seconds.

    Returns:
        List of `MlflowChampionModelRecord` summaries for registered `@champion` models.
    """
    # Skip discovery immediately when tracking URI is non-HTTP or unhealthy.
    uri = tracking_uri.strip().rstrip("/")
    if not uri.startswith(("http://", "https://")):
        return []
    sess = create_http_session(retries=1, default_timeout=(2.0, timeout)) if session is None else session
    try:
        # Confirm `/health` before enumerating registered models via REST search.
        if not probe_mlflow_health(uri, session=sess, timeout=min(timeout, 2.0)):
            return []
        # Fetch registered models from MLflow REST search endpoint.
        search_resp = sess.get(f"{uri}/api/2.0/mlflow/registered-models/search", timeout=timeout)
        if not search_resp.ok:
            return []
        # Extract `registered_models` list from MLflow search JSON envelope.
        payload = search_resp.json()
        raw_models = payload.get("registered_models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            return []

        # Resolve `@champion` alias, backing run metrics/tags, and governance tags per model.
        discovered: list[MlflowChampionModelRecord] = []
        for rm in raw_models:
            # Validate registered model entry and skip blank names.
            if not isinstance(rm, dict):
                continue
            # Extract non-empty registered model name before querying `@champion` alias.
            model_name = str(rm.get("name") or "").strip()
            if not model_name:
                continue
            # Query MLflow `@champion` alias metadata for the current registered model.
            alias_resp = sess.get(
                f"{uri}/api/2.0/mlflow/registered-models/alias",
                # Request the `champion` model version alias via query params.
                params={"name": model_name, "alias": "champion"},
                timeout=timeout,
            )
            if not alias_resp.ok:
                continue
            # Validate `model_version` mapping returned by the alias endpoint.
            alias_body = alias_resp.json()
            ver = alias_body.get("model_version") if isinstance(alias_body, dict) else None
            if not isinstance(ver, dict):
                continue

            # Fetch backing MLflow run metrics, tags, and parameters when `run_id` is present.
            run_metrics: dict[str, float] = {}
            run_tags: dict[str, str] = {}
            run_params: dict[str, str] = {}
            # Extract run ID from model version metadata before fetching run metrics.
            run_id = str(ver.get("run_id") or "").strip()
            if run_id:
                # Retrieve run payload from MLflow REST `runs/get` endpoint.
                run_resp = sess.get(
                    f"{uri}/api/2.0/mlflow/runs/get",
                    params={"run_id": run_id},
                    timeout=timeout,
                )
                # Parse nested `run.data` metrics, tags, and parameters when available.
                if run_resp.ok:
                    # Safely navigate `run.data` dictionary in MLflow JSON response.
                    run_body = run_resp.json()
                    run_data = (
                        run_body.get("run", {}).get("data", {})
                        # Guard against missing or non-dict `run` sub-objects.
                        if isinstance(run_body, dict) and isinstance(run_body.get("run"), dict)
                        else {}
                    )
                    if isinstance(run_data, dict):
                        # Collect numeric run metrics (AUC, PSI, demographic parity diff).
                        for m in run_data.get("metrics") or []:
                            if isinstance(m, dict) and m.get("key") is not None:
                                # Record numeric metric values while ignoring non-numeric entries.
                                raw_val = m.get("value")
                                if isinstance(raw_val, (int, float)):
                                    run_metrics[str(m["key"])] = float(raw_val)
                        # Normalize run-level tags and params into string dictionaries.
                        run_tags = _extract_mlflow_kv_list(run_data.get("tags"))
                        run_params = _extract_mlflow_kv_list(run_data.get("params"))

            # Merge model-version tags over run tags and parse comma-delimited lineage tables.
            ver_tags = _extract_mlflow_kv_list(ver.get("tags"))
            merged_tags = {**run_tags, **ver_tags}
            raw_inputs = merged_tags.get("input_tables", "")
            # Split comma-delimited lineage source tables cleanly.
            input_tables = tuple(t.strip() for t in raw_inputs.split(",") if t.strip())
            # Resolve output table, Fairlearn status, and governance classification tags.
            output_table = merged_tags.get("output_table", "").strip()
            dp_diff = run_metrics.get("demographic_parity_diff")
            raw_fl = merged_tags.get("fairlearn_status", "").strip().upper()
            # Prefer explicit Fairlearn status tag before falling back to parity diff threshold.
            if raw_fl == "PASS":
                fairlearn_status: Literal["PASS", "ALERT", "UNAUDITED"] = "PASS"
            # Derive Fairlearn PASS/ALERT/UNAUDITED status from explicit tag or parity diff.
            elif raw_fl == "ALERT":
                fairlearn_status = "ALERT"
            # Fall back to demographic parity threshold (<= 0.15) when status tag is absent.
            elif dp_diff is not None:
                fairlearn_status = "ALERT" if dp_diff > 0.15 else "PASS"
            else:
                fairlearn_status = "UNAUDITED"
            # Resolve canonical sensitivity and FERPA tier tags for the model's output table.
            sens_tag, ferpa_tag = resolve_classification_tags(
                output_table,
                explicit_sensitivity=merged_tags.get("sensitivity_level", ""),
                explicit_ferpa=merged_tags.get("ferpa_tier", ""),
            )
            # Append typed `@champion` record with metrics, lineage, and OpenMetadata tags.
            discovered.append(
                MlflowChampionModelRecord(
                    name=model_name,
                    version=str(ver.get("version") or "1"),
                    # Include source run ID, algorithm label, and prediction target metadata.
                    run_id=run_id,
                    algorithm=merged_tags.get("algorithm") or run_params.get("algorithm") or "XGBoost",
                    target=merged_tags.get("target") or "risk_score",
                    description=str(ver.get("description") or rm.get("description") or "").strip(),
                    # Attach lineage inputs/outputs and resolved domain steward owner.
                    input_tables=input_tables,
                    output_table=output_table,
                    domain_owner=resolve_domain_owner(
                        output_table,
                        # Prefer explicit model tag owner before falling back to table/env defaults.
                        explicit_owner=merged_tags.get("domain_owner", ""),
                        env_var="EDUOSS_ML_DOMAIN_OWNER",
                    ),
                    # Attach sensitivity/FERPA classifications and fairness/drift telemetry.
                    sensitivity_level=sens_tag,
                    ferpa_tier=ferpa_tag,
                    fairlearn_status=fairlearn_status,
                    demographic_parity_diff=dp_diff,
                    # Include drift PSI, validation ROC-AUC, UI link, and S3 artifact URI.
                    max_psi=run_metrics.get("max_psi"),
                    roc_auc=run_metrics.get("roc_auc"),
                    source_url=f"{mlflow_public_url.rstrip('/')}/#/models/{model_name}",
                    storage=str(ver.get("source") or f"s3://lakehouse-ml-models/{model_name}/"),
                )
            )
        # Return all discovered `@champion` model records.
        return discovered
    except (requests.RequestException, ValueError):
        return []
    finally:
        # Close internally created HTTP session without disturbing caller-supplied sessions.
        if session is None:
            sess.close()


def ensure_mlflow_experiment(
    experiment: str | MlflowExperimentSpec,
    *,
    tracking_uri: str | None = None,
    description: str = "",
    tags: Mapping[str, str] | None = None,
) -> Any:
    """Create or activate an MLflow experiment using a validated `MlflowExperimentSpec`.

    Args:
        experiment: Experiment name string or validated `MlflowExperimentSpec` instance.
        tracking_uri: Optional MLflow tracking URI override.
        description: Experiment note stored when `experiment` is passed as a plain string.
        tags: Optional tag mapping applied when `experiment` is passed as a plain string.

    Returns:
        Active MLflow `Experiment` object returned by `mlflow.set_experiment`.
    """
    import mlflow
    from mlflow.tracking import MlflowClient

    # Normalize string inputs into a validated `MlflowExperimentSpec` instance.
    if isinstance(experiment, MlflowExperimentSpec):
        spec = experiment
    else:
        raw_tags = dict(tags or {})
        # Map well-known governance keys onto dedicated `MlflowExperimentSpec` fields.
        spec = MlflowExperimentSpec(
            name=experiment,
            description=description,
            sensitivity_level=raw_tags.get("sensitivity_level", ""),
            # Carry FERPA tier, ML family, domain owner, and any extra custom tags.
            ferpa_tier=raw_tags.get("ferpa_tier", ""),
            ml_family=raw_tags.get("ml_family", ""),
            domain_owner=raw_tags.get("domain_owner", ""),
            extra_tags=raw_tags,
        )

    # Bind resolved tracking URI and create/activate the named MLflow experiment.
    uri = resolve_mlflow_tracking_uri(tracking_uri) or mlflow.get_tracking_uri()
    if uri and mlflow.get_tracking_uri() != uri:
        mlflow.set_tracking_uri(uri)
    exp = mlflow.set_experiment(spec.name)
    # Apply description note and governance classification tags via `MlflowClient`.
    client = MlflowClient(tracking_uri=uri or None)
    if spec.description:
        client.set_experiment_tag(exp.experiment_id, "mlflow.note.content", spec.description)
    # Apply normalized classification and custom experiment tags.
    for k, v in spec.to_experiment_tags().items():
        client.set_experiment_tag(exp.experiment_id, str(k), str(v))
    return exp
