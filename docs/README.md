# Documentation Hub (`docs/`)

Documentation in **`edu-oss`** follows the **Diátaxis** structure (getting started, operator how-to guides, reference & certification ledgers, and printable executive materials) while keeping a single source of truth across repository Markdown and the live Zensical Cookbook (`/cookbook/`).

## Guide Index

| Document | Audience | Purpose |
| :--- | :--- | :--- |
| [`QUICKSTART.md`](./QUICKSTART.md) | Developers & Evaluators | Prerequisites, cross-platform setup, and `make` / Python CLI command reference |
| [`WALKTHROUGH.md`](./WALKTHROUGH.md) | IR Teams & Stakeholders | End-to-end pipeline workflow walkthrough across Portal, Postgres/MinIO/dbt, Dagster, OpenMetadata, Superset, EduAI, Frappe, Cookbook, Tabularis, VSCodium, and MLflow |
| [`CAMPUS-CUTOVER-RUNBOOK.md`](./CAMPUS-CUTOVER-RUNBOOK.md) | IR Directors, DBAs & Stewards | Synthetic purge, Tier 1–3 campus onboarding, 2–4 week `dbt-audit-helper` parallel shadow run, Steward sign-off, and rollback |
| [`IT-PROVISIONING.md`](./IT-PROVISIONING.md) | Central IT, InfoSec & Cloud/k3s Admins | Remote Ubuntu 24.04 demo/pilot VM (`cloud-init.yaml`, ACME, Tailscale), declarative JSON provisioning, 4-pool OpenTofu/Ansible CIS/Helm IaC, cross-platform Center Node setup, 3-tier transition, PQC CBOM, and IT sign-off packet |
| [`HUMAN-VALIDATION-RUNBOOK.md`](./HUMAN-VALIDATION-RUNBOOK.md) | QA Operators & Evaluators | Step-by-step remote laptop → Center Node hands-on QA checklist across `demo`, `standup`, and multi-user isolation |
| [`CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md) | Central IT, CISO & Maintainers | Consolidated **Provisional → Certified** ledger for host platforms, browsers, remote connections, and verification standards |
| [`ADR-TEMPLATE.md`](./ADR-TEMPLATE.md) | Contributors | Standard Architecture Decision Record template (see `01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md`) |
| [`edu-oss-playbook.html`](./edu-oss-playbook.html) | Executives & IT Leadership | Print-ready HTML/CSS source for [`edu-oss-playbook.pdf`](../edu-oss-playbook.pdf) (`make pdf`) |

## Cookbook Source-of-Truth Convention (`docs/cookbook/`)

`docs/cookbook/` serves the interactive **Zensical IR Data Cookbook** (`/cookbook/`). Core policy and SOP pages originate in the phase directories (such as `05-service-delivery-and-pm/kb-sops/`, `04-bi-and-analytics/Campus-Data-Literacy-Guide.md`, `06-federal-reporting-accreditation-plan/Master-Reporting-Calendar.md`, and `07-executive-strategy-and-tco/`) and are synchronized into `docs/cookbook/` and Frappe Helpdesk KB by `05-service-delivery-and-pm/ticketing/build_cookbook.py` and `seed_frappe_helpdesk.py`. Edit the canonical phase source document rather than duplicating content manually.
