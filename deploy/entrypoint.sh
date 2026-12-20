#!/usr/bin/env bash
set -euo pipefail

ROLE="${1:-dagster-webserver}"
mkdir -p /app/data/exports /app/logs
if [[ "$ROLE" == "dagster-webserver" || "$ROLE" == "dagster-daemon" ]]; then
  mkdir -p "${DAGSTER_HOME:-/app/.dagster}"
  if [[ -w "${DAGSTER_HOME:-/app/.dagster}" && ! -f "${DAGSTER_HOME:-/app/.dagster}/dagster.yaml" ]]; then
    printf 'telemetry:\n  enabled: false\n' > "${DAGSTER_HOME:-/app/.dagster}/dagster.yaml" 2>/dev/null || true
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
    python /app/05-service-delivery-and-pm/ticketing/build_cookbook.py >/dev/null 2>&1 || true
    exec python /app/04-bi-and-analytics/ai_assistant/web_app.py
    ;;
  *)
    exec "$@"
    ;;
esac
