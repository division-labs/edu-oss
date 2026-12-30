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
    """
    has_pending = bool(getattr(pipeline, "has_pending_data", False))
    extracted = list(pipeline.list_extracted_load_packages()) if hasattr(pipeline, "list_extracted_load_packages") else []
    normalized = list(pipeline.list_normalized_load_packages()) if hasattr(pipeline, "list_normalized_load_packages") else []
    if not has_pending and not extracted and not normalized:
        return None

    pipeline_name = str(getattr(pipeline, "pipeline_name", "unknown"))
    dataset_name = str(getattr(pipeline, "dataset_name", "unknown"))
    allow_inc_drop = os.getenv("EDUOSS_DLT_DROP_PENDING_INCREMENTAL", "false").strip().lower() in {"1", "true", "yes"}
    should_drop = write_disposition == "replace" or allow_inc_drop
    action = (
        "dropped_orphaned_replace_packages"
        if write_disposition == "replace"
        else ("dropped_orphaned_incremental_override" if allow_inc_drop else "blocked_pending_incremental_packages")
    )
    record: dict[str, object] = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "pipeline_name": pipeline_name,
        "dataset_name": dataset_name,
        "write_disposition": write_disposition,
        "extracted_load_ids": [str(x) for x in extracted],
        "normalized_load_ids": [str(x) for x in normalized],
        "action": action,
    }
    try:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
    except OSError as exc:
        _RECOVERY_LOGGER.warning("Unable to write ELT recovery audit record to %s: %s", audit_path, exc)

    log_event(
        _RECOVERY_LOGGER,
        logging.WARNING,
        "Orphaned pending dlt load package(s) detected",
        pipeline=pipeline_name,
        write_disposition=write_disposition,
        extracted_count=len(extracted),
        normalized_count=len(normalized),
        action=action,
    )
    if should_drop:
        pipeline.drop_pending_packages()
        return record
    raise RuntimeError(
        f"Pending incremental dlt load package(s) detected on {pipeline_name} "
        f"(extracted={extracted}, normalized={normalized}). Inspect and replay before overwriting, "
        "or set EDUOSS_DLT_DROP_PENDING_INCREMENTAL=true after operator sign-off."
    )

CONN_LOGGER = get_logger("eduoss.connectors")


def make_duckdb_destination(duckdb_path: Path) -> Any:
    """Create a dlt DuckDB destination enforcing memory_limit and thread bounds."""
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    mem_limit = os.getenv("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB").strip() or "1500MB"
    try:
        threads = max(1, int(os.getenv("EDUOSS_DUCKDB_THREADS", "2").strip() or "2"))
    except ValueError:
        threads = 2
    return dlt.destinations.duckdb(
        DuckDbCredentials(
            str(duckdb_path),
            global_config={"memory_limit": mem_limit, "threads": threads},
        )
    )


def get_connector_secret(key: str, default: str = "") -> str:
    """Resolve a campus connector secret via fail-closed `*_FILE` or environment variable."""
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_secret

    return get_secret(key, default)


def get_ods_pg_connect_kwargs() -> dict[str, Any]:
    """Return PostgreSQL ODS connection kwargs (honoring `ODS_POSTGRES_*` overrides)."""
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs, get_secret

    kwargs: dict[str, Any] = dict(get_pg_connect_kwargs())
    if os.getenv("ODS_POSTGRES_HOST", "").strip():
        kwargs["host"] = os.getenv("ODS_POSTGRES_HOST", "").strip()
    if os.getenv("ODS_POSTGRES_PORT", "").strip():
        kwargs["port"] = int(os.getenv("ODS_POSTGRES_PORT", "").strip())
    if os.getenv("ODS_POSTGRES_DB", "").strip():
        kwargs["dbname"] = os.getenv("ODS_POSTGRES_DB", "").strip()
    if os.getenv("ODS_POSTGRES_USER", "").strip():
        kwargs["user"] = os.getenv("ODS_POSTGRES_USER", "").strip()
    ods_pw = get_secret("ODS_POSTGRES_PASSWORD", "")
    if ods_pw:
        kwargs["password"] = ods_pw
    return kwargs


_get_ods_pg_connect_kwargs = get_ods_pg_connect_kwargs


def resolve_dlt_destination(config: ConnectorConfig) -> Any:
    """Return a configured dlt Postgres ODS or DuckDB destination matching `config.ingestion_target`."""
    if config.ingestion_target == "postgres_ods":
        kw = get_ods_pg_connect_kwargs()
        host = str(kw["host"])
        port = int(kw["port"])
        db = str(kw["dbname"])
        user = quote_plus(str(kw["user"]))
        pw = quote_plus(str(kw["password"]))
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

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

    def info(self, msg: object) -> None: ...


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
    hint = _DEFAULT_ISSUE_HINTS.get(erp, "M0.2.3")

    def _unimplemented(config: ConnectorConfig) -> Mapping[str, object]:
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
    """Register or override a pluggable campus extractor for `source_erp`."""
    normalized = source_erp.strip().lower()
    if normalized not in CAMPUS_ERPS:
        raise ValueError(
            f"Unsupported campus SOURCE_ERP {source_erp!r}; expected one of {CAMPUS_ERPS}."
        )
    _CONNECTOR_REGISTRY[normalized] = connector_fn


def get_campus_connector(source_erp: str) -> CampusConnectorFn:
    """Resolve the registered extractor callable for `source_erp`."""
    normalized = source_erp.strip().lower()
    if normalized not in _CONNECTOR_REGISTRY:
        raise ValueError(
            f"Unsupported campus SOURCE_ERP {source_erp!r}; expected one of {CAMPUS_ERPS}."
        )
    return _CONNECTOR_REGISTRY[normalized]


def _register_builtin_connectors() -> None:
    from ingestion.connectors.ethos import register_ethos_connector
    from ingestion.connectors.rest_external import register_csv_connector
    from ingestion.connectors.sql_sis import register_sql_sis_connectors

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
        if self.source_mode == "campus" and self.source_erp == "synthetic":
            raise ValueError(
                "SOURCE_MODE=campus requires a real SOURCE_ERP "
                f"({', '.join(CAMPUS_ERPS)}); 'synthetic' is not permitted in campus mode."
            )
        if self.source_mode == "synthetic" and self.source_erp != "synthetic":
            raise ValueError(
                "SOURCE_MODE=synthetic must use SOURCE_ERP='synthetic' "
                f"(got {self.source_erp!r}). Set SOURCE_MODE=campus to use a campus ERP."
            )
        return self

    def target_for_source(self, source_name: str) -> IngestionTarget:
        """Return effective ingestion target for `source_name`, honoring per-source opt-outs."""
        cleaned = source_name.strip().lower()
        return self.source_targets.get(cleaned, self.ingestion_target)

    def config_for_source(self, source_name: str) -> ConnectorConfig:
        """Return a ConnectorConfig bound to the resolved target for `source_name`."""
        resolved = self.target_for_source(source_name)
        if resolved == self.ingestion_target:
            return self
        return self.model_copy(update={"ingestion_target": resolved})

    @property
    def raw_schema(self) -> str:
        """Landing schema for raw Bronze tables (`raw_sis` or `raw_<erp>`)."""
        return "raw_sis" if self.source_mode == "synthetic" else f"raw_{self.source_erp}"

    @property
    def dbt_raw_sis_schema(self) -> str:
        """Target schema bound to dbt `source('raw_sis', ...)`."""
        override = os.getenv("DBT_RAW_SIS_SCHEMA", "").strip()
        if override:
            return override
        if self.source_mode == "synthetic":
            return "raw_sis"
        return f"raw_{self.source_erp}_adapter"


def _parse_source_targets(src: Mapping[str, str]) -> dict[str, IngestionTarget]:
    """Parse optional per-source target overrides (`EDUOSS_SOURCE_TARGETS_JSON` and `<SRC>_INGESTION_TARGET`)."""
    parsed_targets: dict[str, IngestionTarget] = {}
    raw_json = src.get("EDUOSS_SOURCE_TARGETS_JSON", "").strip()
    if raw_json:
        try:
            loaded = json.loads(raw_json)
        except ValueError as exc:
            raise ValueError(f"Invalid EDUOSS_SOURCE_TARGETS_JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError("EDUOSS_SOURCE_TARGETS_JSON must decode to a JSON object mapping source -> target.")
        for k, v in loaded.items():
            s_key = str(k).strip().lower()
            s_val = str(v).strip().lower()
            if s_val not in INGESTION_TARGETS:
                raise ValueError(
                    f"Invalid target {s_val!r} for source {s_key!r} in EDUOSS_SOURCE_TARGETS_JSON; "
                    f"expected one of {INGESTION_TARGETS}."
                )
            if s_key:
                parsed_targets[s_key] = cast("IngestionTarget", s_val)

    for env_k, env_v in src.items():
        if env_k.endswith("_INGESTION_TARGET") and env_k != "INGESTION_TARGET" and str(env_v).strip():
            s_key = env_k.removesuffix("_INGESTION_TARGET").strip().lower()
            s_val = str(env_v).strip().lower()
            if s_val not in INGESTION_TARGETS:
                raise ValueError(
                    f"Invalid {env_k}={s_val!r}; expected one of {INGESTION_TARGETS}."
                )
            if s_key:
                parsed_targets[s_key] = cast("IngestionTarget", s_val)
    return parsed_targets


def load_connector_config(env: Mapping[str, str] | None = None) -> ConnectorConfig:
    """Parse and validate routing variables from `env` (or `os.environ`)."""
    src = os.environ if env is None else env
    mode_raw = src.get("SOURCE_MODE", "synthetic").strip().lower() or "synthetic"
    if mode_raw not in SOURCE_MODES:
        raise ValueError(f"Invalid SOURCE_MODE={mode_raw!r}; expected one of {SOURCE_MODES}.")

    default_erp = "synthetic" if mode_raw == "synthetic" else "banner"
    erp_raw = src.get("SOURCE_ERP", "").strip().lower() or default_erp

    target_raw = src.get("INGESTION_TARGET", "postgres_ods").strip().lower() or "postgres_ods"
    if target_raw not in INGESTION_TARGETS:
        raise ValueError(
            f"Invalid INGESTION_TARGET={target_raw!r}; expected one of {INGESTION_TARGETS}."
        )

    default_tier = "3" if mode_raw == "synthetic" else "1"
    tier_raw = src.get("INGESTION_TIER", "").strip() or default_tier
    try:
        tier_val = int(tier_raw)
    except ValueError as exc:
        raise ValueError(
            f"Invalid INGESTION_TIER={tier_raw!r}; expected integer 1, 2, or 3."
        ) from exc
    if tier_val not in INGESTION_TIERS:
        raise ValueError(f"Invalid INGESTION_TIER={tier_val!r}; expected one of {INGESTION_TIERS}.")

    duckdb_raw = Path(src.get("DUCKDB_PATH", "data/university_lakehouse.duckdb"))
    duckdb_path = duckdb_raw if duckdb_raw.is_absolute() else (REPO_ROOT / duckdb_raw).resolve()
    source_targets = _parse_source_targets(src)

    return ConnectorConfig(
        source_mode=cast("SourceMode", mode_raw),
        source_erp=cast("SourceErp", erp_raw),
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
    "+mart_modality_parity",
    "+mart_curricular_bottleneck_network",
    "+mart_fvt_ge_readiness",
    "+mart_program_portfolio_viability",
)


def resolve_dlt_schema_contract(
    mode: str | None = None,
) -> TSchemaContractDict | TSchemaEvolutionMode:
    """Resolve `dlt` `schema_contract` policy (defaults to freezing column data types)."""
    raw = (
        os.getenv("EDUOSS_DLT_SCHEMA_CONTRACT", "data_type_freeze")
        if mode is None
        else mode
    ).strip().lower() or "data_type_freeze"
    if raw == "data_type_freeze":
        return {"tables": "evolve", "columns": "evolve", "data_type": "freeze"}
    if raw == "freeze":
        return "freeze"
    if raw == "evolve":
        return "evolve"
    raise ValueError(
        f"Invalid EDUOSS_DLT_SCHEMA_CONTRACT={raw!r}; expected 'data_type_freeze', 'freeze', or 'evolve'."
    )


def get_dbt_build_vars(config: ConnectorConfig | None = None) -> dict[str, object]:
    """Return dbt `--vars` payload binding `raw_sis` to the active ERP adapter & tier."""
    cfg = load_connector_config() if config is None else config
    return {
        "source_mode": cfg.source_mode,
        "source_erp": cfg.source_erp,
        "ingestion_target": cfg.ingestion_target,
        "ingestion_tier": cfg.ingestion_tier,
    }


def build_dbt_cli_args(config: ConnectorConfig | None = None) -> list[str]:
    """Construct `dbt` CLI arguments, injecting `--vars` and tier selectors when `SOURCE_MODE=campus`."""
    cfg = load_connector_config() if config is None else config
    if cfg.source_mode == "synthetic":
        return ["build"]
    args = ["build", "--vars", json.dumps(get_dbt_build_vars(cfg), sort_keys=True)]
    if cfg.ingestion_tier == 1:
        args.extend(["--select", *TIER_1_DBT_SELECTORS])
    elif cfg.ingestion_tier == 2:
        args.extend(["--select", *TIER_2_DBT_SELECTORS])
    return args


def _get_duckdb_dlt_load_watermark(duckdb_path: Path, ods_schema: str, table_name: str) -> str | None:
    if not duckdb_path.exists():
        return None
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        row = con.execute(
            f'SELECT MAX("_ods_source_load_id") FROM "{ods_schema}"."{table_name}";'
        ).fetchone()
        return str(row[0]) if row and row[0] is not None else None
    except duckdb.Error:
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
    if since_dlt_load_id is not None:
        query: sql.Composed = sql.SQL('SELECT * FROM {}.{} WHERE "_dlt_load_id" > %s').format(
            sql.Identifier(ods_schema),
            sql.Identifier(table_name),
        )
        params: tuple[object, ...] | None = (since_dlt_load_id,)
    else:
        query = sql.SQL("SELECT * FROM {}.{}").format(
            sql.Identifier(ods_schema),
            sql.Identifier(table_name),
        )
        params = None
    with conn.cursor() as cur:
        if params is not None:
            cur.execute(query, params)
        else:
            cur.execute(query)
        cols: list[str] | None = None
        while True:
            batch = cur.fetchmany(batch_size)
            if not batch:
                break
            if cols is None:
                cols = [d[0] for d in (cur.description or ())]
            records: list[dict[str, object]] = []
            for row in batch:
                rec = dict(zip(cols, row, strict=True))
                if "_dlt_load_id" in rec:
                    rec["_ods_source_load_id"] = rec["_dlt_load_id"]
                if "_dlt_id" in rec:
                    rec["_ods_source_row_id"] = rec["_dlt_id"]
                records.append(rec)
            yield records


def _get_pg_table_columns(conn: psycopg2.extensions.connection, ods_schema: str, table_name: str) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s;
            """,
            (ods_schema, table_name),
        )
        return {str(row[0]).lower() for row in cur.fetchall()}


def sync_postgres_ods_to_duckdb(
    ods_schema: str,
    duckdb_path: Path,
    tables: Sequence[str] | None = None,
) -> list[str]:
    """Read-only mirror from Server 1 PostgreSQL ODS (`raw_<erp>`) to Server 2 DuckDB.

    Preserves `_ods_source_load_id` / `_ods_source_row_id` so subsequent runs extract
    only `WHERE "_dlt_load_id" > :last_load_id` and merge incrementally on `_ods_source_row_id`,
    falling back to `replace` on initial backfill or non-dlt tables.
    """
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    conn = psycopg2.connect(**_get_ods_pg_connect_kwargs())
    try:
        conn.set_session(readonly=True, autocommit=True)
        if tables is None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW')
                    ORDER BY table_name;
                    """,
                    (ods_schema,),
                )
                target_tables = [str(row[0]) for row in cur.fetchall()]
        else:
            target_tables = list(tables)

        if not target_tables:
            return []

        pipeline = dlt.pipeline(
            pipeline_name=f"ods_{ods_schema}_to_lakehouse",
            destination=make_duckdb_destination(duckdb_path),
            dataset_name=ods_schema,
        )
        resources = []
        for tbl in target_tables:
            last_load_id = _get_duckdb_dlt_load_watermark(duckdb_path, ods_schema, tbl)
            pg_cols = _get_pg_table_columns(conn, ods_schema, tbl) if last_load_id is not None else set()
            use_incremental = (
                last_load_id is not None
                and "_dlt_load_id" in pg_cols
                and "_dlt_id" in pg_cols
            )
            if use_incremental:
                resources.append(
                    dlt.resource(
                        _iter_postgres_ods_table(conn, ods_schema, tbl, since_dlt_load_id=last_load_id),
                        name=tbl,
                        write_disposition="merge",
                        primary_key="_ods_source_row_id",
                    )
                )
            else:
                resources.append(
                    dlt.resource(
                        _iter_postgres_ods_table(conn, ods_schema, tbl),
                        name=tbl,
                        write_disposition="replace",
                    )
                )
        pipeline.run(resources)
        return target_tables
    finally:
        conn.close()


def run_campus_external_connectors(
    config: ConnectorConfig,
    logger: LoggerLike | None = None,
) -> list[str]:
    """Run configured Canvas/Slate REST and NSC/PowerFAIDS filesystem extractors with per-source routing."""
    from ingestion.connectors.filesystem_external import (
        run_nsc_filesystem_connector,
        run_powerfaids_filesystem_connector,
    )
    from ingestion.connectors.rest_external import run_canvas_connector, run_slate_connector

    loaded: list[str] = []
    ods_tables_to_mirror: list[str] = []
    checks: list[tuple[str, str, Callable[[ConnectorConfig], dict[str, object]]]] = [
        ("CANVAS_BASE_URL", "canvas", run_canvas_connector),
        ("SLATE_QUERY_URL", "slate", run_slate_connector),
        ("NSC_BUCKET_URL", "nsc", run_nsc_filesystem_connector),
        ("POWERFAIDS_BUCKET_URL", "powerfaids", run_powerfaids_filesystem_connector),
    ]
    for env_key, label, fn in checks:
        if os.getenv(env_key, "").strip():
            src_cfg = config.config_for_source(label)
            if logger is not None:
                logger.info(
                    f"Running configured campus external connector: {label} (target={src_cfg.ingestion_target})"
                )
            res = fn(src_cfg)
            tbls = res.get("tables")
            if isinstance(tbls, (list, tuple)):
                tbl_names = [str(t) for t in tbls]
                loaded.extend(tbl_names)
                if src_cfg.ingestion_target == "postgres_ods":
                    ods_tables_to_mirror.extend(tbl_names)

    if ods_tables_to_mirror:
        sync_postgres_ods_to_duckdb(
            ods_schema="raw_external",
            duckdb_path=config.duckdb_path,
            tables=ods_tables_to_mirror,
        )
    return loaded


def route_bronze_ingestion(
    config: ConnectorConfig | None = None,
    logger: LoggerLike | None = None,
) -> IngestionRouterResult:
    """Dispatch Bronze ingestion based on `SOURCE_MODE`, `SOURCE_ERP`, and `INGESTION_TARGET`."""
    cfg = load_connector_config() if config is None else config
    dbt_vars = get_dbt_build_vars(cfg)

    if str(ELT_ROOT) not in sys.path:
        sys.path.insert(0, str(ELT_ROOT))

    if cfg.source_mode == "synthetic":
        from ingestion.dlt_external_sources import run_external_bronze
        from ingestion.dlt_sis_bronze import run_sis_bronze

        if logger is not None:
            logger.info(
                f"Routing Bronze ingestion: mode={cfg.source_mode}, "
                f"target={cfg.ingestion_target}, tier={cfg.ingestion_tier}"
            )
        if "duckdb_path" in inspect.signature(run_sis_bronze).parameters:
            run_sis_bronze(duckdb_path=cfg.duckdb_path)
        else:
            run_sis_bronze()
        if "duckdb_path" in inspect.signature(run_external_bronze).parameters:
            run_external_bronze(duckdb_path=cfg.duckdb_path)
        else:
            run_external_bronze()
        return IngestionRouterResult(
            source_mode=cfg.source_mode,
            source_erp=cfg.source_erp,
            ingestion_target=cfg.ingestion_target,
            ingestion_tier=cfg.ingestion_tier,
            raw_schema=cfg.raw_schema,
            dbt_vars=dbt_vars,
            ods_synced=False,
            details={"pipeline": "synthetic_sis_and_external"},
        )

    sis_cfg = cfg.config_for_source(cfg.source_erp)
    connector_fn = get_campus_connector(sis_cfg.source_erp)
    t_conn = time.monotonic()
    log_event(
        CONN_LOGGER,
        logging.INFO,
        "Campus Bronze connector started",
        erp=sis_cfg.source_erp,
        target=sis_cfg.ingestion_target,
        tier=sis_cfg.ingestion_tier,
    )
    if logger is not None:
        logger.info(
            f"Routing Bronze ingestion: mode={sis_cfg.source_mode}, erp={sis_cfg.source_erp}, "
            f"target={sis_cfg.ingestion_target}, tier={sis_cfg.ingestion_tier}"
        )
    raw_details = dict(connector_fn(sis_cfg))
    raw_tables = raw_details.get("tables")
    tables_loaded = tuple(str(t) for t in raw_tables) if isinstance(raw_tables, (list, tuple)) else ()
    log_event(
        CONN_LOGGER,
        logging.INFO,
        "Campus Bronze connector finished",
        erp=sis_cfg.source_erp,
        target=sis_cfg.ingestion_target,
        tier=sis_cfg.ingestion_tier,
        table_count=len(tables_loaded),
        status=str(raw_details.get("status", "ok")),
        elapsed_ms=round((time.monotonic() - t_conn) * 1000.0, 1),
    )

    ods_synced = bool(raw_details.get("ods_synced", False))
    if not raw_details.get("skipped") and sis_cfg.ingestion_target == "postgres_ods" and not ods_synced:
        synced_tables = sync_postgres_ods_to_duckdb(
            ods_schema=sis_cfg.raw_schema,
            duckdb_path=sis_cfg.duckdb_path,
            tables=tables_loaded or None,
        )
        tables_loaded = tuple(synced_tables) if synced_tables else tables_loaded
        ods_synced = True

    if not raw_details.get("skipped") and cfg.ingestion_tier >= 3:
        ext_tables = run_campus_external_connectors(cfg, logger=logger)
        if ext_tables:
            raw_details["external_tables"] = ext_tables

    return IngestionRouterResult(
        source_mode=sis_cfg.source_mode,
        source_erp=sis_cfg.source_erp,
        ingestion_target=sis_cfg.ingestion_target,
        ingestion_tier=sis_cfg.ingestion_tier,
        raw_schema=sis_cfg.raw_schema,
        dbt_vars=get_dbt_build_vars(sis_cfg),
        tables_loaded=tables_loaded,
        ods_synced=ods_synced,
        details=raw_details,
    )


_register_builtin_connectors()
