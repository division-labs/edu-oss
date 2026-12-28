"""Canonical Bronze entity contract registry and deterministic codegen helpers.

Loads `contracts/canonical_entities.yaml` as the single abstract interface between
upstream campus extractors/adapters and Silver dbt models, replacing duplicated tier
sets across Python and SQL while driving Arrow/Pandera validation and typed dbt empty
relations for unpopulated optional/higher-tier feeds.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import pyarrow as pa
import yaml
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CANONICAL_ENTITIES_PATH = REPO_ROOT / "contracts" / "canonical_entities.yaml"
DEFAULT_DBT_EMPTY_RELATIONS_MACRO_PATH = (
    REPO_ROOT
    / "02-elt-and-orchestration"
    / "university_analytics"
    / "macros"
    / "_generated_canonical_empty_relations.sql"
)

_DECIMAL_RE = re.compile(r"^decimal\(\s*(\d+)\s*,\s*(\d+)\s*\)$", re.IGNORECASE)
_TEXT_PREFIX_RE = re.compile(r"^(?:varchar|character varying|text|char)(?:\(\d+\))?$", re.IGNORECASE)


class CanonicalColumnSpec(BaseModel):
    """Typed column definition inside a canonical Bronze entity contract."""

    name: str
    sql_type: str
    nullable: bool = True
    sensitivity: str | None = None
    description: str = ""


class CanonicalEntitySpec(BaseModel):
    """Typed Bronze entity contract mapping upstream data into Silver dbt."""

    schema_name: Literal["raw_sis", "raw_external", "raw_historical_census"]
    tier: Literal[1, 2, 3]
    optional: bool = False
    category: str
    grain: str
    primary_key: list[str] = Field(default_factory=list)
    csv_alias: str | None = None
    staging_models: list[str] = Field(default_factory=list)
    columns: list[CanonicalColumnSpec] = Field(default_factory=list)

    def column_names(self) -> set[str]:
        """Return lowercase set of declared canonical column names.

        Returns:
            Set of lowercase column identifiers declared on this entity.
        """
        return {col.name.lower() for col in self.columns}


class CanonicalEntitiesRegistry(BaseModel):
    """Top-level validated registry loaded from ``contracts/canonical_entities.yaml``."""

    version: str
    description: str = ""
    entities: dict[str, CanonicalEntitySpec]

    def get_entity(self, name: str) -> CanonicalEntitySpec | None:
        """Look up an entity contract by canonical lowercase name.

        Args:
            name: Canonical entity name (e.g. ``sis_person_identity``).

        Returns:
            Matching ``CanonicalEntitySpec`` or ``None`` if unknown.
        """
        return self.entities.get(name.strip().lower())

    def entities_for_tier(
        self,
        tier: int,
        *,
        schema_name: str | None = None,
        include_optional: bool = True,
    ) -> dict[str, CanonicalEntitySpec]:
        """Filter canonical entities active up to ``tier``.

        Args:
            tier: Progressive ingestion tier (``1``, ``2``, or ``3``).
            schema_name: Optional schema filter (e.g. ``"raw_sis"``).
            include_optional: Whether to include entities marked ``optional=True``.

        Returns:
            Ordered dictionary of matching entity names to specifications.
        """
        return {
            name: spec
            for name, spec in self.entities.items()
            if spec.tier <= tier
            and (schema_name is None or spec.schema_name == schema_name)
            and (include_optional or not spec.optional)
        }

    def csv_tables_for_tier(self, tier: int) -> set[str]:
        """Return expected ``raw_csv`` table aliases active for ``tier``.

        Args:
            tier: Progressive ingestion tier (``1``, ``2``, or ``3``).

        Returns:
            Lowercase set of ``raw_csv`` table names expected at ``tier``.
        """
        out: set[str] = set()
        for name, spec in self.entities.items():
            if spec.schema_name != "raw_sis" or spec.tier > tier:
                continue
            out.add((spec.csv_alias or name).lower())
        return out

    def staging_views_for_tier(self, tier: int) -> frozenset[str]:
        """Return ``stg_*`` dbt staging view names active for ``tier``.

        Args:
            tier: Progressive ingestion tier (``1``, ``2``, or ``3``).

        Returns:
            Frozen set of lowercase dbt staging model names.
        """
        views: set[str] = set()
        for spec in self.entities.values():
            if spec.schema_name == "raw_sis" and spec.tier <= tier:
                views.update(m.lower() for m in spec.staging_models)
        return frozenset(views)

    def external_staging_map(self) -> dict[str, tuple[str, str]]:
        """Map external dbt staging views to ``(schema_name, table_name)``.

        Returns:
            Dictionary mapping staging model name to its primary external Bronze source.
        """
        mapping: dict[str, tuple[str, str]] = {}
        for name, spec in self.entities.items():
            if spec.schema_name != "raw_external":
                continue
            for model_name in spec.staging_models:
                # Preserve deterministic first-declared primary relation per staging view.
                mapping.setdefault(model_name.lower(), (spec.schema_name, name.lower()))
        return mapping


def _sql_type_to_arrow(sql_type: str) -> pa.DataType:
    """Convert a DuckDB canonical SQL type string into a ``pyarrow.DataType``."""
    clean = sql_type.strip().lower()
    if clean in {"bigint", "int8"}:
        return pa.int64()
    if clean in {"integer", "int", "int4"}:
        return pa.int32()
    if clean in {"smallint", "int2"}:
        return pa.int16()
    if clean in {"double", "double precision", "float8", "real", "float4"}:
        return pa.float64()
    if clean in {"boolean", "bool"}:
        return pa.bool_()
    if clean == "date":
        return pa.date32()
    if clean == "time":
        return pa.time64("us")
    if clean == "timestamptz":
        return pa.timestamp("us", tz="UTC")
    if clean == "timestamp":
        return pa.timestamp("us")
    if dec_match := _DECIMAL_RE.fullmatch(clean):
        return pa.decimal128(int(dec_match.group(1)), int(dec_match.group(2)))
    if _TEXT_PREFIX_RE.fullmatch(clean):
        return pa.string()
    return pa.string()


def to_pyarrow_schema(
    entity_name: str,
    registry: CanonicalEntitiesRegistry | None = None,
) -> pa.Schema:
    """Build a ``pyarrow.Schema`` for ``entity_name`` from the canonical registry.

    Args:
        entity_name: Canonical entity identifier in ``contracts/canonical_entities.yaml``.
        registry: Optional preloaded ``CanonicalEntitiesRegistry``.

    Returns:
        Typed ``pyarrow.Schema`` with nullability flags matching the contract.

    Raises:
        KeyError: If ``entity_name`` is absent from the registry.
    """
    reg = load_canonical_entities() if registry is None else registry
    spec = reg.get_entity(entity_name)
    if spec is None:
        raise KeyError(f"Unknown canonical entity {entity_name!r}.")
    fields = [
        pa.field(col.name, _sql_type_to_arrow(col.sql_type), nullable=col.nullable)
        for col in spec.columns
    ]
    return pa.schema(fields)


def compile_pandera_schema(
    entity_name: str,
    registry: CanonicalEntitiesRegistry | None = None,
) -> Any:
    """Compile a ``pandera.DataFrameSchema`` directly from ``contracts/canonical_entities.yaml``.

    Shares one single schema source with optional ML and public-collector pipelines
    without requiring ``pandera`` in core Phase 1/2 environments.

    Args:
        entity_name: Canonical entity identifier in ``contracts/canonical_entities.yaml``.
        registry: Optional preloaded ``CanonicalEntitiesRegistry``.

    Returns:
        Configured ``pandera.DataFrameSchema`` instance.

    Raises:
        ImportError: If optional ``pandera`` package is not installed in the active venv.
        KeyError: If ``entity_name`` is absent from the registry.
    """
    try:
        import pandera.pandas as pa_df  # type: ignore[import-not-found]
    except ImportError:
        import pandera as pa_df  # type: ignore[import-not-found]

    reg = load_canonical_entities() if registry is None else registry
    spec = reg.get_entity(entity_name)
    if spec is None:
        raise KeyError(f"Unknown canonical entity {entity_name!r}.")

    # Map canonical DuckDB SQL types to Pandera/pandas-compatible dtype representations.
    cols: dict[str, Any] = {}
    for col in spec.columns:
        st = col.sql_type.strip().lower()
        if st in {"bigint", "integer", "smallint"}:
            dtype: object = "Int64" if col.nullable else int
        elif st in {"double", "double precision", "real"} or _DECIMAL_RE.fullmatch(st):
            dtype = float
        elif st in {"boolean", "bool"}:
            dtype = "boolean" if col.nullable else bool
        else:
            dtype = object
        cols[col.name] = pa_df.Column(dtype, nullable=col.nullable, coerce=True, required=True)
    return pa_df.DataFrameSchema(cols, strict=False, coerce=True)


@lru_cache(maxsize=4)
def _load_cached_registry(resolved_path: str) -> CanonicalEntitiesRegistry:
    raw = yaml.safe_load(Path(resolved_path).read_text(encoding="utf-8")) or {}
    return CanonicalEntitiesRegistry.model_validate(raw)


def load_canonical_entities(
    contracts_path: Path | None = None,
) -> CanonicalEntitiesRegistry:
    """Load and validate ``contracts/canonical_entities.yaml``.

    Args:
        contracts_path: Optional override path to the canonical entities YAML file.

    Returns:
        Validated ``CanonicalEntitiesRegistry`` instance.
    """
    target = DEFAULT_CANONICAL_ENTITIES_PATH if contracts_path is None else contracts_path
    return _load_cached_registry(str(target.resolve()))


def render_dbt_empty_relations_macro(
    registry: CanonicalEntitiesRegistry | None = None,
) -> str:
    """Render deterministic Jinja macros providing tier flags and typed empty relations.

    Compiled from ``contracts/canonical_entities.yaml`` so dbt never duplicates column
    lists or tier assignments when optional or higher-tier sources are unconfigured.

    Args:
        registry: Optional preloaded ``CanonicalEntitiesRegistry``.

    Returns:
        Formatted Jinja SQL macro file contents compatible with ``sqlfluff``.
    """
    reg = load_canonical_entities() if registry is None else registry
    lines: list[str] = [
        "{# AUTO-GENERATED by contract_registry.py from contracts/canonical_entities.yaml. Do not hand-edit. #}",
        "",
        "{% macro canonical_entity_tier(table_name) %}",
        "    {%- set tiers = {",
    ]
    for idx, (name, spec) in enumerate(reg.entities.items()):
        comma = "," if idx + 1 < len(reg.entities) else ""
        lines.append(f"        '{name}': {spec.tier}{comma}")
    lines.extend(
        [
            "    } -%}",
            "    {{- tiers.get(table_name, 3) -}}",
            "{% endmacro %}",
            "",
            "{% macro canonical_entity_is_optional(table_name) %}",
            "    {%- set opt_flags = {",
        ]
    )
    for idx, (name, spec) in enumerate(reg.entities.items()):
        comma = "," if idx + 1 < len(reg.entities) else ""
        flag = "true" if spec.optional else "false"
        lines.append(f"        '{name}': {flag}{comma}")
    lines.extend(
        [
            "    } -%}",
            "    {{- opt_flags.get(table_name, false) -}}",
            "{% endmacro %}",
            "",
            "{% macro canonical_empty_relation(table_name) %}",
        ]
    )
    for idx, (name, spec) in enumerate(reg.entities.items()):
        branch = "if" if idx == 0 else "elif"
        lines.append(f"    {{% {branch} table_name == '{name}' %}}")
        lines.append("        (")
        lines.append("            select")
        for c_idx, col in enumerate(spec.columns):
            comma = "," if c_idx + 1 < len(spec.columns) else ""
            lines.append(f"                cast(null as {col.sql_type.lower()}) as {col.name.lower()}{comma}")
        lines.append("            where 1 = 0")
        lines.append("        )")
    lines.extend(
        [
            "    {% else %}",
            "        {{ exceptions.raise_compiler_error(\"Unknown canonical entity '\" ~ table_name ~ \"' in contracts/canonical_entities.yaml.\") }}",
            "    {% endif %}",
            "{% endmacro %}",
            "",
        ]
    )
    return "\n".join(lines)


def sync_or_check_dbt_macro(
    macro_path: Path = DEFAULT_DBT_EMPTY_RELATIONS_MACRO_PATH,
    *,
    registry: CanonicalEntitiesRegistry | None = None,
    check_only: bool = False,
) -> bool:
    """Write or verify parity of ``_generated_canonical_empty_relations.sql``.

    Args:
        macro_path: Target dbt macro file path.
        registry: Optional preloaded ``CanonicalEntitiesRegistry``.
        check_only: When ``True``, check parity without writing to disk.

    Returns:
        ``True`` when file matches generated content (or after writing when ``check_only=False``).
    """
    rendered = render_dbt_empty_relations_macro(registry)
    if check_only:
        return macro_path.is_file() and macro_path.read_text(encoding="utf-8") == rendered
    macro_path.parent.mkdir(parents=True, exist_ok=True)
    macro_path.write_text(rendered, encoding="utf-8")
    return True
