"""SOURCE_MODE=synthetic|campus ingestion router and ODS-to-Lakehouse sync (Issue #8 / M0.2.3-01).

Routes Dagster Bronze ingestion between the deterministic synthetic reference stack
(`SOURCE_MODE=synthetic`, preserving CI and quickstart behavior) and pluggable real-campus
ERP/API/SFTP extractors (`SOURCE_MODE=campus`, supporting `SOURCE_ERP`, `INGESTION_TARGET`,
and progressive `INGESTION_TIER=1|2|3`), and builds matching dbt Core `--vars` bindings.

References:
  - ROADMAP.md (M0.2.3-01): Two-layer Anti-Corruption Layer & configurable ODS mirror
  - 07-executive-strategy-and-tco/Org-Chart-and-Central-IT-RACI.md: Joint Custody for postgres_ods
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import quote_plus

import dlt
import duckdb
import psycopg2
from dlt.common.schema.typing import TSchemaContractDict, TSchemaEvolutionMode
from dlt.destinations.impl.duckdb.configuration import DuckDbCredentials
from psycopg2 import sql
from pydantic import BaseModel, Field, model_validator

REPO_ROOT = Path(__file__).resolve().parents[3]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from structured_log import get_logger, log_event

ELT_RECOVERY_AUDIT_PATH = REPO_ROOT / "data" / "audit" / "elt_recovery_audit.jsonl"
_RECOVERY_LOGGER = get_logger("eduoss.elt.recovery")


def reconcile_pending_dlt_packages(
    pipeline: Any,
    *,
    write_disposition: Literal["replace", "merge", "append"] = "replace",
    audit_path: Path = ELT_RECOVERY_AUDIT_PATH,
) -> dict[str, object] | None:
    """Audit and reconcile orphaned pending dlt load packages after an interrupted/OOM run.

    Full-snapshot ``replace`` pipelines record an immutable audit entry in
    ``data/audit/elt_recovery_audit.jsonl`` before dropping stale partial packages.
    Incremental ``merge`` / ``append`` pipelines fail loudly (unless explicitly overridden
    via ``EDUOSS_DLT_DROP_PENDING_INCREMENTAL=true``) so no watermarked delta is silently lost.

    Args:
        pipeline: Active ``dlt.Pipeline`` instance to inspect for pending load packages.
        write_disposition: Pipeline write disposition (``"replace"``, ``"merge"``, or ``"append"``).
        audit_path: JSONL file path where ELT recovery audit entries are appended.

    Returns:
        Audit record dictionary if orphaned packages were dropped, or ``None`` if none existed.

    Raises:
        RuntimeError: When pending incremental packages exist and override is disabled.
    """
    # Inspect dlt staging directories for any extracted or normalized pending packages.
    has_pending = bool(getattr(pipeline, "has_pending_data", False))
    extracted = list(pipeline.list_extracted_load_packages()) if hasattr(pipeline, "list_extracted_load_packages") else []
    normalized = list(pipeline.list_normalized_load_packages()) if hasattr(pipeline, "list_normalized_load_packages") else []
    # Return early when no pending staging artifacts exist from a prior crash.
    if not has_pending and not extracted and not normalized:
        return None

    # Resolve pipeline identity and check whether operator override permits dropping incremental deltas.
    pipeline_name = str(getattr(pipeline, "pipeline_name", "unknown"))
    dataset_name = str(getattr(pipeline, "dataset_name", "unknown"))
    allow_inc_drop = os.getenv("EDUOSS_DLT_DROP_PENDING_INCREMENTAL", "false").strip().lower() in {"1", "true", "yes"}
    should_drop = write_disposition == "replace" or allow_inc_drop
    # Classify the reconciliation decision for immutable audit logging.
    action = (
        "dropped_orphaned_replace_packages"
        if write_disposition == "replace"
        else ("dropped_orphaned_incremental_override" if allow_inc_drop else "blocked_pending_incremental_packages")
    )
    # Build an immutable JSONL audit record capturing load IDs and disposition policy.
    record: dict[str, object] = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "pipeline_name": pipeline_name,
        "dataset_name": dataset_name,
        # Capture write disposition, orphaned package IDs, and remediation action.
        "write_disposition": write_disposition,
        "extracted_load_ids": [str(x) for x in extracted],
        "normalized_load_ids": [str(x) for x in normalized],
        "action": action,
    }
    try:
        # Persist recovery audit record before mutating dlt pending state.
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
    except OSError as exc:
        # Warn without aborting recovery when the local audit log is read-only.
        _RECOVERY_LOGGER.warning("Unable to write ELT recovery audit record to %s: %s", audit_path, exc)

    # Emit structured warning telemetry so operators and Dagster runs see the recovery event.
    log_event(
        _RECOVERY_LOGGER,
        logging.WARNING,
        "Orphaned pending dlt load package(s) detected",
        # Include pipeline metadata and package counts in structured log fields.
        pipeline=pipeline_name,
        write_disposition=write_disposition,
        extracted_count=len(extracted),
        normalized_count=len(normalized),
        # Attach policy outcome (`dropped_*` vs `blocked_*`) for alerting rules.
        action=action,
    )
    # Drop orphaned packages when permitted; otherwise halt to protect watermarked deltas.
    if should_drop:
        pipeline.drop_pending_packages()
        return record
    # Fail loudly on incremental pipelines unless operator override was explicitly enabled.
    raise RuntimeError(
        f"Pending incremental dlt load package(s) detected on {pipeline_name} "
        f"(extracted={extracted}, normalized={normalized}). Inspect and replay before overwriting, "
        "or set EDUOSS_DLT_DROP_PENDING_INCREMENTAL=true after operator sign-off."
    )

CONN_LOGGER = get_logger("eduoss.connectors")


def make_duckdb_destination(duckdb_path: Path) -> Any:
    """Create a ``dlt`` DuckDB destination configured with memory and thread limits.

    Args:
        duckdb_path: Local filesystem path to the Server 2 DuckDB lakehouse.

    Returns:
        Configured ``dlt.destinations.duckdb`` instance with ``memory_limit`` and
        ``threads`` injected into DuckDB's ``global_config``.
    """
    # Ensure parent folder exists before DuckDB file creation and parse resource caps.
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    mem_limit = os.getenv("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB").strip() or "1500MB"
    try:
        # Clamp DuckDB thread count to >= 1 even if env overrides are invalid.
        threads = max(1, int(os.getenv("EDUOSS_DUCKDB_THREADS", "2").strip() or "2"))
    except ValueError:
        threads = 2
    # DuckDbCredentials passes `global_config` as DuckDB `SET` pragmas on open so
    # dlt loads respect container RAM caps instead of claiming 80% of host RAM.
    return dlt.destinations.duckdb(
        DuckDbCredentials(
            str(duckdb_path),
            global_config={"memory_limit": mem_limit, "threads": threads},
        )
    )


def get_connector_secret(key: str, default: str = "") -> str:
    """Resolve a campus connector secret via fail-closed ``*_FILE`` or environment variable.

    Args:
        key: Base environment variable or Docker secret key name.
        default: Fallback string returned when neither file nor env var is set.

    Returns:
        Resolved secret string value.
    """
    # Ensure `scripts/` is on `sys.path` when connectors run outside repo root.
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    # Delegate fail-closed `<KEY>_FILE` vs env lookup to shared `runtime_secrets`.
    from runtime_secrets import get_secret

    return get_secret(key, default)


def get_ods_pg_connect_kwargs() -> dict[str, Any]:
    """Return PostgreSQL ODS connection kwargs (honoring ``ODS_POSTGRES_*`` overrides).

    Returns:
        Dictionary of ``psycopg2`` connection arguments (host, port, dbname, user, password, sslmode).
    """
    # Ensure `scripts/` is on `sys.path` to load shared secret and Postgres kwargs helpers.
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs, get_secret

    # Start from local `SIS_POSTGRES_*` connection defaults and overlay `ODS_POSTGRES_*` overrides.
    kwargs: dict[str, Any] = dict(get_pg_connect_kwargs())
    if os.getenv("ODS_POSTGRES_HOST", "").strip():
        kwargs["host"] = os.getenv("ODS_POSTGRES_HOST", "").strip()
    # Apply explicit ODS port override when set.
    if os.getenv("ODS_POSTGRES_PORT", "").strip():
        kwargs["port"] = int(os.getenv("ODS_POSTGRES_PORT", "").strip())
    # Overlay external ODS database name and login role when explicitly configured.
    if os.getenv("ODS_POSTGRES_DB", "").strip():
        kwargs["dbname"] = os.getenv("ODS_POSTGRES_DB", "").strip()
    if os.getenv("ODS_POSTGRES_USER", "").strip():
        kwargs["user"] = os.getenv("ODS_POSTGRES_USER", "").strip()
    # Resolve optional `ODS_POSTGRES_PASSWORD` (supporting `*_FILE` mounted secrets).
    ods_pw = get_secret("ODS_POSTGRES_PASSWORD", "")
    if ods_pw:
        kwargs["password"] = ods_pw
    return kwargs


_get_ods_pg_connect_kwargs = get_ods_pg_connect_kwargs


def resolve_dlt_destination(config: ConnectorConfig) -> Any:
    """Return a configured ``dlt`` Postgres ODS or DuckDB destination matching ``config.ingestion_target``.

    Args:
        config: Active ``ConnectorConfig`` specifying target mode and DuckDB path.

    Returns:
        Configured ``dlt.destinations.postgres`` or ``dlt.destinations.duckdb`` object.
    """
    # Build URL-encoded PostgreSQL DSN when routing Bronze ingestion to the relational ODS.
    if config.ingestion_target == "postgres_ods":
        kw = get_ods_pg_connect_kwargs()
        host = str(kw["host"])
        port = int(kw["port"])
        # Percent-encode user and password safely for RFC 3986 PostgreSQL connection URIs.
        db = str(kw["dbname"])
        user = quote_plus(str(kw["user"]))
        pw = quote_plus(str(kw["password"]))
        # Honor configured TLS sslmode (`prefer`/`require`/`verify-full`) in the dlt destination.
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    # Default lakehouse target lands directly in Server 2 DuckDB.
    return make_duckdb_destination(config.duckdb_path)

SOURCE_MODES = ("synthetic", "campus")
CAMPUS_ERPS = ("banner", "ethos", "peoplesoft", "jenzabar", "csv")
INGESTION_TARGETS = ("lakehouse", "postgres_ods")
INGESTION_TIERS = (1, 2, 3)

SourceMode = Literal["synthetic", "campus"]
SourceErp = Literal["synthetic", "banner", "ethos", "peoplesoft", "jenzabar", "csv"]
IngestionTarget = Literal["lakehouse", "postgres_ods"]
IngestionTier = Literal[1, 2, 3]


class LoggerLike(Protocol):
    """Minimal structured logger interface compatible with Dagster AssetExecutionContext.log."""

    def info(self, msg: object) -> None:
        """Emit an informational log message.

        Args:
            msg: Structured or string log message object.
        """
        ...


@dataclass(frozen=True)
class IngestionRouterResult:
    """Structured outcome emitted by `route_bronze_ingestion`."""

    source_mode: SourceMode
    source_erp: SourceErp
    ingestion_target: IngestionTarget
    ingestion_tier: IngestionTier
    raw_schema: str
    dbt_vars: dict[str, object]
    tables_loaded: tuple[str, ...] = ()
    ods_synced: bool = False
    details: dict[str, object] = field(default_factory=dict)

    def as_asset_value(self) -> str:
        """Encode the active mode, ERP, target, and tier into a Dagster asset string.

        Returns:
            Colon-delimited summary tag stored on the Bronze Dagster asset.
        """
        return (
            f"bronze_loaded:{self.source_mode}:{self.source_erp}:"
            f"{self.ingestion_target}:tier{self.ingestion_tier}"
        )


CampusConnectorFn = Callable[["ConnectorConfig"], Mapping[str, object]]

_DEFAULT_ISSUE_HINTS: dict[str, str] = {
    "banner": "M0.2.3-02 (#9)",
    "peoplesoft": "M0.2.3-02 (#9)",
    "jenzabar": "M0.2.3-02 (#9)",
    "csv": "M0.2.3-03 (#10)",
    "ethos": "M0.2.3-06 (#59)",
}


def _make_unimplemented_connector(erp: str) -> CampusConnectorFn:
    """Create a placeholder connector raising ``NotImplementedError`` with roadmap hint.

    Args:
        erp: Campus ERP name used to look up the tracking issue reference.

    Returns:
        Stub callable matching ``CampusConnectorFn``.
    """
    hint = _DEFAULT_ISSUE_HINTS.get(erp, "M0.2.3")

    def _unimplemented(config: ConnectorConfig) -> Mapping[str, object]:
        """Raise ``NotImplementedError`` describing the unimplemented campus connector.

        Args:
            config: Active ``ConnectorConfig`` requested by the caller.

        Raises:
            NotImplementedError: Always raised when invoked before registration.
        """
        # Surface actionable registration guidance if an unknown/unwired ERP is invoked.
        raise NotImplementedError(
            f"Campus connector for SOURCE_ERP={config.source_erp!r} (tier={config.ingestion_tier}, "
            f"target={config.ingestion_target}) is scheduled in {hint}; register a custom extractor "
            "via register_campus_connector() or implement the production connector module."
        )

    return _unimplemented


_CONNECTOR_REGISTRY: dict[str, CampusConnectorFn] = {
    erp: _make_unimplemented_connector(erp) for erp in CAMPUS_ERPS
}


def register_campus_connector(source_erp: str, connector_fn: CampusConnectorFn) -> None:
    """Register or override a pluggable campus extractor for ``source_erp``.

    Args:
        source_erp: Supported campus ERP identifier (``banner``, ``ethos``,
            ``peoplesoft``, ``jenzabar``, or ``csv``).
        connector_fn: Extractor callable accepting ``ConnectorConfig``.

    Raises:
        ValueError: If ``source_erp`` is not in ``CAMPUS_ERPS``.
    """
    # Validate and register custom/built-in connector callable in `_CONNECTOR_REGISTRY`.
    normalized = source_erp.strip().lower()
    if normalized not in CAMPUS_ERPS:
        # Reject unknown ERP keys early with the supported allowlist.
        raise ValueError(
            f"Unsupported campus SOURCE_ERP {source_erp!r}; expected one of {CAMPUS_ERPS}."
        )
    _CONNECTOR_REGISTRY[normalized] = connector_fn


def get_campus_connector(source_erp: str) -> CampusConnectorFn:
    """Resolve the registered extractor callable for ``source_erp``.

    Args:
        source_erp: Campus ERP key to look up in ``_CONNECTOR_REGISTRY``.

    Returns:
        Registered ``CampusConnectorFn`` callable.

    Raises:
        ValueError: If ``source_erp`` is unknown.
    """
    # Normalize ERP key and fetch registered extractor from `_CONNECTOR_REGISTRY`.
    normalized = source_erp.strip().lower()
    if normalized not in _CONNECTOR_REGISTRY:
        # Reject unknown ERP names before returning stub or live callable.
        raise ValueError(
            f"Unsupported campus SOURCE_ERP {source_erp!r}; expected one of {CAMPUS_ERPS}."
        )
    return _CONNECTOR_REGISTRY[normalized]


def _register_builtin_connectors() -> None:
    """Register built-in SQL ERP, Workday/CSV, and Ellucian Ethos connectors."""
    # Defer imports until registry initialization so sub-modules can import `router` cleanly.
    from ingestion.connectors.ethos import register_ethos_connector
    from ingestion.connectors.rest_external import register_csv_connector
    from ingestion.connectors.sql_sis import register_sql_sis_connectors

    # Populate `_CONNECTOR_REGISTRY` with Banner/PeopleSoft/Jenzabar, CSV/RaaS, and Ethos.
    register_sql_sis_connectors()
    register_csv_connector()
    register_ethos_connector()


def reset_campus_connectors() -> None:
    """Restore default connector registrations & stubs (primarily for test isolation)."""
    _CONNECTOR_REGISTRY.clear()
    for erp in CAMPUS_ERPS:
        _CONNECTOR_REGISTRY[erp] = _make_unimplemented_connector(erp)
    _register_builtin_connectors()


class ConnectorConfig(BaseModel):
    """Typed ingestion routing configuration resolved from environment variables."""

    source_mode: SourceMode = "synthetic"
    source_erp: SourceErp = "synthetic"
    ingestion_target: IngestionTarget = "postgres_ods"
    ingestion_tier: IngestionTier = Field(default=3)
    duckdb_path: Path = Field(default=REPO_ROOT / "data" / "university_lakehouse.duckdb")
    source_targets: dict[str, IngestionTarget] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_combinations(self) -> ConnectorConfig:
        """Enforce mutual consistency between ``source_mode`` and ``source_erp``.

        Returns:
            Validated ``ConnectorConfig`` instance.

        Raises:
            ValueError: If ``campus`` mode uses ``synthetic`` ERP or vice versa.
        """
        # Prevent campus deployments from accidentally pointing at the synthetic generator.
        if self.source_mode == "campus" and self.source_erp == "synthetic":
            # Reject mismatched `SOURCE_ERP` when running in synthetic mode.
            raise ValueError(
                "SOURCE_MODE=campus requires a real SOURCE_ERP "
                f"({', '.join(CAMPUS_ERPS)}); 'synthetic' is not permitted in campus mode."
            )
        # Prevent synthetic CI/demo runs from accidentally invoking a campus ERP connector.
        if self.source_mode == "synthetic" and self.source_erp != "synthetic":
            raise ValueError(
                "SOURCE_MODE=synthetic must use SOURCE_ERP='synthetic' "
                f"(got {self.source_erp!r}). Set SOURCE_MODE=campus to use a campus ERP."
            )
        # Return validated config after both cross-field invariants pass.
        return self

    def target_for_source(self, source_name: str) -> IngestionTarget:
        """Return effective ingestion target for `source_name`, honoring per-source opt-outs."""
        cleaned = source_name.strip().lower()
        return self.source_targets.get(cleaned, self.ingestion_target)

    def config_for_source(self, source_name: str) -> ConnectorConfig:
        """Return a ``ConnectorConfig`` bound to the resolved target for ``source_name``.

        Args:
            source_name: Upstream connector or vendor identifier (e.g., ``"canvas"``, ``"banner"``).

        Returns:
            Either ``self`` (when target matches default) or a copied config with updated target.
        """
        # Resolve per-source override and reuse `self` when no target change is needed.
        resolved = self.target_for_source(source_name)
        if resolved == self.ingestion_target:
            return self
        return self.model_copy(update={"ingestion_target": resolved})

    @property
    def raw_schema(self) -> str:
        """Landing schema for raw Bronze tables (``raw_sis`` or ``raw_<erp>``)."""
        return "raw_sis" if self.source_mode == "synthetic" else f"raw_{self.source_erp}"

    @property
    def dbt_raw_sis_schema(self) -> str:
        """Target schema bound to dbt ``source('raw_sis', ...)``.

        Returns:
            Adapter or synthetic schema name string.
        """
        # Honor explicit `DBT_RAW_SIS_SCHEMA` override before choosing synthetic vs adapter schema.
        override = os.getenv("DBT_RAW_SIS_SCHEMA", "").strip()
        if override:
            return override
        # Synthetic mode reads `raw_sis` directly; campus mode reads `raw_<erp>_adapter`.
        if self.source_mode == "synthetic":
            return "raw_sis"
        return f"raw_{self.source_erp}_adapter"


def _parse_source_targets(src: Mapping[str, str]) -> dict[str, IngestionTarget]:
    """Parse optional per-source target overrides (``EDUOSS_SOURCE_TARGETS_JSON`` and ``<SRC>_INGESTION_TARGET``).

    Args:
        src: Environment variable mapping to inspect.

    Returns:
        Dictionary mapping lowercase source keys to validated ``IngestionTarget`` values.

    Raises:
        ValueError: If JSON decoding fails or any configured target is invalid.
    """
    # Decode optional JSON object mapping source prefixes to ingestion targets.
    parsed_targets: dict[str, IngestionTarget] = {}
    raw_json = src.get("EDUOSS_SOURCE_TARGETS_JSON", "").strip()
    if raw_json:
        try:
            # Parse JSON payload and surface malformed JSON with an explicit ValueError.
            loaded = json.loads(raw_json)
        except ValueError as exc:
            raise ValueError(f"Invalid EDUOSS_SOURCE_TARGETS_JSON: {exc}") from exc
        # Reject non-object JSON payloads such as lists or bare strings.
        if not isinstance(loaded, dict):
            raise ValueError("EDUOSS_SOURCE_TARGETS_JSON must decode to a JSON object mapping source -> target.")
        # Normalize each source key and validate its target against `INGESTION_TARGETS`.
        for k, v in loaded.items():
            s_key = str(k).strip().lower()
            s_val = str(v).strip().lower()
            if s_val not in INGESTION_TARGETS:
                # Reject unrecognized target names immediately with supported choices.
                raise ValueError(
                    f"Invalid target {s_val!r} for source {s_key!r} in EDUOSS_SOURCE_TARGETS_JSON; "
                    f"expected one of {INGESTION_TARGETS}."
                )
            # Store validated lowercase target override for non-empty source keys.
            if s_key:
                parsed_targets[s_key] = cast("IngestionTarget", s_val)

    # Apply explicit `<SOURCE>_INGESTION_TARGET` env overrides with precedence over JSON defaults.
    for env_k, env_v in src.items():
        if env_k.endswith("_INGESTION_TARGET") and env_k != "INGESTION_TARGET" and str(env_v).strip():
            # Strip suffix to normalize source key and validate target literal.
            s_key = env_k.removesuffix("_INGESTION_TARGET").strip().lower()
            s_val = str(env_v).strip().lower()
            # Reject invalid env override values before returning the routing map.
            if s_val not in INGESTION_TARGETS:
                raise ValueError(
                    f"Invalid {env_k}={s_val!r}; expected one of {INGESTION_TARGETS}."
                )
            # Store validated per-source ingestion target override.
            if s_key:
                parsed_targets[s_key] = cast("IngestionTarget", s_val)
    return parsed_targets


def load_connector_config(env: Mapping[str, str] | None = None) -> ConnectorConfig:
    """Parse and validate routing variables from ``env`` (or ``os.environ``).

    Args:
        env: Optional environment dictionary overriding ``os.environ``.

    Returns:
        Validated ``ConnectorConfig`` instance.

    Raises:
        ValueError: If ``SOURCE_MODE``, ``INGESTION_TARGET``, or ``INGESTION_TIER``
            has an invalid value.
    """
    src = os.environ if env is None else env
    # Normalize and validate `SOURCE_MODE` (`synthetic` vs `campus`).
    mode_raw = src.get("SOURCE_MODE", "synthetic").strip().lower() or "synthetic"
    if mode_raw not in SOURCE_MODES:
        raise ValueError(f"Invalid SOURCE_MODE={mode_raw!r}; expected one of {SOURCE_MODES}.")

    # Default ERP to `synthetic` in synthetic mode and `banner` in campus mode.
    default_erp = "synthetic" if mode_raw == "synthetic" else "banner"
    erp_raw = src.get("SOURCE_ERP", "").strip().lower() or default_erp

    target_raw = src.get("INGESTION_TARGET", "postgres_ods").strip().lower() or "postgres_ods"
    if target_raw not in INGESTION_TARGETS:
        # Surface clear integer validation error when `INGESTION_TIER` is non-numeric.
        raise ValueError(
            f"Invalid INGESTION_TARGET={target_raw!r}; expected one of {INGESTION_TARGETS}."
        )

    # Default progressive tier to 3 in synthetic mode and 1 (core) in campus mode.
    default_tier = "3" if mode_raw == "synthetic" else "1"
    tier_raw = src.get("INGESTION_TIER", "").strip() or default_tier
    try:
        # Parse tier integer and validate it belongs to `{1, 2, 3}`.
        tier_val = int(tier_raw)
    except ValueError as exc:
        # Re-raise with actionable bounds when `INGESTION_TIER` is non-numeric.
        raise ValueError(
            f"Invalid INGESTION_TIER={tier_raw!r}; expected integer 1, 2, or 3."
        ) from exc
    # Validate progressive tier is strictly 1 (core), 2 (mid), or 3 (full).
    if tier_val not in INGESTION_TIERS:
        raise ValueError(f"Invalid INGESTION_TIER={tier_val!r}; expected one of {INGESTION_TIERS}.")

    # Resolve relative `DUCKDB_PATH` against `REPO_ROOT` so CWD never shifts DB location.
    duckdb_raw = Path(src.get("DUCKDB_PATH", "data/university_lakehouse.duckdb"))
    duckdb_path = duckdb_raw if duckdb_raw.is_absolute() else (REPO_ROOT / duckdb_raw).resolve()
    source_targets = _parse_source_targets(src)

    # Construct and validate the typed `ConnectorConfig` Pydantic model.
    return ConnectorConfig(
        source_mode=cast("SourceMode", mode_raw),
        source_erp=cast("SourceErp", erp_raw),
        # Bind validated destination target, onboarding tier, and resolved DuckDB path.
        ingestion_target=cast("IngestionTarget", target_raw),
        ingestion_tier=cast("IngestionTier", tier_val),
        duckdb_path=duckdb_path,
        source_targets=source_targets,
    )


TIER_1_DBT_SELECTORS: tuple[str, ...] = (
    "+dim_academic_calendar",
    "+mart_census_control_totals",
    "+mart_fte_reconciliation",
    "+mart_ipeds_e12_instructional",
    "+mart_ipeds_ef_comprehensive",
    "+mart_ipeds_ef_key_value_upload",
    "+sem_enrollment_kpis",
    "seed_*",
)

TIER_2_DBT_SELECTORS: tuple[str, ...] = TIER_1_DBT_SELECTORS + (
    "+mart_ipeds_retention",
    "+mart_course_bottlenecks",
    "+mart_ipeds_completions_c",
    "+mart_ipeds_hr_summary",
    "+mart_faculty_workload",
    "+mart_cupahr_faculty_survey",
    "+mart_delaware_cost_study",
    "+mart_transfer_articulation",
    "+mart_student_risk_holds",
)


def resolve_dlt_schema_contract(
    mode: str | None = None,
) -> TSchemaContractDict | TSchemaEvolutionMode:
    """Resolve the ``dlt`` ``schema_contract`` policy for campus Bronze loads.

    Defaults to ``data_type_freeze`` so new vendor tables and columns may
    evolve safely while unexpected upstream type shifts fail fast instead of
    silently creating variant columns in DuckDB/PostgreSQL.

    Args:
        mode: Optional explicit mode (``"data_type_freeze"``, ``"freeze"``, or
            ``"evolve"``); defaults to ``EDUOSS_DLT_SCHEMA_CONTRACT``.

    Returns:
        A ``dlt`` schema-contract dictionary or mode literal.

    Raises:
        ValueError: If ``mode`` is not one of the three supported policies.
    """
    # Resolve schema-contract mode from explicit argument or `EDUOSS_DLT_SCHEMA_CONTRACT`.
    raw = (
        # Default to `data_type_freeze` when neither argument nor env var is provided.
        os.getenv("EDUOSS_DLT_SCHEMA_CONTRACT", "data_type_freeze")
        if mode is None
        else mode
    ).strip().lower() or "data_type_freeze"
    # Map policy string to dlt's contract dictionary or evolution literal.
    if raw == "data_type_freeze":
        # Allow new tables/columns (`evolve`) while rejecting silent type changes (`freeze`).
        return {"tables": "evolve", "columns": "evolve", "data_type": "freeze"}
    # `freeze` locks all schema evolution; `evolve` permits automatic widening.
    if raw == "freeze":
        return "freeze"
    if raw == "evolve":
        return "evolve"
    # Fail loudly on unrecognized contract policy names.
    raise ValueError(
        # Show the exact invalid value and accepted schema-contract choices.
        f"Invalid EDUOSS_DLT_SCHEMA_CONTRACT={raw!r}; expected 'data_type_freeze', 'freeze', or 'evolve'."
    )


def get_dbt_build_vars(config: ConnectorConfig | None = None) -> dict[str, object]:
    """Return the dbt ``--vars`` dictionary binding ``raw_sis`` to ERP & tier.

    Args:
        config: Optional connector configuration; resolved from env if omitted.

    Returns:
        JSON-serializable dict passed to ``dbt build --vars``.
    """
    cfg = load_connector_config() if config is None else config
    # Serialize active mode, ERP, target, and progressive tier for dbt `--vars`.
    return {
        # Bind dbt `var('source_mode')` and `var('source_erp')` for adapter routing.
        "source_mode": cfg.source_mode,
        "source_erp": cfg.source_erp,
        "ingestion_target": cfg.ingestion_target,
        "ingestion_tier": cfg.ingestion_tier,
    }


def build_dbt_cli_args(config: ConnectorConfig | None = None) -> list[str]:
    """Construct ``dbt`` CLI arguments with ``--vars`` and tier ``--select`` scopes.

    Args:
        config: Optional connector configuration; resolved from env if omitted.

    Returns:
        Argument list beginning with ``"build"`` ready for ``DbtCliResource``.
    """
    cfg = load_connector_config() if config is None else config
    if cfg.source_mode == "synthetic":
        return ["build"]
    # Build campus-mode dbt args carrying active adapter/source-mode vars JSON.
    args = ["build", "--vars", json.dumps(get_dbt_build_vars(cfg), sort_keys=True)]
    # Tier 1/2 deployments only ingest subsets of SIS tables, so narrow dbt node
    # selection avoids failing on unpopulated Tier 3 marts (Aid, Housing, Adv).
    if cfg.ingestion_tier == 1:
        args.extend(["--select", *TIER_1_DBT_SELECTORS])
    # Tier 2 adds retention, completions, HR, workload, and transfer marts.
    elif cfg.ingestion_tier == 2:
        args.extend(["--select", *TIER_2_DBT_SELECTORS])
    return args


def _get_duckdb_dlt_load_watermark(duckdb_path: Path, ods_schema: str, table_name: str) -> str | None:
    """Query max ``_ods_source_load_id`` already mirrored in Server 2 DuckDB.

    Args:
        duckdb_path: Local path to the DuckDB lakehouse file.
        ods_schema: Target DuckDB schema mirroring the Postgres ODS schema.
        table_name: Target table name inside ``ods_schema``.

    Returns:
        Latest mirrored ``_dlt_load_id`` string, or ``None`` on first load.
    """
    if not duckdb_path.exists():
        # Table or `_ods_source_load_id` column missing on initial sync -> full replace.
        return None
    # Open DuckDB read-only to read the high-watermark before launching dlt write pipeline.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Query max mirrored `_ods_source_load_id`; falls back to None if missing.
        row = con.execute(
            # Safe double-quoted schema.table identifier lookup on DuckDB lakehouse.
            f'SELECT MAX("_ods_source_load_id") FROM "{ods_schema}"."{table_name}";'
        ).fetchone()
        return str(row[0]) if row and row[0] is not None else None
    except duckdb.Error:
        # Missing table or column on initial load signals a full replace mirror.
        return None
    finally:
        con.close()


def _iter_postgres_ods_table(
    conn: psycopg2.extensions.connection,
    ods_schema: str,
    table_name: str,
    since_dlt_load_id: str | None = None,
    batch_size: int = 10_000,
) -> Iterator[list[dict[str, object]]]:
    """Stream rows from a Server 1 PostgreSQL ODS table in bounded batches.

    Args:
        conn: Open read-only ``psycopg2`` connection to the ODS database.
        ods_schema: Source PostgreSQL ODS schema name.
        table_name: Source PostgreSQL ODS table or view name.
        since_dlt_load_id: Optional exclusive lower-bound watermark on
            ``"_dlt_load_id"`` for incremental sync.
        batch_size: Maximum rows per yielded batch (defaults to ``10_000``).

    Yields:
        Lists of row dictionaries with ``_ods_source_load_id`` and
        ``_ods_source_row_id`` lineage columns attached.
    """
    # Build identifier-safe `psycopg2.sql` SELECT filtered by `_dlt_load_id` when incremental.
    if since_dlt_load_id is not None:
        query: sql.Composed = sql.SQL('SELECT * FROM {}.{} WHERE "_dlt_load_id" > %s').format(
            # Safely quote ODS schema and table identifiers for parameterized query.
            sql.Identifier(ods_schema),
            sql.Identifier(table_name),
        )
        params: tuple[object, ...] | None = (since_dlt_load_id,)
    else:
        # Full table scan on initial mirror load or views lacking `_dlt_load_id`.
        query = sql.SQL("SELECT * FROM {}.{}").format(
            # Safely quote Postgres ODS schema and table identifiers.
            sql.Identifier(ods_schema),
            sql.Identifier(table_name),
        )
        params = None
    # Open cursor and execute incremental or full-scan ODS query.
    with conn.cursor() as cur:
        if params is not None:
            cur.execute(query, params)
        else:
            cur.execute(query)
        # Initialize column list on first fetched batch.
        cols: list[str] | None = None
        # Page results via `fetchmany(batch_size)` to keep client memory flat.
        while True:
            # Fetch bounded chunks via `fetchmany` so large ODS tables stay low-RAM.
            batch = cur.fetchmany(batch_size)
            if not batch:
                break
            # Cache column names once from `psycopg2` cursor description on first batch.
            if cols is None:
                cols = [d[0] for d in (cur.description or ())]
            # Convert raw driver tuples into dicts and preserve ODS lineage keys.
            records: list[dict[str, object]] = []
            for row in batch:
                # Map row tuple to dict keyed by ODS column name.
                rec = dict(zip(cols, row, strict=True))
                # Preserve upstream ODS `_dlt_load_id`/`_dlt_id` under `_ods_source_*`
                # so DuckDB's own dlt run can generate fresh `_dlt_id` values.
                if "_dlt_load_id" in rec:
                    rec["_ods_source_load_id"] = rec["_dlt_load_id"]
                # Copy `_dlt_id` so incremental DuckDB `merge` has a stable PK.
                if "_dlt_id" in rec:
                    rec["_ods_source_row_id"] = rec["_dlt_id"]
                records.append(rec)
            yield records


def _get_pg_table_columns(conn: psycopg2.extensions.connection, ods_schema: str, table_name: str) -> set[str]:
    """Query lowercase column names for ``ods_schema.table_name`` from Postgres catalogs.

    Args:
        conn: Open ``psycopg2`` connection to Postgres ODS.
        ods_schema: PostgreSQL schema name.
        table_name: PostgreSQL table/view name.

    Returns:
        Set of lowercase column names (empty if cursor mocks omit ``fetchall``).
    """
    # Query `information_schema.columns` so dynamic column alignment matches ODS schema.
    with conn.cursor() as cur:
        cur.execute(  # Parameterize schema/table filter against Postgres catalog view.
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s;
            """,
            (ods_schema, table_name),
        )
        # Normalize column identifiers to lowercase for case-insensitive matching.
        return {str(row[0]).lower() for row in cur.fetchall()}


def sync_postgres_ods_to_duckdb(
    ods_schema: str,
    duckdb_path: Path,
    tables: Sequence[str] | None = None,
) -> list[str]:
    """Mirror Server 1 PostgreSQL ODS (``raw_<erp>``) incrementally to Server 2 DuckDB.

    Preserves source ``_dlt_load_id`` / ``_dlt_id`` columns as
    ``_ods_source_load_id`` / ``_ods_source_row_id`` so subsequent syncs pull
    only rows matching ``WHERE "_dlt_load_id" > :last_load_id`` and merge on
    ``_ods_source_row_id``, falling back to ``replace`` on initial loads or
    non-dlt tables.

    Args:
        ods_schema: Source PostgreSQL ODS schema name (e.g. ``"raw_banner"``).
        duckdb_path: Local path to the Server 2 DuckDB lakehouse file.
        tables: Optional explicit subset of table names; discovers all base
            tables and views in ``ods_schema`` when omitted.

    Returns:
        List of table names synchronized into DuckDB.
    """
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    conn = psycopg2.connect(**_get_ods_pg_connect_kwargs())
    try:
        # Read-only autocommit prevents holding idle-in-transaction snapshots on ODS.
        conn.set_session(readonly=True, autocommit=True)
        # Discover all base tables and views in `ods_schema` when `tables` is omitted.
        if tables is None:
            with conn.cursor() as cur:
                # Query Postgres `information_schema.tables` for mirror candidates.
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW')
                    ORDER BY table_name;
                    """,
                    # Scope catalog lookup to the active `raw_<erp>` ODS schema.
                    (ods_schema,),
                )
                target_tables = [str(row[0]) for row in cur.fetchall()]
        else:
            target_tables = list(tables)

        # Short-circuit cleanly when the ODS schema has no tables to mirror yet.
        if not target_tables:
            return []

        # Create a DuckDB-targeted dlt pipeline mirroring `ods_schema`.
        pipeline = dlt.pipeline(
            # Isolate dlt state per mirrored ODS schema.
            pipeline_name=f"ods_{ods_schema}_to_lakehouse",
            destination=make_duckdb_destination(duckdb_path),
            dataset_name=ods_schema,
        )
        # Build incremental or full-replace resources for each discovered ODS table.
        resources = []
        for tbl in target_tables:
            # Query DuckDB's max synced `_ods_source_load_id` watermark before opening
            # incremental Postgres reads so only newer dlt loads are transferred.
            last_load_id = _get_duckdb_dlt_load_watermark(duckdb_path, ods_schema, tbl)
            pg_cols = _get_pg_table_columns(conn, ods_schema, tbl) if last_load_id is not None else set()
            # Enable incremental merge only when both watermark and dlt lineage columns exist.
            use_incremental = (
                # Require non-null DuckDB watermark plus Postgres `_dlt_load_id` and `_dlt_id`.
                last_load_id is not None
                and "_dlt_load_id" in pg_cols
                and "_dlt_id" in pg_cols
            )
            if use_incremental:
                # Incremental `merge` pulls only rows added/updated after `last_load_id`.
                resources.append(
                    dlt.resource(
                        # Stream only rows newer than DuckDB's `_ods_source_load_id` watermark.
                        _iter_postgres_ods_table(conn, ods_schema, tbl, since_dlt_load_id=last_load_id),
                        # Preserve target table name and full-replace disposition.
                        name=tbl,
                        # Merge on `_ods_source_row_id` (copied from source `_dlt_id`)
                        # rather than raw `_dlt_id` so the target DuckDB dlt pipeline
                        # keeps its own independent `_dlt_id` / `_dlt_load_id` lineage.
                        write_disposition="merge",
                        primary_key="_ods_source_row_id",
                    )
                )
            else:
                # Initial sync or non-dlt Postgres view performs a full `replace` load.
                resources.append(
                    dlt.resource(
                        # Stream all rows without watermark filter for initial/view loads.
                        _iter_postgres_ods_table(conn, ods_schema, tbl),
                        name=tbl,
                        write_disposition="replace",
                    )
                )
        # Materialize all ODS tables/deltas into DuckDB in one dlt run.
        pipeline.run(resources)
        # Return synchronized table names for downstream router/Dagster telemetry.
        return target_tables
    finally:
        # Always close Postgres ODS connection after mirror finishes.
        conn.close()


def run_campus_external_connectors(
    config: ConnectorConfig,
    logger: LoggerLike | None = None,
) -> list[str]:
    """Run configured Canvas/Slate REST and NSC/PowerFAIDS filesystem extractors with per-source routing.

    Args:
        config: Active ``ConnectorConfig`` carrying default and per-source ingestion targets.
        logger: Optional Dagster-compatible structured logger.

    Returns:
        List of Bronze ``raw_external`` table names loaded across all configured feeds.
    """
    from ingestion.connectors.filesystem_external import (
        # NSC clearinghouse and PowerFAIDS/COD flat-file connectors.
        run_nsc_filesystem_connector,
        run_powerfaids_filesystem_connector,
    )
    from ingestion.connectors.rest_external import run_canvas_connector, run_slate_connector

    # Collect loaded `raw_external` table names across all active external feeds.
    loaded: list[str] = []
    ods_tables_to_mirror: list[str] = []
    checks: list[tuple[str, str, Callable[[ConnectorConfig], dict[str, object]]]] = [
        # Pair required activation env var with connector label and entrypoint function.
        ("CANVAS_BASE_URL", "canvas", run_canvas_connector),
        ("SLATE_QUERY_URL", "slate", run_slate_connector),
        # Filesystem/S3/SFTP external feeds (NSC clearinghouse & PowerFAIDS/COD).
        ("NSC_BUCKET_URL", "nsc", run_nsc_filesystem_connector),
        ("POWERFAIDS_BUCKET_URL", "powerfaids", run_powerfaids_filesystem_connector),
    ]
    for env_key, label, fn in checks:
        # Execute each configured external connector and collect loaded table names.
        if os.getenv(env_key, "").strip():
            # Bind connector config to this feed's effective per-source target.
            src_cfg = config.config_for_source(label)
            if logger is not None:
                logger.info(
                    f"Running configured campus external connector: {label} (target={src_cfg.ingestion_target})"
                )
            # Invoke connector and extract returned Bronze table list.
            res = fn(src_cfg)
            tbls = res.get("tables")
            # Collect loaded table names so postgres_ods mode can mirror `raw_external`.
            if isinstance(tbls, (list, tuple)):
                tbl_names = [str(t) for t in tbls]
                loaded.extend(tbl_names)
                # Queue newly landed Postgres ODS tables for DuckDB mirror sync.
                if src_cfg.ingestion_target == "postgres_ods":
                    ods_tables_to_mirror.extend(tbl_names)

    # Mirror any `postgres_ods`-routed external tables down into Server 2 DuckDB.
    if ods_tables_to_mirror:
        sync_postgres_ods_to_duckdb(
            # Target `raw_external` schema with explicit newly extracted table list.
            ods_schema="raw_external",
            duckdb_path=config.duckdb_path,
            tables=ods_tables_to_mirror,
        )
    return loaded


def route_bronze_ingestion(
    config: ConnectorConfig | None = None,
    logger: LoggerLike | None = None,
) -> IngestionRouterResult:
    """Dispatch Bronze ingestion based on ``SOURCE_MODE``, ``SOURCE_ERP``, and target.

    In ``synthetic`` mode, invokes ``dlt_sis_bronze`` and ``dlt_external_sources``.
    In ``campus`` mode, runs the registered ERP connector, optionally syncs
    Server 1 ``postgres_ods`` deltas down to DuckDB, and executes Tier-3
    external REST/filesystem feeds (Canvas, Slate, NSC, PowerFAIDS).

    Args:
        config: Optional pre-parsed ``ConnectorConfig``; loads from env if ``None``.
        logger: Optional Dagster-compatible structured logger.

    Returns:
        Immutable ``IngestionRouterResult`` summarizing schema, dbt vars, and
        loaded table names.
    """
    cfg = load_connector_config() if config is None else config
    dbt_vars = get_dbt_build_vars(cfg)

    # Ensure `02-elt-and-orchestration/` is importable for lazy extractor imports.
    if str(ELT_ROOT) not in sys.path:
        sys.path.insert(0, str(ELT_ROOT))

    if cfg.source_mode == "synthetic":
        # Lazy-import synthetic extractors so campus-only containers avoid loading Faker/etc.
        from ingestion.dlt_external_sources import run_external_bronze
        from ingestion.dlt_sis_bronze import run_sis_bronze

        # Log synthetic pipeline routing details when Dagster context logger is attached.
        if logger is not None:
            # Emit target and tier context for synthetic Bronze execution.
            logger.info(
                f"Routing Bronze ingestion: mode={cfg.source_mode}, "
                f"target={cfg.ingestion_target}, tier={cfg.ingestion_tier}"
            )
        # Inspect signature for backward compatibility with monkeypatched test doubles.
        if "duckdb_path" in inspect.signature(run_sis_bronze).parameters:
            run_sis_bronze(duckdb_path=cfg.duckdb_path)
        else:
            run_sis_bronze()
        # Execute deterministic Canvas/Slate/NSC external mocks after SIS Bronze finishes.
        if "duckdb_path" in inspect.signature(run_external_bronze).parameters:
            run_external_bronze(duckdb_path=cfg.duckdb_path)
        else:
            run_external_bronze()
        # Return synthetic mode routing outcome with `ods_synced=False`.
        return IngestionRouterResult(
            source_mode=cfg.source_mode,
            source_erp=cfg.source_erp,
            ingestion_target=cfg.ingestion_target,
            # Record tier, target schema, dbt vars, and pipeline tag.
            ingestion_tier=cfg.ingestion_tier,
            raw_schema=cfg.raw_schema,
            dbt_vars=dbt_vars,
            ods_synced=False,
            # Identify synthetic dual-pipeline run in `details` metadata.
            details={"pipeline": "synthetic_sis_and_external"},
        )

    # Resolve per-source config for the primary SIS ERP and look up its connector callable.
    sis_cfg = cfg.config_for_source(cfg.source_erp)
    connector_fn = get_campus_connector(sis_cfg.source_erp)
    t_conn = time.monotonic()
    # Record structured connector start telemetry before invoking ERP extraction.
    log_event(
        CONN_LOGGER,
        logging.INFO,
        "Campus Bronze connector started",
        # Attach ERP vendor, resolved destination target, and active tier.
        erp=sis_cfg.source_erp,
        target=sis_cfg.ingestion_target,
        tier=sis_cfg.ingestion_tier,
    )
    if logger is not None:
        # Log selected ERP connector, destination target, and onboarding tier.
        logger.info(
            f"Routing Bronze ingestion: mode={sis_cfg.source_mode}, erp={sis_cfg.source_erp}, "
            f"target={sis_cfg.ingestion_target}, tier={sis_cfg.ingestion_tier}"
        )
    # Invoke the registered campus ERP connector and normalize returned table names.
    raw_details = dict(connector_fn(sis_cfg))
    raw_tables = raw_details.get("tables")
    tables_loaded = tuple(str(t) for t in raw_tables) if isinstance(raw_tables, (list, tuple)) else ()
    # Emit structured completion metrics including table count, status, and duration.
    log_event(
        CONN_LOGGER,
        logging.INFO,
        "Campus Bronze connector finished",
        # Record ERP, target, and active progressive tier for audit telemetry.
        erp=sis_cfg.source_erp,
        target=sis_cfg.ingestion_target,
        tier=sis_cfg.ingestion_tier,
        # Record loaded table count, connector status, and wall-clock latency in ms.
        table_count=len(tables_loaded),
        status=str(raw_details.get("status", "ok")),
        elapsed_ms=round((time.monotonic() - t_conn) * 1000.0, 1),
    )

    # Track whether the connector already synced ODS -> DuckDB (or skipped via blackout).
    ods_synced = bool(raw_details.get("ods_synced", False))
    if not raw_details.get("skipped") and sis_cfg.ingestion_target == "postgres_ods" and not ods_synced:
        # Mirror newly landed Postgres ODS tables down into DuckDB for dbt transformations.
        synced_tables = sync_postgres_ods_to_duckdb(
            ods_schema=sis_cfg.raw_schema,
            duckdb_path=sis_cfg.duckdb_path,
            tables=tables_loaded or None,
        )
        # Preserve synced table names and mark `ods_synced=True` for caller telemetry.
        tables_loaded = tuple(synced_tables) if synced_tables else tables_loaded
        ods_synced = True

    # External LMS/CRM/Clearinghouse/Aid connectors attach at full Tier 3.
    if not raw_details.get("skipped") and cfg.ingestion_tier >= 3:
        ext_tables = run_campus_external_connectors(cfg, logger=logger)
        if ext_tables:
            raw_details["external_tables"] = ext_tables

    # Return immutable routing result consumed by Dagster assets and integration tests.
    return IngestionRouterResult(
        source_mode=sis_cfg.source_mode,
        source_erp=sis_cfg.source_erp,
        ingestion_target=sis_cfg.ingestion_target,
        # Record tier, raw schema, compiled dbt vars, and loaded Bronze table tuple.
        ingestion_tier=sis_cfg.ingestion_tier,
        raw_schema=sis_cfg.raw_schema,
        dbt_vars=get_dbt_build_vars(sis_cfg),
        tables_loaded=tables_loaded,
        # Preserve ODS sync flag and connector telemetry dict.
        ods_synced=ods_synced,
        details=raw_details,
    )


_register_builtin_connectors()
