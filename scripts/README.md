# Operator, Lifecycle & Verification Scripts (`scripts/`)

Cross-platform Python and shell automation backing the root [`Makefile`](../Makefile) targets. Every script supports Linux, macOS, and Windows (via `.venv` provisioned by `make bootstrap`).

## Script Map

| Category | Scripts | Primary `make` Targets |
| :--- | :--- | :--- |
| **Lifecycle & Runtime** | `eduoss_cli.py`, `demo_stack.py`, `start_stack.py`, `stop_stack.py`, `quickstart.sh`, `runtime_env.py`, `runtime_secrets.py`, `service_clients.py`, `console_ui.py`, `console_provisioners.py`, `brand_tokens.py`, `structured_log.py` | `bootstrap`, `demo-up`, `demo-down`, `demo-reset`, `start`, `stop`, `down`, `prod-up`, `quickstart` |
| **Campus Onboarding & Cutover** | `init_campus.py`, `transition_standup.py`, `provision_schema.py`, `provision_minio_iam.py`, `validate_env.py`, `setup_vscode_workbench.py` | `init-campus`, `purge-synthetic`, `transition-standup`, `export-ca`, `validate-env`, `vscode-setup` |
| **IaC & Multi-User Workspaces** | `render_provision_iac.py`, `setup_center_node.py`, `workspace_broker.py`, `http_security.py` | `render-iac`, `verify-iac` |
| **Security, Crypto & DR** | `check_container_hardening.py`, `crypto_policy.py`, `break_glass.py`, `backup_rollback.py`, `restore_drill.sh`, `compliance_audit_report.py` | `check-hardening`, `break-glass`, `backup-worm-init`, `deploy-upgrade`, `rollback`, `restore-drill`, `compliance-audit` |
| **Diagnostics, Validation & Red-Team** | `doctor.py`, `verify_live_seams.py`, `verify_diamond_e2e.py`, `security_redteam.py`, `verify_portal_e2e.py`, `eval_eduai_benchmark.py`, `verification_ledger.py` | `doctor`, `doctor-watch`, `verify-seams`, `validate-diamond`, `security-redteam`, `security-audit` |
| **Documentation Rendering** | `render_pdf.py` | `pdf` |

## Shared Plumbing Conventions

- Import environment loading (`load_merged_env`), dynamic module loading (`load_python_module`), CA verification (`resolve_local_ca_verify`), and in-network Docker execution (`run_in_app_network`) from `scripts/runtime_env.py` rather than duplicating helpers.
- Record automated verification attestations to `data/audit/verification_ledger.jsonl` via `scripts/verification_ledger.py` (SHA-256/SHA-384 hash-chained, ingested automatically by `make compliance-audit`).
