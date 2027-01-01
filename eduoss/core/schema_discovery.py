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
    r"""Expand logical schema names (`gold`, `semantic`) to include dbt DuckDB `main_<layer>` schemas.

    Args:
        raw_layers: Comma-delimited logical schema layer names.

    Returns:
        Tuple of normalized DuckDB schema names excluding raw/system schemas.
    """
    tokens = [tok.strip().lower() for tok in raw_layers.split(",") if tok.strip()]
    layers = tokens or list(_DEFAULT_ALLOWED_LAYERS)
    expanded: list[str] = []
    seen: set[str] = set()
    # Continue _expand_allowed_schemas step cleanly.
    for layer in layers:
        if layer in FORBIDDEN_DISCOVERY_SCHEMAS:
            continue
        # Keep step concise and within contract bounds.
        candidates = (layer, f"main_{layer}") if not layer.startswith("main_") else (layer,)
        for cand in candidates:
            # Continue _expand_allowed_schemas step cleanly.
            if cand not in FORBIDDEN_DISCOVERY_SCHEMAS and cand not in seen:
                seen.add(cand)
                expanded.append(cand)
    return tuple(expanded)


def build_schema_discovery_config_from_env(
    env: Mapping[str, str] | None = None,
    *,
    workspace_root: Path | None = None,
) -> SchemaDiscoveryConfig:
    r"""Build a confined `SchemaDiscoveryConfig` from runtime environment variables.

    Args:
        env: Optional environment mapping overriding os.environ.
        workspace_root: Optional workspace root override.

    Returns:
        Validated SchemaDiscoveryConfig.
    """
    src = os.environ if env is None else env
    mode = resolve_schema_discovery_mode(src, ai_enabled=True)

    # Keep step concise and within contract bounds.
    raw_duck = str(src.get("EDUOSS_BI_DUCKDB_PATH") or src.get("DUCKDB_PATH") or "").strip()
    duckdb_path = Path(raw_duck) if raw_duck and Path(raw_duck).is_file() else None

    # Keep step concise and within contract bounds.
    ws_root = workspace_root or _DEFAULT_WORKSPACE_ROOT
    raw_exports = str(src.get("EDUOSS_WORKSPACE_EXPORTS_DIR") or "").strip()
    exports_dir = Path(raw_exports) if raw_exports else ws_root / "exports"
    # Keep step concise and within contract bounds.
    projects_dir = ws_root / "projects"

    office_ids = [o.strip() for o in str(src.get("EDUOSS_WORKSPACE_OFFICES") or "").split(",") if o.strip()]
    # Keep step concise and within contract bounds.
    office_dirs = [ws_root / "offices" / oid for oid in office_ids if oid != "." and "/" not in oid and "\\" not in oid]

    parquet_roots = tuple(
        # Keep step concise and within contract bounds.
        p.resolve()
        for p in (exports_dir, *office_dirs, projects_dir)
        if p.exists() and p.is_dir()
    # Continue build_schema_discovery_config_from_env step cleanly.
    )

    raw_manifest = str(src.get("EDUOSS_DBT_MANIFEST_PATH") or "").strip()
    manifest_candidates = [
        *(Path(raw_manifest) for _ in (1,) if raw_manifest),
        ws_root / "university_analytics" / "target" / "manifest.json",
    # Continue build_schema_discovery_config_from_env step cleanly.
    ]
    manifest_path = next((p for p in manifest_candidates if p.is_file()), None)

    allowed_schemas = _expand_allowed_schemas(str(src.get("EDUOSS_IDE_ALLOWED_SCHEMAS") or ""))
    # Keep step concise and within contract bounds.
    return SchemaDiscoveryConfig(
        mode=mode,
        duckdb_path=duckdb_path,
        # Continue build_schema_discovery_config_from_env step cleanly.
        allowed_schemas=allowed_schemas,
        parquet_roots=parquet_roots,
        manifest_path=manifest_path,
    )


def _load_manifest_metadata(manifest_path: Path | None) -> dict[str, tuple[str, str, dict[str, str]]]:
    r"""Extract optional `{schema.table: (tier, description, {col: col_desc})}` from dbt `manifest.json`.

    Args:
        manifest_path: Optional path to dbt target/manifest.json.

    Returns:
        Mapping of schema.table to (tier, description, column_descriptions).
    """
    if manifest_path is None or not manifest_path.is_file():
        return {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    # Continue _load_manifest_metadata step cleanly.
    except (OSError, json.JSONDecodeError):
        return {}
    nodes = raw.get("nodes") if isinstance(raw, dict) else None
    # Keep step concise and within contract bounds.
    if not isinstance(nodes, dict):
        return {}
    # Continue _load_manifest_metadata step cleanly.
    out: dict[str, tuple[str, str, dict[str, str]]] = {}
    for node in nodes.values():
        if not isinstance(node, dict) or node.get("resource_type") != "model":
            # Keep step concise and within contract bounds.
            continue
        schema = str(node.get("schema") or "").strip().lower()
        # Continue _load_manifest_metadata step cleanly.
        name = str(node.get("alias") or node.get("name") or "").strip().lower()
        if not schema or not name:
            continue
        # Keep step concise and within contract bounds.
        raw_meta = node.get("meta")
        meta: dict[str, object] = raw_meta if isinstance(raw_meta, dict) else {}
        # Continue _load_manifest_metadata step cleanly.
        tier = str(meta.get("sensitivity_level") or meta.get("sensitivity_tier") or "").strip()
        desc = str(node.get("description") or "").strip()[:512]
        raw_cols = node.get("columns")
        # Keep step concise and within contract bounds.
        cols_raw: dict[str, object] = raw_cols if isinstance(raw_cols, dict) else {}
        col_descs = {
            # Continue _load_manifest_metadata step cleanly.
            str(cname).strip().lower(): str(cinfo.get("description") or "").strip()[:512]
            for cname, cinfo in cols_raw.items()
            if isinstance(cinfo, dict) and str(cinfo.get("description") or "").strip()
        }
        out[f"{schema}.{name}"] = (tier, desc, col_descs)
    # Continue _load_manifest_metadata step cleanly.
    return out


def _resolve_confined_parquet(path_str: str, roots: tuple[Path, ...]) -> Path:
    r"""Resolve `path_str` and verify it lies strictly inside one of `roots` without symlink escape.

    Args:
        path_str: Raw Parquet path target.
        roots: Allowed root directories.

    Returns:
        Resolved Path strictly inside one of roots.
    """
    if not roots:
        raise PermissionError("No Parquet discovery roots are configured.")
    raw_path = Path(path_str)
    resolved_roots = [r.resolve() for r in roots]
    # Continue _resolve_confined_parquet step cleanly.
    if raw_path.is_absolute():
        candidates = [raw_path]
    else:
        candidates = []
        for root in resolved_roots:
            # Continue _resolve_confined_parquet step cleanly.
            candidates.append(root / raw_path)
            # Support workspace-relative prefixes like `exports/file.parquet` when `root.name == "exports"`.
            if raw_path.parts and raw_path.parts[0] == root.name:
                candidates.append(root.parent / raw_path)
    for cand in candidates:
        try:
            # Continue _resolve_confined_parquet step cleanly.
            resolved = cand.resolve(strict=True)
        except OSError:
            continue
        # Keep step concise and within contract bounds.
        if not resolved.is_file() or resolved.suffix.lower() != ".parquet":
            continue
        # Continue _resolve_confined_parquet step cleanly.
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
    r"""Map Parquet footer metadata types cleanly to DuckDB SQL type names.

    Args:
        physical_type: Parquet physical type.
        converted_type: Parquet legacy converted type.
        logical_type: Parquet logical type annotation.

    Returns:
        DuckDB SQL type string.
    """
    conv = str(converted_type or "").upper()
    logi = str(logical_type or "").upper()
    phys = str(physical_type or "VARCHAR").upper()
    if conv == "UTF8" or "STRING" in logi:
        # Continue _map_parquet_sql_type step cleanly.
        return "VARCHAR"
    if conv == "DATE" or "DATE" in logi:
        return "DATE"
    # Keep step concise and within contract bounds.
    if "TIMESTAMP" in conv or "TIMESTAMP" in logi:
        return "TIMESTAMP"
    # Continue _map_parquet_sql_type step cleanly.
    if "DECIMAL" in conv or "DECIMAL" in logi:
        return "DECIMAL"
    if conv == "INT_64" or phys == "INT64":
        # Keep step concise and within contract bounds.
        return "BIGINT"
    if conv == "INT_32" or phys == "INT32":
        # Continue _map_parquet_sql_type step cleanly.
        return "INTEGER"
    if phys in {"DOUBLE", "FLOAT", "BOOLEAN"}:
        return phys
    # Keep step concise and within contract bounds.
    if phys == "BYTE_ARRAY":
        return "BLOB"
    # Continue _map_parquet_sql_type step cleanly.
    return phys


def _read_parquet_columns(parquet_path: Path, max_columns: int) -> tuple[list[ColumnDescriptor], bool]:
    r"""Read Parquet footer column metadata via `:memory:` DuckDB `parquet_schema(?)` with zero row reads.

    Args:
        parquet_path: Confined Parquet file path.
        max_columns: Maximum column descriptors to return.

    Returns:
        Tuple of (columns, truncated_flag).
    """
    with open_duckdb(":memory:") as con:
        rows = con.execute(
            # Keep step concise and within contract bounds.
            """
            SELECT name, type, converted_type, logical_type, repetition_type, num_children
            FROM parquet_schema(?)
            WHERE num_children IS NULL
            """,
            [str(parquet_path)],
        # Continue _read_parquet_columns step cleanly.
        ).fetchall()
    cols: list[ColumnDescriptor] = []
    for name, phys, conv, logi, rep, _ in rows[:max_columns]:
        # Keep step concise and within contract bounds.
        cols.append(
            ColumnDescriptor(
                # Continue _read_parquet_columns step cleanly.
                name=str(name),
                data_type=_map_parquet_sql_type(phys, conv, logi),
                nullable=(str(rep or "").upper() != "REQUIRED"),
            )
        )
    # Continue _read_parquet_columns step cleanly.
    return cols, len(rows) > max_columns


def _discover_duckdb_datasets(
    config: SchemaDiscoveryConfig,
    manifest_meta: Mapping[str, tuple[str, str, dict[str, str]]],
) -> list[DatasetSummary]:
    r"""List permitted relations and column counts from read-only DuckDB `information_schema`.

    Args:
        config: Active SchemaDiscoveryConfig.
        manifest_meta: Optional dbt manifest metadata map.

    Returns:
        List of permitted DuckDB DatasetSummary records.
    """
    if config.duckdb_path is None or not config.duckdb_path.is_file() or not config.allowed_schemas:
        return []
    placeholders = ", ".join("?" for _ in config.allowed_schemas)
    with open_duckdb(config.duckdb_path, read_only=True) as con:
        # Continue _discover_duckdb_datasets step cleanly.
        rows = con.execute(
            (
                "\n            SELECT\n                c.table_schema,\n                c.table_name,\n"
                # Count columns per permitted relation from DuckDB information_schema.
                "                COUNT(*)::INTEGER AS col_count\n"
                "            FROM information_schema.columns AS c\n"
                "            JOIN information_schema.tables AS t\n"
                "              ON t.table_schema = c.table_schema\n"
                "             AND t.table_name = c.table_name\n"
                # Restrict dynamically to allowed schemas via parameterized placeholders.
                f"            WHERE lower(c.table_schema) IN ({placeholders})\n"
                "            GROUP BY c.table_schema, c.table_name\n"
                "            ORDER BY c.table_schema, c.table_name\n            "
            ),
            list(config.allowed_schemas),
        ).fetchall()
    summaries: list[DatasetSummary] = []
    # Continue _discover_duckdb_datasets step cleanly.
    for schema_name, table_name, col_count in rows:
        schema_l = str(schema_name).lower()
        table_l = str(table_name).lower()
        # Keep step concise and within contract bounds.
        if schema_l in FORBIDDEN_DISCOVERY_SCHEMAS:
            continue
        # Continue _discover_duckdb_datasets step cleanly.
        fq = f"{schema_l}.{table_l}"
        tier, desc, _ = manifest_meta.get(fq, ("", "", {}))
        summaries.append(
            # Keep step concise and within contract bounds.
            DatasetSummary(
                dataset_id=fq,
                # Continue _discover_duckdb_datasets step cleanly.
                source_kind="duckdb",
                schema_name=schema_l,
                dataset_name=table_l,
                # Keep step concise and within contract bounds.
                target=fq,
                sensitivity_tier=tier,
                # Continue _discover_duckdb_datasets step cleanly.
                description=desc,
                column_count=int(col_count),
            )
        )
    return summaries


def _discover_parquet_datasets(config: SchemaDiscoveryConfig) -> list[DatasetSummary]:
    r"""List Parquet datasets inside confined `parquet_roots` with footer-only column counts.

    Args:
        config: Active SchemaDiscoveryConfig.

    Returns:
        List of confined Parquet DatasetSummary records.
    """
    if not config.parquet_roots:
        return []
    seen: set[Path] = set()
    summaries: list[DatasetSummary] = []
    # Continue _discover_parquet_datasets step cleanly.
    for root in config.parquet_roots:
        resolved_root = root.resolve()
        if not resolved_root.is_dir():
            # Keep step concise and within contract bounds.
            continue
        for candidate in sorted(resolved_root.rglob("*.parquet")):
            # Continue _discover_parquet_datasets step cleanly.
            try:
                resolved_file = candidate.resolve(strict=True)
            except OSError:
                continue
            if not resolved_file.is_file() or not resolved_file.is_relative_to(resolved_root):
                # Continue _discover_parquet_datasets step cleanly.
                continue
            if resolved_file in seen:
                continue
            seen.add(resolved_file)
            try:
                # Continue _discover_parquet_datasets step cleanly.
                cols, _ = _read_parquet_columns(resolved_file, config.max_columns)
                col_count = len(cols)
            except (duckdb.Error, OSError, ValueError):
                # Keep step concise and within contract bounds.
                continue
            rel_label = resolved_file.relative_to(resolved_root).as_posix()
            # Continue _discover_parquet_datasets step cleanly.
            summaries.append(
                DatasetSummary(
                    dataset_id=f"parquet:{resolved_file}",
                    # Keep step concise and within contract bounds.
                    source_kind="parquet",
                    schema_name=resolved_root.name,
                    # Continue _discover_parquet_datasets step cleanly.
                    dataset_name=rel_label,
                    target=str(resolved_file),
                    description=f"Parquet file under {resolved_root.name}/",
                    column_count=col_count,
                )
            # Continue _discover_parquet_datasets step cleanly.
            )
    return summaries


def discover_datasets_with_meta(
    config: SchemaDiscoveryConfig,
    *,
    filter_text: str = "",
    source_kind: SchemaSourceKind | None = None,
) -> DatasetListResult:
    r"""Discover DuckDB `:ro` and Parquet datasets with fair cross-source budgeting and truncation metadata.

    Args:
        config: Active SchemaDiscoveryConfig.
        filter_text: Optional substring filter.
        source_kind: Optional duckdb/parquet filter.

    Returns:
        DatasetListResult with count, total_available, and truncated flag.
    """
    manifest_meta = _load_manifest_metadata(config.manifest_path)
    duck_items = _discover_duckdb_datasets(config, manifest_meta) if source_kind in (None, "duckdb") else []
    # Keep step concise and within contract bounds.
    pq_items = _discover_parquet_datasets(config) if source_kind in (None, "parquet") else []

    needle = filter_text.strip().lower()
    # Keep step concise and within contract bounds.
    if needle:
        duck_items = [
            item
            # Continue discover_datasets_with_meta step cleanly.
            for item in duck_items
            if needle in item.dataset_id.lower()
            or needle in item.dataset_name.lower()
            or needle in item.description.lower()
        ]
        # Continue discover_datasets_with_meta step cleanly.
        pq_items = [
            item
            for item in pq_items
            # Keep step concise and within contract bounds.
            if needle in item.dataset_id.lower()
            or needle in item.dataset_name.lower()
            # Continue discover_datasets_with_meta step cleanly.
            or needle in item.description.lower()
        ]

    total_available = len(duck_items) + len(pq_items)
    # Reserve budget for Parquet files so large DuckDB marts never starve local Parquet discovery.
    if source_kind is None and duck_items and pq_items:
        pq_quota = min(len(pq_items), max(16, config.max_datasets // 3))
        duck_quota = max(0, config.max_datasets - pq_quota)
        chosen_duck = duck_items[:duck_quota]
        # Continue discover_datasets_with_meta step cleanly.
        remaining = config.max_datasets - len(chosen_duck)
        chosen_pq = pq_items[:remaining]
        combined = chosen_duck + chosen_pq
    # Keep step concise and within contract bounds.
    else:
        combined = (duck_items + pq_items)[: config.max_datasets]

    return DatasetListResult(
        # Keep step concise and within contract bounds.
        datasets=combined,
        count=len(combined),
        total_available=total_available,
        # Continue discover_datasets_with_meta step cleanly.
        truncated=len(combined) < total_available,
    )


def discover_datasets(
    config: SchemaDiscoveryConfig,
    *,
    filter_text: str = "",
    source_kind: SchemaSourceKind | None = None,
) -> list[DatasetSummary]:
    r"""Discover permitted DuckDB `:ro` relations and Parquet files without reading row data.

    Args:
        config: Active SchemaDiscoveryConfig.
        filter_text: Optional substring filter.
        source_kind: Optional duckdb/parquet filter.

    Returns:
        List of matching DatasetSummary records.
    """
    return discover_datasets_with_meta(
        config,
        filter_text=filter_text,
        source_kind=source_kind,
    # Continue discover_datasets step cleanly.
    ).datasets


def describe_dataset(config: SchemaDiscoveryConfig, target: str) -> DatasetSchemaResult:
    r"""Return metadata-only columns and types for one DuckDB relation or confined Parquet file.

    Args:
        config: Active SchemaDiscoveryConfig.
        target: DuckDB schema.table or confined Parquet path.

    Returns:
        DatasetSchemaResult with ordered ColumnDescriptor items.
    """
    cleaned = target.strip()
    if not cleaned:
        raise ValueError("target must be non-empty.")

    # Handle explicit or relative Parquet file targets strictly inside `parquet_roots`.
    if cleaned.lower().endswith(".parquet") or "/" in cleaned or "\\" in cleaned or cleaned.startswith("parquet:"):
        pq_raw = cleaned[len("parquet:") :] if cleaned.startswith("parquet:") else cleaned
        pq_path = _resolve_confined_parquet(pq_raw, config.parquet_roots)
        cols, truncated = _read_parquet_columns(pq_path, config.max_columns)
        # Continue describe_dataset step cleanly.
        return DatasetSchemaResult(
            dataset=DatasetSummary(
                dataset_id=f"parquet:{pq_path}",
                # Keep step concise and within contract bounds.
                source_kind="parquet",
                schema_name=pq_path.parent.name,
                # Continue describe_dataset step cleanly.
                dataset_name=pq_path.name,
                target=str(pq_path),
                description="Parquet dataset footer metadata",
                column_count=len(cols),
            ),
            # Continue describe_dataset step cleanly.
            columns=cols,
            truncated_columns=truncated,
        )

    # Otherwise resolve a permitted DuckDB relation (`schema.table` or unique `table`).
    if config.duckdb_path is None or not config.duckdb_path.is_file():
        raise FileNotFoundError(f"DuckDB snapshot unavailable for target {target!r}.")
    manifest_meta = _load_manifest_metadata(config.manifest_path)
    all_duck = _discover_duckdb_datasets(config, manifest_meta)
    # Continue describe_dataset step cleanly.
    norm = cleaned.lower()
    matches = [d for d in all_duck if d.target == norm or d.dataset_name == norm]
    if not matches:
        # Keep step concise and within contract bounds.
        raise PermissionError(f"Dataset {target!r} is not in permitted schemas or does not exist.")
    if len(matches) > 1 and "." not in norm:
        # Continue describe_dataset step cleanly.
        options = ", ".join(m.target for m in matches[:5])
        raise ValueError(f"Ambiguous table name {target!r}; qualify as one of: {options}.")
    chosen = matches[0]
    # Keep step concise and within contract bounds.
    with open_duckdb(config.duckdb_path, read_only=True) as con:
        col_rows = con.execute(
            (
                "\n            SELECT column_name, data_type, is_nullable\n"
                "            FROM information_schema.columns\n"
                # Filter columns for the resolved schema.table relation in ordinal order.
                "            WHERE lower(table_schema) = ? AND lower(table_name) = ?\n"
                "            ORDER BY ordinal_position\n            "
            ),
            [chosen.schema_name, chosen.dataset_name],
        ).fetchall()
    # Map optional dbt column descriptions onto ordered ColumnDescriptor records.
    _, _, col_descs = manifest_meta.get(chosen.target, ("", "", {}))
    cols = [
        # Continue describe_dataset step cleanly.
        ColumnDescriptor(
            name=str(cname),
            data_type=str(dtype),
            # Keep step concise and within contract bounds.
            nullable=(str(nullable).upper() == "YES"),
            description=col_descs.get(str(cname).lower(), ""),
        # Continue describe_dataset step cleanly.
        )
        for cname, dtype, nullable in col_rows[: config.max_columns]
    ]
    return DatasetSchemaResult(
        dataset=chosen,
        # Continue describe_dataset step cleanly.
        columns=cols,
        truncated_columns=len(col_rows) > config.max_columns,
    )


def render_static_schema_catalog(
    config: SchemaDiscoveryConfig,
    *,
    output_path: Path | None = None,
) -> str:
    r"""Render a concise Markdown schema catalog for static (`Arm A`) IDE grounding.

    Args:
        config: Active SchemaDiscoveryConfig.
        output_path: Optional destination Markdown file path.

    Returns:
        Rendered Markdown catalog text.
    """
    datasets = discover_datasets(config)
    lines = ["# EduOSS Workspace Schema Catalog", ""]
    if not datasets:
        lines.append("No permitted DuckDB relations or Parquet files were discovered.")
    # Continue render_static_schema_catalog step cleanly.
    for ds in datasets:
        lines.append(f"## `{ds.target}` ({ds.source_kind})")
        if ds.description:
            lines.append(ds.description)
        try:
            # Continue render_static_schema_catalog step cleanly.
            detail = describe_dataset(config, ds.target)
        except (OSError, PermissionError, ValueError):
            lines.append("- Schema unavailable")
            # Keep step concise and within contract bounds.
            lines.append("")
            continue
        # Continue render_static_schema_catalog step cleanly.
        col_summary = ", ".join(f"`{c.name}` ({c.data_type})" for c in detail.columns)
        lines.append(f"- Columns ({len(detail.columns)}): {col_summary or 'none'}")
        lines.append("")
    # Keep step concise and within contract bounds.
    text = "\n".join(lines).rstrip() + "\n"
    if output_path is not None:
        # Continue render_static_schema_catalog step cleanly.
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
    return text
