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

### Windows (Native PowerShell or WSL 2 Ubuntu)

**Option 1 — Native Windows PowerShell (Docker Desktop + Python 3.12 + [`uv`](https://docs.astral.sh/uv/), no `make` required):**
```powershell
# Install uv (fast Python 3.12 toolchain) alongside Docker Desktop & Git for Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```
*(Git preserves LF line endings for container scripts automatically via `.gitattributes`.)*

**Option 2 — Windows WSL 2 Ubuntu (full `make` parity):**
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
`make demo-up` and `make quickstart FULL=1` launch **EduAI** (`/eduai/` or `:8502`) by default, preconfigured via `OLLAMA_HOST` and `OLLAMA_MODEL` (default `gemma4:26b` — a 26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows, fitting cleanly on 32 GB machines alongside Docker/Colima; remote CPU VMs default to `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL`) in `.env`. Install [Ollama](https://ollama.com) and pull weights to enable live Text-to-SQL:
```bash
ollama pull gemma4:26b
```
*(You can also point `OLLAMA_MODEL` to `gemma4:26b-mlx`, `gemma4:26b-a4b-it-qat`, or any other local Ollama model tag. Core `make quickstart` pipelines run end-to-end without Ollama.)*

### Verify Prerequisites
```bash
docker --version && docker compose version && uv --version
```

---

## Launch the Turnkey Portal (`https://localhost/`)

Navigate to the folder where you want the repository placed, clone `edu-oss`, and launch the unified `deploy/docker-compose.prod.yml` stack with embedded Dex OIDC (`--profile demo-auth`), Tabularis (`/dba/`), VSCodium (`/ide/`), and MLflow (`/mlflow/`) at **`https://localhost/`**:

```bash
# macOS / Linux / WSL 2
mkdir -p ~/projects && cd ~/projects
git clone https://github.com/division-labs/edu-oss.git && cd edu-oss
make bootstrap
make demo-up                           # Or `DEMO_SCALE=ci make demo-up` for fast ~1k-student seeding
```

```powershell
# Windows PowerShell (no `make` required — identical command verbs via scripts/eduoss_cli.py)
mkdir ~\projects; cd ~\projects
git clone https://github.com/division-labs/edu-oss.git; cd edu-oss
python scripts/eduoss_cli.py bootstrap
python scripts/eduoss_cli.py demo-up   # Or `--scale ci` for fast ~1k-student seeding
```

| Action | macOS / Linux / WSL 2 | Windows PowerShell (no `make`) |
| :--- | :--- | :--- |
| Bootstrap `.venv` & `.env` | `make bootstrap` | `python scripts/eduoss_cli.py bootstrap` |
| Launch Turnkey Portal (`https://localhost/`) | `make demo-up` | `python scripts/eduoss_cli.py demo-up` |
| Pull latest GHCR images | `make demo-pull` | `python scripts/eduoss_cli.py demo-pull` |
| Pause (keep data & volumes) | `make stop` | `python scripts/eduoss_cli.py stop` |
| Remove containers (keep volumes & `data/`) | `make down` | `python scripts/eduoss_cli.py down` |
| Factory reset (wipe containers, volumes & `data/`) | `make reset` | `python scripts/eduoss_cli.py reset` |
| Restore exact fresh `git clone` | `make distclean CONFIRM=1` | `python scripts/eduoss_cli.py distclean --confirm` |

---

## Optional Host-Mode Dev Stacks (Direct Ports)

### Fast Core Pipeline (~60 seconds, No BI/ITSM Containers)

Starts **PostgreSQL 16 + PgBouncer**, **MinIO**, seeds the `--scale ci` university dataset, runs **`dlt`** Bronze ingestion, builds the unified **`dbt` Core** Medallion warehouse and data quality tests, generates Phase 6 State SLDS/SEM/Accreditation outputs, and runs `ruff` + `sqlfluff` + `pytest`:

```bash
make bootstrap
make quickstart
```

### Full Host-Mode 7-Phase Stack (`FULL=1`)

Brings up everything in Core **plus** direct-port **OpenMetadata (`:8585`)**, **Apache Superset (`:8088`)**, **Frappe Helpdesk (`:8089`)**, **Zensical Cookbook (`:3080`)**, **Dagster (`:3000`)**, and **EduAI (`:8502`)**:

```bash
make bootstrap
make quickstart FULL=1
make verify SUITE=smoke
```

---

## Live Consoles & Default Credentials

| Service | URL | Credentials |
| :--- | :--- | :--- |
| **Turnkey Portal (`make demo-up`)** | `https://localhost/` | Clickable **Demo presets** (`provost_user` / `provost`, `dean_eng_user` / `deaneng`, `ir_analyst` / `analyst`, `admin` / `admin`) |
| **MinIO Console** | `http://127.0.0.1:9001` | `minioadmin` / `change_me_local_minio` |
| **Dagster UI** | `http://127.0.0.1:3000` | — |
| **OpenMetadata** | `http://127.0.0.1:8585` | `admin@open-metadata.org` / `admin` (`ir_analyst`, `provost_user`, `dean_eng_user`) |
| **Apache Superset** | `http://127.0.0.1:8088` | `admin` / `admin` (`provost_user`/`provost`, `dean_eng_user`/`deaneng`, `ir_analyst`/`analyst`) |
| **Frappe Helpdesk** | `http://127.0.0.1:8089/helpdesk` | `Administrator` / `admin` (`ir_analyst@eduoss.local` / `analyst`, `provost_user@eduoss.local` / `provost`, `dean_eng_user@eduoss.local` / `deaneng`) |
| **Zensical Cookbook** | `http://127.0.0.1:3080` (or `/cookbook/`) | Editable IR & Analyst Cookbook (`Admin`/`Analyst` inline WYSIWYG editing behind Portal SSO) |
| **EduAI (Local Chat)** | `http://127.0.0.1:8502` | Server-enforced RBAC (`X-Eduoss-Role` / `IR_AI_ROLE`) |

> **Security Note:** Replace placeholder credentials in `.env` and front services with [`deploy/Caddyfile`](../deploy/Caddyfile) + campus OIDC before exposing any port beyond `localhost`.

---

## `make` Command Reference & Troubleshooting

| Command | Purpose |
| :--- | :--- |
| `make help` | List all available `edu-oss` starter targets |
| `make bootstrap` | Copy `.env.example` → `.env`, create Python 3.12 `.venv` via `uv`, and install dependencies |
| `make demo-up` / `make down` / `make reset` | One-command turnkey Portal stack (`https://localhost/` + Dex OIDC + Tabularis), teardown, or factory volume wipe |
| `make quickstart` / `FULL=1` | One-command host-mode core stack or full 7-phase platform launch |
| `make start` / `CORE=1` | Fast-resume an already-initialized stack after `make stop` / `make down` (no re-seeding) |
| `make verify` / `SUITE=diamond\|smoke\|all` | Run live cross-service integration seams, Diamond E2E contracts, or console smoke tests |
| `make security` / `REDTEAM=1` | Run container hardening, IaC parity, `pip-audit`, Trivy, GHCR supply-chain, or live Red-Team checks |
| `make phase1` / `ACTION=down` | Start or stop Phase 1 containers (`sis-postgres`, `sis-pgbouncer`, `minio`) |
| `make stop` | Gracefully stop Dagster (`:3000`) & EduAI (`:8502`) and pause all Compose stacks (keeps volumes) |
| `make down` | Stop Dagster & EduAI and tear down all Compose containers/networks (keeps named volumes) |
| `make reset` / `make distclean CONFIRM=1` | Factory reset (volumes, `data/`, `logs/`) or full fresh-clone restore (`reset` + `git clean -fdx`) |
| `make minio-init` | Idempotently create `lakehouse-bronze`, `lakehouse-silver`, and `lakehouse-gold` (versioned) |
| `make seed` / `SCALE=ci\|full` | Load deterministic `--scale ci` (~1k) or `--scale full` (120k+ persons) SIS data |
| `make dbt-build` | Run unified `university_analytics` models, snapshots, and data quality tests |
| `make eduai` / `make dagster` | Launch **EduAI** (`:8502`) or **Dagster UI** (`:3000`) standalone |
| `make lint` / `make test` | Run `ruff check .` + `pyright` + `sqlfluff lint` and `pytest` suites |
| `make vscode-setup` | Pre-install VS Code extensions (`dbt`, `SQLFluff`, `Ruff`, `Python`) & `~/.pgpass` |
| `make pdf` | Render [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](../edu-oss-playbook.pdf) from [`docs/edu-oss-playbook.html`](./edu-oss-playbook.html) |
| `make restore-drill` | Run non-destructive encrypted backup restore drill into temp volumes & log RPO/RTO |

- **`docker compose` not found on macOS:** Ensure `~/.docker/config.json` includes `"/opt/homebrew/lib/docker/cli-plugins"` under `cliPluginsExtraDirs`.
- **Host PostgreSQL already running on port `5432` (e.g., Postgres.app / Homebrew PostgreSQL):** `quickstart.sh` automatically detects the conflict and sets `SIS_POSTGRES_PORT=5433` (or the next free port) in `.env`. For manual `make phase1` runs, set `SIS_POSTGRES_PORT=5433` in `.env` before starting containers.
- **OpenMetadata / Superset out of memory on macOS:** Run `colima stop && colima start --cpu 4 --memory 12`.
- **First-boot Frappe Helpdesk timing on Apple Silicon:** `ghcr.io/frappe/helpdesk:main` runs under amd64 emulation; initial site & DocType installation takes ~3–5 minutes on first launch (subsequent starts are fast).
- **MinIO image pulls:** `01-oltp-olap-and-dba/docker-compose.yml` uses `cgr.dev/chainguard/minio:latest` (no Docker Hub login required).

---

## Remote Analyst & DBM Access (Tabularis Web & Engineering IDEs)

Analysts and DBAs keep **zero campus databases or `L3`/`L4` student PII on personal laptops** and most users never need SSH tunnels or local SQL client installs:

1. **Tabularis Web (Role-Isolated DBM & Analyst SQL Portal — Apache-2.0):**
   - **Local / LAN Dev (`make start`):** Open **`https://<analytics-host>:8978`** (or `https://127.0.0.1:8978`, accepting Caddy's local self-signed TLS cert; dev password `EduossTabularisLocal2026!`) for SQL Notebooks, Visual `EXPLAIN` plan graphs, Visual Query Builder, inline CRUD, and DDL generation across **PostgreSQL** (`sis-postgres` direct DBA + `sis-pgbouncer` analyst RBAC) and **DuckDB** (`university_lakehouse_bi.duckdb`).
   - **Production Zero-Trust (`--profile admin`):** Access **`https://<host>/dba/`** behind Caddy + `oauth2-proxy` (`TABULARIS_AUTH=proxy`, `--base-path /dba/`, zero host ports). `Admin` routes to full `tabularis` (`Postgres Direct` + `PgBouncer` + `DuckDB`), while `Analyst` routes to isolated `tabularis-analyst` (`PgBouncer` read-only + `DuckDB`).

2. **VSCodium (`Open-Remote-SSH`) / VS Code `Remote - SSH` / Campus VDI & Optional VSCodium Web (`--profile ide`):**
   - For engineers authoring dbt models, Python scripts, and SQLFluff-linted SQL, connect via **Open-Remote-SSH** (`jeanp413.open-remote-ssh` in VSCodium) or **Remote - SSH** (`ms-vscode-remote.remote-ssh`) from any client OS to `<user>@<analytics-host>` (or open VSCodium/VS Code on a Campus VDI jumpbox) and open the `EduOSS` folder.
   - Run **`make vscode-setup`** in the integrated terminal (or accept the workspace recommended extensions prompt) to install [`.vscode/extensions.json`](../.vscode/extensions.json) (`bastienboutonnet.vscode-dbt`, `sqlfluff.vscode-sqlfluff`, `charliermarsh.ruff`, `ms-python.python`) and write local-dev `~/.pgpass` (`0600`) entries for `psql` / CLI access without committing plaintext passwords to git.
   - For deployments without VDI/SSH access, enable the optional browser VSCodium (Code - OSS) IDE behind Caddy + `oauth2-proxy` at `https://<host>/ide/` (`docker compose -f deploy/docker-compose.prod.yml --profile ide up -d --build`), pre-baked from [`deploy/vscodium.Dockerfile`](../deploy/vscodium.Dockerfile).

---

## Stopping, Resuming & Resetting the Stack

All persistent state lives in named Docker volumes (`sis_postgres_data`, `minio_data`, `om_db_data`, `om_search_data`, `superset_home`, `frappe_mariadb_data`, `frappe_sites`, `frappe_redis_queue_data`) plus local `data/` and `.dagster/` directories:

- **Pause at end of day (preserves all containers, seeded data, dashboards, tickets & MinIO buckets):**
  ```bash
  make stop
  # Optional on macOS to reclaim Docker VM RAM:
  colima stop
  ```
- **Resume the next day in ~60s without re-seeding (`make start CORE=1` for Phase 1 + Dagster + EduAI only):**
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
