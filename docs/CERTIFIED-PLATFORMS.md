# Certified Platforms & Remote Connection Ledger

This ledger tracks which host platforms, container runtimes, and remote access topologies have been verified end-to-end for each **`edu-oss`** release. Entries move from **Provisional** to **Certified** only after completing a clean-machine install and full verification gate.

---

## Certification Gate Criteria

A local host platform is marked **Certified** for a version after passing all of the following from a clean checkout (no pre-existing `.env`, `.venv`, `data/`, or Docker volumes):

1. `make bootstrap` (provisions `.env` and `.venv` via `uv` / Python)
2. `make demo-up` (full `--scale full` OLTP seed, `dlt` Bronze load, `dbt build`, and console bootstrap)
3. `make doctor` (runtime health, `L1`/`L2` BI snapshot isolation, Bronze contract, and backup readiness)
4. `verify_portal_e2e.py --include-mlflow --include-ide` (live HTTPS/OIDC RBAC across all personas + UI checks)
5. Interactive checks on **EduAI** (local Ollama Text-to-SQL), **Apache Superset** (certified tabs & college RLS), **EduOSS Cookbook** (create/edit/delete), **EduOSS Kanban**, **OpenMetadata**, **Dagster OSS**, **Tabularis**, **VSCodium**, and **MLflow**

A remote connection topology is marked **Certified** after confirming browser login, TLS trust, OIDC callbacks, and interactive console parity from the client device to the remote host.

---

## Release `v0.4.0`

### Local Host Platforms

| Platform | Hardware / OS | Container Runtime & Arch | Status | Scope Verified | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Mac Mini** | Apple Silicon · macOS | Colima + Docker CLI (`linux/arm64`) | **Certified** (`2026-12-20`) | Clean-machine `make bootstrap` + `make demo-up` (`--scale full`), `--profile ml` + `--profile ide`, `doctor.py` (`FAIL=0`), 4-role Portal E2E | Verified on 64 GB host / 12 GiB Colima VM |
| **MacBook Pro** | Apple Silicon · macOS | Colima / Docker Desktop (`linux/arm64`) | **Provisional** | — | Awaiting clean-machine fresh install on MacBook Pro |
| **Windows 11 Workstation** | x86_64 · Windows 11 | Docker Desktop + Native Windows (`uv`) / WSL 2 (`linux/amd64`) | **Provisional** | — | Awaiting live Windows host verification |
| **Linux Server / Remote VM** | x86_64 / ARM64 · Ubuntu 24.04 | Docker Engine + Compose plugin | **Provisional** | — | Awaiting live standalone Linux VM run |

### Remote Connections

> Provisionally empty until cross-machine remote tests are confirmed.

| Client Device | Target Host | Transport & Ingress | Status | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **MacBook Pro** | Mac Mini | LAN / Tailscale · Caddy HTTPS (`EDUOSS_DOMAIN`) | **Provisional** | Pending live cross-machine test |
| **Windows Laptop** | Mac Mini | LAN / Tailscale · Caddy HTTPS (`EDUOSS_DOMAIN`) | **Provisional** | Pending live cross-machine test |
| **Remote Browser** | Ubuntu Demo VM (`cloud-init.yaml`) | HTTPS (`nip.io` / custom DNS · Caddy ACME) | **Provisional** | Pending live VM test |
