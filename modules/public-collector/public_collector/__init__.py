"""Isolated L1_Public Higher-Ed & Geospatial Enrichment Collector for edu-oss.

Publishes immutable Zstd Parquet snapshots plus a SHA-256 ``manifest.json``
into ``data/public_benchmarks/`` (and optionally MinIO ``lakehouse-public-benchmarks/``).
Contains zero imports from ``02-elt-and-orchestration/`` and never touches student PII.
"""

from __future__ import annotations

from public_collector.collector import (
    DEFAULT_BENCHMARK_DIR,
    DEFAULT_PUBLIC_BUCKET,
    collect_public_enrichment,
    verify_public_manifest,
)
from public_collector.contracts import (
    ALLOWED_QUERY_KEY_NAMES,
    CollectorMode,
    PublicArtifactEntry,
    PublicCollectorConfig,
    PublicDatasetManifest,
    PublicSourceSpec,
    validate_bls_post_payload,
    validate_public_query_params,
)

__all__ = [
    "ALLOWED_QUERY_KEY_NAMES",
    "CollectorMode",
    "DEFAULT_BENCHMARK_DIR",
    "DEFAULT_PUBLIC_BUCKET",
    "PublicArtifactEntry",
    "PublicCollectorConfig",
    "PublicDatasetManifest",
    "PublicSourceSpec",
    "collect_public_enrichment",
    "validate_bls_post_payload",
    "validate_public_query_params",
    "verify_public_manifest",
]
