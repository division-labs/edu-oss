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
`make demo-up` launches **EduAI** (`/eduai/`) by default, preconfigured via `OLLAMA_HOST` and `OLLAMA_MODEL` (default `gemma4:26b` — a 26B-A4B MoE model resolving to 16 GB MLX `nvfp4` on Apple Silicon and `Q4_K_M` on Linux/Windows, fitting cleanly on 32 GB machines alongside Docker/Colima; remote CPU VMs default to `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL`) in `.env`. Install [Ollama](https://ollama.com) and pull weights to enable live Text-to-SQL:
```bash
ollama pull gemma4:26b
```
*(You can also point `OLLAMA_MODEL` to `gemma4:26b-mlx`, `gemma4:26b-a4b-it-qat`, or any other local Ollama model tag. Core data, dbt, BI, governance, and ITSM services run end-to-end without Ollama.)*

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
make demo-up
```

```powershell
# Windows PowerShell (no make required)
mkdir ~\projects; cd ~\projects
git clone https://github.com/division-labs/edu-oss.git; cd edu-oss
python scripts/eduoss_cli.py bootstrap
python scripts/eduoss_cli.py demo-up
```

*(Pass `DEMO_SCALE=ci make demo-up` or `python scripts/eduoss_cli.py demo-up --scale ci` for a fast ~1k-student seed.)*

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

## Live Consoles & Default Credentials

All services run behind Caddy HTTPS (`https://localhost/`) + Dex OIDC SSO on the isolated `eduoss_data_internal` network (zero backend host ports):

| Service | Portal Path | Credentials |
| :--- | :--- | :--- |
| Turnkey Landing Portal | `https://localhost/` | Clickable Demo presets (`provost_user` / `provost`, `dean_eng_user` / `deaneng`, `ir_analyst` / `analyst`, `admin` / `admin`) |
| EduAI (Local Chat) | `https://localhost/eduai/` | OIDC SSO (server-enforced RBAC) |
| Apache Superset | `https://localhost/superset/` | OIDC SSO (`provost_user`, `dean_eng_user`, `ir_analyst`, `admin`) |
| Frappe Helpdesk & Portal | `https://localhost/helpdesk/` & `/help/` | OIDC SSO (`/sso/frappe` in demo; Customers route to `/help/`, Agents to `/helpdesk/` & `/kanban/`) |
| Projects (Epics & Gantt) | `https://localhost/projects/` | OIDC SSO (`admin` & `ir_analyst`, hidden from `provost_user` & `dean_eng_user` by default) |
| OpenMetadata | `https://localhost/governance/` | OIDC SSO (`provost_user`, `ir_analyst`, `admin`) |
| Zensical Data Cookbook | `https://localhost/cookbook/` | OIDC SSO (`Admin`/`Analyst` inline WYSIWYG editing) |
| Dagster OSS | `https://localhost/dagster/` | OIDC SSO (`ir_analyst`, `admin`) |
| Tabularis Web DBM | `https://localhost/dba/` | OIDC SSO (`admin` full DBM; `ir_analyst` read-only PgBouncer + DuckDB) |
| MinIO Console | `https://localhost/minio/` | OIDC SSO (`admin` only) |

> **Security Note:** Replace placeholder credentials in `.env` and switch `EDUOSS_ENV=production` + campus OIDC before exposing any host beyond `localhost`.

---

## `make` Command Reference & Troubleshooting

| Command | Purpose |
| :--- | :--- |
| `make help` | List all available `edu-oss` commands |
| `make bootstrap` | Copy `.env.example` → `.env`, create Python 3.12 `.venv` via `uv`, and install dependencies |
| `make demo-up` / `DEV=1` / `BUILD=1` / `PULL=1` | Launch turnkey Portal stack (`https://localhost/` + Dex OIDC + `eduoss-bootstrap`; `DEV=1` mounts local seeding scripts `:ro`) |
| `make demo-pull` | Pull latest prebuilt multi-arch GHCR & upstream container images |
| `make prod-up` | Launch standup/production stack (validates `.env` & internal TLS) |
| `make stop` / `make down` | Pause containers or tear down containers/networks (keeps named volumes) |
| `make reset` / `make distclean CONFIRM=1` | Factory reset (volumes, `data/`, `logs/`) or full fresh-clone restore (`reset` + `git clean -fdx`) |
| `make doctor` | Read-only preflight & live health diagnostic across all internal services |
| `make verify` / `SUITE=diamond\|all` | Run live cross-service integration seams or Diamond E2E contracts |
| `make security` / `REDTEAM=1` | Run container hardening, IaC parity, `pip-audit`, Trivy, GHCR supply-chain, or live Red-Team checks |
| `make dbt-build` / `make reconcile` | Run unified `university_analytics` models/tests or parallel-run shadow reconciliation |
| `make lint` / `make test` | Run `ruff check .` + `pyright` + `sqlfluff lint` and `pytest` suites |
| `make vscode-setup` | Pre-install VS Code extensions (`dbt`, `SQLFluff`, `Ruff`, `Python`) & `~/.pgpass` |
| `make pdf` | Render [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](../edu-oss-playbook.pdf) from [`docs/edu-oss-playbook.html`](./edu-oss-playbook.html) |
| `make restore-drill` | Run non-destructive encrypted backup restore drill into temp volumes & log RPO/RTO |

- **`docker compose` not found on macOS:** Ensure `~/.docker/config.json` includes `"/opt/homebrew/lib/docker/cli-plugins"` under `cliPluginsExtraDirs`.
- **OpenMetadata / Superset out of memory on macOS:** Run `colima stop && colima start --cpu 4 --memory 12`.
- **First-boot Frappe Helpdesk timing on Apple Silicon:** `ghcr.io/frappe/helpdesk` runs under amd64 emulation; initial site & DocType installation takes ~3–5 minutes on first launch (subsequent starts are fast).
- **MinIO image pulls:** `deploy/docker-compose.prod.yml` uses `cgr.dev/chainguard/minio:latest` (no Docker Hub login required).

---

## Remote Analyst & DBM Access (Tabularis Web & Engineering IDEs)

Analysts and DBAs keep **zero campus databases or `L3`/`L4` student PII on personal laptops** and most users never need SSH tunnels or local SQL client installs:

1. **Tabularis Web (Role-Isolated DBM & Analyst SQL Portal — Apache-2.0):**
   - Access **`https://<host>/dba/`** behind Caddy + `oauth2-proxy` (`TABULARIS_AUTH=proxy`, `--base-path /dba/`, zero host ports). `Admin` routes to full `tabularis` (`Postgres Direct` + `PgBouncer` + `DuckDB`), while `Analyst` routes to isolated `tabularis-analyst` (`PgBouncer` read-only + `DuckDB`).

2. **VSCodium (`Open-Remote-SSH`) / VS Code `Remote - SSH` / Campus VDI & Optional VSCodium Web (`--profile ide`):**
   - For engineers authoring dbt models, Python scripts, and SQLFluff-linted SQL, connect via **Open-Remote-SSH** (`jeanp413.open-remote-ssh` in VSCodium) or **Remote - SSH** (`ms-vscode-remote.remote-ssh`) from any client OS to `<user>@<analytics-host>` (or open VSCodium/VS Code on a Campus VDI jumpbox) and open the `EduOSS` folder.
   - Run **`make vscode-setup`** in the integrated terminal (or accept the workspace recommended extensions prompt) to install [`.vscode/extensions.json`](../.vscode/extensions.json) (`bastienboutonnet.vscode-dbt`, `sqlfluff.vscode-sqlfluff`, `charliermarsh.ruff`, `ms-python.python`) and write local-dev `~/.pgpass` (`0600`) entries for `psql` / CLI access without committing plaintext passwords to git.
   - For deployments without VDI/SSH access, enable the optional browser VSCodium (Code - OSS) IDE behind Caddy + `oauth2-proxy` at `https://<host>/ide/` (`--profile ide`), pre-baked from [`deploy/vscodium.Dockerfile`](../deploy/vscodium.Dockerfile).

---

## Stopping, Resuming & Resetting the Stack

All persistent state lives in named Docker volumes (`sis_postgres_data`, `minio_data`, `om_db_data`, `om_search_data`, `superset_home`, `frappe_mariadb_data`, `frappe_sites`, `frappe_redis_queue_data`) plus local `data/` directories:

- **Pause at end of day (preserves all containers, seeded data, dashboards, tickets & MinIO buckets):**
  ```bash
  make stop
  # Optional on macOS to reclaim Docker VM RAM:
  colima stop
  ```
- **Resume the next day without re-seeding:**
  ```bash
  make demo-up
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
