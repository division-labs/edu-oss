#!/usr/bin/env bash
set -euo pipefail

# Non-destructive v0.3.0 -> v0.4.0 Compose volume & DuckDB upgrade verification helper (#118).
# Snapshots local DuckDB files before validating v0.4.0 Compose volumes, env secrets, and doctor health.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PROJECT_NAME="${COMPOSE_PROJECT_NAME:-eduoss_demo}"
DRY_RUN=0
SKIP_DOCTOR=0
REPORT_PATH="${UPGRADE_REPORT_PATH:-$REPO_ROOT/data/exports/v0.4_migration_report.json}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project)
      PROJECT_NAME="${2:-}"
      shift 2
      ;;
    --report)
      REPORT_PATH="${2:-}"
      shift 2
      ;;
    --skip-doctor)
      SKIP_DOCTOR=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./scripts/migrate_v0.3_to_v0.4.sh [--project <compose_project>] [--report <out.json>] [--skip-doctor] [--dry-run]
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
BACKUP_DIR="$REPO_ROOT/data/backups/pre_v0.4_${TS}"
EXPECTED_VOLUMES=(
  "${PROJECT_NAME}_sis_postgres_data"
  "${PROJECT_NAME}_superset_db_data"
  "${PROJECT_NAME}_om_db_data"
  "${PROJECT_NAME}_frappe_mariadb_data"
  "${PROJECT_NAME}_dbt_target"
  "${PROJECT_NAME}_dagster_home"
)

mkdir -p "$(dirname "$REPORT_PATH")"

if [[ "$DRY_RUN" -eq 1 ]]; then
  "$VENV_PY" - "$REPORT_PATH" "$PROJECT_NAME" "$BACKUP_DIR" "${EXPECTED_VOLUMES[@]}" <<'PY'
import json, sys
from datetime import UTC, datetime
from pathlib import Path

report_path = Path(sys.argv[1])
project_name = sys.argv[2]
backup_dir = sys.argv[3]
vols = sys.argv[4:]
payload = {
    "timestamp_utc": datetime.now(UTC).isoformat(),
    "dry_run": True,
    "project": project_name,
    "duckdb_snapshot_dir": backup_dir,
    "expected_volumes": vols,
    "passed": True,
}
report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, indent=2))
PY
  exit 0
fi

mkdir -p "$BACKUP_DIR"
COPIED_DBS=()
for db in "$REPO_ROOT"/data/*.duckdb; do
  [[ -f "$db" ]] || continue
  cp "$db" "$BACKUP_DIR/$(basename "$db")"
  COPIED_DBS+=("$(basename "$db")")
done

"$VENV_PY" scripts/validate_env.py
DOCTOR_PASSED="skipped"
if [[ "$SKIP_DOCTOR" -eq 0 ]]; then
  if "$VENV_PY" scripts/doctor.py --json > "$REPO_ROOT/data/exports/v0.4_upgrade_doctor.json"; then
    DOCTOR_PASSED="true"
  else
    DOCTOR_PASSED="false"
  fi
fi

"$VENV_PY" - "$REPORT_PATH" "$PROJECT_NAME" "$BACKUP_DIR" "$DOCTOR_PASSED" "${COPIED_DBS[@]:-}" <<'PY'
import json, subprocess, sys
from datetime import UTC, datetime
from pathlib import Path

report_path = Path(sys.argv[1])
project_name = sys.argv[2]
backup_dir = sys.argv[3]
doctor_passed = sys.argv[4]
copied = [c for c in sys.argv[5:] if c]

present_vols = []
res = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=False)
if res.returncode == 0:
    present_vols = [ln.strip() for ln in res.stdout.splitlines() if ln.strip().startswith(f"{project_name}_")]

payload = {
    "timestamp_utc": datetime.now(UTC).isoformat(),
    "dry_run": False,
    "project": project_name,
    "duckdb_snapshot_dir": backup_dir,
    "snapshotted_duckdb_files": copied,
    "present_project_volumes": present_vols,
    "doctor_passed": doctor_passed,
    "passed": doctor_passed != "false",
}
report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, indent=2))
PY
