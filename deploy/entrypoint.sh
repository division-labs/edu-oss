#!/usr/bin/env bash
set -euo pipefail

ROLE="${1:-dagster-webserver}"
mkdir -p /app/data/exports/ml /app/logs
if [[ "$ROLE" == "dagster-webserver" || "$ROLE" == "dagster-daemon" ]]; then
  mkdir -p "${DAGSTER_HOME:-/app/.dagster}"
  if [[ -n "${EDUOSS_DUCKDB_TEMP_DIR:-}" ]]; then
    mkdir -p "${EDUOSS_DUCKDB_TEMP_DIR}" 2>/dev/null || true
  fi
  if [[ -w "${DAGSTER_HOME:-/app/.dagster}" && -f /app/02-elt-and-orchestration/orchestration/dagster.yaml ]]; then
    cp -f /app/02-elt-and-orchestration/orchestration/dagster.yaml "${DAGSTER_HOME:-/app/.dagster}/dagster.yaml" 2>/dev/null || true
  elif [[ -w "${DAGSTER_HOME:-/app/.dagster}" && ! -f "${DAGSTER_HOME:-/app/.dagster}/dagster.yaml" ]]; then
    printf 'telemetry:\n  enabled: false\n' > "${DAGSTER_HOME:-/app/.dagster}/dagster.yaml" 2>/dev/null || true
  fi
  DBT_TARGET_DIR="/app/02-elt-and-orchestration/university_analytics/target"
  if [[ -w "$DBT_TARGET_DIR" && -f /app/.eduoss-image-stamp && -d /app/.eduoss-baked-dbt-target ]]; then
    IMG_STAMP="$(cat /app/.eduoss-image-stamp)"
    CUR_STAMP="$(cat "${DBT_TARGET_DIR}/.eduoss-image-stamp" 2>/dev/null || true)"
    if [[ "$IMG_STAMP" != "$CUR_STAMP" ]]; then
      cp -a /app/.eduoss-baked-dbt-target/. "${DBT_TARGET_DIR}/" 2>/dev/null || true
      printf '%s\n' "$IMG_STAMP" > "${DBT_TARGET_DIR}/.eduoss-image-stamp" 2>/dev/null || true
    fi
  fi
fi

if [[ "$ROLE" == "dagster-webserver" || "$ROLE" == "dagster-daemon" || "$ROLE" == "eduai" ]]; then
  python /app/scripts/validate_env.py --quiet
fi

case "$ROLE" in
  dagster-webserver)
    cd /app/02-elt-and-orchestration
    PREFIX_ARGS=()
    if [[ -n "${DAGSTER_PATH_PREFIX:-}" ]]; then
      PREFIX_ARGS+=(--path-prefix "${DAGSTER_PATH_PREFIX}")
    fi
    exec dagster-webserver -f orchestration/definitions.py -h 0.0.0.0 -p "${DAGSTER_PORT:-3000}" "${PREFIX_ARGS[@]}"
    ;;
  dagster-daemon)
    cd /app/02-elt-and-orchestration
    exec dagster-daemon run -f orchestration/definitions.py
    ;;
  eduai)
    export IR_AI_HOST="${IR_AI_HOST:-0.0.0.0}"
    python /app/05-service-delivery-and-pm/ticketing/build_cookbook.py
    exec python /app/04-bi-and-analytics/ai_assistant/web_app.py
    ;;
  authz-pdp)
    export EDUOSS_PDP_HOST="${EDUOSS_PDP_HOST:-0.0.0.0}"
    export EDUOSS_PDP_PORT="${EDUOSS_PDP_PORT:-8503}"
    exec python /app/scripts/authz_pdp.py
    ;;
  *)
    exec "$@"
    ;;
esac
