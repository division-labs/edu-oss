# Deployment, Zero-Trust Ingress & Enterprise IaC (`deploy/`)

This directory contains the containerized runtime definitions, reverse-proxy policies, declarative provisioning schemas, and generated Infrastructure-as-Code (IaC) artifacts for **`edu-oss`**.

## Directory Map

| Path | Role |
| :--- | :--- |
| `docker-compose.prod.yml` | Unified zero-trust runtime (`eduoss_edge` + `eduoss_data_internal`, only Caddy binds `80`/`443`) |
| `docker-compose.secrets.yml` | Docker `_FILE` secret mount overlay for production credentials |
| `docker-compose.internal-tls.yml` | Internal mutual/service TLS overlay between containers |
| `docker-compose.demo-tls.yml` | Local development/demo CA trust overlay (`~/.eduoss/demo-tls/root.crt`) |
| `docker-compose.gpu-nvidia.yml` | Optional NVIDIA GPU passthrough overlay (`--profile gpu`) |
| `docker-compose.egress.yml` | Optional controlled egress overlay for campus upstream connectors |
| `docker-compose.dev.yml` | Optional local development overlay bind-mounting seeding scripts `:ro` into ephemeral `bootstrap` |
| `Caddyfile` & `Caddyfile.subdomains` | Path-based and wildcard-subdomain Caddy 2.9 TLS, OIDC `forward_auth`, reusable RBAC snippets (`require_admin`, `require_ops`, `require_ide`, `require_governance`), and workspace routing |
| `*.Dockerfile` & `entrypoint.sh` | Reproducible multi-arch container definitions (`eduoss-app`, `eduoss-bootstrap`, `superset`, `cookbook`, `tabularis`, `vscodium`, `mlflow`) |
| `provision.demo-32gb.json` & `provision.campus.example.json` | Declarative provisioning specs validated against `schemas/eduoss.provision.schema.json` |
| `iac/opentofu/` | Generated 4-pool (`core`, `storage`, `workspaces`, `gpu`) OpenTofu HCL (`make iac`) |
| `iac/ansible-cis/` | Generated CIS Level 1 Linux hardening playbook (`nftables`, `auditd`, `sysctl`, LUKS check) |
| `helm/eduoss/` | Generated Pod Security Standards (`Restricted`) k3s/Kubernetes Helm chart with `NetworkPolicy` & `ExternalSecret` |
| `cloud-init.yaml` & `cloud-init-cis.yaml` | Ubuntu 24.04 cloud-init bootstrap profiles (demo VM & CIS-hardened Center Node) |
| `dex/` & `keycloak/` | Turnkey demo Dex OIDC template (`--profile demo-auth`) and Keycloak realm export |
| `minio-iam/`, `pgbouncer/`, `tls/`, `vscodium/` | Scoped S3 IAM policies, SCRAM-SHA-256 PgBouncer generator, internal PKI script, and VSCodium webview config |

## Common Operations

```bash
make demo-up            # Start turnkey local Portal stack with demo Dex OIDC
make prod-up            # Start hardened standup/production Compose stack
make security    # Audit CIS/NIST container posture & internal network isolation
make iac         # Re-render OpenTofu, Ansible CIS, cloud-init-cis & Helm from provision JSON
make iac CHECK=1         # Verify committed IaC matches the active provision schema (zero drift)
```

For full operator walkthroughs, see [`docs/IT-PROVISIONING.md`](../docs/IT-PROVISIONING.md) and [`docs/CAMPUS-CUTOVER-RUNBOOK.md`](../docs/CAMPUS-CUTOVER-RUNBOOK.md).
