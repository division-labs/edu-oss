"""Pydantic v2 contracts for database-agnostic IDE schema discovery and A/B evaluation."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from eduoss.core.env import SchemaDiscoveryMode

SchemaSourceKind = Literal["duckdb", "parquet"]

FORBIDDEN_DISCOVERY_SCHEMAS: frozenset[str] = frozenset(
    {
        "raw_sis",
        "raw_external",
        "pg_catalog",
        "information_schema",
        "temp",
    }
)


class ColumnDescriptor(BaseModel):
    """Metadata-only descriptor for one column in a DuckDB relation or Parquet dataset."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=256)
    data_type: str = Field(..., min_length=1, max_length=128)
    nullable: bool | None = None
    description: str = Field(default="", max_length=512)


class DatasetSummary(BaseModel):
    """Metadata-only summary for one discoverable DuckDB relation or Parquet file."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: str = Field(..., min_length=1, max_length=512)
    source_kind: SchemaSourceKind
    schema_name: str = Field(default="", max_length=128)
    dataset_name: str = Field(..., min_length=1, max_length=256)
    target: str = Field(..., min_length=1, max_length=512)
    sensitivity_tier: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=512)
    column_count: int = Field(default=0, ge=0, le=10000)


class DatasetSchemaResult(BaseModel):
    """Full metadata-only schema result for one inspected DuckDB relation or Parquet dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset: DatasetSummary
    columns: list[ColumnDescriptor] = Field(default_factory=list)
    truncated_columns: bool = False


class DatasetListResult(BaseModel):
    """Metadata-only dataset listing with total availability and truncation indicators."""

    model_config = ConfigDict(extra="forbid")

    datasets: list[DatasetSummary] = Field(default_factory=list)
    count: int = Field(default=0, ge=0)
    total_available: int = Field(default=0, ge=0)
    truncated: bool = False


class SchemaDiscoveryConfig(BaseModel):
    """Confinement and RBAC scope configuration for database-agnostic IDE schema discovery."""

    model_config = ConfigDict(extra="forbid")

    mode: SchemaDiscoveryMode = "mcp_single"
    duckdb_path: Path | None = None
    allowed_schemas: tuple[str, ...] = (
        "main_gold",
        "main_semantic",
        "gold",
        "semantic",
        "snapshots",
    )
    parquet_roots: tuple[Path, ...] = ()
    manifest_path: Path | None = None
    max_datasets: int = Field(default=128, ge=1, le=500)
    max_columns: int = Field(default=200, ge=1, le=1000)

    @field_validator("allowed_schemas")
    @classmethod
    def _reject_forbidden_schemas(cls, schemas: tuple[str, ...]) -> tuple[str, ...]:
        """Filter forbidden raw/internal schemas and deduplicate allowed schema names.

        Args:
            schemas: Candidate schema name tuple.

        Returns:
            Deduplicated tuple excluding forbidden raw/system schemas.
        """
        # Normalize schema tokens and drop forbidden raw_sis/raw_external/system schemas.
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in schemas:
            name = raw.strip().lower()
            # Skip blank or restricted schemas before deduplicating.
            if not name or name in FORBIDDEN_DISCOVERY_SCHEMAS:
                continue
            # Preserve first-seen ordering while deduplicating schema names.
            if name not in seen:
                seen.add(name)
                cleaned.append(name)
        return tuple(cleaned)


class DiscoverSchemaInput(BaseModel):
    """Input schema for the single-tool (`discover_schema`) MCP surface."""

    model_config = ConfigDict(extra="forbid")

    target: str = Field(default="", max_length=512)
    filter: str = Field(default="", max_length=128)

    @field_validator("target", "filter", mode="before")
    @classmethod
    def _strip_text(cls, val: object) -> str:
        return "" if val is None else str(val).strip()


class ListDatasetsInput(BaseModel):
    """Input schema for the split-tool `list_datasets` MCP surface."""

    model_config = ConfigDict(extra="forbid")

    filter: str = Field(default="", max_length=128)
    source: SchemaSourceKind | None = None

    @field_validator("filter", mode="before")
    @classmethod
    def _strip_filter(cls, val: object) -> str:
        return "" if val is None else str(val).strip()


class DescribeSchemaInput(BaseModel):
    """Input schema for the split-tool `describe_schema` MCP surface."""

    model_config = ConfigDict(extra="forbid")

    target: str = Field(..., min_length=1, max_length=512)

    @field_validator("target", mode="before")
    @classmethod
    def _strip_target(cls, val: object) -> str:
        """Normalize and require a non-empty dataset target string.

        Args:
            val: Raw target argument.

        Returns:
            Stripped non-empty dataset target string.
        """
        # Reject None or whitespace-only target inputs cleanly.
        if val is None:
            raise ValueError("target is required.")
        cleaned = str(val).strip()
        # Ensure at least one non-whitespace character remains after stripping.
        if not cleaned:
            raise ValueError("target must be non-empty.")
        return cleaned
