#!/usr/bin/env bash
set -euo pipefail

# Separate production PostgreSQL ODS initialization from synthetic demo SIS DDL.
# Always installs idempotent ODS audit & joint-custody roles (init_postgres_ods.sql).
# Only installs synthetic 3NF demo SIS tables (init_sis_oltp.sql) in synthetic demo mode.

SQL_DIR="${EDUOSS_SQL_DIR:-/opt/eduoss-sql}"
PSQL_BIN="${PSQL_BIN:-psql}"
DB_USER="${POSTGRES_USER:-sis_admin}"
DB_NAME="${POSTGRES_DB:-sis_oltp}"

SOURCE_MODE_LC="$(printf '%s' "${SOURCE_MODE:-synthetic}" | tr '[:upper:]' '[:lower:]')"
EDUOSS_ENV_LC="$(printf '%s' "${EDUOSS_ENV:-demo}" | tr '[:upper:]' '[:lower:]')"
LOAD_SYNTH_LC="$(printf '%s' "${EDUOSS_LOAD_SYNTHETIC_DDL:-auto}" | tr '[:upper:]' '[:lower:]')"

run_sql() {
  local sql_file="$1"
  echo "[eduoss-pg-init] Applying $(basename "$sql_file") to database '${DB_NAME}'"
  "${PSQL_BIN}" -v ON_ERROR_STOP=1 --username "${DB_USER}" --dbname "${DB_NAME}" -f "${sql_file}"
}

if [[ -f "${SQL_DIR}/init_postgres_ods.sql" ]]; then
  run_sql "${SQL_DIR}/init_postgres_ods.sql"
fi

should_load_synthetic=false
if [[ "${LOAD_SYNTH_LC}" == "true" || "${LOAD_SYNTH_LC}" == "1" || "${LOAD_SYNTH_LC}" == "yes" ]]; then
  should_load_synthetic=true
elif [[ "${LOAD_SYNTH_LC}" == "auto" && "${SOURCE_MODE_LC}" == "synthetic" && "${EDUOSS_ENV_LC}" == "demo" ]]; then
  should_load_synthetic=true
fi

if [[ "${should_load_synthetic}" == "true" && -f "${SQL_DIR}/init_sis_oltp.sql" ]]; then
  run_sql "${SQL_DIR}/init_sis_oltp.sql"
else
  echo "[eduoss-pg-init] Skipping synthetic init_sis_oltp.sql (SOURCE_MODE=${SOURCE_MODE_LC}, EDUOSS_ENV=${EDUOSS_ENV_LC})."
fi
