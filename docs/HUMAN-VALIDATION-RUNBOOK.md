# Human Validation & Remote QA Runbook

> **Audience:** IR Directors, Campus IT Evaluators, InfoSec Reviewers, and QA Operators  
> **Companion Documents:** [`docs/CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md) · [`docs/ENTERPRISE-IT-PROVISIONING.md`](./ENTERPRISE-IT-PROVISIONING.md) · [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md)

This runbook provides the hands-on human acceptance checklist complementing `make verify SUITE=diamond`, `make security REDTEAM=1`, and `make verify`. It is designed for logging in from a remote **MacBook Pro** or **Windows laptop** to any target **Center Node** (Linux server, Mac Mini, or Windows PC) over LAN Wi-Fi, Tailscale, or public HTTPS (`demo.university.edu` → `data-sandbox.university.edu` → `data.university.edu`).

---

## 1. Remote Client TLS & CA Trust Setup

If your Center Node uses public ACME (`caddy_acme`) or Tailscale HTTPS, skip straight to Section 2. For internal LAN / self-signed CA deployments (`caddy_internal` or local demo CA):

1. Export the Center Node Root CA on the host:
   ```bash
   make export-ca
   ```
2. Install the exported `root.crt` on the remote client laptop:
   - **macOS:** `security add-trusted-cert -d -r trustRoot -k ~/Library/Keychains/login.keychain-db root.crt`
   - **Windows (PowerShell as Administrator):** `Import-Certificate -FilePath .\root.crt -CertStoreLocation Cert:\LocalMachine\Root`
   - **Ubuntu/Debian Linux:** `sudo cp root.crt /usr/local/share/ca-certificates/eduoss-root.crt && sudo update-ca-certificates`
3. Verify zero certificate warnings at `https://<center-node-host>/caddy-healthz` and confirm WebSocket (`wss://`) connections succeed on `/ide/`, `/helpdesk`, and `/dagster/`.

---

## 2. Automated Pre-Flight Before Hands-On QA

Run the non-destructive automated suites from the remote client (or Center Node) so results are appended to the hash-chained verification ledger (`data/audit/verification_ledger.jsonl`):

```bash
make doctor
make verify SUITE=diamond BASE_URL=https://<center-node-host> DIAMOND_MODE=<demo|standup>
make security REDTEAM=1 BASE_URL=https://<center-node-host> DIAMOND_MODE=<demo|standup>
```

Verify that on non-loopback Center Node hosts, external port `:11434` (Ollama) is **unreachable** from the remote laptop while EduAI continues answering queries in-network.

---

## 3. Hands-On Walkthrough — `demo` Evaluation (4 Personas)

Test in a clean browser profile (or Private Window when switching personas) across all four turnkey roles:

| Persona | Expected Access | Expected Blocks | Hands-On Check |
| :--- | :--- | :--- | :--- |
| **Provost** (`provost_user@eduoss.local`) | Portal, EduAI, Superset, Helpdesk, OpenMetadata, Cookbook | Dagster (`/dagster/`), Tabularis (`/dba/`), VSCodium (`/ide/`) | Confirm all 6 Superset tabs render, tab-scoped filters work cleanly, and EduAI answers Fall census headcount while refusing student SSN prompts. |
| **Dean of Engineering** (`dean_eng_user@eduoss.local`) | Portal, EduAI, Superset (ENG RLS), Helpdesk, Cookbook | OpenMetadata (`/governance/`), Dagster, Tabularis, VSCodium, Net Tuition NTR | Confirm Superset Tab 2/3 shows `ENG` rows only, CSV export is disabled, and EduAI blocks `mart_net_tuition_aid` queries. |
| **IR Analyst** (`ir_analyst@eduoss.local`) | Full analytics stack (Portal, EduAI, Superset, Helpdesk, OpenMetadata, Cookbook, Dagster, Tabularis, VSCodium, MLflow) | None (L3/L4 tables remain excluded from BI DuckDB & EduAI) | Confirm Cookbook WYSIWYG edit/save works, Frappe Kanban board opens, Tabularis queries `L2` BI DuckDB, and VSCodium executes `01_gateway_dfw_xgboost_workbench.ipynb` on the `eduoss-venv` kernel with MLflow logging. |
| **Admin** (`admin@eduoss.local`) | Full platform & operational admin | None | Confirm OpenMetadata lineage/glossary/profiler views, Dagster assets/schedules/sensors, and Mailpit (`/mail/` when `--profile mail-demo` is active) load cleanly. |

---

## 4. Hands-On Walkthrough — `standup` & Multi-User Acceptance

Before promoting a campus environment to production (`data.university.edu`):

1. **External OIDC & MFA Enforcement:** Sign in via your institutional IdP (Okta, Entra ID, or Keycloak). Confirm MFA (`acr_values`) is prompted, non-institutional email domains are rejected (`OIDC_ALLOWED_DOMAINS`), and signing out revokes the Redis session cleanly.
2. **Concurrent Multi-User & Multi-Admin Isolation (`--profile multiuser`):**
   - Open two separate browser sessions logged in simultaneously as two distinct analysts or two distinct admins (`user1@university.edu` and `user2@university.edu`).
   - Verify VSCodium (`/ide/`) isolates each user's `0700` private home directory while sharing `02770` office folders cleanly.
   - Verify Tabularis (`/dba/`) isolates per-user notebooks and saved queries.
   - Verify EduAI (`/eduai/`) isolates per-user `(user_email, role)` history and enforces per-user `429 Retry-After` fairness without stalling the second user.
3. **3-Tier Domain & Email Transition (`make transition-standup`):**
   - Verify `make transition-standup --dry-run` reports clean SPF/DKIM/DMARC & OIDC redirect URI checklists for `demo.university.edu` → `data-sandbox.university.edu` → `data.university.edu`.
   - Confirm `ALERT_MODE=shadow` suppresses external paging during staging and `ALERT_MODE=live` routes production alerts and Frappe Email-to-Ticket cleanly through the campus IMAP/SMTP relay.
4. **Evidence & Ledger Promotion:**
   - Run `make audit MODE=signoff` and `make audit MODE=access-review` to generate the CISO/Central IT evidence bundle.
   - Promote verified rows from **Provisional** to **Certified** in [`docs/CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md).
