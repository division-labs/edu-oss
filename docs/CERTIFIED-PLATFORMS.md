# Certified Platforms & Remote Connection Ledger

This ledger tracks which host platforms, container runtimes, remote access topologies, and browsers have been verified end-to-end for each **`edu-oss`** release. Entries move from **Provisional** to **Certified** only after completing a clean-machine install and passing every item in the corresponding checklist below.

---

## Certification Gate Checklists

### 1. Local Host Platform Checklist
- [ ] Clean checkout boot: `make bootstrap` (provisions `.env` and `.venv` via `uv` / Python)
- [ ] Clean-slate stack build & seed: `make reset && make demo-up` (`--scale full` OLTP seed, `dlt` Bronze load, `dbt build` with `WARN=0 ERROR=0`, and console bootstraps with zero probe timeouts)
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

### 4. Standards, Diamond Service-Delivery, Red-Team & Supply-Chain Checklist
Standards attestations follow a strict 4-state model (`PASS`, `FAIL`, `PROVISIONAL`, `WAIVED`) across three verification tiers and are recorded automatically in the tamper-evident hash-chained runtime ledger (`data/audit/verification_ledger.jsonl`, ingested by `make audit`):
- [ ] **Tier 1 (Deterministic PR CI — `ubuntu-latest`, `windows-latest` + local macOS `arm64`):** CLI/schema/non-`localhost` matrix, IaC parity (`tofu validate`, `helm lint`, `ansible-lint`), Trivy config scan, `pip-audit`, PostgreSQL RLS + dbt + pytest
- [ ] **Tier 2 (Live Single-Host Center Node — `demo`):** `make doctor`, `make verify`, `make verify SUITE=diamond`, `make security REDTEAM=1` (edge header spoofing, SQL/prompt injection, AI DDoS/DRR/`>64KB` cap, `:ro` tamper, internal network egress block), and container RSS within the Colima VM memory ceiling
- [ ] **Tier 3 (Operator Pre-Cutover & Release Gate — `standup` / Remote / Signed Release):** `make verify SUITE=diamond --mode standup --base-url https://<center-node>`, `make security REDTEAM=1 --mode standup --base-url https://<center-node>`, external campus OIDC IdP MFA + IMAP/SMTP relay (`DKIM`/`DMARC`), external host `:11434` Ollama firewall block, off-site S3 replication + live restore-drill, and `cosign` / SPDX SBOM supply-chain verification (`make security`)

---

## Release `v0.5.0-rc.x` (Current Pre-Release Candidates)

### Local Host Platforms

| Platform | Hardware / OS | Container Runtime & Arch | Status | Scope Verified | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Mac Mini** | Apple Silicon · macOS | Colima + Docker CLI (`linux/arm64`) | **Certified** | Full `--scale full` clean-slate boot over LAN mDNS (`HOST=<center-node>.local`), `make doctor` (`FAIL=0`), host Ollama loopback isolation (`127.0.0.1:11434`), strict-TLS remote ingress | Tested with Colima (`linux/arm64`) as a remote Center Node serving a separate MacBook Pro client |
| **MacBook Pro** | Apple Silicon · macOS | Colima / Docker Desktop (`linux/arm64`) | **Certified** | Full `--scale full` clean-slate boot, `make doctor`, 4-role E2E + live `gemma4:26b` Decider/SQL, strict-TLS Safari/WebKit & Edge, Caddy `0`-zombie health | Tested with Colima (`linux/arm64`) + host Ollama `gemma4:26b` MLX Metal GPU; `frappe/helpdesk` runs via Rosetta `linux/amd64` |
| **Windows 11 Workstation** | x86_64 · Windows 11 | Docker Desktop + Native Windows (`uv`) / WSL 2 (`linux/amd64`) | **Provisional** | — | Awaiting live Windows host verification |
| **Linux Server / Remote VM** | x86_64 / ARM64 · Ubuntu 24.04 | Docker Engine + Compose plugin | **Provisional** | — | Awaiting live standalone Linux VM run |

### Browsers

| Browser | Engine & OS | Local Demo CA Trust Path | Status | Scope Verified | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Safari** | WebKit · macOS | `~/Library/Keychains/login.keychain-db` (auto-trusted by `demo_stack.py`) | **Certified** | Strict-TLS WebKit 27.2 E2E (`--strict-tls --include-mlflow --include-ide --include-ide-notebook`), `/sso/frappe`, Superset/OpenMetadata/Cookbook/Dagster/Tabularis/MLflow, VSCodium `eduoss-venv` notebook + Private Window sign-off | Clear Safari `localhost` Website Data once if upgrading from an older demo CA cert |
| **Google Chrome** | Blink · macOS / Windows / Linux | macOS login Keychain / Windows Root store / Linux system CA | **Provisional** | — | Pending live Chrome sign-off |
| **Microsoft Edge** | Blink · macOS / Windows | macOS login Keychain / Windows Root store | **Certified** | Strict-TLS `msedge` E2E (`--strict-tls --include-mlflow --include-ide --include-ide-notebook`), `/sso/frappe`, Superset/OpenMetadata/Cookbook/Dagster/Tabularis/MLflow, VSCodium `eduoss-venv` notebook | Verified on macOS (`--browser msedge --strict-tls`) |
| **Mozilla Firefox** | Gecko · macOS / Windows / Linux | `security.enterprise_roots.enabled` / NSS cert store (`certutil`) | **Provisional** | — | Pending live Firefox sign-off |

### Remote Connections

> Follow the step-by-step macOS, Windows, and Linux remote testing procedure in [`docs/HUMAN-VALIDATION-RUNBOOK.md`](./HUMAN-VALIDATION-RUNBOOK.md).

| Client Device | Target Host | Transport & Ingress | Status | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **MacBook Pro** | Mac Mini | LAN mDNS · Caddy HTTPS (`EDUOSS_DOMAIN`) | **Certified** | Passed `make verify-remote` (strict TLS `/caddy-healthz`, `:11434` Ollama port block, remote Diamond E2E, full Security Red-Team, 4-role Edge browser E2E) plus live visual spot check in Edge |
| **Windows Laptop** | Mac Mini | LAN / Tailscale · Caddy HTTPS (`EDUOSS_DOMAIN`) | **Provisional** | Pending live cross-machine test |
| **Remote Browser** | Ubuntu Demo VM (`cloud-init.yaml`) | HTTPS (`nip.io` / custom DNS · Caddy ACME) | **Provisional** | Pending live VM test |

### Gate Verification Ledger

| Target | Gate Checklist | Passed Checks & Evidence |
| :--- | :--- | :--- |
| **Mac Mini** (`linux/arm64` Colima) | Checklist 1 (Host) | `make reset && make demo-up HOST=<center-node>.local` (`--scale full`), `make doctor` (`FAIL=0`), exported internal Root CA (`make export-ca`), host Ollama bound strictly to `127.0.0.1:11434` |
| **MacBook Pro -> Mac Mini** (LAN mDNS) | Checklist 2 (Remote) | `make verify-remote BASE_URL=https://<center-node>.local BROWSER=msedge` (`PASSED`: strict HTTPS `/caddy-healthz`, `:11434` unreachable, remote Diamond E2E, full Security Red-Team, 4-role strict-TLS Edge browser E2E) plus live Edge spot check |
| **MacBook Pro** (`linux/arm64` Colima) | Checklist 1 (Host) | `make bootstrap`; `make reset && make demo-up` (`--scale full`, `dbt build` `PASS=178 WARN=0 ERROR=0`); `make doctor` (`FAIL=0`); `verify_portal_e2e.py --include-mlflow --include-ide --include-decider` (`passed: true`, 4 roles); local Ollama `gemma4:26b` (`nvfp4` Metal GPU MLX) Text-to-SQL & Decider; `caddy` (`0` zombies, `healthy`) |
| **Safari** (`WebKit 27.2`, macOS) | Checklist 3 (Browser) | `verify_portal_e2e.py --browser webkit --strict-tls --include-mlflow --include-ide --include-ide-notebook` (`passed: true`, 4 roles, `page_errors=[]`, `failed_assets=[]`, `ide_notebook` 3 cells / `eduoss-venv` / executed); interactive Superset tabs, OpenMetadata, Cookbook, Dagster, Tabularis, MLflow, `/sso/frappe`, and Private Window sign-off |
| **Microsoft Edge** (macOS) | Checklist 3 (Browser) | `verify_portal_e2e.py --browser msedge --strict-tls --include-mlflow --include-ide --include-ide-notebook` (`passed: true`, 4 roles, `page_errors=[]`, `failed_assets=[]`, `ide_notebook` 3 cells / `eduoss-venv` / executed); interactive Superset tabs, OpenMetadata, Cookbook, Dagster, Tabularis, MLflow, `/sso/frappe` |

### Standards & Compliance Verification Matrix

| Standard Domain | Tier | Status | Verification Command & Evidence |
| :--- | :--- | :--- | :--- |
| **Cross-Platform CLI, Schema & IaC Parity** | `tier1_ci` | **Certified** | GitHub Actions cross-platform matrix (`ubuntu-latest`, `windows-latest`) + native macOS `arm64`, `make iac CHECK=1`, `tofu validate`, `helm lint`, `ansible-lint`, `make lint`, `make test` |
| **Static Security, CodeQL & Hardening** | `tier1_ci` | **Certified** | `make security`, `make security` (Trivy config + `pip-audit`; upstream `pillow` `CVE-2026-137940` tracked as explicit `WAIVED` exception in `#223`), GitHub CodeQL (`0` open alerts) |
| **Diamond Service-Delivery (`demo` Live Stack)** | `tier2_live_local` | **Certified** | `make verify SUITE=diamond` (`FAIL=0`): Caddy HTTPS + OIDC/JWKS + WS routes, Superset tab-scoped native filters (`0` rejected) + Dean CSV block, `make verify` live seams, backup readiness & VM memory ceiling (`<= 12 GiB`) |
| **Adversarial Red-Team (`demo` Live Stack)** | `tier2_live_local` | **Certified** | `make security REDTEAM=1` (`FAIL=0`): Caddy edge header-spoofing/CRLF/open-redirect blocks, role boundaries, workspace traversal neutralization, DuckDB SQL/prompt-injection/FERPA small-cell masking, AI `>64KB` cap + `429`/DRR/cancel, `:ro` tamper block & internal-network egress block |
| **Hash-Chained Verification Ledger** | `tier2_live_local` | **Certified** | `data/audit/verification_ledger.jsonl` (`chain_valid: true`) automatically ingested by `make audit` |
| **Remote 2-Machine & External Ollama Firewall** | `tier3_operator_cutover` | **Certified** | `make verify-remote BASE_URL=https://<center-node>.local BROWSER=msedge` passed from MacBook Pro to Mac Mini over LAN mDNS with strict TLS and external `:11434` blocked (Windows laptop & Ubuntu VM still pending) |
| **Campus `standup` External OIDC MFA & Email Relay** | `tier3_operator_cutover` | **Provisional** | `make verify SUITE=diamond --mode standup` & `make security REDTEAM=1 --mode standup` — pending live institutional IdP & IMAP/SMTP cutover |
| **Off-Site S3 Replication & Signed GHCR Supply Chain (`cosign`/SBOM)** | `tier3_operator_cutover` | **Provisional** | `make security` & live `make restore-drill` — executed at `v0.5.0` release tag & campus cutover |
