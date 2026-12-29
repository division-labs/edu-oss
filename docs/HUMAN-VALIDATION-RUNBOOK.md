# Human Validation & Remote QA Runbook

- **Audience:** IR Directors, Campus IT Evaluators, InfoSec Reviewers, QA Operators
- **Related Guides:** [`docs/CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md) · [`docs/IT-PROVISIONING.md`](./IT-PROVISIONING.md) · [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md)

This runbook is the single step-by-step procedure for local and cross-machine testing across **macOS**, **Windows 11**, and **Ubuntu 24.04 Linux** (LAN Wi-Fi, Tailscale, or public HTTPS) — covering host setup, Root CA trust, external Ollama firewall verification, automated certification checks, and hands-on 4-persona QA.

---

## 1. Host Preparation (Center Node: macOS, Windows, or Linux)

Run these steps on the machine hosting the EduOSS stack (for example, a Mac Mini, Windows 11 workstation, or Ubuntu 24.04 VM):

1. **Clone, bootstrap, and pull the latest images:**

   | Host OS | Commands |
   | :--- | :--- |
   | macOS / Linux | `git clone https://github.com/division-labs/edu-oss.git ~/EduOSS && cd ~/EduOSS` then `make bootstrap && make demo-pull` |
   | Windows 11 (PowerShell) | `git clone https://github.com/division-labs/edu-oss.git $HOME\EduOSS; Set-Location $HOME\EduOSS` then `python scripts/eduoss_cli.py bootstrap; python scripts/eduoss_cli.py demo-pull` |

2. **Launch directly with `HOST=<hostname>` (or set `EDUOSS_DOMAIN` in `.env`):**
   ```bash
   # macOS / Linux (automatically sets EDUOSS_DOMAIN, exports Root CA + SHA-256 fingerprint, and prints client verify command)
   make reset && make demo-up HOST=mac-mini.local && make doctor

   # Windows 11 (PowerShell)
   python scripts/eduoss_cli.py reset; python scripts/eduoss_cli.py demo-up --host win-node.local; .venv\Scripts\python.exe scripts/doctor.py
   ```
   *(Skip `HOST=...` for single-machine `localhost` testing. Use mDNS `.local`, LAN IP, Tailscale MagicDNS `*.ts.net`, or public DNS.)*

3. **Preview and apply host Ollama firewall lockdown (`:11434`):**
   Keep port `11434` reachable only from loopback and local container bridges so remote LAN clients cannot query Ollama directly while EduAI continues working in-network:
   ```bash
   # Preview OS-specific rules (macOS pf, Windows Defender Firewall, or Linux nftables)
   .venv/bin/python scripts/setup_center_node.py --platform auto --dry-run
   ```
   *(Windows PowerShell: `.venv\Scripts\python.exe scripts/setup_center_node.py --platform windows --dry-run`)*

4. **Copy the exported Root CA & verify its SHA-256 fingerprint (internal LAN / `.local` deployments only):**
   Skip this step when using public ACME (`caddy_acme`) or Tailscale HTTPS. `make demo-up HOST=...` automatically exports `data/exports/eduoss-caddy-root-ca.crt` and prints its `CA SHA-256` fingerprint (or re-run `make export-ca` / `.venv\Scripts\python.exe scripts/transition_standup.py export-ca`). Copy that single file to each remote test client (via `scp`, AirDrop, or file share) and verify the SHA-256 fingerprint matches before trusting.

---

## 2. Remote Client TLS, Browser Trust & Firewall Verification

Run these steps on the remote client laptop (for example, a MacBook Pro, Windows laptop, or Linux workstation) connecting to `https://<center-node-host>/`:

1. **Trust `eduoss-caddy-root-ca.crt` on the client OS:**

   | Client OS | Trust Command |
   | :--- | :--- |
   | macOS | `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain eduoss-caddy-root-ca.crt` |
   | Windows 11 (Admin PowerShell) | `Import-Certificate -FilePath .\eduoss-caddy-root-ca.crt -CertStoreLocation Cert:\LocalMachine\Root` |
   | Ubuntu / Debian Linux | `sudo cp eduoss-caddy-root-ca.crt /usr/local/share/ca-certificates/eduoss-root.crt && sudo update-ca-certificates` |

   *(Firefox note: enable `security.enterprise_roots.enabled = true` in `about:config` or import `eduoss-caddy-root-ca.crt` under Privacy & Security → View Certificates → Authorities.)*

2. **Verify HTTPS ingress and external Ollama port block from the remote client:**
   ```bash
   # Expected: HTTP 200 OK with zero TLS warnings
   curl -fsSI https://<center-node-host>/caddy-healthz

   # Expected: connection refused / timeout (blocked by host firewall)
   curl --max-time 3 http://<center-node-host>:11434/api/tags
   ```

---

## 3. Automated Remote Certification Suite

On a remote test laptop, install only the lightweight `remote-qa` client dependencies (no dbt, ML libraries, or campus DB drivers required):

| Platform | Thin Client Install | One-Command Remote Certification |
| :--- | :--- | :--- |
| macOS / Linux | `make bootstrap REMOTE_QA=1` | `make verify-remote BASE_URL=https://<center-node-host> BROWSER=<webkit\|chrome\|msedge\|firefox>` |
| Windows 11 (PowerShell) | `python scripts/eduoss_cli.py bootstrap --remote-qa` | `python scripts/eduoss_cli.py verify-remote --base-url https://<center-node-host> --browser msedge` |

`verify-remote` runs every non-destructive certification gate in order with strict TLS enforced:
1. Strict HTTPS `/caddy-healthz` check + remote `:11434` Ollama firewall-block verification
2. `scripts/verify_diamond_e2e.py --mode demo --base-url https://<center-node-host>`
3. `scripts/security_redteam.py --mode demo --base-url https://<center-node-host>`
4. `scripts/verify_portal_e2e.py --base-url https://<center-node-host> --strict-tls`

*(Optional flags: pass `--ca-cert ./eduoss-caddy-root-ca.crt` for explicit CA pinning, `--include-mlflow --include-ide --include-ide-notebook` for full ML/IDE browser checks, or `DIAMOND_MODE=standup` / `--mode standup` for pre-production campus standup validation.)*

---

## 4. Hands-On Walkthrough — `demo` Evaluation (4 Personas)

Test in a clean browser profile (or Private Window when switching personas) at `https://<center-node-host>/`:

| Persona | Expected Access | Expected Blocks | Hands-On Check |
| :--- | :--- | :--- | :--- |
| Provost (`provost_user@eduoss.local`) | Portal, EduAI, Superset, Helpdesk, OpenMetadata, Cookbook | Dagster (`/dagster/`), Tabularis (`/dba/`), VSCodium (`/ide/`) | Confirm all 6 Superset tabs render, tab-scoped filters work, and EduAI answers Fall census headcount while refusing student SSN prompts. |
| Dean of Engineering (`dean_eng_user@eduoss.local`) | Portal, EduAI, Superset (ENG RLS), Helpdesk, Cookbook | OpenMetadata (`/governance/`), Dagster, Tabularis, VSCodium, Net Tuition NTR | Confirm Superset Tab 2/3 shows `ENG` rows only, CSV export is disabled, and EduAI blocks `mart_net_tuition_aid` queries. |
| IR Analyst (`ir_analyst@eduoss.local`) | Full analytics stack (Portal, EduAI, Superset, Helpdesk, OpenMetadata, Cookbook, Dagster, Tabularis, VSCodium, MLflow) | L3/L4 tables remain excluded from BI DuckDB & EduAI | Confirm Cookbook WYSIWYG edit/save works, Frappe Kanban board opens, Tabularis queries L2 BI DuckDB, and VSCodium executes `01_gateway_dfw_xgboost_workbench.ipynb` on `eduoss-venv` with MLflow logging. |
| Admin (`admin@eduoss.local`) | Full platform & operational admin | None | Confirm OpenMetadata lineage/glossary/profiler views, Dagster assets/schedules/sensors, and WebSockets (`/ide/`, `/helpdesk/`, `/dagster/`) load cleanly. |

---

## 5. Pre-Production `standup` & Multi-User Acceptance

Before promoting a campus environment to production (`data.university.edu`):

1. **External OIDC & MFA Enforcement:** Sign in via your campus IdP (Okta, Entra ID, or Keycloak). Confirm MFA (`acr_values`) is prompted, non-institutional email domains are rejected (`OIDC_ALLOWED_DOMAINS`), and sign-out revokes the Redis session.
2. **Concurrent Multi-User Isolation (`--profile multiuser`):** Sign in simultaneously across two separate browser profiles as two distinct users; verify per-user `0700` VSCodium home isolation, Tabularis query isolation, and EduAI `(user_email, role)` history isolation + `429 Retry-After` fairness.
3. **3-Tier Domain & Email Transition:** Verify `make transition-standup --dry-run` (SPF/DKIM/DMARC & OIDC redirect checklists), confirm `ALERT_MODE=shadow` suppresses external paging during staging, and confirm `ALERT_MODE=live` delivers alerts and Frappe Email-to-Ticket cleanly.
4. **Ledger & Certification Promotion:** Run `make audit MODE=signoff` and `make audit MODE=access-review`, then promote verified rows from Provisional to Certified in [`docs/CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md).

---

## 6. Teardown & Test CA Cleanup (Host & Remote Client)

After finishing a temporary LAN or remote evaluation, clean up both machines so no test containers, volumes, or temporary internal Root CAs remain installed.

### On the Host (Center Node)

```bash
# Keep volumes/data for later, or run a full factory reset:
make down                        # Remove containers & networks only
make reset ROTATE_CA=1           # Remove containers, volumes, DuckDB snapshots, exports & demo CA
```

If you tested from a separate temporary clone directory, delete that folder after `make reset ROTATE_CA=1`.

### On the Remote Client

1. **Remove the temporary Caddy Root CA trust entry:**
   - **macOS:**
     ```bash
     # Find the SHA-1 hash of the temporary Caddy Local Authority cert, then remove it:
     openssl x509 -in ~/Downloads/eduoss-caddy-root-ca.crt -noout -fingerprint -sha1
     sudo security delete-certificate -Z <SHA1_WITHOUT_COLONS> /Library/Keychains/System.keychain
     rm -f ~/Downloads/eduoss-caddy-root-ca.crt
     ```
   - **Windows (Admin PowerShell / Command Prompt):**
     ```powershell
     certutil -delstore ROOT "Caddy Local Authority"
     Remove-Item .\eduoss-caddy-root-ca.crt -ErrorAction SilentlyContinue
     ```
   - **Linux (Debian/Ubuntu):**
     ```bash
     sudo rm -f /usr/local/share/ca-certificates/eduoss-root-ca.crt && sudo update-ca-certificates
     ```
2. **Optional thin-client folder cleanup:** Remove the temporary `edu-oss` QA clone (or `.venv`) if you will not reuse it for future `make verify-remote` runs.

