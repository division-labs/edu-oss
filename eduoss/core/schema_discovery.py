"""Database-agnostic, metadata-only schema discovery over read-only DuckDB snapshots and Parquet files."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

import duckdb

from eduoss.contracts.schema_discovery import (
    FORBIDDEN_DISCOVERY_SCHEMAS,
    ColumnDescriptor,
    DatasetListResult,
    DatasetSchemaResult,
    DatasetSummary,
    SchemaDiscoveryConfig,
    SchemaSourceKind,
)
from eduoss.core.clients import open_duckdb
from eduoss.core.env import resolve_schema_discovery_mode

_DEFAULT_WORKSPACE_ROOT = Path("/home/eduoss/workspace")
_DEFAULT_ALLOWED_LAYERS: tuple[str, ...] = ("gold", "semantic", "snapshots")


def _expand_allowed_schemas(raw_layers: str) -> tuple[str, ...]:
    """Expand logical schema names (`gold`, `semantic`) to include dbt DuckDB `main_<layer>` schemas."""
    tokens = [tok.strip().lower() for tok in raw_layers.split(",") if tok.strip()]
    layers = tokens or list(_DEFAULT_ALLOWED_LAYERS)
    expanded: list[str] = []
    seen: set[str] = set()
    for layer in layers:
        if layer in FORBIDDEN_DISCOVERY_SCHEMAS:
            continue
        candidates = (layer, f"main_{layer}") if not layer.startswith("main_") else (layer,)
        for cand in candidates:
            if cand not in FORBIDDEN_DISCOVERY_SCHEMAS and cand not in seen:
                seen.add(cand)
                expanded.append(cand)
    return tuple(expanded)


def build_schema_discovery_config_from_env(
    env: Mapping[str, str] | None = None,
    *,
    workspace_root: Path | None = None,
) -> SchemaDiscoveryConfig:
    """Build a confined `SchemaDiscoveryConfig` from runtime environment variables."""
    src = os.environ if env is None else env
    mode = resolve_schema_discovery_mode(src, ai_enabled=True)

    raw_duck = str(src.get("EDUOSS_BI_DUCKDB_PATH") or src.get("DUCKDB_PATH") or "").strip()
    duckdb_path = Path(raw_duck) if raw_duck and Path(raw_duck).is_file() else None

    ws_root = workspace_root or _DEFAULT_WORKSPACE_ROOT
    raw_exports = str(src.get("EDUOSS_WORKSPACE_EXPORTS_DIR") or "").strip()
    exports_dir = Path(raw_exports) if raw_exports else ws_root / "exports"
    projects_dir = ws_root / "projects"

    office_ids = [o.strip() for o in str(src.get("EDUOSS_WORKSPACE_OFFICES") or "").split(",") if o.strip()]
    office_dirs = [ws_root / "offices" / oid for oid in office_ids if oid != "." and "/" not in oid and "\\" not in oid]

    parquet_roots = tuple(
        p.resolve()
        for p in (exports_dir, *office_dirs, projects_dir)
        if p.exists() and p.is_dir()
    )

    raw_manifest = str(src.get("EDUOSS_DBT_MANIFEST_PATH") or "").strip()
    manifest_candidates = [
        *(Path(raw_manifest) for _ in (1,) if raw_manifest),
        ws_root / "university_analytics" / "target" / "manifest.json",
    ]
    manifest_path = next((p for p in manifest_candidates if p.is_file()), None)

    allowed_schemas = _expand_allowed_schemas(str(src.get("EDUOSS_IDE_ALLOWED_SCHEMAS") or ""))
    return SchemaDiscoveryConfig(
        mode=mode,
        duckdb_path=duckdb_path,
        allowed_schemas=allowed_schemas,
        parquet_roots=parquet_roots,
        manifest_path=manifest_path,
    )


def _load_manifest_metadata(manifest_path: Path | None) -> dict[str, tuple[str, str, dict[str, str]]]:
    """Extract optional `{schema.table: (tier, description, {col: col_desc})}` from dbt `manifest.json`."""
    if manifest_path is None or not manifest_path.is_file():
        return {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    nodes = raw.get("nodes") if isinstance(raw, dict) else None
    if not isinstance(nodes, dict):
        return {}
    out: dict[str, tuple[str, str, dict[str, str]]] = {}
    for node in nodes.values():
        if not isinstance(node, dict) or node.get("resource_type") != "model":
            continue
        schema = str(node.get("schema") or "").strip().lower()
        name = str(node.get("alias") or node.get("name") or "").strip().lower()
        if not schema or not name:
            continue
        raw_meta = node.get("meta")
        meta: dict[str, object] = raw_meta if isinstance(raw_meta, dict) else {}
        tier = str(meta.get("sensitivity_level") or meta.get("sensitivity_tier") or "").strip()
        desc = str(node.get("description") or "").strip()[:512]
        raw_cols = node.get("columns")
        cols_raw: dict[str, object] = raw_cols if isinstance(raw_cols, dict) else {}
        col_descs = {
            str(cname).strip().lower(): str(cinfo.get("description") or "").strip()[:512]
            for cname, cinfo in cols_raw.items()
            if isinstance(cinfo, dict) and str(cinfo.get("description") or "").strip()
        }
        out[f"{schema}.{name}"] = (tier, desc, col_descs)
    return out


def _resolve_confined_parquet(path_str: str, roots: tuple[Path, ...]) -> Path:
    """Resolve `path_str` and verify it lies strictly inside one of `roots` without symlink escape."""
    if not roots:
        raise PermissionError("No Parquet discovery roots are configured.")
    raw_path = Path(path_str)
    resolved_roots = [r.resolve() for r in roots]
    if raw_path.is_absolute():
        candidates = [raw_path]
    else:
        candidates = []
        for root in resolved_roots:
            candidates.append(root / raw_path)
            # Support workspace-relative prefixes like `exports/file.parquet` when `root.name == "exports"`.
            if raw_path.parts and raw_path.parts[0] == root.name:
                candidates.append(root.parent / raw_path)
    for cand in candidates:
        try:
            resolved = cand.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_file() or resolved.suffix.lower() != ".parquet":
            continue
        for root in resolved_roots:
            if resolved.is_relative_to(root):
                return resolved
    # Also reject explicit escape paths clearly rather than silently succeeding.
    raise PermissionError(f"Parquet path {path_str!r} is missing or outside allowed workspace roots.")


def _map_parquet_sql_type(
    physical_type: object,
    converted_type: object,
    logical_type: object,
) -> str:
    """Map Parquet footer metadata types cleanly to DuckDB SQL type names."""
    conv = str(converted_type or "").upper()
    logi = str(logical_type or "").upper()
    phys = str(physical_type or "VARCHAR").upper()
    if conv == "UTF8" or "STRING" in logi:
        return "VARCHAR"
    if conv == "DATE" or "DATE" in logi:
        return "DATE"
    if "TIMESTAMP" in conv or "TIMESTAMP" in logi:
        return "TIMESTAMP"
    if "DECIMAL" in conv or "DECIMAL" in logi:
        return "DECIMAL"
    if conv == "INT_64" or phys == "INT64":
        return "BIGINT"
    if conv == "INT_32" or phys == "INT32":
        return "INTEGER"
    if phys in {"DOUBLE", "FLOAT", "BOOLEAN"}:
        return phys
    if phys == "BYTE_ARRAY":
        return "BLOB"
    return phys


def _read_parquet_columns(parquet_path: Path, max_columns: int) -> tuple[list[ColumnDescriptor], bool]:
    """Read Parquet footer column metadata via `:memory:` DuckDB `parquet_schema(?)` with zero row reads."""
    with open_duckdb(":memory:") as con:
        rows = con.execute(
            """
            SELECT name, type, converted_type, logical_type, repetition_type, num_children
            FROM parquet_schema(?)
            WHERE num_children IS NULL
            """,
            [str(parquet_path)],
        ).fetchall()
    cols: list[ColumnDescriptor] = []
    for name, phys, conv, logi, rep, _ in rows[:max_columns]:
        cols.append(
            ColumnDescriptor(
                name=str(name),
                data_type=_map_parquet_sql_type(phys, conv, logi),
                nullable=(str(rep or "").upper() != "REQUIRED"),
            )
        )
    return cols, len(rows) > max_columns


def _discover_duckdb_datasets(
    config: SchemaDiscoveryConfig,
    manifest_meta: Mapping[str, tuple[str, str, dict[str, str]]],
) -> list[DatasetSummary]:
    """List permitted relations and column counts from read-only DuckDB `information_schema`."""
    if config.duckdb_path is None or not config.duckdb_path.is_file() or not config.allowed_schemas:
        return []
    placeholders = ", ".join("?" for _ in config.allowed_schemas)
    with open_duckdb(config.duckdb_path, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT
                c.table_schema,
                c.table_name,
                COUNT(*)::INTEGER AS col_count
            FROM information_schema.columns AS c
            JOIN information_schema.tables AS t
              ON t.table_schema = c.table_schema
             AND t.table_name = c.table_name
            WHERE lower(c.table_schema) IN ({placeholders})
            GROUP BY c.table_schema, c.table_name
            ORDER BY c.table_schema, c.table_name
            """,
            list(config.allowed_schemas),
        ).fetchall()
    summaries: list[DatasetSummary] = []
    for schema_name, table_name, col_count in rows:
        schema_l = str(schema_name).lower()
        table_l = str(table_name).lower()
        if schema_l in FORBIDDEN_DISCOVERY_SCHEMAS:
            continue
        fq = f"{schema_l}.{table_l}"
        tier, desc, _ = manifest_meta.get(fq, ("", "", {}))
        summaries.append(
            DatasetSummary(
                dataset_id=fq,
                source_kind="duckdb",
                schema_name=schema_l,
                dataset_name=table_l,
                target=fq,
                sensitivity_tier=tier,
                description=desc,
                column_count=int(col_count),
            )
        )
    return summaries


def _discover_parquet_datasets(config: SchemaDiscoveryConfig) -> list[DatasetSummary]:
    """List Parquet datasets inside confined `parquet_roots` with footer-only column counts."""
    if not config.parquet_roots:
        return []
    seen: set[Path] = set()
    summaries: list[DatasetSummary] = []
    for root in config.parquet_roots:
        resolved_root = root.resolve()
        if not resolved_root.is_dir():
            continue
        for candidate in sorted(resolved_root.rglob("*.parquet")):
            try:
                resolved_file = candidate.resolve(strict=True)
            except OSError:
                continue
            if not resolved_file.is_file() or not resolved_file.is_relative_to(resolved_root):
                continue
            if resolved_file in seen:
                continue
            seen.add(resolved_file)
            try:
                cols, _ = _read_parquet_columns(resolved_file, config.max_columns)
                col_count = len(cols)
            except (duckdb.Error, OSError, ValueError):
                continue
            rel_label = resolved_file.relative_to(resolved_root).as_posix()
            summaries.append(
                DatasetSummary(
                    dataset_id=f"parquet:{resolved_file}",
                    source_kind="parquet",
                    schema_name=resolved_root.name,
                    dataset_name=rel_label,
                    target=str(resolved_file),
                    description=f"Parquet file under {resolved_root.name}/",
                    column_count=col_count,
                )
            )
    return summaries


def discover_datasets_with_meta(
    config: SchemaDiscoveryConfig,
    *,
    filter_text: str = "",
    source_kind: SchemaSourceKind | None = None,
) -> DatasetListResult:
    """Discover DuckDB `:ro` and Parquet datasets with fair cross-source budgeting and truncation metadata."""
    manifest_meta = _load_manifest_metadata(config.manifest_path)
    duck_items = _discover_duckdb_datasets(config, manifest_meta) if source_kind in (None, "duckdb") else []
    pq_items = _discover_parquet_datasets(config) if source_kind in (None, "parquet") else []

    needle = filter_text.strip().lower()
    if needle:
        duck_items = [
            item
            for item in duck_items
            if needle in item.dataset_id.lower()
            or needle in item.dataset_name.lower()
            or needle in item.description.lower()
        ]
        pq_items = [
            item
            for item in pq_items
            if needle in item.dataset_id.lower()
            or needle in item.dataset_name.lower()
            or needle in item.description.lower()
        ]

    total_available = len(duck_items) + len(pq_items)
    # Reserve budget for Parquet files so large DuckDB marts never starve local Parquet discovery.
    if source_kind is None and duck_items and pq_items:
        pq_quota = min(len(pq_items), max(16, config.max_datasets // 3))
        duck_quota = max(0, config.max_datasets - pq_quota)
        chosen_duck = duck_items[:duck_quota]
        remaining = config.max_datasets - len(chosen_duck)
        chosen_pq = pq_items[:remaining]
        combined = chosen_duck + chosen_pq
    else:
        combined = (duck_items + pq_items)[: config.max_datasets]

    return DatasetListResult(
        datasets=combined,
        count=len(combined),
        total_available=total_available,
        truncated=len(combined) < total_available,
    )


def discover_datasets(
    config: SchemaDiscoveryConfig,
    *,
    filter_text: str = "",
    source_kind: SchemaSourceKind | None = None,
) -> list[DatasetSummary]:
    """Discover permitted DuckDB `:ro` relations and Parquet files without reading row data."""
    return discover_datasets_with_meta(
        config,
        filter_text=filter_text,
        source_kind=source_kind,
    ).datasets


def describe_dataset(config: SchemaDiscoveryConfig, target: str) -> DatasetSchemaResult:
    """Return metadata-only columns and types for one DuckDB relation or confined Parquet file."""
    cleaned = target.strip()
    if not cleaned:
        raise ValueError("target must be non-empty.")

    # Handle explicit or relative Parquet file targets strictly inside `parquet_roots`.
    if cleaned.lower().endswith(".parquet") or "/" in cleaned or "\\" in cleaned or cleaned.startswith("parquet:"):
        pq_raw = cleaned[len("parquet:") :] if cleaned.startswith("parquet:") else cleaned
        pq_path = _resolve_confined_parquet(pq_raw, config.parquet_roots)
        cols, truncated = _read_parquet_columns(pq_path, config.max_columns)
        return DatasetSchemaResult(
            dataset=DatasetSummary(
                dataset_id=f"parquet:{pq_path}",
                source_kind="parquet",
                schema_name=pq_path.parent.name,
                dataset_name=pq_path.name,
                target=str(pq_path),
                description="Parquet dataset footer metadata",
                column_count=len(cols),
            ),
            columns=cols,
            truncated_columns=truncated,
        )

    # Otherwise resolve a permitted DuckDB relation (`schema.table` or unique `table`).
    if config.duckdb_path is None or not config.duckdb_path.is_file():
        raise FileNotFoundError(f"DuckDB snapshot unavailable for target {target!r}.")
    manifest_meta = _load_manifest_metadata(config.manifest_path)
    all_duck = _discover_duckdb_datasets(config, manifest_meta)
    norm = cleaned.lower()
    matches = [d for d in all_duck if d.target == norm or d.dataset_name == norm]
    if not matches:
        raise PermissionError(f"Dataset {target!r} is not in permitted schemas or does not exist.")
    if len(matches) > 1 and "." not in norm:
        options = ", ".join(m.target for m in matches[:5])
        raise ValueError(f"Ambiguous table name {target!r}; qualify as one of: {options}.")
    chosen = matches[0]
    with open_duckdb(config.duckdb_path, read_only=True) as con:
        col_rows = con.execute(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE lower(table_schema) = ? AND lower(table_name) = ?
            ORDER BY ordinal_position
            """,
            [chosen.schema_name, chosen.dataset_name],
        ).fetchall()
    _, _, col_descs = manifest_meta.get(chosen.target, ("", "", {}))
    cols = [
        ColumnDescriptor(
            name=str(cname),
            data_type=str(dtype),
            nullable=(str(nullable).upper() == "YES"),
            description=col_descs.get(str(cname).lower(), ""),
        )
        for cname, dtype, nullable in col_rows[: config.max_columns]
    ]
    return DatasetSchemaResult(
        dataset=chosen,
        columns=cols,
        truncated_columns=len(col_rows) > config.max_columns,
    )


def render_static_schema_catalog(
    config: SchemaDiscoveryConfig,
    *,
    output_path: Path | None = None,
) -> str:
    r"""Render a concise Markdown schema catalog for static (`Arm A`) IDE grounding."""
    datasets = discover_datasets(config)
    lines = ["# EduOSS Workspace Schema Catalog", ""]
    if not datasets:
        lines.append("No permitted DuckDB relations or Parquet files were discovered.")
    for ds in datasets:
        lines.append(f"## `{ds.target}` ({ds.source_kind})")
        if ds.description:
            lines.append(ds.description)
        try:
            detail = describe_dataset(config, ds.target)
        except (OSError, PermissionError, ValueError):
            lines.append("- Schema unavailable")
            lines.append("")
            continue
        col_summary = ", ".join(f"`{c.name}` ({c.data_type})" for c in detail.columns)
        lines.append(f"- Columns ({len(detail.columns)}): {col_summary or 'none'}")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
    return text
