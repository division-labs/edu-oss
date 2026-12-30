"""Standalone CLI and Python runner publishing immutable L1_Public Parquet + SHA-256 manifest.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from public_collector.contracts import (
    PublicArtifactEntry,
    PublicCollectorConfig,
    PublicDatasetManifest,
    normalize_collector_mode,
)
from public_collector.http_client import FetchJsonFn, PostJsonFn, default_fetch_json, default_post_json
from public_collector.sources import ALL_PUBLIC_SOURCES, PublicEnrichmentSource

DEFAULT_BENCHMARK_DIR = Path("data/public_benchmarks")
DEFAULT_PUBLIC_BUCKET = "lakehouse-public-benchmarks"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_parquet_table(path: Path, rows: list[dict[str, Any]]) -> tuple[int, tuple[str, ...]]:
    table = pa.Table.from_pylist(rows)
    pq.write_table(table, path, compression="zstd")
    return int(table.num_rows), tuple(str(name) for name in table.column_names)


def _parse_csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    parts = tuple(p.strip() for p in raw.split(",") if p.strip())
    return parts or default


def _opt_path_env(name: str) -> Path | None:
    raw = os.getenv(name, "").strip()
    return Path(raw) if raw else None


def collect_public_enrichment(
    cfg: PublicCollectorConfig | None = None,
    *,
    sources: tuple[PublicEnrichmentSource, ...] = ALL_PUBLIC_SOURCES,
    fetcher: FetchJsonFn = default_fetch_json,
    poster: PostJsonFn = default_post_json,
    minio_client: Any = None,
) -> PublicDatasetManifest:
    """Publish immutable L1_Public Parquet files and SHA-256 manifest.json into ``cfg.output_dir``."""
    config = cfg or PublicCollectorConfig(
        mode=normalize_collector_mode(None),
        output_dir=Path(os.getenv("EDUOSS_PUBLIC_BENCHMARKS_DIR", str(DEFAULT_BENCHMARK_DIR))),
        campus_lat=float(os.getenv("EDUOSS_CAMPUS_LAT", "39.9612")),
        campus_lon=float(os.getenv("EDUOSS_CAMPUS_LON", "-82.9988")),
        state_fips=_parse_csv_env("EDUOSS_PUBLIC_STATE_FIPS", ("39",)),
        home_unitid=os.getenv("EDUOSS_HOME_UNITID", "").strip(),
        peer_unitids=_parse_csv_env("EDUOSS_PEER_UNITIDS", ()),
        acs_year=int(os.getenv("EDUOSS_ACS_YEAR", "2023")),
        ccd_year=int(os.getenv("EDUOSS_CCD_YEAR", "2022")),
        ruca_csv_path=_opt_path_env("EDUOSS_RUCA_CSV"),
        svi_csv_path=_opt_path_env("EDUOSS_SVI_CSV"),
        ceeb_nces_csv_path=_opt_path_env("EDUOSS_CEEB_NCES_CSV"),
        wiche_csv_path=_opt_path_env("EDUOSS_WICHE_CSV"),
        geocode_input_csv_path=_opt_path_env("EDUOSS_GEOCODE_INPUT_CSV"),
        census_api_key=os.getenv("CENSUS_API_KEY", "").strip(),
        scorecard_api_key=os.getenv("SCORECARD_API_KEY", "").strip(),
        bls_api_key=os.getenv("BLS_API_KEY", "").strip(),
        upload_to_minio=os.getenv("EDUOSS_PUBLIC_UPLOAD_MINIO", "false").strip().lower() in {"1", "true", "yes"},
        minio_bucket=os.getenv("MINIO_BUCKET_PUBLIC_BENCHMARKS", DEFAULT_PUBLIC_BUCKET),
    )

    out_dir = config.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(UTC).isoformat()

    if config.mode == "off":
        manifest = PublicDatasetManifest(
            collector_mode="off",
            collector_status="collector_off",
            generated_at_utc=generated_at,
            campus_lat=config.campus_lat,
            campus_lon=config.campus_lon,
            artifacts=(),
            warnings=("EDUOSS_ENABLE_PUBLIC_APIS=off; public enrichment collector disabled by campus policy.",),
        )
        (out_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return manifest

    artifacts: list[PublicArtifactEntry] = []
    warnings: list[str] = []
    degraded = False

    for src in sources:
        spec = src.spec(config)
        tables, mode_used, warn = src.collect(config, fetcher=fetcher, poster=poster)
        if warn:
            warnings.append(warn)
            degraded = True
        for table_name, rows in tables.items():
            file_name = f"{table_name}.parquet"
            target_path = out_dir / file_name
            row_count, cols = _write_parquet_table(target_path, rows)
            digest = _sha256_file(target_path)
            artifacts.append(
                PublicArtifactEntry(
                    table_name=table_name,
                    file_name=file_name,
                    source_id=spec.source_id,
                    vintage=spec.vintage,
                    mode_used="live" if mode_used == "live" else "cached",
                    row_count=row_count,
                    sha256=digest,
                    byte_size=target_path.stat().st_size,
                    columns=cols,
                )
            )

    manifest = PublicDatasetManifest(
        collector_mode=config.mode,
        collector_status="degraded_cached_fallback" if degraded else "ready",
        generated_at_utc=generated_at,
        campus_lat=config.campus_lat,
        campus_lon=config.campus_lon,
        artifacts=tuple(artifacts),
        warnings=tuple(warnings),
    )
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")

    if config.upload_to_minio and minio_client is not None:
        bucket = config.minio_bucket
        if not minio_client.bucket_exists(bucket):
            minio_client.make_bucket(bucket)
        for art in artifacts:
            minio_client.fput_object(bucket, f"latest/{art.file_name}", str(out_dir / art.file_name))
        minio_client.fput_object(bucket, "latest/manifest.json", str(manifest_path))

    return manifest


def verify_public_manifest(benchmark_dir: Path) -> PublicDatasetManifest:
    """Load and cryptographically verify every Parquet artifact listed in ``manifest.json``."""
    manifest_path = benchmark_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing public enrichment manifest: {manifest_path}")
    manifest = PublicDatasetManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    for art in manifest.artifacts:
        fpath = benchmark_dir / art.file_name
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing L1_Public Parquet artifact listed in manifest: {fpath}")
        actual = _sha256_file(fpath)
        if actual != art.sha256:
            raise ValueError(
                f"SHA-256 checksum mismatch for {art.file_name}: expected {art.sha256}, got {actual}"
            )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated L1_Public enrichment collector.")
    parser.add_argument("--mode", choices=("cached", "live", "off"), default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    mode = normalize_collector_mode(args.mode)
    out_dir = args.output_dir or Path(os.getenv("EDUOSS_PUBLIC_BENCHMARKS_DIR", str(DEFAULT_BENCHMARK_DIR)))
    cfg = PublicCollectorConfig(mode=mode, output_dir=out_dir)
    manifest = collect_public_enrichment(cfg)
    print(json.dumps({"status": manifest.collector_status, "artifacts": len(manifest.artifacts), "output_dir": str(out_dir)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
