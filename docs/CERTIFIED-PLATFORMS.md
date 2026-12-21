# Certified Platforms & Remote Connection Ledger

This ledger tracks which host platforms, container runtimes, remote access topologies, and browsers have been verified end-to-end for each **`edu-oss`** release. Entries move from **Provisional** to **Certified** only after completing a clean-machine install and passing every item in the corresponding checklist below.

---

## Certification Gate Checklists

### 1. Local Host Platform Checklist
- [ ] Clean checkout boot: `make bootstrap` (provisions `.env` and `.venv` via `uv` / Python)
- [ ] Clean-slate stack build & seed: `make demo-reset && make demo-up` (`--scale full` OLTP seed, `dlt` Bronze load, `dbt build` with `WARN=0 ERROR=0`, and console bootstraps with zero probe timeouts)
- [ ] Diagnostic preflight: `make doctor` (`FAIL=0`; runtime health, `L1`/`L2` BI snapshot isolation, Bronze contract, and backup readiness)
- [ ] Automated E2E perimeter: `.venv/bin/python scripts/verify_portal_e2e.py --include-mlflow --include-ide` (`passed: true` across `provost`, `dean_eng`, `ir_analyst`, and `admin`)
- [ ] Host AI / ML runtime: local Ollama (`gemma4:26b` / Apple Silicon MLX or CUDA GPU passthrough or 2-bit CPU fallback) answers EduAI Text-to-SQL

### 2. Remote Connection Checklist
- [ ] TLS & CA trust verified from the remote client against `EDUOSS_DOMAIN` (ACME, Tailscale HTTPS, or exported Root CA via `make export-ca`)
- [ ] OIDC login & callback redirects resolve cleanly back to the remote host URL across all 4 evaluation personas
- [ ] Interactive console parity (EduAI, Superset, Cookbook, Kanban, OpenMetadata, Dagster, Tabularis, VSCodium, MLflow) from the remote browser

### 3. Browser Checklist
- [ ] **TLS & WebSocket (`wss://`) trust:** HTTPS page loads, WebSockets, Service Workers, and sandboxed subframes load cleanly with zero mixed-content or untrusted-cert failures (in demo mode on `localhost`, trusts `~/.eduoss/demo-tls/root.crt`)
- [ ] **OIDC SSO & session cookies:** Dex / campus OIDC login, persona switching (sign out → sign in), and `oauth2-proxy` cookies work across `/`, `/superset/`, `/governance/`, `/helpdesk/`, `/app/`, `/dagster/`, `/dba/`, `/ide/`, `/mlflow/`, and `/cookbook/`
- [ ] **BI & Governance rendering:** Superset 6-tab Command Center + college RLS / FERPA `< 10` suppression, OpenMetadata lineage/glossary, and EduOSS Cookbook WYSIWYG edit/save render without console errors
- [ ] **Operations & DBA:** Frappe Helpdesk / EduOSS Kanban, Dagster runs, Tabularis (`admin` vs `ir_analyst` isolation), and MLflow experiment views load interactively
- [ ] **VSCodium & Jupyter Notebooks (`/ide/`):** Opens `/home/eduoss/workspace` with zero `Restricted Mode` prompt (`enableWorkspaceTrust: false`), renders `.ipynb` Markdown/code cells via same-origin webviews, discovers the `eduoss-venv` kernel (`/opt/eduoss-venv/bin/python`), and executes notebook cells to completion

---

## Release `v0.5.0-rc.1` (Current Candidate)

### Local Host Platforms

| Platform | Hardware / OS | Container Runtime & Arch | Status | Scope Verified | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Mac Mini** | Apple Silicon · macOS | Colima + Docker CLI (`linux/arm64`) | **Provisional** | — | Re-verify `v0.5.0-rc.1` clean-machine gate |
| **MacBook Pro** | Apple Silicon · macOS | Colima / Docker Desktop (`linux/arm64`) | **Provisional** | — | Clean-slate `v0.5.0-rc.1` build + E2E passed; awaiting user browser sign-off |
| **Windows 11 Workstation** | x86_64 · Windows 11 | Docker Desktop + Native Windows (`uv`) / WSL 2 (`linux/amd64`) | **Provisional** | — | Awaiting live Windows host verification |
| **Linux Server / Remote VM** | x86_64 / ARM64 · Ubuntu 24.04 | Docker Engine + Compose plugin | **Provisional** | — | Awaiting live standalone Linux VM run |

### Browsers

| Browser | Engine & OS | Local Demo CA Trust Path | Status | Scope Verified | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Safari** | WebKit · macOS | `~/Library/Keychains/login.keychain-db` (auto-trusted by `demo_stack.py`) | **Provisional** | WebKit 27.2 E2E + VSCodium `eduoss-venv` notebook execution | Pending live Safari visual sign-off |
| **Google Chrome** | Blink · macOS / Windows / Linux | macOS login Keychain / Windows Root store / Linux system CA | **Provisional** | — | Pending live Chrome sign-off |
| **Microsoft Edge** | Blink · macOS / Windows | macOS login Keychain / Windows Root store | **Provisional** | Headless Edge Portal E2E (`verify_portal_e2e.py`) | Pending live interactive Edge sign-off |
| **Mozilla Firefox** | Gecko · macOS / Windows / Linux | `security.enterprise_roots.enabled` / NSS cert store (`certutil`) | **Provisional** | — | Pending live Firefox sign-off |

### Remote Connections

> Provisionally empty until cross-machine remote tests are confirmed.

| Client Device | Target Host | Transport & Ingress | Status | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **MacBook Pro** | Mac Mini | LAN / Tailscale · Caddy HTTPS (`EDUOSS_DOMAIN`) | **Provisional** | Pending live cross-machine test |
| **Windows Laptop** | Mac Mini | LAN / Tailscale · Caddy HTTPS (`EDUOSS_DOMAIN`) | **Provisional** | Pending live cross-machine test |
| **Remote Browser** | Ubuntu Demo VM (`cloud-init.yaml`) | HTTPS (`nip.io` / custom DNS · Caddy ACME) | **Provisional** | Pending live VM test |
