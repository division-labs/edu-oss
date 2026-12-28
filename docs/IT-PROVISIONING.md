# IT Provisioning, IaC & Security Sign-Off Guide

> **Audience:** Central IT Infrastructure, InfoSec / CISO, Cloud/Kubernetes Administrators, and DBAs  
> **Companion Documents:** [`deploy/README.md`](../deploy/README.md) · [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md) · [`docs/HUMAN-VALIDATION-RUNBOOK.md`](./HUMAN-VALIDATION-RUNBOOK.md) · [`docs/CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md)

This guide covers declarative campus provisioning, remote demo/pilot VM deployment (`cloud-init.yaml`), 4-pool Infrastructure-as-Code rendering, cross-platform Center Node hardening, 3-tier domain/email cutover, secrets/break-glass operations, and generating Central IT & CISO sign-off evidence bundles.

---

## 1. Remote Demo & Pilot VM (`deploy/cloud-init.yaml`)

To stand up a turnkey Ubuntu 24.04 demo or pilot VM quickly (cloud or on-premises) using pre-built multi-arch GHCR images, embedded Dex OIDC (`--profile demo-auth`), and [`deploy/provision.demo-32gb.json`](../deploy/provision.demo-32gb.json):

### Recommended Host & VM Sizing

| Profile | vCPU | RAM | Disk | Ollama Model (`ollama pull`) | Notes |
| :--- | :---: | :---: | :---: | :--- | :--- |
| Apple Silicon (macOS Host) | 8+ | 24–32+ GB | 100 GB | `gemma4:26b-mlx` | Native Metal/MLX via `host.docker.internal:11434` |
| Linux/Windows GPU (Host or `--profile gpu`) | 8+ | 32+ GB (+16 GB VRAM) | 150 GB NVMe | `gemma4:26b` | Host GPU first, or `--profile gpu` with `deploy/docker-compose.gpu-nvidia.yml` |
| CPU-Only Evaluation Box (Fallback) | 8 | 32 GB | 100 GB NVMe | `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL` | 2-bit Gemma 4 26B-A4B MoE quantization |

### Cloud-Init Ingress Options

Provide [`deploy/cloud-init.yaml`](../deploy/cloud-init.yaml) as VM user-data (or write `/etc/eduoss-vm.env` first). Cloud-init configures `ufw` (`22`, `80`, `443` only), generates random `.env` secrets (`0600`), pulls GHCR images, starts `deploy/docker-compose.prod.yml --profile demo-auth`, seeds the demo dataset, and runs `make doctor`.

- **Public HTTPS via Caddy ACME:** Point DNS (for example `demo.university.edu`) to the VM IP and set `EDUOSS_DOMAIN=demo.university.edu`, `EDUOSS_INGRESS_MODE=caddy_acme`, and `EDUOSS_ACME_EMAIL=ir-ops@university.edu`.
- **Private Campus Evaluation via Tailscale VPN:** Set `EDUOSS_INGRESS_MODE=tailscale` and `TAILSCALE_AUTHKEY=tskey-auth-...` so `ufw` restricts `:443` solely to `tailscale0` and Caddy binds to the VM's MagicDNS hostname.
- **Optional Wildcard Subdomains:** Set `OAUTH2_PROXY_COOKIE_DOMAINS=.<domain>` and `OAUTH2_PROXY_WHITELIST_DOMAINS=.<domain>`, and mount [`deploy/Caddyfile.subdomains`](../deploy/Caddyfile.subdomains) in place of `./Caddyfile` to expose `superset.<domain>`, `eduai.<domain>`, `helpdesk.<domain>`, and sibling consoles on dedicated subdomains.

Once `/var/log/cloud-init-output.log` completes, verify from `/opt/eduoss/repo` with `make doctor`, `make verify`, `make verify SUITE=diamond`, and `make security REDTEAM=1`. When ready to promote from evaluation (`EDUOSS_ENV=demo`) to campus data (`EDUOSS_ENV=sandbox` or `production`), switch `OIDC_ISSUER_URL` / `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` to your campus IdP, disable `--profile demo-auth`, and follow [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md).

---

## 2. Declarative Provisioning & Generated IaC

All campus runtime parameters live in a single schema-validated JSON manifest (`deploy/schemas/eduoss.provision.schema.json`, example at [`deploy/provision.campus.example.json`](../deploy/provision.campus.example.json)):

- **Topologies (`iac.topology_mode`):**
  - `single_node` — Consolidated Center Node (Linux server, Mac Mini, or Windows/WSL2 workstation) running `deploy/docker-compose.prod.yml`.
  - `pooled_cluster` — Four trust-tier node pools (`core`, `storage`, `workspaces`, `gpu`) with optional `kata` or `gvisor` `RuntimeClass` isolation for multi-user workspaces.
- **Render & Verify Zero Drift:**
  ```bash
  make iac PROVISION_CONFIG=deploy/provision.campus.example.json
  make iac CHECK=1 PROVISION_CONFIG=deploy/provision.campus.example.json
  ```
  Generates and validates:
  - **OpenTofu HCL (`deploy/iac/opentofu/`):** 4-pool topology variables, network segmentation, and outputs (`tofu validate`).
  - **Ansible CIS Level 1 (`deploy/iac/ansible-cis/`):** Pure `ansible.builtin` tasks configuring `nftables` (blocking external `:11434` Ollama), `auditd`, CIS kernel `sysctl` parameters, and LUKS2 verification (`ansible-lint` clean).
  - **CIS Cloud-Init (`deploy/cloud-init-cis.yaml`):** Ubuntu 24.04 unattended hardened bootstrap.
  - **k3s / Kubernetes Helm Chart (`deploy/helm/eduoss/`):** Pod Security Standards (`Restricted`), default-deny `NetworkPolicy`, `ExternalSecret` (`v1`), `RWO`/`RWX` PVCs, `ResourceQuota`/`LimitRange`, and `automountServiceAccountToken: false`.

---

## 3. Cross-Platform Center Node Host Preparation

Prepare any target host OS (Linux, macOS, or Windows/WSL2) without hardcoding platform assumptions:

```bash
./.venv/bin/python scripts/setup_center_node.py --platform auto --dry-run
```

- Verifies full-disk encryption (Linux LUKS, macOS FileVault, Windows BitLocker).
- Generates OS-native firewall rules (`nftables`, `pf` anchor, or Windows Defender Firewall) restricting host Ollama port `:11434` to loopback and container bridge CIDRs.
- Renders Colima VM sizing (macOS) or `.wslconfig` ceilings (Windows/WSL2).

---

## 4. 3-Tier Domain, TLS, OIDC & Email Transition

Promote environments cleanly across the three canonical institutional tiers:

| Tier | Example Hostname | Profile & Email Mode | Alert Mode |
| :--- | :--- | :--- | :--- |
| **1. Evaluation / Demo** | `demo.university.edu` *(or `localhost`)* | `demo`, `mailpit_demo` (`--profile mail-demo`) | `shadow` |
| **2. Campus Sandbox / Pilot** | `data-sandbox.university.edu` | `sandbox`, campus IMAP/SMTP relay | `shadow` |
| **3. Production Standup** | `data.university.edu` | `standup`, campus IMAP/SMTP relay (`mailpit_demo` rejected) | `live` |

Execute dry-run and cutover promotion via:

```bash
./.venv/bin/python scripts/transition_standup.py promote --config deploy/provision.campus.example.json --dry-run
make transition-standup CONFIG=<campus-standup.provision.json>
```

Before switching `EDUOSS_SECURITY_PROFILE=standup`:
- Configure Central IT DNS records (`A`/`AAAA`, plus SPF, DKIM selector, and `_dmarc` alignment matching `MAIL_FROM`).
- Restrict `OIDC_ALLOWED_DOMAINS` to your institutional domain (e.g. `university.edu`), enable `EDUOSS_REQUIRE_MFA=true`, and register the OIDC callback URIs emitted by `transition_standup.py`.
- Verify `EDUOSS_MULTIUSER_ENABLED=true` (when using `--profile multiuser`) and configure `OIDC_ROLE_MAPPING_JSON`, `OM_ADMIN_PRINCIPALS`, and `TABULARIS_TRUSTED_PROXIES` via environment rather than editing Compose manifests.

---

## 5. Secrets, Break-Glass, Backup/DR & Post-Quantum CBOM

- **Secrets Parity (`scripts/runtime_secrets.py`):** Supports Docker `_FILE` secret mounts (`deploy/docker-compose.secrets.yml`), Vault/ExternalSecrets (`deploy/helm/eduoss/templates/externalsecret.yaml`), and cloud KMS backends.
- **Emergency Break-Glass (`make break-glass`):** Issues a short-lived, audited emergency admin token during campus IdP outages without weakening standard OIDC enforcement.
- **WORM Backups, PITR & Atomic Rollback:**
  ```bash
  make backup-worm-init                                 # MinIO Object Lock WORM + off-site S3 replication
  make restore-drill                                    # Non-destructive restore verification + RPO/RTO log
  make deploy-upgrade UPGRADE_TAG=<target-tag>          # Atomic checkpoint + auto-rollback on health failure
  ```
- **Crypto-Agility & PQC Migration (`scripts/crypto_policy.py`):** Switch `EDUOSS_CRYPTO_PROFILE` cleanly from `classical_modern` (`TLS 1.2+`, `X25519MLKEM768` offered, `SHA-256`, `GPG`) → `pqc_hybrid` (`TLS 1.3`, `X25519MLKEM768`, `SHA-384`, `age`) → `pqc_strict` (`ML-DSA-65`).

---

## 6. Generating Central IT & CISO Sign-Off Evidence

```bash
make audit MODE=signoff      # HECVAT 4.1.6, NIST 800-53/190/AI RMF, CIS, VPAT, FERPA, GLBA, Local-AI Proof & PQC CBOM
make audit MODE=access-review   # Quarterly IdP groups vs. OpenMetadata Domain Owners & pg_roles recertification diff
make audit       # Quarterly FERPA, pgaudit, stale Sandbox, EduAI & Verification Ledger report
make doctor WATCH=1           # Continuous soak monitoring honoring ALERT_MODE=shadow
```

All generated JSON and Markdown bundles land in `data/exports/` and ingest the tamper-evident hash chain from `data/audit/verification_ledger.jsonl` and `data/audit/ai_query_audit.jsonl`.

- **EduAI Audit Retention & Prompt Redaction (`EDUOSS_AI_PROMPT_RETENTION`, `EDUOSS_AUDIT_RETENTION_DAYS`):** Set `EDUOSS_AI_PROMPT_RETENTION=redact_blocked` (default) to redact blocked/disabled prompts and strip numeric or PII indicators on disk while keeping `question_sha256` and `question_chars`, or `hash_only` to omit all verbatim prompts on disk and keep sidebar history ephemeral in browser `sessionStorage`. Production and `standup` profiles reject `full` retention, and `EDUOSS_AUDIT_RETENTION_DAYS` (default `365`) governs rotated archive pruning with hash-chain anchor preservation.
