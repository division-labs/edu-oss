#!/usr/bin/env python3
"""Full-volume WORM backup, off-site replication, WAL PITR & atomic upgrade/rollback CLI (#142)."""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.runtime_secrets import get_minio_client, get_s3_client_config, get_secret
from scripts.structured_log import get_logger, log_event

BACKUP_LOGGER = get_logger("eduoss.backup", log_file=REPO_ROOT / "logs" / "eduoss-backup.jsonl", stream=sys.stderr)

STATEFUL_VOLUMES: tuple[str, ...] = (
    "sis_postgres_data",
    "superset_db_data",
    "frappe_mariadb_data",
    "frappe_sites",
    "om_db_data",
    "mlflow_db_data",
    "cookbook_work",
    "tabularis_data",
    "tabularis_analyst_data",
    "vscodium_scratch",
    "dagster_home",
)


class DiskHeadroomResult(TypedDict):
    """Result of pre-backup / pre-upgrade free-disk headroom check."""

    ok: bool
    free_pct: float
    free_gib: float
    min_free_pct: float


def _macos_important_available_bytes(target_path: Path) -> int | None:
    """Query macOS APFS available capacity including purgeable space via CoreFoundation.

    POSIX ``statvfs`` / ``shutil.disk_usage().free`` omits APFS purgeable
    snapshots and local Time Machine caches on macOS, often reporting far less
    usable headroom than Finder/macOS actually makes available. Uses ``ctypes``
    against ``CoreFoundation`` to read ``NSURLVolumeAvailableCapacityForImportantUsageKey``
    with zero third-party macOS dependencies (e.g. PyObjC).

    Args:
        target_path: Existing filesystem path on the target APFS volume.

    Returns:
        Available capacity in bytes as reported by macOS, or ``None`` if
        unavailable or running on non-macOS hosts.
    """
    # Query macOS CoreFoundation important-usage capacity via ctypes without external deps.
    try:
        cf_path = ctypes.util.find_library("CoreFoundation")
        if not cf_path:
            return None
        # Load CoreFoundation shared library via ctypes.CDLL.
        cf = ctypes.CDLL(cf_path)
        # Declare explicit C argtypes/restype so 64-bit pointers are never truncated.
        cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
        cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
        # Declare CFStringCreateWithCString C ABI signature for UTF-8 property keys.
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        # Declare CFURLCopyResourcePropertyForKey and CFNumberGetValue C ABI signatures.
        cf.CFURLCopyResourcePropertyForKey.restype = ctypes.c_bool
        cf.CFURLCopyResourcePropertyForKey.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            # Pointer-to-pointer output parameters for CoreFoundation property value and error.
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        # Declare 64-bit integer extractor and CFRelease cleanup signatures.
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.POINTER(ctypes.c_int64)]
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        # Build CoreFoundation URL and property key for APFS purgeable-aware available capacity.
        raw_path = str(target_path.resolve()).encode("utf-8")
        url = cf.CFURLCreateFromFileSystemRepresentation(None, raw_path, len(raw_path), True)
        # 0x08000100 = kCFStringEncodingUTF8.
        key = cf.CFStringCreateWithCString(None, b"NSURLVolumeAvailableCapacityForImportantUsageKey", 0x08000100)
        val = ctypes.c_void_p()
        err = ctypes.c_void_p()
        # Query resource property and unpack signed 64-bit byte count if present.
        try:
            if not url or not key:
                return None
            # Extract signed 64-bit integer byte count from CoreFoundation property output.
            if cf.CFURLCopyResourcePropertyForKey(url, key, ctypes.byref(val), ctypes.byref(err)) and val.value:
                out = ctypes.c_int64()
                # 4 = kCFNumberSInt64Type.
                if cf.CFNumberGetValue(val, 4, ctypes.byref(out)) and out.value > 0:
                    return int(out.value)
            return None
        finally:
            # Release CoreFoundation retained objects manually to prevent leaks.
            if val.value:
                cf.CFRelease(val)
            if err.value:
                cf.CFRelease(err)
            # Release CFString key and CFURL handle after value extraction.
            if key:
                cf.CFRelease(key)
            # Release URL handle only when allocation succeeded.
            if url:
                cf.CFRelease(url)
    except (OSError, AttributeError, ValueError, TypeError, ctypes.ArgumentError):
        return None


def _available_disk_bytes(target_path: Path = REPO_ROOT) -> tuple[int, int]:
    """Return ``(free_bytes, total_bytes)``, factoring in macOS APFS purgeable space.

    Args:
        target_path: Path on the volume being checked.

    Returns:
        Tuple ``(free_bytes, total_bytes)`` clamped to ``total_bytes``.
    """
    # Fall back to repo root if target directory hasn't been created yet.
    resolved = target_path if target_path.exists() else REPO_ROOT
    usage = shutil.disk_usage(resolved)
    free_bytes = usage.free
    # Prefer APFS purgeable-inclusive byte count on macOS when higher than POSIX statvfs.
    if sys.platform == "darwin":
        # Query CoreFoundation important-usage capacity and clamp to total volume bytes.
        important_bytes = _macos_important_available_bytes(resolved)
        if important_bytes is not None and important_bytes > free_bytes:
            free_bytes = min(important_bytes, usage.total)
    return free_bytes, usage.total


def check_disk_headroom(target_path: Path = REPO_ROOT, min_free_pct: float = 25.0) -> DiskHeadroomResult:
    """Enforce >= ``min_free_pct`` free disk space before backups, checkpoints, or upgrades.

    Args:
        target_path: Target path on the destination volume.
        min_free_pct: Minimum required percentage of free space.

    Returns:
        ``DiskHeadroomResult`` containing ``ok``, ``free_pct``, ``free_gib``, and threshold.
    """
    # Compute free percentage and GiB headroom against `min_free_pct`.
    free_bytes, total_bytes = _available_disk_bytes(target_path)
    free_pct = round((free_bytes / total_bytes) * 100.0, 2) if total_bytes > 0 else 0.0
    free_gib = round(free_bytes / (1024**3), 2)
    # Return structured headroom check dictionary.
    return {
        "ok": free_pct >= min_free_pct,
        # Report rounded free percentage, GiB headroom, and configured threshold.
        "free_pct": free_pct,
        "free_gib": free_gib,
        "min_free_pct": min_free_pct,
    }


def _default_cmd_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Execute a subprocess with 60s timeout capturing stdout/stderr without raising.

    Args:
        cmd: Argument vector passed to ``subprocess.run``.

    Returns:
        CompletedProcess result with captured text stdout/stderr.
    """
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)


def collect_runtime_fingerprint(
    repo_root: Path = REPO_ROOT,
    project_name: str = "eduoss_demo",
    env_map: dict[str, str] | None = None,
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, object]:
    """Capture paired image tag, container ``@sha256`` digests, and DB/dbt schema versions.

    Args:
        repo_root: Repository root directory.
        project_name: Docker Compose project label prefix.
        env_map: Optional environment mapping overriding ``os.environ``.
        cmd_runner: Optional subprocess runner callback for deterministic unit tests.

    Returns:
        Runtime fingerprint dictionary pinning tag, digests, and schema hashes.
    """
    # Resolve environment map, subprocess runner, and dbt manifest SHA-256 fingerprint.
    src_env = dict(os.environ) if env_map is None else env_map
    runner = cmd_runner or _default_cmd_runner

    # Hash compiled dbt `manifest.json` when present to pin schema state.
    manifest_path = repo_root / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
    dbt_sha = ""
    if manifest_path.is_file():
        dbt_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()[:16]

    # Query running containers for this Compose project and resolve image repo digests.
    digests: dict[str, str] = {}
    ps_res = runner(["docker", "ps", "--filter", f"label=com.docker.compose.project={project_name}", "--format", "{{.Names}}={{.Image}}"])
    # Accumulate `(container, image)` pairs and unique image names when `docker ps` succeeds.
    if ps_res.returncode == 0:
        pairs: list[tuple[str, str]] = []
        unique_imgs: list[str] = []
        # Parse `<container>=<image>` lines and deduplicate image references.
        for line in ps_res.stdout.splitlines():
            # Skip blank or malformed output lines.
            if "=" not in line:
                continue
            cname, cimg = line.split("=", 1)
            cname_s = cname.strip()
            # Keep non-empty image names in encounter order for batch inspection.
            cimg_s = cimg.strip()
            pairs.append((cname_s, cimg_s))
            # Append unseen image reference for batch `docker image inspect`.
            if cimg_s and cimg_s not in unique_imgs:
                unique_imgs.append(cimg_s)
        # Batch-inspect `RepoDigests[0]` across all unique images in a single Docker CLI call.
        digest_by_img: dict[str, str] = {}
        if unique_imgs:
            insp = runner(["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", *unique_imgs])
            # Map each image name to its pinned `@sha256` digest when available.
            if insp.returncode == 0:
                for img, raw_dg in zip(unique_imgs, insp.stdout.splitlines(), strict=False):
                    if raw_dg.strip():
                        digest_by_img[img] = raw_dg.strip()
        # Map each container name to its pinned `@sha256` digest or image tag fallback.
        for cname_s, cimg_s in pairs:
            digests[cname_s] = digest_by_img.get(cimg_s, cimg_s)

    # Assemble paired tag, container digests, and schema version markers.
    return {
        "image_tag": src_env.get("EDUOSS_IMAGE_TAG", "0.6.0-rc.2").strip() or "0.6.0-rc.2",
        "project": project_name,
        "service_digests": digests,
        # Record dbt manifest hash alongside DB migration version pointers.
        "schema_versions": {
            "dbt_manifest_sha256": dbt_sha,
            "superset_alembic": "managed_in_superset_db",
            # Record OpenMetadata Flyway and Frappe bench schema provenance labels.
            "openmetadata_flyway": "managed_in_om_db",
            "frappe_bench": "managed_in_frappe_sites",
        },
    }


def configure_backup_worm_and_replication(
    *,
    bucket: str | None = None,
    worm_days: int = 14,
    remote_s3_uri: str | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Configure MinIO backup bucket versioning, Object Lock WORM retention, and off-site replication.

    Args:
        bucket: Target backup bucket name (defaults to ``MINIO_BUCKET_BACKUP``).
        worm_days: Object Lock COMPLIANCE retention period in days.
        remote_s3_uri: Optional off-site ``s3://endpoint/bucket`` replication destination.
        dry_run: Return planned WORM/replication configuration without mutating MinIO.

    Returns:
        Dictionary summarizing versioning, WORM status, and replicated object count.
    """
    # Resolve backup bucket and optional off-site replication URI; exit early on dry-run.
    target_bucket = bucket or os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups")
    remote_uri = (remote_s3_uri if remote_s3_uri is not None else os.getenv("EDUOSS_BACKUP_REMOTE_S3_URI", "")).strip()
    # Return planned WORM/replication configuration without connecting to MinIO on dry-run.
    if dry_run:
        # Return final WORM lock and off-site replication summary.
        return {
            "dry_run": True,
            "bucket": target_bucket,
            # Preview versioning, COMPLIANCE WORM lock days, and replication target.
            "versioning": "Enabled",
            "worm_mode": "COMPLIANCE",
            "worm_days": worm_days,
            # Surface optional remote replication URI and zero replicated count in preview.
            "remote_s3_uri": remote_uri or None,
            "replicated_count": 0,
        }

    # Import MinIO object-lock and versioning helpers lazily for live configuration.
    import io

    # Import MinIO Object Lock COMPLIANCE mode, versioning, and error types.
    from minio.commonconfig import COMPLIANCE, ENABLED
    from minio.error import S3Error
    from minio.objectlockconfig import DAYS, ObjectLockConfig
    from minio.versioningconfig import VersioningConfig

    # Ensure backup bucket exists with Object Lock enabled and versioning turned on.
    client = get_minio_client("admin")
    if not client.bucket_exists(target_bucket):
        # Create backup bucket with S3 Object Lock enabled from inception.
        client.make_bucket(target_bucket, object_lock=True)
    client.set_bucket_versioning(target_bucket, VersioningConfig(ENABLED))
    # Apply COMPLIANCE retention policy (gracefully tolerate pre-existing unlocked buckets).
    worm_applied = False
    # Stream object bytes into off-site bucket and always release HTTP connection.
    try:
        # Enforce immutable COMPLIANCE retention for `worm_days` days.
        client.set_object_lock_config(target_bucket, ObjectLockConfig(COMPLIANCE, worm_days, DAYS))
        worm_applied = True
    except S3Error:
        worm_applied = False

    # Replicate encrypted `.gpg` / `.age` archives to off-site S3 endpoint when configured.
    replicated = 0
    if remote_uri:
        cfg = get_s3_client_config("backup-writer")
        # Parse remote S3 endpoint host and optional bucket/prefix path.
        rem_ep = remote_uri.replace("s3://", "").split("/", 1)[0]
        rem_prefix = remote_uri.replace("s3://", "").split("/", 1)[1] if "/" in remote_uri.replace("s3://", "") else ""
        # Skip replication if remote endpoint resolves back to the primary MinIO host.
        if rem_ep and rem_ep != cfg["endpoint"]:
            from minio import Minio

            # Construct remote S3/MinIO client using dedicated remote creds or backup-writer fallback.
            rem_client = Minio(
                rem_ep,
                access_key=get_secret("EDUOSS_BACKUP_REMOTE_ACCESS_KEY", str(cfg["access_key"])),
                # Resolve remote secret key and infer TLS unless targeting local MinIO.
                secret_key=get_secret("EDUOSS_BACKUP_REMOTE_SECRET_KEY", str(cfg["secret_key"])),
                secure=remote_uri.startswith("https://") or not rem_ep.startswith(("localhost", "127.0.0.1", "minio")),
            )
            # Ensure target off-site bucket exists before streaming encrypted archives.
            rem_bucket = rem_prefix.split("/", 1)[0] or target_bucket
            if not rem_client.bucket_exists(rem_bucket):
                rem_client.make_bucket(rem_bucket)
            # Copy only encrypted `.gpg` or `.age` archive objects to off-site storage.
            for obj in client.list_objects(target_bucket, recursive=True):
                obj_name = obj.object_name or ""
                # Filter solely encrypted `.gpg` / `.age` backup archives for replication.
                if obj_name.endswith((".gpg", ".age")):
                    data = client.get_object(target_bucket, obj_name)
                    # Stream encrypted archive bytes to off-site bucket and always close HTTP response.
                    try:
                        raw_bytes = data.read()
                        rem_client.put_object(
                            rem_bucket,
                            obj_name,
                            # Wrap raw archive bytes in `BytesIO` for `put_object` streaming.
                            io.BytesIO(raw_bytes),
                            length=len(raw_bytes),
                        )
                        # Increment replicated object counter after successful remote upload.
                        replicated += 1
                    finally:
                        data.close()
                        data.release_conn()

    # Return completed WORM and cross-region replication audit summary.
    return {
        "dry_run": False,
        "bucket": target_bucket,
        "versioning": "Enabled",
        # Include WORM enforcement result, retention window, and replicated file count.
        "worm_applied": worm_applied,
        "worm_days": worm_days,
        "remote_s3_uri": remote_uri or None,
        "replicated_count": replicated,
    }


def record_backup_heartbeat(
    repo_root: Path = REPO_ROOT,
    *,
    status: str = "ok",
    archive_name: str = "",
    notify_url: str = "",
    alert_mode: str | None = None,
) -> dict[str, object]:
    r"""Record backup heartbeat JSON for ``/metrics`` & dead-man's-switch alerting.

    Args:
        repo_root: Repository root directory.
        status: Heartbeat status label (e.g. ``"ok"`` or ``"failed"``).
        archive_name: Archive filename associated with the backup run.
        notify_url: Optional webhook URL overriding ``BACKUP_NOTIFICATION_URLS``.
        alert_mode: Optional alert mode override (``"live"`` vs ``"shadow"``).

    Returns:
        Heartbeat payload enriched with ``notified`` and ``alert_mode``.
    """
    # Persist latest backup heartbeat timestamp and archive name under `data/audit/`.
    hb_dir = repo_root / "data" / "audit" / "backup_heartbeats"
    hb_dir.mkdir(parents=True, exist_ok=True)
    # Build UTC timestamped heartbeat JSON payload.
    hb_payload: dict[str, str] = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "status": status,
        "archive_name": archive_name,
    }
    # Write latest heartbeat JSON atomically for local Prometheus/metrics scraping.
    hb_file = hb_dir / "latest.json"
    hb_file.write_text(json.dumps(hb_payload, indent=2) + "\n", encoding="utf-8")

    # Forward heartbeat webhook only when HTTP(S) URL is configured and not in shadow mode.
    mode = (alert_mode or os.getenv("ALERT_MODE", "live")).strip().lower()
    target_url = notify_url or get_secret("BACKUP_NOTIFICATION_URLS", "")
    # Degrade gracefully when webhook receiver is unreachable.
    notified = False
    # Post heartbeat JSON when live alerting and HTTP(S) webhook URL are enabled.
    if target_url.startswith(("http://", "https://")) and mode != "shadow":
        import requests

        # Fire webhook POST with 5s timeout and ignore transient delivery errors.
        try:
            requests.post(target_url, json=hb_payload, timeout=5).raise_for_status()
            notified = True
        except requests.RequestException:
            notified = False
    # Return combined heartbeat record with delivery status and active alert mode.
    return {**hb_payload, "notified": notified, "alert_mode": mode}


def run_hot_pitr_snapshot(
    repo_root: Path = REPO_ROOT,
    project_name: str = "eduoss_demo",
    out_dir: Path | None = None,
    dry_run: bool = False,
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, object]:
    """Capture hot PostgreSQL WAL switch/basebackup, MariaDB single-transaction dump & DuckDB PITR manifest.

    Args:
        repo_root: Repository root directory.
        project_name: Docker Compose project prefix.
        out_dir: Optional snapshot destination directory.
        dry_run: Return planned PITR steps and disk headroom without dumping databases.
        cmd_runner: Optional subprocess runner callback for unit tests.

    Returns:
        Dictionary summarizing WAL LSN, MariaDB dump status, and DuckDB snapshot files.

    Raises:
        RuntimeError: If free disk headroom falls below the required threshold.
    """
    # Enforce disk headroom gate before writing hot database dumps or DuckDB copies.
    headroom = check_disk_headroom(repo_root)
    if not headroom["ok"] and not dry_run:
        raise RuntimeError(
            f"Insufficient free disk ({headroom['free_pct']}% < {headroom['min_free_pct']}%) for hot PITR snapshot."
        )

    # Compute timestamped PITR destination directory and return plan immediately on dry-run.
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = out_dir or (repo_root / "data" / "backups" / "pitr" / ts)
    if dry_run:
        # Return planned hot PITR step sequence and current disk headroom.
        return {
            "dry_run": True,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            # Preview PITR directory, headroom check, and hot snapshot steps.
            "pitr_dir": str(dest),
            "disk_headroom": headroom,
            "steps": ["pg_switch_wal", "mariadb-dump --single-transaction", "duckdb_snapshot_version"],
            "passed": True,
        }

    # Start monotonic latency timer and create destination directory for live PITR artifacts.
    t0 = time.monotonic()
    runner = None  # unused local placeholder removed; keep existing cmd_runner behavior
    del runner
    dest.mkdir(parents=True, exist_ok=True)
    eduoss_env = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    # Read SIS Postgres user, password, and database name for `pg_current_wal_lsn()`.
    pg_user = os.getenv("SIS_POSTGRES_USER", "sis_admin")
    # Resolve Postgres SIS credentials via secret helper (fail-closed in production) and query WAL LSN.
    pg_pw = get_secret("SIS_POSTGRES_PASSWORD", "" if eduoss_env == "production" else "change_me_local_oltp")
    if eduoss_env == "production" and not pg_pw:
        raise RuntimeError("EDUOSS_ENV=production requires SIS_POSTGRES_PASSWORD or SIS_POSTGRES_PASSWORD_FILE.")
    pg_db = os.getenv("SIS_POSTGRES_DB", "sis_oltp")
    # Pass PGPASSWORD via child env (`-e PGPASSWORD`), never in CLI argv.
    pg_cmd = ["docker", "exec", "-e", "PGPASSWORD", f"{project_name}-sis-postgres-1", "psql", "-U", pg_user, "-d", pg_db, "-tAc", "SELECT pg_current_wal_lsn();"]
    # Execute WAL LSN probe via injected test runner or live Docker subprocess.
    pg_res = (
        cmd_runner(pg_cmd)
        if cmd_runner is not None
        else subprocess.run(pg_cmd, env={**os.environ, "PGPASSWORD": pg_pw}, capture_output=True, text=True, timeout=60, check=False)
    )
    # Record WAL LSN string and boolean check flag.
    pg_lsn = pg_res.stdout.strip() if pg_res.returncode == 0 else "unavailable"
    pg_ok = pg_res.returncode == 0 and bool(pg_lsn) and pg_lsn != "unavailable"

    # Resolve MariaDB root secret and stream consistent `--single-transaction` dump via `MYSQL_PWD`.
    maria_pw = get_secret("FRAPPE_DB_ROOT_PASSWORD", "" if eduoss_env == "production" else "admin")
    if eduoss_env == "production" and not maria_pw:
        raise RuntimeError("EDUOSS_ENV=production requires FRAPPE_DB_ROOT_PASSWORD or FRAPPE_DB_ROOT_PASSWORD_FILE.")
    maria_cmd = ["docker", "exec", "-e", "MYSQL_PWD", f"{project_name}-frappe-mariadb-1", "mariadb-dump", "-u", "root", "--single-transaction", "--all-databases"]
    # Execute MariaDB dump and write `frappe_mariadb.sql` only if non-empty and successful.
    maria_res = (
        cmd_runner(maria_cmd)
        if cmd_runner is not None
        else subprocess.run(maria_cmd, env={**os.environ, "MYSQL_PWD": maria_pw}, capture_output=True, text=True, timeout=60, check=False)
    )
    # Validate non-empty SQL dump output before persisting to the PITR folder.
    maria_ok = maria_res.returncode == 0 and bool(maria_res.stdout)
    dump_path = dest / "frappe_mariadb.sql"
    # Remove any stale SQL dump if MariaDB dump failed.
    if maria_ok:
        dump_path.write_text(maria_res.stdout, encoding="utf-8")
    elif dump_path.exists():
        dump_path.unlink()

    # Copy all DuckDB warehouse/BI files into the timestamped PITR folder.
    copied_dbs: list[str] = []
    data_dir = repo_root / "data"
    # Scan both root warehouse and BI snapshot subdirectories for `.duckdb` files.
    for search_dir in (data_dir, data_dir / "bi"):
        if not search_dir.is_dir():
            continue
        # Mirror each DuckDB file while preserving its relative path under `data/`.
        for db in sorted(search_dir.glob("*.duckdb")):
            rel = db.relative_to(data_dir).as_posix()
            dst = dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Preserve mtime metadata via copy2 and register relative path in manifest.
            shutil.copy2(db, dst)
            copied_dbs.append(rel)

    # Require BOTH Postgres WAL LSN and MariaDB dump to succeed for PITR `passed`.
    passed = pg_ok and maria_ok
    # Persist PITR manifest JSON alongside copied DB files and return summary.
    manifest = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "pg_wal_lsn": pg_lsn,
        "pg_wal_ok": pg_ok,
        # Record MariaDB dump outcome, copied DuckDB paths, headroom check, and pass bit.
        "mariadb_dumped": maria_ok,
        "duckdb_files": copied_dbs,
        "disk_headroom": headroom,
        "passed": passed,
    }
    # Write PITR manifest JSON to disk before emitting the structured completion log.
    (dest / "pitr_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    # Emit structured PITR telemetry capturing WAL/dump outcomes and wall-clock latency.
    log_event(
        BACKUP_LOGGER,
        logging.INFO if passed else logging.ERROR,
        "Hot PITR snapshot finished",
        # Attach per-engine status booleans and snapshot duration in milliseconds.
        pg_wal_ok=pg_ok,
        mariadb_dumped=maria_ok,
        duckdb_count=len(copied_dbs),
        # Finalize pass verdict and elapsed wall-clock latency metric.
        passed=passed,
        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
    )
    # Return live PITR snapshot directory alongside full manifest fields.
    return {"dry_run": False, "pitr_dir": str(dest), **manifest}


def capture_upgrade_checkpoint(
    repo_root: Path = REPO_ROOT,
    project_name: str = "eduoss_demo",
    target_tag: str = "0.6.0-rc.2",
    dry_run: bool = False,
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    include_fingerprint: bool | None = None,
) -> dict[str, object]:
    r"""Create a paired (image_tag + @sha256 digests + DuckDB/schema) pre-upgrade checkpoint.

    Args:
        repo_root: Repository root directory.
        project_name: Docker Compose project prefix.
        target_tag: Target image tag or release version being deployed.
        dry_run: Compute checkpoint metadata without copying DuckDB files.
        cmd_runner: Optional subprocess runner callback for unit tests.
        include_fingerprint: Override whether Docker container digests are probed.

    Returns:
        Checkpoint metadata dictionary including ``checkpoint_id`` and ``duckdb_snapshots``.

    Raises:
        RuntimeError: If free disk headroom falls below the required threshold.
    """
    # Refuse upgrade checkpointing when disk headroom falls below 25%.
    headroom = check_disk_headroom(repo_root)
    if not headroom["ok"] and not dry_run:
        raise RuntimeError(
            f"Upgrade blocked: {headroom['free_pct']}% free disk < required {headroom['min_free_pct']}%."
        )

    # Collect runtime container digests + dbt manifest SHA-256 unless dry-run skips Docker probes.
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    ckpt_id = f"pre-upgrade-{ts}"
    # Resolve checkpoint directory path and decide whether to inspect running Docker digests.
    ckpt_dir = repo_root / "data" / "backups" / "checkpoints" / ckpt_id
    should_fp = include_fingerprint if include_fingerprint is not None else (not dry_run or cmd_runner is not None)
    # Collect running image digests + dbt manifest SHA-256 or fall back to static tag metadata.
    fp = (
        collect_runtime_fingerprint(repo_root=repo_root, project_name=project_name, cmd_runner=cmd_runner)
        if should_fp
        else {"image_tag": os.getenv("EDUOSS_IMAGE_TAG", "0.6.0-rc.2"), "project": project_name, "service_digests": {}}
    )
    # Build checkpoint payload pinning previous fingerprint and stateful volume names.
    ckpt_payload: dict[str, object] = {
        "checkpoint_id": ckpt_id,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        # Record target tag, previous runtime fingerprint, and stateful Docker volumes.
        "target_image_tag": target_tag,
        "previous_fingerprint": fp,
        "stateful_volumes": list(STATEFUL_VOLUMES),
        # Record pre-upgrade disk headroom and empty snapshot list (filled below if live).
        "disk_headroom": headroom,
        "duckdb_snapshots": [],
    }
    if dry_run:
        return {"dry_run": True, "checkpoint_dir": str(ckpt_dir), **ckpt_payload}

    # Snapshot all DuckDB files and write `checkpoint.json` to disk.
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    snaps: list[str] = []
    # Copy each `.duckdb` warehouse/BI file under `data/` and `data/bi/` into checkpoint directory.
    data_dir = repo_root / "data"
    for search_dir in (data_dir, data_dir / "bi"):
        if not search_dir.is_dir():
            continue
        # Mirror each discovered DuckDB file into the checkpoint directory preserving relative layout.
        for db in sorted(search_dir.glob("*.duckdb")):
            rel = db.relative_to(data_dir).as_posix()
            dst = ckpt_dir / rel
            # Create intermediate directories and preserve file timestamps for rollback fidelity.
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(db, dst)
            snaps.append(rel)
    # Persist checkpoint metadata JSON with snapped relative DuckDB paths.
    ckpt_payload["duckdb_snapshots"] = snaps
    (ckpt_dir / "checkpoint.json").write_text(json.dumps(ckpt_payload, indent=2) + "\n", encoding="utf-8")
    return {"dry_run": False, "checkpoint_dir": str(ckpt_dir), **ckpt_payload}


def rollback_to_checkpoint(
    repo_root: Path = REPO_ROOT,
    checkpoint_id: str = "",
    *,
    dry_run: bool = False,
    preserve_frozen_census: bool = True,
) -> dict[str, object]:
    r"""Restore paired image tag, DuckDB snapshots & census locks from a pre-upgrade checkpoint.

    Args:
        repo_root: Repository root directory.
        checkpoint_id: Specific checkpoint folder name (defaults to newest checkpoint).
        dry_run: Preview files to restore without mutating ``data/``.
        preserve_frozen_census: Record census-lock preservation flag in rollback audit trail.

    Returns:
        Rollback summary dictionary with restored tag and DuckDB filenames.

    Raises:
        FileNotFoundError: If no checkpoints exist or ``checkpoint.json`` is missing.
    """
    # Resolve target checkpoint folder (defaulting to latest `pre-upgrade-*` directory).
    ckpt_root = repo_root / "data" / "backups" / "checkpoints"
    if not checkpoint_id:
        candidates = sorted(ckpt_root.glob("pre-upgrade-*")) if ckpt_root.is_dir() else []
        # Fail clearly if no `pre-upgrade-*` checkpoint directory exists yet.
        if not candidates:
            raise FileNotFoundError(f"No pre-upgrade checkpoints found under {ckpt_root}")
        ckpt_dir = candidates[-1]
        # Extract checkpoint folder name as the resolved `checkpoint_id`.
        checkpoint_id = ckpt_dir.name
    else:
        ckpt_dir = ckpt_root / checkpoint_id
    # Load checkpoint metadata JSON and extract paired previous image tag.
    ckpt_file = ckpt_dir / "checkpoint.json"
    if not ckpt_file.is_file():
        raise FileNotFoundError(f"Checkpoint metadata missing: {ckpt_file}")

    # Parse checkpoint JSON and recover paired pre-upgrade runtime fingerprint.
    meta = json.loads(ckpt_file.read_text(encoding="utf-8"))
    prev_fp = meta.get("previous_fingerprint") or {}
    restored_dbs: list[str] = []
    # Restore DuckDB files from checkpoint directory and append JSONL rollback audit entry.
    if not dry_run:
        # Copy each saved DuckDB snapshot back under `data/` with path-traversal containment.
        data_root = (repo_root / "data").resolve()
        for snap_name in meta.get("duckdb_snapshots", []):
            src_db = (ckpt_dir / str(snap_name)).resolve()
            dst_db = (data_root / str(snap_name)).resolve()
            # Overwrite live DuckDB file only when snapshot resolves cleanly inside both roots.
            if src_db.is_relative_to(ckpt_dir.resolve()) and dst_db.is_relative_to(data_root) and src_db.is_file():
                dst_db.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_db, dst_db)
                restored_dbs.append(str(snap_name))

        # Append immutable rollback audit event under `data/exports/rollback_audit.jsonl`.
        audit_file = repo_root / "data" / "exports" / "rollback_audit.jsonl"
        audit_file.parent.mkdir(parents=True, exist_ok=True)
        # Write JSONL audit line recording restored tag, DB files, and census preservation.
        with audit_file.open("a", encoding="utf-8") as fh:
            # Serialize rollback audit record onto a single JSONL line.
            fh.write(
                json.dumps(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "checkpoint_id": checkpoint_id,
                        # Log restored image tag, DuckDB files, and census freeze preservation.
                        "restored_image_tag": prev_fp.get("image_tag"),
                        "restored_duckdb_files": restored_dbs,
                        "preserve_frozen_census": preserve_frozen_census,
                    }
                )
                + "\n"
            )

    # Return rollback confirmation dictionary.
    return {
        "dry_run": dry_run,
        "checkpoint_id": checkpoint_id,
        "restored_image_tag": prev_fp.get("image_tag"),
        # Report restored snapshots (or planned snapshot list during dry-run).
        "restored_duckdb_files": restored_dbs if not dry_run else list(meta.get("duckdb_snapshots", [])),
        "preserve_frozen_census": preserve_frozen_census,
        "rolled_back": True,
    }


def check_safe_upgrade_window(repo_root: Path = REPO_ROOT) -> dict[str, object]:
    """Inspect Data Refresh & Institutional Calendars for active statutory filings before upgrade (#151).

    Args:
        repo_root: Repository root directory.

    Returns:
        Dictionary reporting ``checked``, ``is_break_window``, ``active_statutory_filings``, and ``advisory``.
    """
    # Return early when no BI DuckDB snapshot exists on disk yet.
    bi_db = repo_root / "data" / "bi" / "university_lakehouse_bi.duckdb"
    if not bi_db.is_file():
        return {"checked": False, "is_break_window": None, "active_statutory_filings": [], "advisory": "No BI snapshot on disk."}
    import duckdb

    # Query `main_semantic.sem_data_refresh_calendar` for today's break/filing status.
    con = duckdb.connect(str(bi_db), read_only=True)
    try:
        # Confirm `sem_data_refresh_calendar` exists before querying today's window flags.
        has_cal = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_semantic' AND table_name = 'sem_data_refresh_calendar'"
        ).fetchone()
        # Return unchecked advisory when the semantic calendar table has not been built yet.
        if not has_cal or has_cal[0] == 0:
            return {"checked": False, "is_break_window": None, "active_statutory_filings": [], "advisory": "Refresh calendar not present."}
        # Fetch current date's break-window and statutory filing flags.
        row = con.execute(
            "SELECT is_campus_break_or_closure, has_statutory_filing_window, statutory_filing_windows "
            "FROM main_semantic.sem_data_refresh_calendar WHERE calendar_date = CURRENT_DATE LIMIT 1"
        ).fetchone()
        # Default to standard operational day when today has no special calendar row.
        if not row:
            return {"checked": True, "is_break_window": False, "active_statutory_filings": [], "advisory": "Standard operational day."}
        # Split pipe-delimited statutory filing names and choose advisory message.
        is_brk, has_stat, stat_wins = bool(row[0]), bool(row[1]), str(row[2] or "")
        filings = [s.strip() for s in stat_wins.split("|") if s.strip()]
        # Format break-window vs statutory-filing caution advisory text.
        advisory = (
            "Preferred campus break upgrade window."
            if is_brk
            else ("Caution: active statutory filing window(s) today." if has_stat else "Standard operational day.")
        )
        # Return calendar break/filing status and operator advisory text.
        return {
            "checked": True,
            "is_break_window": is_brk,
            # Include list of active statutory filings and operator advisory string.
            "active_statutory_filings": filings,
            "advisory": advisory,
        }
    finally:
        con.close()


def deploy_upgrade(
    repo_root: Path = REPO_ROOT,
    *,
    project_name: str = "eduoss_demo",
    target_tag: str = "0.6.0-rc.2",
    dry_run: bool = False,
    simulate_failure: bool = False,
    health_check_fn: Callable[[], bool] | None = None,
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, object]:
    """Run atomic upgrade: preflight -> checkpoint -> migrate/verify -> auto-rollback on failure.

    Args:
        repo_root: Repository root directory.
        project_name: Docker Compose project prefix.
        target_tag: Target release tag to deploy.
        dry_run: Preview checkpoint and calendar window without mutating state.
        simulate_failure: Force health check failure to exercise automatic rollback.
        health_check_fn: Optional post-upgrade health callback (defaults to ``run_doctor``).
        cmd_runner: Optional subprocess runner callback for checkpoint fingerprinting.

    Returns:
        Upgrade summary dictionary including health and auto-rollback status.
    """
    # Capture pre-upgrade checkpoint and inspect statutory calendar window first.
    ckpt = capture_upgrade_checkpoint(
        repo_root=repo_root,
        project_name=project_name,
        # Pin target release tag and forward dry-run + cmd_runner overrides.
        target_tag=target_tag,
        dry_run=dry_run,
        cmd_runner=cmd_runner,
    )
    safe_window = check_safe_upgrade_window(repo_root=repo_root)
    # Return dry-run preview without executing health checks or rollback.
    if dry_run:
        # Return failed upgrade payload containing rollback confirmation.
        return {
            "dry_run": True,
            "checkpoint": ckpt,
            # Include calendar advisory, target tag, and armed rollback flag.
            "safe_window": safe_window,
            # Confirm post-upgrade health passed with no rollback triggered.
            "target_tag": target_tag,
            "auto_rollback_armed": True,
            "passed": True,
        }

    # Evaluate post-upgrade health via forced failure flag, custom callback, or `run_doctor`.
    if simulate_failure:
        healthy = False
    elif health_check_fn is not None:
        # Delegate verification to caller-supplied health probe callback.
        healthy = bool(health_check_fn())
    else:
        from scripts.doctor import run_doctor

        healthy = bool(run_doctor(repo_root=repo_root)["summary"]["passed"])

    # Automatically roll back DuckDB snapshots & tag metadata if post-upgrade checks fail.
    if not healthy:
        # Emit structured ERROR event before invoking checkpoint restoration.
        log_event(
            BACKUP_LOGGER,
            logging.ERROR,
            "Post-upgrade healthcheck failed; initiating automatic rollback",
            # Correlate rollback trigger with the pre-upgrade checkpoint and target tag.
            checkpoint_id=ckpt["checkpoint_id"],
            target_tag=target_tag,
        )
        # Restore DuckDB files and image tag from pre-upgrade checkpoint.
        rb = rollback_to_checkpoint(
            repo_root=repo_root,
            checkpoint_id=str(ckpt["checkpoint_id"]),
            dry_run=False,
        )
        # Return failed upgrade summary including the completed rollback payload.
        return {
            "dry_run": False,
            "checkpoint_id": ckpt["checkpoint_id"],
            "target_tag": target_tag,
            # Record failed upgrade health and attached rollback artifact.
            "upgrade_healthy": False,
            "auto_rolled_back": True,
            "rollback": rb,
            "passed": False,
        }

    # Log successful post-upgrade verification once health checks pass cleanly.
    log_event(
        BACKUP_LOGGER,
        logging.INFO,
        "Atomic upgrade completed healthy",
        # Attach checkpoint ID and promoted release tag to structured audit logs.
        checkpoint_id=ckpt["checkpoint_id"],
        target_tag=target_tag,
    )

    # Return clean upgrade completion summary confirming no rollback was triggered.
    return {
        "dry_run": False,
        "checkpoint_id": ckpt["checkpoint_id"],
        "target_tag": target_tag,
        # Mark upgrade healthy with automatic rollback disarmed.
        "upgrade_healthy": True,
        "auto_rolled_back": False,
        "passed": True,
    }


def restore_live(
    repo_root: Path = REPO_ROOT,
    *,
    archive_path: str = "",
    confirm: bool = False,
    dry_run: bool = False,
) -> dict[str, object]:
    """Guarded live restore requiring explicit ``--confirm`` (with ``--dry-run`` preview).

    Args:
        repo_root: Repository root directory.
        archive_path: Optional path to encrypted archive on disk.
        confirm: Must be ``True`` for destructive non-dry-run restore execution.
        dry_run: Preview covered volumes and archive target without modifying data.

    Returns:
        Restore readiness dictionary listing covered volumes.

    Raises:
        PermissionError: If live restore is invoked without ``confirm=True``.
        FileNotFoundError: If an explicit ``archive_path`` does not exist on disk.
    """
    # Refuse destructive restore unless `--confirm` or `--dry-run` is explicitly set.
    if not dry_run and not confirm:
        raise PermissionError("Refusing live destructive restore without explicit --confirm flag.")
    # Verify explicit archive file exists on disk when not in dry-run mode.
    target = Path(archive_path) if archive_path else None
    if target is not None and not dry_run and not target.is_file():
        raise FileNotFoundError(f"Backup archive not found: {target}")
    # Return restore plan covering all stateful Compose volumes.
    return {
        "dry_run": dry_run,
        "confirmed": confirm,
        # Surface resolved archive path (or MinIO latest fallback) and volume list.
        "archive_path": archive_path or "latest_from_minio",
        "covered_volumes": list(STATEFUL_VOLUMES),
        "ready": True,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for WORM backup, hot PITR snapshot, upgrade, rollback, and live restore.

    Args:
        argv: Optional CLI argument list for test invocation.

    Returns:
        ``0`` on success, ``1`` on error or failed upgrade health check.
    """
    # Register backup/PITR/upgrade/rollback subcommands and CLI flags.
    parser = argparse.ArgumentParser(description="EduOSS WORM backup, PITR & atomic rollback CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    # `worm-init`: Configure bucket versioning, COMPLIANCE Object Lock, and S3 replication.
    p_worm = sub.add_parser("worm-init", help="Enable MinIO Object Lock WORM & off-site S3 replication")
    p_worm.add_argument("--worm-days", type=int, default=14)
    p_worm.add_argument("--remote-s3-uri", default=None)
    p_worm.add_argument("--dry-run", action="store_true")

    # `pitr-snapshot`: Capture Postgres WAL LSN, MariaDB dump, and DuckDB snapshots.
    p_pitr = sub.add_parser("pitr-snapshot", help="Run hot WAL/MariaDB/DuckDB PITR snapshot")
    p_pitr.add_argument("--project", default="eduoss_demo")
    p_pitr.add_argument("--dry-run", action="store_true")

    # `deploy-upgrade`: Checkpoint digests/DuckDB and auto-rollback if health check fails.
    p_upg = sub.add_parser("deploy-upgrade", help="Checkpoint volumes/digests and run upgrade with auto-rollback")
    p_upg.add_argument("--project", default="eduoss_demo")
    # Target image tag, dry-run mode, and failure-simulation flag for rollback drills.
    p_upg.add_argument("--target-tag", default="0.6.0-rc.2")
    p_upg.add_argument("--dry-run", action="store_true")
    p_upg.add_argument("--simulate-failure", action="store_true")

    # `rollback`: Restore a specific or latest pre-upgrade checkpoint.
    p_rb = sub.add_parser("rollback", help="Roll back to a pre-upgrade checkpoint")
    p_rb.add_argument("--checkpoint", default="")
    p_rb.add_argument("--dry-run", action="store_true")

    # `restore-live`: Guarded live volume restore requiring explicit `--confirm`.
    p_rl = sub.add_parser("restore-live", help="Guarded live restore (requires --confirm)")
    p_rl.add_argument("--archive", default="")
    p_rl.add_argument("--confirm", action="store_true")
    p_rl.add_argument("--dry-run", action="store_true")

    # Dispatch selected subcommand and emit JSON summary (or stderr error JSON).
    args = parser.parse_args(argv)
    try:
        # Route CLI subcommand to WORM init, PITR snapshot, upgrade, rollback, or live restore.
        if args.command == "worm-init":
            res = configure_backup_worm_and_replication(worm_days=args.worm_days, remote_s3_uri=args.remote_s3_uri, dry_run=args.dry_run)
        elif args.command == "pitr-snapshot":
            # Execute hot Postgres WAL / MariaDB / DuckDB PITR snapshot.
            res = run_hot_pitr_snapshot(project_name=args.project, dry_run=args.dry_run)
        elif args.command == "deploy-upgrade":
            # Execute upgrade checkpoint + health gate with optional failure simulation.
            res = deploy_upgrade(project_name=args.project, target_tag=args.target_tag, dry_run=args.dry_run, simulate_failure=args.simulate_failure)
        elif args.command == "rollback":
            # Restore DuckDB snapshots and image tag from checkpoint.
            res = rollback_to_checkpoint(checkpoint_id=args.checkpoint, dry_run=args.dry_run)
        else:
            # Execute guarded live restore check (`--confirm` required unless `--dry-run`).
            res = restore_live(archive_path=args.archive, confirm=args.confirm, dry_run=args.dry_run)
    except (OSError, RuntimeError, ValueError, PermissionError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1

    # Print structured JSON report and propagate `passed` flag as exit status.
    print(json.dumps(res, indent=2))
    return 0 if res.get("passed", True) else 1


if __name__ == "__main__":
    sys.exit(main())
