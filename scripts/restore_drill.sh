#!/usr/bin/env bash
set -euo pipefail

# Non-destructive encrypted backup restore drill & RPO/RTO verification (Issue #13 / M0.2.4-02).
# Restores into isolated temporary Docker volumes & temp DuckDB workspaces without touching live data.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ARCHIVE_ARG=""
DRY_RUN=0
WITH_LIVE_SMOKE=0
REPORT_PATH="${RESTORE_DRILL_REPORT_PATH:-$REPO_ROOT/data/exports/restore_drill_report.json}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --archive)
      ARCHIVE_ARG="${2:-}"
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
    --with-live-smoke)
      WITH_LIVE_SMOKE=1
      shift
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./scripts/restore_drill.sh [--archive <path.gpg>] [--report <out.json>] [--with-live-smoke] [--dry-run]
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
START_EPOCH="$(date -u +%s)"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/eduoss_restore_drill_${TS}_XXXXXX")"
TEMP_VOL="eduoss_restore_drill_pg_${TS}"
TEMP_PG="eduoss-restore-drill-pg-${TS}"

cleanup() {
  docker rm -f "$TEMP_PG" >/dev/null 2>&1 || true
  docker volume rm -f "$TEMP_VOL" >/dev/null 2>&1 || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

mkdir -p "$(dirname "$REPORT_PATH")"

if [[ "$DRY_RUN" -eq 1 ]]; then
  "$VENV_PY" - "$REPORT_PATH" "$TEMP_VOL" "$TEMP_PG" <<'PY'
import json, os, sys
from datetime import UTC, datetime
from pathlib import Path

report_path, temp_vol, temp_pg = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
payload = {
    "timestamp_utc": datetime.now(UTC).isoformat(),
    "dry_run": True,
    "temp_volume": temp_vol,
    "temp_container": temp_pg,
    "bucket": os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"),
    "pg_isready_passed": None,
    "dbt_build_passed": None,
    "live_smoke_passed": None,
    "rpo_seconds": None,
    "rto_seconds": 0,
    "passed": True,
}
report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, indent=2))
PY
  exit 0
fi

command -v docker >/dev/null 2>&1 || { echo "ERROR: docker is required" >&2; exit 1; }

ENCRYPTED_PATH="$WORK_DIR/backup.tar.gpg"
ARCHIVE_NAME=""
ARCHIVE_MTIME_EPOCH="$START_EPOCH"

if [[ -n "$ARCHIVE_ARG" ]]; then
  cp "$ARCHIVE_ARG" "$ENCRYPTED_PATH"
  ARCHIVE_NAME="$(basename "$ARCHIVE_ARG")"
  ARCHIVE_MTIME_EPOCH="$("$VENV_PY" -c "import os, sys; print(int(os.path.getmtime(sys.argv[1])))" "$ARCHIVE_ARG")"
else
  FETCH_META="$("$VENV_PY" - "$ENCRYPTED_PATH" <<'PY'
import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path("scripts").resolve()))
from runtime_secrets import get_minio_client

out_path = Path(sys.argv[1])
bucket = os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups")
client = get_minio_client("admin")
if not client.bucket_exists(bucket):
    raise SystemExit(f"Backup bucket '{bucket}' does not exist in MinIO.")
objs = [o for o in client.list_objects(bucket, recursive=True) if o.object_name.endswith((".gpg", ".age"))]
if not objs:
    raise SystemExit(f"No encrypted .gpg or .age backup archives found in s3://{bucket}/.")
latest = max(objs, key=lambda o: o.last_modified)
client.fget_object(bucket, latest.object_name, str(out_path))
print(json.dumps({"name": latest.object_name, "epoch": int(latest.last_modified.timestamp())}))
PY
)"
  ARCHIVE_NAME="$("$VENV_PY" -c 'import json, sys; print(json.loads(sys.argv[1])["name"])' "$FETCH_META")"
  ARCHIVE_MTIME_EPOCH="$("$VENV_PY" -c 'import json, sys; print(json.loads(sys.argv[1])["epoch"])' "$FETCH_META")"
fi

RPO_SECONDS="$((START_EPOCH - ARCHIVE_MTIME_EPOCH))"
if [[ "$RPO_SECONDS" -lt 0 ]]; then
  RPO_SECONDS=0
fi

DECRYPTED_TAR="$WORK_DIR/backup.tar.out"
if [[ "$ARCHIVE_NAME" == *.age ]]; then
  AGE_KEY_FILE="${BACKUP_AGE_IDENTITY_FILE:-}"
  [[ -n "$AGE_KEY_FILE" && -f "$AGE_KEY_FILE" ]] || { echo "ERROR: BACKUP_AGE_IDENTITY_FILE required for .age archives" >&2; exit 1; }
  if command -v age >/dev/null 2>&1; then
    age -d -i "$AGE_KEY_FILE" -o "$DECRYPTED_TAR" "$ENCRYPTED_PATH"
  elif command -v rage >/dev/null 2>&1; then
    rage -d -i "$AGE_KEY_FILE" -o "$DECRYPTED_TAR" "$ENCRYPTED_PATH"
  else
    echo "ERROR: age or rage CLI is required to decrypt .age backup archives" >&2
    exit 1
  fi
else
  command -v gpg >/dev/null 2>&1 || { echo "ERROR: gpg is required to decrypt .gpg backup archives" >&2; exit 1; }
  PASSPHRASE=""
  if [[ -n "${BACKUP_GPG_PASSPHRASE_FILE:-}" ]]; then
    if [[ ! -f "${BACKUP_GPG_PASSPHRASE_FILE}" ]]; then
      echo "ERROR: BACKUP_GPG_PASSPHRASE_FILE missing or unreadable: ${BACKUP_GPG_PASSPHRASE_FILE}" >&2
      exit 1
    fi
    PASSPHRASE="$(cat "$BACKUP_GPG_PASSPHRASE_FILE")"
    [[ -n "$PASSPHRASE" ]] || { echo "ERROR: BACKUP_GPG_PASSPHRASE_FILE is empty: ${BACKUP_GPG_PASSPHRASE_FILE}" >&2; exit 1; }
  elif [[ "${EDUOSS_ENV:-demo}" == "production" ]]; then
    PASSPHRASE="${BACKUP_GPG_PASSPHRASE:?BACKUP_GPG_PASSPHRASE or BACKUP_GPG_PASSPHRASE_FILE required in production}"
  else
    PASSPHRASE="${BACKUP_GPG_PASSPHRASE:-change_me_backup_gpg_passphrase}"
  fi
  printf '%s' "$PASSPHRASE" | gpg --batch --yes --passphrase-fd 0 --output "$DECRYPTED_TAR" --decrypt "$ENCRYPTED_PATH"
fi

EXTRACT_DIR="$WORK_DIR/extracted"
mkdir -p "$EXTRACT_DIR"
if tar --zstd -tf "$DECRYPTED_TAR" >/dev/null 2>&1; then
  tar --zstd -xf "$DECRYPTED_TAR" -C "$EXTRACT_DIR"
else
  tar -xzf "$DECRYPTED_TAR" -C "$EXTRACT_DIR"
fi

VERIFIED_VOLUME_CLASSES=""
for vol_cls in sis_postgres_data superset_db_data frappe_mariadb_data frappe_sites om_db_data mlflow_db_data cookbook_work tabularis_data tabularis_analyst_data vscodium_scratch dagster_home lakehouse_data; do
  if [[ -n "$(find "$EXTRACT_DIR" -maxdepth 3 -type d -name "$vol_cls" | head -n 1 || true)" ]]; then
    VERIFIED_VOLUME_CLASSES="${VERIFIED_VOLUME_CLASSES}${vol_cls},"
  fi
done

# 1. Non-destructive PostgreSQL volume restore + pg_isready + table check
PG_BACKUP_DIR="$(find "$EXTRACT_DIR" -maxdepth 3 -type d -name 'sis_postgres_data' | head -n 1 || true)"
PG_PASSED=0
PG_PERSON_COUNT=0
if [[ -n "$PG_BACKUP_DIR" && -d "$PG_BACKUP_DIR" ]]; then
  docker volume create "$TEMP_VOL" >/dev/null
  docker run --rm -v "$TEMP_VOL:/target" -v "$PG_BACKUP_DIR:/src:ro" alpine:3.20 \
    sh -c 'cp -a /src/. /target/'
  docker run -d --name "$TEMP_PG" \
    -p "127.0.0.1::5432" \
    -v "$TEMP_VOL:/var/lib/postgresql/data" \
    postgres:16-alpine >/dev/null
  for _ in $(seq 1 30); do
    if docker exec "$TEMP_PG" pg_isready -U "${SIS_POSTGRES_USER:-sis_admin}" -d "${SIS_POSTGRES_DB:-sis_oltp}" >/dev/null 2>&1; then
      PG_PASSED=1
      break
    fi
    sleep 2
  done
  if [[ "$PG_PASSED" -eq 1 ]]; then
    PG_PW=""
    if [[ -n "${SIS_POSTGRES_PASSWORD_FILE:-}" ]]; then
      if [[ ! -f "${SIS_POSTGRES_PASSWORD_FILE}" ]]; then
        echo "ERROR: SIS_POSTGRES_PASSWORD_FILE missing or unreadable: ${SIS_POSTGRES_PASSWORD_FILE}" >&2
        exit 1
      fi
      PG_PW="$(cat "$SIS_POSTGRES_PASSWORD_FILE")"
      [[ -n "$PG_PW" ]] || { echo "ERROR: SIS_POSTGRES_PASSWORD_FILE is empty" >&2; exit 1; }
    else
      PG_PW="${SIS_POSTGRES_PASSWORD:-change_me_local_oltp}"
    fi
    PG_PERSON_COUNT="$(PGPASSWORD="$PG_PW" docker exec -e PGPASSWORD "$TEMP_PG" psql -U "${SIS_POSTGRES_USER:-sis_admin}" -d "${SIS_POSTGRES_DB:-sis_oltp}" -tAc "SELECT COUNT(*) FROM sis_person_identity;" | tr -d '[:space:]')"
  fi
fi

# 2. Isolated DuckDB dbt build verification against restored lakehouse data
DBT_PASSED=0
RESTORED_DUCKDB="$(find "$EXTRACT_DIR" -maxdepth 4 -type f -name 'university_lakehouse.duckdb' | head -n 1 || true)"
if [[ -n "$RESTORED_DUCKDB" && -f "$RESTORED_DUCKDB" ]]; then
  TEMP_DUCKDB="$WORK_DIR/restored_lakehouse.duckdb"
  cp "$RESTORED_DUCKDB" "$TEMP_DUCKDB"
  mkdir -p "$WORK_DIR/dbt_profiles"
  cat > "$WORK_DIR/dbt_profiles/profiles.yml" <<EOF
university_analytics:
  target: drill
  outputs:
    drill:
      type: duckdb
      path: "$TEMP_DUCKDB"
      threads: 2
EOF
  (
    cd "$REPO_ROOT/02-elt-and-orchestration/university_analytics"
    "$REPO_ROOT/.venv/bin/dbt" build --profiles-dir "$WORK_DIR/dbt_profiles" >/dev/null
  )
  DBT_PASSED=1
fi

# 3. Optional live stack verification check
SMOKE_PASSED="null"
if [[ "$WITH_LIVE_SMOKE" -eq 1 ]]; then
  if make verify SUITE=seams >/dev/null 2>&1; then
    SMOKE_PASSED="true"
  else
    SMOKE_PASSED="false"
  fi
fi

END_EPOCH="$(date -u +%s)"
RTO_SECONDS="$((END_EPOCH - START_EPOCH))"

"$VENV_PY" - "$REPORT_PATH" "$ARCHIVE_NAME" "$RPO_SECONDS" "$RTO_SECONDS" "$PG_PASSED" "${PG_PERSON_COUNT:-0}" "$DBT_PASSED" "$SMOKE_PASSED" "$TEMP_VOL" "$VERIFIED_VOLUME_CLASSES" <<'PY'
import json, sys
from datetime import UTC, datetime
from pathlib import Path

(
    report_path,
    archive_name,
    rpo_s,
    rto_s,
    pg_ok,
    pg_cnt,
    dbt_ok,
    smoke_raw,
    temp_vol,
    vol_classes_raw,
) = sys.argv[1:]

smoke_val = None if smoke_raw == "null" else (smoke_raw == "true")
pg_passed = pg_ok == "1"
dbt_passed = dbt_ok == "1"
overall = pg_passed and dbt_passed and (smoke_val is not False)
vol_classes = [v for v in vol_classes_raw.split(",") if v]

payload = {
    "timestamp_utc": datetime.now(UTC).isoformat(),
    "dry_run": False,
    "archive_name": archive_name,
    "temp_volume": temp_vol,
    "verified_volume_classes": vol_classes,
    "pg_isready_passed": pg_passed,
    "restored_sis_person_identity_count": int(pg_cnt or 0),
    "dbt_build_passed": dbt_passed,
    "live_smoke_passed": smoke_val,
    "rpo_seconds": int(rpo_s),
    "rto_seconds": int(rto_s),
    "passed": overall,
}
Path(report_path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, indent=2))
if not overall:
    raise SystemExit(1)
PY
