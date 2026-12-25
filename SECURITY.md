# Security & Privacy Policy

## Synthetic Data Only
This repository contains **100% synthetic** higher-education records (`--scale ci` / `--scale full`). Never commit real student education records (FERPA), financial aid / Title IV records (GLBA Safeguards Rule), health records (HIPAA/PHI), or human-subjects research data (RHI/IRB) to issues, pull requests, or logs.

## Security Controls & Evidence Bundles
- **Zero-Trust Perimeter & Local AI Isolation:** Every application sits on `eduoss_data_internal` (`internal: true`) behind Caddy TLS + OIDC `forward_auth`; EduAI runs 100% locally via Ollama with zero outbound egress and metadata-only schema prompting (`EDUOSS_EDUAI_ENABLED` incident kill switch).
- **Automated Verification & Sign-Off Evidence:** Run `make security`, `make verify SUITE=diamond`, `make security REDTEAM=1`, `make audit MODE=signoff` (HECVAT 4.1.6, NIST SP 800-53 / 800-190 / AI RMF, CIS, VPAT, FERPA, GLBA & PQC CBOM), and `make audit MODE=access-review`. See [`docs/ENTERPRISE-IT-PROVISIONING.md`](./docs/ENTERPRISE-IT-PROVISIONING.md) and [`docs/CERTIFIED-PLATFORMS.md`](./docs/CERTIFIED-PLATFORMS.md).

## Reporting a Vulnerability
Please **do not** open a public GitHub issue for security vulnerabilities. Report vulnerabilities privately via **GitHub Security Advisories** (`Security → Advisories → Report a vulnerability` on `division-labs/edu-oss`).
