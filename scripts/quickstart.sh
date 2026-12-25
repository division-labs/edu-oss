#!/usr/bin/env bash
set -euo pipefail

# One-command quickstart for edu-oss.
# Usage:
#   ./scripts/quickstart.sh          # Fast core stack (Postgres, MinIO, dlt, dbt, Phase 6, tests)
#   ./scripts/quickstart.sh --full   # Full stack (+ OpenMetadata, Superset, Frappe Helpdesk)

MODE="core"
SCALE="ci"
if [[ "${1:-}" == "--full" ]]; then
  MODE="full"
  SCALE="full"
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -x "/opt/homebrew/bin/brew" ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
fi

echo "==> [0/6] Checking prerequisites (docker, docker compose, uv/python3, curl, make)..."
command -v docker >/dev/null 2>&1 || { echo "ERROR: docker not found. See docs/QUICKSTART.md"; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "ERROR: curl not found. See docs/QUICKSTART.md"; exit 1; }
command -v make >/dev/null 2>&1 || { echo "ERROR: make not found. See docs/QUICKSTART.md"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "ERROR: 'docker compose' plugin not found. See docs/QUICKSTART.md"; exit 1; }
docker info >/dev/null 2>&1 || { echo "ERROR: Docker daemon not running (run 'colima start --cpu 4 --memory 12' on macOS)."; exit 1; }

wait_for_url() {
  local url="$1"
  local label="$2"
  local max_attempts="$3"
  local sleep_secs="$4"
  local attempt=1
  while [[ "$attempt" -le "$max_attempts" ]]; do
    if curl -sf "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep "$sleep_secs"
    attempt=$((attempt + 1))
  done
  echo "ERROR: Timed out waiting for ${label} at ${url}" >&2
  return 1
}

echo "==> [1/6] Bootstrapping .env and Python 3.12 .venv..."
make bootstrap
set -a
source .env
set +a

# Ensure DAGSTER_HOME and DUCKDB_PATH are absolute paths (Dagster rejects relative DAGSTER_HOME and changes cwd)
if [[ -z "${DAGSTER_HOME:-}" ]]; then
  export DAGSTER_HOME="$REPO_ROOT/.dagster"
elif [[ "${DAGSTER_HOME}" != /* ]]; then
  export DAGSTER_HOME="$REPO_ROOT/${DAGSTER_HOME#./}"
fi
mkdir -p "$DAGSTER_HOME"
if [[ -n "${DUCKDB_PATH:-}" && "${DUCKDB_PATH}" != /* ]]; then
  export DUCKDB_PATH="$REPO_ROOT/${DUCKDB_PATH#./}"
fi

# Ensure 127.0.0.1 (avoids macOS localhost -> ::1 routing to host services instead of Docker) and resolve port 5432 conflicts
if [[ "${SIS_POSTGRES_HOST:-127.0.0.1}" == "localhost" ]]; then
  .venv/bin/python -c '
from pathlib import Path
p = Path(".env")
txt = p.read_text(encoding="utf-8").replace("SIS_POSTGRES_HOST=localhost", "SIS_POSTGRES_HOST=127.0.0.1")
p.write_text(txt, encoding="utf-8")
'
  export SIS_POSTGRES_HOST="127.0.0.1"
fi

BOUND_PG_PORT="$(docker port eduoss-sis-postgres 5432/tcp 2>/dev/null | head -n 1 | awk -F: '{print $NF}' || true)"
NEW_PG_PORT="$(BOUND_PG_PORT="$BOUND_PG_PORT" .venv/bin/python -c '
import os, socket
from pathlib import Path
import psycopg2

desired = int(os.getenv("SIS_POSTGRES_PORT", "5432"))
bound = os.environ.get("BOUND_PG_PORT", "").strip()

def is_in_use(port: int) -> bool:
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            pass
    return False

def can_connect_eduoss(port: int) -> bool:
    try:
        conn = psycopg2.connect(
            host=os.getenv("SIS_POSTGRES_HOST", "127.0.0.1"),
            port=port,
            dbname=os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
            user=os.getenv("SIS_POSTGRES_USER", "sis_admin"),
            password=os.getenv("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
            connect_timeout=2,
        )
        conn.close()
        return True
    except Exception:
        return False

needs_rebind = False
if bound == str(desired):
    if not can_connect_eduoss(desired):
        needs_rebind = True
elif is_in_use(desired):
    needs_rebind = True

if not needs_rebind:
    print(desired)
else:
    candidate = 5433 if desired == 5432 else desired + 1
    while is_in_use(candidate):
        candidate += 1
    p = Path(".env")
    lines = p.read_text(encoding="utf-8").splitlines()
    out = []
    updated = False
    for line in lines:
        if line.startswith("SIS_POSTGRES_PORT="):
            out.append(f"SIS_POSTGRES_PORT={candidate}")
            updated = True
        else:
            out.append(line)
    if not updated:
        out.append(f"SIS_POSTGRES_PORT={candidate}")
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(candidate)
')"
if [[ "$NEW_PG_PORT" != "${SIS_POSTGRES_PORT:-5432}" ]]; then
  echo "INFO: Host port ${SIS_POSTGRES_PORT:-5432} is already in use; configured SIS_POSTGRES_PORT=${NEW_PG_PORT} in .env for eduoss-sis-postgres."
  export SIS_POSTGRES_PORT="$NEW_PG_PORT"
fi

echo "==> [2/6] Starting Server 1 (PostgreSQL 16 + PgBouncer) & MinIO..."
make phase1
pg_ready=0
for _ in $(seq 1 30); do
  if docker exec eduoss-sis-postgres pg_isready -U "${SIS_POSTGRES_USER:-sis_admin}" -d "${SIS_POSTGRES_DB:-sis_oltp}" >/dev/null 2>&1; then
    pg_ready=1
    break
  fi
  sleep 2
done
if [[ "$pg_ready" -ne 1 ]]; then
  echo "ERROR: eduoss-sis-postgres did not become ready." >&2
  docker logs eduoss-sis-postgres --tail 30 >&2 || true
  exit 1
fi
wait_for_url "http://127.0.0.1:9000/minio/health/live" "MinIO" 30 2
make minio-init

echo "==> [3/6] Seeding synthetic SIS (${SCALE}) & applying PostgreSQL RLS policies..."
.venv/bin/python 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale "$SCALE" --seed 42
docker exec -i -e PGPASSWORD="${SIS_POSTGRES_PASSWORD:-change_me_local_oltp}" -e PGOPTIONS="-c client_min_messages=warning" eduoss-sis-postgres \
  psql -v ON_ERROR_STOP=1 -U "${SIS_POSTGRES_USER:-sis_admin}" -d "${SIS_POSTGRES_DB:-sis_oltp}" < 01-oltp-olap-and-dba/sql/rls_policies.sql >/dev/null
docker exec -i -e PGPASSWORD="${SIS_POSTGRES_PASSWORD:-change_me_local_oltp}" -e PGOPTIONS="-c client_min_messages=warning" eduoss-sis-postgres \
  psql -v ON_ERROR_STOP=1 -U "${SIS_POSTGRES_USER:-sis_admin}" -d "${SIS_POSTGRES_DB:-sis_oltp}" < 01-oltp-olap-and-dba/sql/rls_dev_test_users.sql >/dev/null

echo "==> [4/6] Running dlt Bronze ingestion & unified dbt Core build..."
.venv/bin/python 02-elt-and-orchestration/ingestion/dlt_sis_bronze.py
.venv/bin/python 02-elt-and-orchestration/ingestion/dlt_external_sources.py
make dbt-build

echo "==> [5/6] Generating Phase 6 State SLDS, SEM 5-Yr Forecast & Accreditation Matrix..."
.venv/bin/python 06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
.venv/bin/python 06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py
.venv/bin/python 06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py

if [[ "$MODE" == "full" ]]; then
  echo "==> [5b] Bringing up OpenMetadata (:8585), Superset (:8088), and Frappe Helpdesk (:8089)..."
  docker compose -f 03-data-governance/openmetadata/docker-compose.yml --profile governance up -d
  wait_for_url "http://127.0.0.1:8585/api/v1/system/version" "OpenMetadata" 60 5 || {
    docker logs eduoss-om-server --tail 40 >&2 || true
    exit 1
  }

  docker compose -f 04-bi-and-analytics/superset/docker-compose.superset.yml --profile bi up -d
  wait_for_url "http://127.0.0.1:8088/health" "Apache Superset" 40 3 || {
    docker logs eduoss-superset --tail 40 >&2 || true
    exit 1
  }
  docker exec eduoss-superset superset db upgrade >/dev/null 2>&1
  docker exec eduoss-superset superset fab create-admin --username admin --firstname Admin --lastname User --email admin@eduoss.local --password admin >/dev/null 2>&1 || true
  docker exec eduoss-superset superset init >/dev/null 2>&1
  if ! docker exec eduoss-superset python -c "import duckdb_engine" >/dev/null 2>&1; then
    docker exec -u 0 eduoss-superset pip install --no-cache-dir duckdb==1.5.6 duckdb-engine==0.17.0 >/dev/null 2>&1
  fi
  .venv/bin/python 04-bi-and-analytics/superset/bootstrap_superset.py
  .venv/bin/python 03-data-governance/scripts/load_openmetadata_governance.py

  echo "    Building Zensical Data Cookbook (:3080) & starting Frappe Helpdesk (:8089) (first Frappe boot creates site & installs DocTypes; ~3-5 min on Apple Silicon)..."
  .venv/bin/python 05-service-delivery-and-pm/ticketing/build_cookbook.py
  docker compose -f 05-service-delivery-and-pm/ticketing/docker-compose.itsm.yml --profile itsm up -d \
    frappe-redis-cache frappe-redis-queue frappe-backend frappe-websocket frappe-queue-short frappe-scheduler frappe-frontend cookbook
  wait_for_url "http://127.0.0.1:8089/api/method/ping" "Frappe Helpdesk" 120 5 || {
    docker logs eduoss-frappe-create-site --tail 30 >&2 || true
    docker logs eduoss-frappe-backend --tail 30 >&2 || true
    exit 1
  }
  wait_for_url "http://127.0.0.1:3080/" "Zensical Cookbook" 30 2 || {
    docker logs eduoss-cookbook --tail 30 >&2 || true
    exit 1
  }
  .venv/bin/python 05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py

  echo "==> [5c] Starting Dagster (:3000) & EduAI (:8502)..."
  mkdir -p logs
  if ! curl -sf http://127.0.0.1:3000/ >/dev/null 2>&1; then
    (cd 02-elt-and-orchestration && PYTHONPATH="$PWD" ../.venv/bin/python -c '
import os, subprocess, sys
with open(os.path.join(sys.argv[1], "logs", "dagster.log"), "ab") as logf:
    proc = subprocess.Popen(
        [sys.argv[2], "dev", "-f", "orchestration/definitions.py", "-h", "127.0.0.1", "-p", "3000"],
        stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True,
    )
    open(os.path.join(sys.argv[1], "logs", "dagster.pid"), "w").write(str(proc.pid) + "\n")
' "$REPO_ROOT" "$REPO_ROOT/.venv/bin/dagster")
    wait_for_url "http://127.0.0.1:3000/" "Dagster UI" 30 2 || {
      tail -n 30 "$REPO_ROOT/logs/dagster.log" >&2 || true
      exit 1
    }
  fi
  if ! curl -sf http://127.0.0.1:8502/healthz >/dev/null 2>&1; then
    .venv/bin/python -c '
import os, subprocess, sys
with open(os.path.join(sys.argv[1], "logs", "eduai.log"), "ab") as logf:
    proc = subprocess.Popen(
        [sys.argv[2], "04-bi-and-analytics/ai_assistant/web_app.py"],
        stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True,
    )
    open(os.path.join(sys.argv[1], "logs", "eduai.pid"), "w").write(str(proc.pid) + "\n")
' "$REPO_ROOT" "$REPO_ROOT/.venv/bin/python"
    wait_for_url "http://127.0.0.1:8502/healthz" "EduAI" 30 1 || {
      tail -n 30 "$REPO_ROOT/logs/eduai.log" >&2 || true
      exit 1
    }
  fi
fi

echo "==> [6/6] Running lint, test verification & soft VS Code workbench setup..."
make lint
make test
if [[ "$MODE" == "full" ]]; then
  make verify SUITE=smoke
fi
.venv/bin/python scripts/setup_vscode_workbench.py --soft >/dev/null || true

echo ""
echo "✅ edu-oss quickstart (${MODE}) complete!"
echo "   - Postgres / PgBouncer : ${SIS_POSTGRES_HOST:-127.0.0.1}:${SIS_POSTGRES_PORT:-5432} / :6432"
echo "   - MinIO Console        : http://127.0.0.1:9001"
if [[ "$MODE" == "full" ]]; then
  echo "   - Dagster UI           : http://127.0.0.1:3000"
  echo "   - OpenMetadata         : http://127.0.0.1:8585 (admin@open-metadata.org / admin)"
  echo "   - Apache Superset      : http://127.0.0.1:8088 (admin / admin)"
  echo "   - Frappe Helpdesk      : http://127.0.0.1:8089/helpdesk (Administrator / admin)"
  echo "   - Zensical Cookbook    : http://127.0.0.1:3080 (static IR & Analyst Cookbook, no login required)"
  echo "   - EduAI (Local Chat)   : http://127.0.0.1:8502"
fi
