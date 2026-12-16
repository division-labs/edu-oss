#!/usr/bin/env bash
set -euo pipefail

ROLE="${1:-dagster-webserver}"
mkdir -p "${DAGSTER_HOME:-/app/.dagster}" /app/data/exports /app/logs

if [[ "$ROLE" == "dagster-webserver" || "$ROLE" == "dagster-daemon" || "$ROLE" == "eduai" ]]; then
  python /app/scripts/validate_env.py --quiet
fi

case "$ROLE" in
  dagster-webserver)
    cd /app/02-elt-and-orchestration
    exec dagster-webserver -f orchestration/definitions.py -h 0.0.0.0 -p "${DAGSTER_PORT:-3000}"
    ;;
  dagster-daemon)
    cd /app/02-elt-and-orchestration
    exec dagster-daemon run -f orchestration/definitions.py
    ;;
  eduai)
    export IR_AI_HOST="${IR_AI_HOST:-0.0.0.0}"
    exec python /app/04-bi-and-analytics/ai_assistant/web_app.py
    ;;
  *)
    exec "$@"
    ;;
esac
