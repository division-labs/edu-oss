# `edu-oss` Quickstart Guide

Get **`edu-oss`** running locally in **one command**.

---

## Prerequisites (macOS & Linux)

### macOS (Apple Silicon / Intel via Homebrew)
```bash
# 1. Install Homebrew (if not installed)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 2. Install Colima (OSS Docker runtime), Docker CLI, Docker Compose, and uv
brew install colima docker docker-compose uv

# 3. Register Homebrew's docker-compose plugin so `docker compose` works
mkdir -p ~/.docker
cat > ~/.docker/config.json <<'EOF'
{
  "cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]
}
EOF

# 4. Start Colima with 4 vCPU / 12 GiB RAM (supports all 7 phases)
colima start --cpu 4 --memory 12
```

### Linux (Ubuntu / Debian)
```bash
# 1. Install Docker Engine & Compose plugin
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER" && newgrp docker

# 2. Install uv (fast Python 3.12 toolchain)
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Windows (WSL 2 Ubuntu)
```powershell
# 1. In PowerShell (Administrator): install WSL 2 with Ubuntu and reboot if prompted
wsl --install -d Ubuntu
```
Then open the **Ubuntu (WSL 2)** terminal and run:
```bash
# 2. Install make, Docker Engine (or enable Docker Desktop WSL 2 integration), and uv
sudo apt-get update && sudo apt-get install -y make curl git
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER" && newgrp docker
curl -LsSf https://astral.sh/uv/install.sh | sh
```
*(Tip: Clone the repository inside the WSL 2 filesystem, e.g. `~/projects/EduOSS`, for fast Docker volume I/O, and open it in VS Code via the **Remote - WSL** extension.)*

### Local AI (Configured by Default for EduAI; Optional for Core Pipeline)
`make quickstart-full` launches **EduAI (`:8502`)** by default, preconfigured via `OLLAMA_HOST` and `OLLAMA_MODEL` (default `gemma4:26b` — a 26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows, fitting cleanly on 32 GB machines alongside Docker/Colima) in `.env`. Install [Ollama](https://ollama.com) and pull weights to enable live Text-to-SQL:
```bash
ollama pull gemma4:26b
```
*(You can also point `OLLAMA_MODEL` to `gemma4:26b-mlx`, `gemma4:26b-a4b-it-qat`, or any other local Ollama model tag. Core `make quickstart` pipelines run end-to-end without Ollama.)*

### Verify Prerequisites
```bash
docker --version && docker compose version && uv --version
```

---

## Option A: Fast Core Quickstart (~60 seconds)

Starts **PostgreSQL 16 + PgBouncer**, **MinIO**, seeds the `--scale ci` university dataset, runs **`dlt`** Bronze ingestion, builds all **29 `dbt` models + 27 tests (`PASS=64`)**, generates Phase 6 State SLDS/SEM/Accreditation outputs, and runs `ruff` + `sqlfluff` + `pytest`:

```bash
make bootstrap
make quickstart
```

---

## Option B: Full 7-Phase Platform Quickstart

Brings up everything in Option A (with `--scale full` 120k+ persons) **plus** **OpenMetadata (`:8585`)**, **Apache Superset (`:8088`)**, **Frappe Helpdesk (`:8089`)**, **Dagster (`:3000`)**, and **EduAI (`:8502`)**, pre-seeded with dashboards, governed SQL queries, Steward owners, persona users, tickets, and KB articles:

```bash
make bootstrap
make quickstart-full
make smoke-test
```

---

## Live Consoles & Default Credentials

| Service | URL | Credentials |
| :--- | :--- | :--- |
| **MinIO Console** | `http://127.0.0.1:9001` | `minioadmin` / `change_me_local_minio` |
| **Dagster UI** | `http://127.0.0.1:3000` | — |
| **OpenMetadata** | `http://127.0.0.1:8585` | `admin@open-metadata.org` / `admin` (`ir_analyst`, `provost_user`, `dean_eng_user`, `dean_arts_user`) |
| **Apache Superset** | `http://127.0.0.1:8088` | `admin` / `admin` (`provost_user`/`provost`, `dean_eng_user`/`deaneng`, `dean_arts_user`/`deanarts`) |
| **Frappe Helpdesk** | `http://127.0.0.1:8089/helpdesk` | `Administrator` / `admin` (`ir_analyst@eduoss.local` / `eduoss_demo_2026`, `provost_user@eduoss.local`, `dean_*`) |
| **EduAI (Local Chat)** | `http://127.0.0.1:8502` | Server-enforced RBAC (`X-Eduoss-Role` / `IR_AI_ROLE`) |

> **Security Note:** Replace placeholder credentials in `.env` and front services with [`docs/Caddyfile.example`](./Caddyfile.example) + campus OIDC before exposing any port beyond `localhost`.

---

## `make` Command Reference & Troubleshooting

| Command | Purpose |
| :--- | :--- |
| `make help` | List all available `edu-oss` starter targets |
| `make bootstrap` | Copy `.env.example` → `.env`, create Python 3.12 `.venv` via `uv`, and install dependencies |
| `make quickstart` / `quickstart-full` | One-command core stack or full 7-phase platform launch |
| `make start` / `make start-core` | Fast-resume an already-initialized stack after `make stop` / `make down` (no re-seeding) |
| `make smoke-test` | Health-check all 6 live consoles and verify EduAI role-scoped RLS |
| `make live-e2e` | Run live E2E injection check across EduAI, Superset & Frappe (`STAGE=baseline\|m0.2.1..m0.2.5`) |
| `make phase1-up` / `phase1-down` | Start or stop Phase 1 containers (`sis-postgres`, `sis-pgbouncer`, `minio`) |
| `make stop` | Gracefully stop Dagster (`:3000`) & EduAI (`:8502`) and pause all Compose stacks (keeps volumes) |
| `make down` | Stop Dagster & EduAI and tear down all Compose containers/networks (keeps named volumes) |
| `make reset` | Factory reset: `make down -v` and clear local `data/*.duckdb`, `data/exports/`, `logs/`, `.dagster/` |
| `make minio-init` | Idempotently create `lakehouse-bronze`, `lakehouse-silver`, and `lakehouse-gold` (versioned) |
| `make seed-ci` / `seed-full` | Load deterministic `--scale ci` (~1k) or `--scale full` (120k+ persons) SIS data |
| `make dbt-build` | Run unified `university_analytics` models, snapshots, and 27 tests |
| `make eduai` / `make dagster` | Launch **EduAI** (`:8502`) or **Dagster UI** (`:3000`) standalone |
| `make lint` / `make test` | Run `ruff check .` + `sqlfluff lint` and `pytest` suites |
| `make vscode-setup` | Pre-install VS Code extensions, SQLTools `.node-runtime`, and `@duckdb/node-api` |
| `make pdf` | Render [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](../edu-oss-playbook.pdf) from [`docs/edu-oss-playbook.html`](./edu-oss-playbook.html) |
| `make restore-drill` | Run non-destructive encrypted backup restore drill into temp volumes & log RPO/RTO |

- **`docker compose` not found on macOS:** Ensure `~/.docker/config.json` includes `"/opt/homebrew/lib/docker/cli-plugins"` under `cliPluginsExtraDirs`.
- **Host PostgreSQL already running on port `5432` (e.g., Postgres.app / Homebrew PostgreSQL):** `quickstart.sh` automatically detects the conflict and sets `SIS_POSTGRES_PORT=5433` (or the next free port) in `.env`. For manual `make phase1-up` runs, set `SIS_POSTGRES_PORT=5433` in `.env` before starting containers.
- **OpenMetadata / Superset out of memory on macOS:** Run `colima stop && colima start --cpu 4 --memory 12`.
- **First-boot Frappe Helpdesk timing on Apple Silicon:** `ghcr.io/frappe/helpdesk:main` runs under amd64 emulation; initial site & DocType installation takes ~3–5 minutes on first launch (subsequent starts are fast).
- **MinIO image pulls:** `01-oltp-olap-and-dba/docker-compose.yml` uses `cgr.dev/chainguard/minio:latest` (no Docker Hub login required).

---

## Remote Analyst Workspaces (`Remote - SSH`, Campus VDI & `--profile ide`)

Analysts keep **zero campus databases or `L3`/`L4` student PII on personal laptops** by running VS Code against the host server / analytics VM via one of three standard workflows:

1. **VS Code `Remote - SSH` (Any POSIX / Windows / macOS Client → Running Host):**
   - Enable OpenSSH server on the host running `edu-oss` (`make start` or `make quickstart-full`) over your campus LAN or VPN, and ensure **Node.js ≥ 22 LTS** is installed on that host (required by SQLTools' `@duckdb/node-api` driver via `"sqltools.useNodeRuntime": true`).
   - From your client laptop's VS Code, install **Remote - SSH** (`ms-vscode-remote.remote-ssh`), connect to `<user>@<analytics-host>`, and open the `EduOSS` folder on the host.
   - Run **`make vscode-setup`** in the integrated terminal (or accept the workspace recommended extensions prompt) to pre-install all extensions from [`.vscode/extensions.json`](../.vscode/extensions.json), write SQLTools' `.node-runtime`, and pre-install `@duckdb/node-api` with zero first-run popups.
   - Query concurrently with zero DuckDB file-lock conflicts and zero `BYPASSRLS` defaults via [`.vscode/settings.json`](../.vscode/settings.json):
     - **`eduoss_duckdb_bi (Read-Only Gold/Semantic)`** — opens `./data/university_lakehouse_bi.duckdb` in `Read Only` mode (`L1_Public`/`L2_Internal` Gold/Semantic tables).
     - **`eduoss_analyst_pgbouncer (RBAC Non-Superuser)`** — connects on `127.0.0.1:6432` (PgBouncer on the host) as `ir_analyst_user` (`test_analyst_pw` in `dev`; provision individual logins via [`01-oltp-olap-and-dba/sql/analyst_rbac_roles.sql`](../01-oltp-olap-and-dba/sql/analyst_rbac_roles.sql) + `deploy/pgbouncer/generate_userlist.py`).
     - **`eduoss_sis_dean_eng (RLS Scoped)`** — connects as `dean_eng_user` (`test_eng_pw` in `dev`) to verify college-level PostgreSQL Row-Level Security.

2. **Campus VDI / Remote Desktop Jumpbox:**
   - Open VS Code directly inside the campus VDI session on the internal network using the exact same [`.vscode/settings.json`](../.vscode/settings.json) connections (`READ_ONLY` BI DuckDB + PgBouncer `:6432` with `askForPassword: true`).

3. **Optional Browser IDE (`codercom/code-server`, `--profile ide`):**
   - For deployments running the unified zero-trust Compose stack without VDI/SSH access, enable the optional browser IDE behind Caddy (`:443`) + `oauth2-proxy` at `https://<host>/ide/`:
     ```bash
     docker compose -f deploy/docker-compose.prod.yml --profile ide up -d --build
     ```
   - Built from [`deploy/code-server.Dockerfile`](../deploy/code-server.Dockerfile), `code-server` pre-bakes all extensions and `@duckdb/node-api` at image build time, runs strictly on the internal `eduoss_internal` Docker network (no host ports), mounts `university_lakehouse_bi.duckdb` read-only (`L1`/`L2` only), and preconfigures SQLTools against `sis-pgbouncer:5432` via [`deploy/code-server/settings.json`](../deploy/code-server/settings.json).

---

## Stopping, Resuming & Resetting the Stack

All persistent state lives in named Docker volumes (`sis_postgres_data`, `minio_data`, `om_db_data`, `om_search_data`, `superset_home`, `frappe_mariadb_data`, `frappe_sites`, `frappe_redis_queue_data`) plus local `data/` and `.dagster/` directories:

- **Pause at end of day (preserves all containers, seeded data, dashboards, tickets & MinIO buckets):**
  ```bash
  make stop
  # Optional on macOS to reclaim Docker VM RAM:
  colima stop
  ```
- **Resume the next day in ~60s without re-seeding (`make start-core` for Phase 1 + Dagster + EduAI only):**
  ```bash
  make start
  ```
- **Full container & network teardown (preserves all named database, MinIO, OpenSearch & Superset volumes):**
  ```bash
  make down
  ```
- **Clean factory reset (deletes all named volumes, DuckDB snapshots, exports & logs; keeps `.env` and `.venv`):**
  ```bash
  make reset
  ```

For the complete step-by-step operator guide across every tool, SQL view, governance workflow, dashboard, and statutory export, see [`docs/WALKTHROUGH.md`](./WALKTHROUGH.md).
