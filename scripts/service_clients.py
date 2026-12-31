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

from scripts.api_contracts import MlflowChampionModelRecord, MlflowExperimentSpec
from scripts.governance_manifest import resolve_classification_tags, resolve_domain_owner
from scripts.runtime_env import resolve_duckdb_path, resolve_mlflow_tracking_uri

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
    post = session.post if session is not None else requests.post
    # Submit DB-provider credentials with refresh token enabled.
    resp = post(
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
    post = session.post if session is not None else requests.post
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    # Deduplicate candidate emails while preserving caller priority order.
    candidates = list(dict.fromkeys(e.strip() for e in emails if e and e.strip()))
    for email in candidates:
        # Attempt OpenMetadata basic-auth login with the base64-encoded password.
        resp = post(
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
    """Resolve `MLFLOW_TRACKING_URI` and return the reachable tracking URI (supporting local stores and `/mlflow` prefix)."""
    uri = resolve_mlflow_tracking_uri(tracking_uri).rstrip("/")
    if not uri:
        return None
    if uri.startswith(("sqlite:", "file:")):
        if not allow_local_store:
            return None
        if uri.startswith("file:"):
            os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
        return uri
    if not uri.startswith(("http://", "https://")):
        return None

    candidates = [uri] if uri.endswith("/mlflow") else [uri, f"{uri}/mlflow"]
    sess = create_http_session(retries=0, default_timeout=(timeout, timeout)) if session is None else session
    try:
        for cand in candidates:
            try:
                resp = sess.get(f"{cand}/health", timeout=timeout)
                if 200 <= resp.status_code < 300:
                    return cand
            except requests.RequestException:
                continue
        return None
    finally:
        if session is None:
            sess.close()


def probe_mlflow_health(
    tracking_uri: str,
    *,
    session: requests.Session | None = None,
    timeout: float = 1.5,
) -> bool:
    """Return True when an MLflow tracking URI is reachable (strict 2xx `/health`, or local store)."""
    return resolve_reachable_mlflow_uri(tracking_uri, session=session, timeout=timeout) is not None


def _extract_mlflow_kv_list(items: object) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(items, list):
        return out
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
    """Discover `@champion` MLflow 3.x models via REST API without requiring the `mlflow` Python SDK."""
    uri = tracking_uri.strip().rstrip("/")
    if not uri.startswith(("http://", "https://")):
        return []
    sess = create_http_session(retries=1, default_timeout=(2.0, timeout)) if session is None else session
    try:
        if not probe_mlflow_health(uri, session=sess, timeout=min(timeout, 2.0)):
            return []
        search_resp = sess.get(f"{uri}/api/2.0/mlflow/registered-models/search", timeout=timeout)
        if not search_resp.ok:
            return []
        payload = search_resp.json()
        raw_models = payload.get("registered_models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            return []

        discovered: list[MlflowChampionModelRecord] = []
        for rm in raw_models:
            if not isinstance(rm, dict):
                continue
            model_name = str(rm.get("name") or "").strip()
            if not model_name:
                continue
            alias_resp = sess.get(
                f"{uri}/api/2.0/mlflow/registered-models/alias",
                params={"name": model_name, "alias": "champion"},
                timeout=timeout,
            )
            if not alias_resp.ok:
                continue
            alias_body = alias_resp.json()
            ver = alias_body.get("model_version") if isinstance(alias_body, dict) else None
            if not isinstance(ver, dict):
                continue

            run_metrics: dict[str, float] = {}
            run_tags: dict[str, str] = {}
            run_params: dict[str, str] = {}
            run_id = str(ver.get("run_id") or "").strip()
            if run_id:
                run_resp = sess.get(
                    f"{uri}/api/2.0/mlflow/runs/get",
                    params={"run_id": run_id},
                    timeout=timeout,
                )
                if run_resp.ok:
                    run_body = run_resp.json()
                    run_data = (
                        run_body.get("run", {}).get("data", {})
                        if isinstance(run_body, dict) and isinstance(run_body.get("run"), dict)
                        else {}
                    )
                    if isinstance(run_data, dict):
                        for m in run_data.get("metrics") or []:
                            if isinstance(m, dict) and m.get("key") is not None:
                                raw_val = m.get("value")
                                if isinstance(raw_val, (int, float)):
                                    run_metrics[str(m["key"])] = float(raw_val)
                        run_tags = _extract_mlflow_kv_list(run_data.get("tags"))
                        run_params = _extract_mlflow_kv_list(run_data.get("params"))

            ver_tags = _extract_mlflow_kv_list(ver.get("tags"))
            merged_tags = {**run_tags, **ver_tags}
            raw_inputs = merged_tags.get("input_tables", "")
            input_tables = tuple(t.strip() for t in raw_inputs.split(",") if t.strip())
            output_table = merged_tags.get("output_table", "").strip()
            dp_diff = run_metrics.get("demographic_parity_diff")
            raw_fl = merged_tags.get("fairlearn_status", "").strip().upper()
            if raw_fl == "PASS":
                fairlearn_status: Literal["PASS", "ALERT", "UNAUDITED"] = "PASS"
            elif raw_fl == "ALERT":
                fairlearn_status = "ALERT"
            elif dp_diff is not None:
                fairlearn_status = "ALERT" if dp_diff > 0.15 else "PASS"
            else:
                fairlearn_status = "UNAUDITED"
            sens_tag, ferpa_tag = resolve_classification_tags(
                output_table,
                explicit_sensitivity=merged_tags.get("sensitivity_level", ""),
                explicit_ferpa=merged_tags.get("ferpa_tier", ""),
            )
            discovered.append(
                MlflowChampionModelRecord(
                    name=model_name,
                    version=str(ver.get("version") or "1"),
                    run_id=run_id,
                    algorithm=merged_tags.get("algorithm") or run_params.get("algorithm") or "XGBoost",
                    target=merged_tags.get("target") or "risk_score",
                    description=str(ver.get("description") or rm.get("description") or "").strip(),
                    input_tables=input_tables,
                    output_table=output_table,
                    domain_owner=resolve_domain_owner(
                        output_table,
                        explicit_owner=merged_tags.get("domain_owner", ""),
                        env_var="EDUOSS_ML_DOMAIN_OWNER",
                    ),
                    sensitivity_level=sens_tag,
                    ferpa_tier=ferpa_tag,
                    fairlearn_status=fairlearn_status,
                    demographic_parity_diff=dp_diff,
                    max_psi=run_metrics.get("max_psi"),
                    roc_auc=run_metrics.get("roc_auc"),
                    source_url=f"{mlflow_public_url.rstrip('/')}/#/models/{model_name}",
                    storage=str(ver.get("source") or f"s3://lakehouse-ml-models/{model_name}/"),
                )
            )
        return discovered
    except (requests.RequestException, ValueError):
        return []
    finally:
        if session is None:
            sess.close()


def ensure_mlflow_experiment(
    experiment: str | MlflowExperimentSpec,
    *,
    tracking_uri: str | None = None,
    description: str = "",
    tags: Mapping[str, str] | None = None,
) -> Any:
    """Create or activate an MLflow experiment using a validated `MlflowExperimentSpec` and unified URI."""
    import mlflow
    from mlflow.tracking import MlflowClient

    if isinstance(experiment, MlflowExperimentSpec):
        spec = experiment
    else:
        raw_tags = dict(tags or {})
        spec = MlflowExperimentSpec(
            name=experiment,
            description=description,
            sensitivity_level=raw_tags.get("sensitivity_level", ""),
            ferpa_tier=raw_tags.get("ferpa_tier", ""),
            ml_family=raw_tags.get("ml_family", ""),
            domain_owner=raw_tags.get("domain_owner", ""),
            extra_tags=raw_tags,
        )

    uri = resolve_mlflow_tracking_uri(tracking_uri) or mlflow.get_tracking_uri()
    if uri and mlflow.get_tracking_uri() != uri:
        mlflow.set_tracking_uri(uri)
    exp = mlflow.set_experiment(spec.name)
    client = MlflowClient(tracking_uri=uri or None)
    if spec.description:
        client.set_experiment_tag(exp.experiment_id, "mlflow.note.content", spec.description)
    for k, v in spec.to_experiment_tags().items():
        client.set_experiment_tag(exp.experiment_id, str(k), str(v))
    return exp
