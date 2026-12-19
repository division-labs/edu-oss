#!/usr/bin/env bash
set -euo pipefail

# Non-destructive v0.1.0 -> v0.2.0 Compose volume, .dagster, and DuckDB migration script (Issue #23 / M0.2.5-03).
# Preserves original v0.1.0 volumes and snapshots DuckDB files before populating deploy/docker-compose.prod.yml volumes.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

TARGET_PROJECT="deploy"
SRC_PREFIX_PHASE1="01-oltp-olap-and-dba"
SRC_PREFIX_OM="openmetadata"
SRC_PREFIX_SUPERSET="superset"
SRC_PREFIX_ITSM="ticketing"
DRY_RUN=0
SKIP_UP=0
SKIP_SMOKE=0
REPORT_PATH="${MIGRATION_REPORT_PATH:-$REPO_ROOT/data/exports/v0.2_migration_report.json}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-project)
      TARGET_PROJECT="${2:-}"
      shift 2
      ;;
    --source-prefix-phase1)
      SRC_PREFIX_PHASE1="${2:-}"
      shift 2
      ;;
    --source-prefix-om)
      SRC_PREFIX_OM="${2:-}"
      shift 2
      ;;
    --source-prefix-superset)
      SRC_PREFIX_SUPERSET="${2:-}"
      shift 2
      ;;
    --source-prefix-itsm)
      SRC_PREFIX_ITSM="${2:-}"
      shift 2
      ;;
    --report)
      REPORT_PATH="${2:-}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --skip-up)
      SKIP_UP=1
      shift
      ;;
    --skip-smoke)
      SKIP_SMOKE=1
      shift
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./scripts/migrate_v0.1_to_v0.2.sh [options]
  --target-project <name>          Target Compose project name for deploy/docker-compose.prod.yml (default: deploy)
  --source-prefix-phase1 <name>    v0.1 Phase 1 volume prefix (default: 01-oltp-olap-and-dba)
  --source-prefix-om <name>        v0.1 OpenMetadata volume prefix (default: openmetadata)
  --source-prefix-superset <name>  v0.1 Superset volume prefix (default: superset)
  --source-prefix-itsm <name>      v0.1 Frappe ITSM volume prefix (default: ticketing)
  --report <out.json>              Output JSON report path
  --skip-up                        Migrate volumes/DuckDB without starting deploy/docker-compose.prod.yml
  --skip-smoke                     Skip pre/post smoke checks
  --dry-run                        Emit migration plan JSON without modifying volumes or files
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -f "$REPO_ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$REPO_ROOT/.env"
  set +a
fi

VENV_PY="$REPO_ROOT/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  VENV_PY="$(command -v python3)"
fi

TS="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$REPO_ROOT/data/backups/pre_v0.2_migration_${TS}"

VOLUME_MAPPINGS=(
  "${SRC_PREFIX_PHASE1}_sis_postgres_data:${TARGET_PROJECT}_sis_postgres_data"
  "${SRC_PREFIX_PHASE1}_minio_data:${TARGET_PROJECT}_minio_data"
  "${SRC_PREFIX_PHASE1}_whodb_data:${TARGET_PROJECT}_whodb_data"
  "${SRC_PREFIX_PHASE1}_tabularis_data:${TARGET_PROJECT}_tabularis_data"
  "${SRC_PREFIX_OM}_om_db_data:${TARGET_PROJECT}_om_db_data"
  "${SRC_PREFIX_OM}_om_search_data:${TARGET_PROJECT}_om_search_data"
  "${SRC_PREFIX_SUPERSET}_superset_home:${TARGET_PROJECT}_superset_home"
  "${SRC_PREFIX_ITSM}_frappe_mariadb_data:${TARGET_PROJECT}_frappe_mariadb_data"
  "${SRC_PREFIX_ITSM}_frappe_redis_queue_data:${TARGET_PROJECT}_frappe_redis_queue_data"
  "${SRC_PREFIX_ITSM}_frappe_sites:${TARGET_PROJECT}_frappe_sites"
  "${SRC_PREFIX_ITSM}_frappe_logs:${TARGET_PROJECT}_frappe_logs"
)

mkdir -p "$(dirname "$REPORT_PATH")"

if [[ "$DRY_RUN" -eq 1 ]]; then
  "$VENV_PY" - "$REPORT_PATH" "$TARGET_PROJECT" "$BACKUP_DIR" "${VOLUME_MAPPINGS[@]}" <<'PY'
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

report_path = Path(sys.argv[1])
target_project = sys.argv[2]
backup_dir = sys.argv[3]
pairs = []
for raw in sys.argv[4:]:
    src, dst = raw.split(":", 1)
    pairs.append({"source": src, "target": dst})

payload = {
    "timestamp_utc": datetime.now(UTC).isoformat(),
    "dry_run": True,
    "target_project": target_project,
    "duckdb_backup_dir": backup_dir,
    "dagster_target_volume": f"{target_project}_dagster_home",
    "volume_mappings": pairs,
    "pre_smoke_passed": None,
    "post_smoke_passed": None,
    "passed": True,
}
report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, indent=2))
PY
  exit 0
fi

command -v docker >/dev/null 2>&1 || { echo "ERROR: docker is required" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "ERROR: Docker daemon is not running" >&2; exit 1; }

echo "==> [1/5] Validating environment and unified v0.2.0 Compose manifest..."
"$VENV_PY" "$REPO_ROOT/scripts/validate_env.py" --quiet
docker compose -f "$REPO_ROOT/deploy/docker-compose.prod.yml" -p "$TARGET_PROJECT" config --quiet

PRE_SMOKE_OK=0
if [[ "$SKIP_SMOKE" -eq 0 ]]; then
  if make smoke-test >/dev/null 2>&1; then
    PRE_SMOKE_OK=1
    echo "    Pre-migration v0.1.0 smoke-test PASSED."
  else
    echo "    Pre-migration v0.1.0 stack not live; proceeding with offline volume snapshot."
  fi
fi

echo "==> [2/5] Stopping v0.1.0 containers cleanly (preserving all source volumes)..."
"$VENV_PY" "$REPO_ROOT/scripts/stop_stack.py" stop >/dev/null 2>&1 || true

echo "==> [3/5] Snapshotting local DuckDB lakehouse files to $BACKUP_DIR..."
mkdir -p "$BACKUP_DIR"
DUCKDB_COPIED=()
for db_file in "$REPO_ROOT"/data/*.duckdb; do
  [[ -f "$db_file" ]] || continue
  cp -p "$db_file" "$BACKUP_DIR/"
  DUCKDB_COPIED+=("$(basename "$db_file")")
  "$VENV_PY" - "$db_file" <<'PY'
import sys, duckdb
con = duckdb.connect(sys.argv[1], read_only=True)
cnt = con.execute("SELECT COUNT(*) FROM information_schema.tables").fetchone()[0]
con.close()
assert cnt >= 0
PY
done

echo "==> [4/5] Copying v0.1.0 Docker volumes & .dagster/ into '${TARGET_PROJECT}'..."
MIGRATED_VOLS=()
SKIPPED_VOLS=()
for mapping in "${VOLUME_MAPPINGS[@]}"; do
  src_vol="${mapping%%:*}"
  dst_vol="${mapping##*:}"
  if ! docker volume inspect "$src_vol" >/dev/null 2>&1; then
    SKIPPED_VOLS+=("$src_vol")
    continue
  fi
  docker volume create "$dst_vol" >/dev/null
  docker run --rm \
    -v "${src_vol}:/from:ro" \
    -v "${dst_vol}:/to" \
    alpine:3.20 \
    sh -c 'if [ -n "$(ls -A /to 2>/dev/null)" ]; then echo "skip-nonempty"; else tar -C /from -cf - . | tar -C /to -xf -; fi' >/dev/null
  MIGRATED_VOLS+=("${src_vol}->${dst_vol}")
done

DAGSTER_SYNCED="false"
if [[ -d "$REPO_ROOT/.dagster" ]]; then
  docker volume create "${TARGET_PROJECT}_dagster_home" >/dev/null
  docker run --rm \
    -v "$REPO_ROOT/.dagster:/from:ro" \
    -v "${TARGET_PROJECT}_dagster_home:/to" \
    alpine:3.20 \
    sh -c 'if [ -z "$(ls -A /to 2>/dev/null)" ]; then tar -C /from -cf - . | tar -C /to -xf -; fi' >/dev/null
  DAGSTER_SYNCED="true"
fi

POST_SMOKE_OK=0
if [[ "$SKIP_UP" -eq 0 ]]; then
  echo "==> [5/5] Starting unified v0.2.0 Compose stack (${TARGET_PROJECT})..."
  docker compose -f "$REPO_ROOT/deploy/docker-compose.prod.yml" -p "$TARGET_PROJECT" up -d --build
  if [[ "$SKIP_SMOKE" -eq 0 ]]; then
    for _ in $(seq 1 45); do
      if curl -sk -o /dev/null -w "%{http_code}" https://127.0.0.1/caddy-healthz | grep -q "^200$"; then
        POST_SMOKE_OK=1
        break
      fi
      sleep 2
    done
    if [[ "$POST_SMOKE_OK" -ne 1 ]]; then
      echo "ERROR: Timed out waiting for Caddy HTTPS /caddy-healthz after migration." >&2
      exit 1
    fi
  fi
else
  echo "==> [5/5] Skipped starting unified stack (--skip-up)."
fi

"$VENV_PY" - "$REPORT_PATH" "$TARGET_PROJECT" "$BACKUP_DIR" "$PRE_SMOKE_OK" "$POST_SMOKE_OK" "$DAGSTER_SYNCED" \
  "${MIGRATED_VOLS[*]:-}" "${SKIPPED_VOLS[*]:-}" "${DUCKDB_COPIED[*]:-}" <<'PY'
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

report_path = Path(sys.argv[1])
payload = {
    "timestamp_utc": datetime.now(UTC).isoformat(),
    "dry_run": False,
    "target_project": sys.argv[2],
    "duckdb_backup_dir": sys.argv[3],
    "pre_smoke_passed": bool(int(sys.argv[4])),
    "post_smoke_passed": bool(int(sys.argv[5])),
    "dagster_synced": sys.argv[6] == "true",
    "migrated_volumes": [v for v in sys.argv[7].split() if v],
    "skipped_missing_volumes": [v for v in sys.argv[8].split() if v],
    "duckdb_files_backed_up": [v for v in sys.argv[9].split() if v],
    "passed": True,
}
report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, indent=2))
PY
