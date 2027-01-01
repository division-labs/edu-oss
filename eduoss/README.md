# Core Platform Package & CLI (`eduoss/`)

Installable Python package backing the root [`Makefile`](../Makefile), Windows PowerShell (`python -m eduoss <verb>`), containerized daemons (`python -m eduoss.authz.pdp`, `python -m eduoss.ops.workspace_broker`, `python -m eduoss.ops.provisioners`), and verification suites.

## Package Layout

| Subpackage | Responsibility | Modules |
| :--- | :--- | :--- |
| `eduoss` | Unified cross-platform CLI (`python -m eduoss`) | `cli`, `__main__` |
| `eduoss.core` | Minimal stdlib/runtime foundations | `env`, `secrets`, `urls`, `sqlite`, `clients`, `http_security`, `logging`, `crypto`, `brand_tokens`, `console_ui` |
| `eduoss.contracts` | Pydantic v2 contracts & governance manifest | `api`, `provision`, `governance` |
| `eduoss.authz` | Composable RBAC store, PDP daemon & RLS | `store`, `pdp`, `rls` |
| `eduoss.governance` | Statutory, audit & reconciliation engines | `reconcile`, `retention`, `statutory_vault`, `compliance_audit`, `program_review` |
| `eduoss.ops` | Lifecycle, provisioning, IaC, workspaces & DR | `stack`, `stop_stack`, `provisioners`, `minio_iam`, `iac`, `workspace_broker`, `doctor`, `validate_env`, `init_campus`, `transition_standup`, `backup_rollback`, `break_glass`, `hardening`, `center_node`, `vscode_workbench`, `pdf` |
| `eduoss.verify` | Verification, red-team, E2E & eval harnesses | `ledger`, `live_seams`, `diamond_e2e`, `portal_e2e`, `remote`, `redteam`, `eval_rag`, `eval_eduai` |
