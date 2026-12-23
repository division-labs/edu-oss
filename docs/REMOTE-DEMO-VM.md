# Remote Demo & Pilot Box Deployment Guide

> **Audience:** Institutional Research Teams, Campus IT Evaluators, and Pilot Administrators  
> **Companion Documents:** [`README.md`](../README.md) · [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md) · [`deploy/cloud-init.yaml`](../deploy/cloud-init.yaml)

Deploy a turnkey, zero-trust **`edu-oss` Remote Demo & Pilot Box** on any Ubuntu 24.04 cloud or on-premises VM in minutes using pre-built multi-arch GHCR images, embedded **Dex** OIDC (`--profile demo-auth`), the **EduOSS Platform Portal** (`/`), optional **`--profile ml`** (`MLflow` + `XGBoost` in VSCodium), declarative [`eduoss.provision.json`](../deploy/provision.demo-32gb.json), and automated firewall/TLS provisioning.

---

## 1. Recommended VM Sizing

| Profile | vCPU | RAM | Disk | Ollama Model (`ollama pull`) | Notes |
| :--- | :---: | :---: | :---: | :--- | :--- |
| **Apple Silicon (macOS Host)** | 8+ | 24–32+ GB | 100 GB | `gemma4:26b-mlx` | Native Metal/MLX via `host.docker.internal:11434` bridge |
| **Linux/Windows GPU (Host or `--profile gpu`)** | 8+ | 32+ GB (+16 GB VRAM) | 150 GB NVMe | `gemma4:26b` | Host GPU first, or `--profile gpu` + `deploy/docker-compose.gpu-nvidia.yml` |
| **CPU-Only Evaluation Box (Fallback)** | 8 | 32 GB | 100 GB NVMe | `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL` | 2-bit Gemma 4 26B-A4B MoE quantization via `ollama pull` |

---

## 2. Deployment Options

### Option A: Public HTTPS via Caddy ACME (Custom Domain)

1. Point an `A` / `AAAA` DNS record (for example `demo.university.edu`, and optionally wildcard `*.demo.university.edu` if using [`deploy/Caddyfile.subdomains`](../deploy/Caddyfile.subdomains)) to your VM's public IP.
2. Provide [`deploy/cloud-init.yaml`](../deploy/cloud-init.yaml) as VM **user-data** on launch (or write `/etc/eduoss-vm.env` first):
   ```bash
   EDUOSS_DOMAIN=demo.university.edu
   EDUOSS_INGRESS_MODE=caddy_acme
   EDUOSS_ACME_EMAIL=ir-ops@university.edu
   ```
3. Cloud-init configures `ufw` (`22`, `80`, `443` only), generates random `.env` secrets (`0600`), pulls `ghcr.io/division-labs/*:${EDUOSS_IMAGE_TAG}`, starts `deploy/docker-compose.prod.yml --profile demo-auth`, seeds the university dataset, and runs `make doctor`.

### Option B: Private Campus Evaluation via Tailscale VPN

For zero public exposure on campus or home-lab evaluations:

1. Generate a Tailscale auth key and set `/etc/eduoss-vm.env` (or pass via cloud-init):
   ```bash
   EDUOSS_INGRESS_MODE=tailscale
   TAILSCALE_AUTHKEY=tskey-auth-...
   ```
2. Cloud-init installs Tailscale, restricts `ufw` `:443` traffic solely to `tailscale0`, binds Caddy to the VM's MagicDNS hostname, and preserves SSH (`22`).

### Optional: Wildcard Subdomain Routing

To expose `superset.<domain>`, `eduai.<domain>`, `helpdesk.<domain>`, `governance.<domain>`, `cookbook.<domain>`, `dagster.<domain>`, `dba.<domain>`, `ide.<domain>`, and `mlflow.<domain>` instead of `/superset/`, `/eduai/`, etc.:

1. Set `OAUTH2_PROXY_COOKIE_DOMAINS=.<domain>` and `OAUTH2_PROXY_WHITELIST_DOMAINS=.<domain>` in `.env`.
2. Mount [`deploy/Caddyfile.subdomains`](../deploy/Caddyfile.subdomains) in place of `./Caddyfile` in `deploy/docker-compose.prod.yml`.

---

## 3. Verification & Persona Walkthrough

Once cloud-init completes (`/var/log/cloud-init-output.log`), verify the box (or test the exact same Portal + Dex OIDC stack locally via `make demo-up` and `make down`):

```bash
cd /opt/eduoss/repo
make doctor
make verify-seams
make validate-diamond
make security-redteam
```

Open `https://<your-domain>/` in a browser. You will be routed through **Caddy → `oauth2-proxy` → embedded Dex OIDC** to the **EduOSS Platform Portal** (`/`), where you can launch any console or sign out and test all 4 evaluation personas:

- `provost_user@eduoss.local` (`provost`) — EduAI, Superset (all colleges + Net Tuition `L2_Internal`), OpenMetadata (`DataConsumer`), Data Cookbook & Frappe Helpdesk (`HD Customer`)
- `dean_eng_user@eduoss.local` (`deaneng`) — EduAI (`ENG` RLS), Superset (`ENG` RLS, Net Tuition excluded), Data Cookbook & Frappe Helpdesk (`HD Customer`)
- `ir_analyst@eduoss.local` (`analyst`) — EduAI, Superset (`Alpha`), Dagster, limited Tabularis (`managed-only` IR PgBouncer + DuckDB), VSCodium (`--profile ide`), OpenMetadata (`DataSteward`) & Frappe Ticket Desk + Kanban (`Agent`)
- `admin@eduoss.local` (`admin`) — Full platform & DBA access across all consoles including full Tabularis DBM (`Postgres Direct` + `PgBouncer` + `DuckDB`), VSCodium, Superset (`Admin`), Dagster & Frappe (`System Manager`)

---

## 4. Promoting from Demo (`EDUOSS_ENV=demo`) to Campus Production

When moving from evaluation to real institutional data:

1. Switch `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, and `OIDC_CLIENT_SECRET` to your campus IdP (Entra ID, Okta, Shibboleth) and disable `--profile demo-auth` (`validate_env.py` automatically rejects `demo-auth` when `EDUOSS_ENV=production`).
2. Follow [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md) (`make purge-synthetic` → `make init-campus` → `make reconcile` shadow parallel run → Steward sign-off → dashboard certification).
