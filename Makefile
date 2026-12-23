.DEFAULT_GOAL := help

ifeq ($(OS),Windows_NT)
PYTHON ?= python
VENV_BIN ?= .venv/Scripts
else
PYTHON ?= python3
VENV_BIN ?= .venv/bin
endif
EDGE_BIN ?=
V ?= 0
VERBOSE ?= 0
PULL ?= 0
EDUOSS_PULL_POLICY ?=

ifneq ($(filter 1 true yes,$(V) $(VERBOSE)),)
export EDUOSS_VERBOSE := 1
endif
ifneq ($(strip $(EDUOSS_PULL_POLICY)),)
export EDUOSS_PULL_POLICY
endif

.PHONY: help bootstrap quickstart quickstart-full demo-up demo-pull demo-down demo-reset start start-core prod-up validate-env doctor doctor-watch check-hardening render-iac verify-iac break-glass transition-email transition-standup export-ca compliance-audit it-signoff-packet access-review-report restore-drill backup-worm-init deploy-upgrade rollback restore-live stop down reset eduai dagster phase1-up phase1-down minio-init init-campus purge-synthetic bronze-contract-check seed-ci seed-full dbt-build reconcile lint test test-rls-live verify-seams validate-diamond security-redteam security-audit verify-supply-chain smoke-test vscode-setup pdf clean

help: ## Show available edu-oss starter commands
	@awk 'BEGIN {FS = ":.*##"; printf "\n\033[1medu-oss — Higher-Education Data & Analytics Stack Commands\033[0m\n\n"} /^[a-zA-Z0-9_-]+:.*?##/ {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2} END {print ""} END {print "  Options: V=1 (or VERBOSE=1) for raw logs; PULL=1 to force-pull GHCR images.\n"}' $(MAKEFILE_LIST)

quickstart: ## One-command fast core quickstart (Postgres, MinIO, dlt, dbt, Phase 6, tests)
	./scripts/quickstart.sh

quickstart-full: ## One-command full stack (+ OpenMetadata, Superset, Frappe Helpdesk, Dagster, EduAI)
	./scripts/quickstart.sh --full

DEMO_SCALE ?= full
PROVISION_CONFIG ?=
BUILD ?=
demo-up: ## One-command turnkey Portal stack (pulls GHCR images first; pass PULL=1 to refresh, BUILD=1 to rebuild, V=1 for verbose)
	@$(VENV_BIN)/python scripts/demo_stack.py up --scale $(DEMO_SCALE) $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),) $(if $(filter 1 true yes,$(BUILD)),--build,) $(if $(filter 1 true yes,$(PULL)),--pull-policy always,)

demo-pull: ## Force-pull latest prebuilt GHCR & upstream container images for the turnkey Portal stack
	@$(VENV_BIN)/python scripts/demo_stack.py pull $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),)

demo-down: ## Tear down turnkey Portal containers/networks (preserves volumes)
	@$(VENV_BIN)/python scripts/demo_stack.py down

demo-reset: ## Wipe turnkey Portal volumes for a fresh demo re-seed
	@$(VENV_BIN)/python scripts/demo_stack.py reset

start: ## Fast-resume initialized full stack after make stop/down (no re-seeding)
	$(VENV_BIN)/python scripts/start_stack.py

start-core: ## Fast-resume initialized Phase 1 + Dagster + EduAI without re-seeding
	$(VENV_BIN)/python scripts/start_stack.py --core

prod-up: ## Start unified containerized standup/production stack (auto-provisions internal TLS if enabled)
	@$(VENV_BIN)/python scripts/eduoss_cli.py prod-up

validate-env: ## Validate .env secrets and OIDC preflight via pydantic
	$(VENV_BIN)/python scripts/validate_env.py

doctor: ## Read-only operator preflight & FERPA/ingress/backup health diagnostic
	$(VENV_BIN)/python scripts/doctor.py

DOCTOR_INTERVAL ?= 30
DOCTOR_ITERATIONS ?= 0
doctor-watch: ## Continuously poll make doctor for soak testing (respects ALERT_MODE=shadow)
	$(VENV_BIN)/python scripts/doctor.py --watch --interval $(DOCTOR_INTERVAL) --iterations $(DOCTOR_ITERATIONS) --notify

check-hardening: ## Audit CIS/NIST container hardening, internal network split, and zero credential broadcast
	$(VENV_BIN)/python scripts/check_container_hardening.py

render-iac: ## Render OpenTofu, Ansible CIS, cloud-init-cis, and k3s/Helm artifacts from PROVISION_CONFIG
	$(VENV_BIN)/python scripts/render_provision_iac.py $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),)

verify-iac: ## Verify committed OpenTofu, Ansible CIS, cloud-init-cis, and Helm artifacts match provision schema
	$(VENV_BIN)/python scripts/render_provision_iac.py --check $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),)

BREAK_GLASS_REASON ?=
break-glass: ## Issue an audited local break-glass emergency token during IdP outages (pass BREAK_GLASS_REASON="...")
	$(VENV_BIN)/python scripts/break_glass.py --confirm --reason "$(BREAK_GLASS_REASON)"

transition-email: ## Configure or transition Frappe Email-to-Ticket from Mailpit demo to campus IMAP/SMTP relay
	$(VENV_BIN)/python 05-service-delivery-and-pm/ticketing/configure_email.py

transition-standup: ## Promote domain, TLS, OIDC & platform email across demo -> pilot -> standup (pass CONFIG=...)
	$(VENV_BIN)/python scripts/transition_standup.py promote --config "$(CONFIG)"

export-ca: ## Export Caddy internal Root CA certificate for MacBook Pro / Windows / Linux LAN testing
	$(VENV_BIN)/python scripts/transition_standup.py export-ca

compliance-audit: ## Generate quarterly FERPA, pg_roles/pgaudit, Sandbox, EduAI & Verification Ledger report
	$(VENV_BIN)/python scripts/compliance_audit_report.py

it-signoff-packet: ## Generate Central IT & CISO Sign-Off Bundle (HECVAT 4.1.6, NIST, CIS, VPAT, FERPA, GLBA & PQC CBOM)
	$(VENV_BIN)/python scripts/compliance_audit_report.py --mode signoff

access-review-report: ## Generate quarterly IdP group vs. OpenMetadata Domain Owners & pg_roles recertification diff
	$(VENV_BIN)/python scripts/compliance_audit_report.py --mode access-review

restore-drill: ## Execute non-destructive backup restore drill into temp volumes & log RPO/RTO
	./scripts/restore_drill.sh

backup-worm-init: ## Enable MinIO Object Lock WORM retention & off-site S3 replication
	$(VENV_BIN)/python scripts/backup_rollback.py worm-init

UPGRADE_TAG ?= 0.5.0-rc.4
deploy-upgrade: ## Checkpoint all volumes/digests and run atomic upgrade with auto-rollback on failure
	$(VENV_BIN)/python scripts/backup_rollback.py deploy-upgrade --target-tag "$(UPGRADE_TAG)"

CHECKPOINT ?=
rollback: ## Roll back images, volumes & DuckDB snapshots to a pre-upgrade checkpoint
	$(VENV_BIN)/python scripts/backup_rollback.py rollback $(if $(CHECKPOINT),--checkpoint "$(CHECKPOINT)",)

restore-live: ## Guarded live destructive restore (requires CONFIRM=1)
	$(VENV_BIN)/python scripts/backup_rollback.py restore-live $(if $(filter 1 true yes,$(CONFIRM)),--confirm,)

eduai: ## Start EduAI local sensitivity-gated chat UI on http://127.0.0.1:8502
	$(VENV_BIN)/python 04-bi-and-analytics/ai_assistant/web_app.py

dagster: ## Start Dagster UI on http://127.0.0.1:3000
	$(VENV_BIN)/python -c "import os, subprocess; from pathlib import Path; r=Path.cwd(); d=r/'.dagster'; d.mkdir(exist_ok=True); env={**os.environ, 'DAGSTER_HOME': str(d), 'DUCKDB_PATH': str(r/'data/university_lakehouse.duckdb'), 'PYTHONPATH': str(r/'02-elt-and-orchestration')}; subprocess.run([str(r/'$(VENV_BIN)'/('dagster.exe' if os.name=='nt' else 'dagster')), 'dev', '-f', 'orchestration/definitions.py', '-h', '127.0.0.1', '-p', '3000'], cwd=r/'02-elt-and-orchestration', env=env, check=True)"

bootstrap: ## Create Python 3.12 venv (via uv when available), install dev tooling, and copy .env
	@$(PYTHON) scripts/eduoss_cli.py bootstrap

phase1-up: ## Start Phase 1 dual-server stack (Postgres 16 + PgBouncer + MinIO)
	docker compose -f 01-oltp-olap-and-dba/docker-compose.yml --profile phase1 up -d

phase1-down: ## Stop active Phase 1 Docker Compose services
	docker compose -f 01-oltp-olap-and-dba/docker-compose.yml --profile phase1 down

stop: ## Pause all local Compose stacks & gracefully stop Dagster (:3000) and EduAI (:8502)
	@$(VENV_BIN)/python scripts/stop_stack.py stop

down: ## Stop Dagster/EduAI and tear down all Compose containers/networks (preserves volumes)
	@$(VENV_BIN)/python scripts/stop_stack.py down

reset: ## Factory reset: stop all services, delete Compose volumes, DuckDB data/ and logs/
	@$(VENV_BIN)/python scripts/eduoss_cli.py reset

minio-init: ## Create lakehouse-bronze, lakehouse-silver, lakehouse-gold, lakehouse-backups, and L2 ML buckets (versioned) in MinIO
	$(VENV_BIN)/python scripts/eduoss_cli.py minio-init

CONFIG ?=
init-campus: ## Interactive/CLI Progressive Tier 1-3 campus onboarding & seed crosswalk wizard
	$(VENV_BIN)/python scripts/init_campus.py $(if $(CONFIG),--config $(CONFIG),)

purge-synthetic: ## Clean-wipe synthetic SIS/DuckDB/MinIO/demo tickets & stamp .campus_initialized
	$(VENV_BIN)/python scripts/init_campus.py --purge-synthetic

bronze-contract-check: ## Validate DuckDB Bronze tables & columns against active dbt adapter/staging contracts
	$(VENV_BIN)/python scripts/eduoss_cli.py bronze-contract-check

seed-ci: ## Load deterministic CI-scale SIS dataset (~1,000 students, seed=42)
	$(VENV_BIN)/python 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale ci --seed 42

seed-full: ## Load full-scale university dataset (~18k Fall headcount / 100k persons / 2M regs)
	$(VENV_BIN)/python 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale full --seed 42

dbt-build: ## Install dbt packages, run unified dbt Core build, and generate catalog.json
	$(VENV_BIN)/python scripts/eduoss_cli.py dbt-build

reconcile: ## Run dbt-audit-helper parallel-run shadow reconciliation across Gold marts
	$(VENV_BIN)/python scripts/eduoss_cli.py reconcile

lint: ## Lint Python (ruff + pyright) and SQL (sqlfluff)
	$(VENV_BIN)/ruff check .
	$(VENV_BIN)/pyright
	$(VENV_BIN)/sqlfluff lint 02-elt-and-orchestration/university_analytics/models
	$(VENV_BIN)/sqlfluff lint --templater jinja 02-elt-and-orchestration/university_analytics/models/adapters

test: ## Run RLS isolation and State SLDS edit-check tests
	$(VENV_BIN)/pytest -n auto

test-rls-live: ## Run all 7 PostgreSQL + PgBouncer RLS tests in-network (0 skipped) against active zero-trust stack
	$(VENV_BIN)/python scripts/verify_live_seams.py --only seam_6_postgres_pgbouncer_rls_live

verify-seams: ## Run pinned 10-seam live cross-service integration suite against active stack
	$(VENV_BIN)/python scripts/verify_live_seams.py

BASE_URL ?=
DIAMOND_MODE ?= auto
validate-diamond: ## Run Diamond Service-Delivery Contract Suite and log hash-chained attestations
	$(VENV_BIN)/python scripts/verify_diamond_e2e.py --mode $(DIAMOND_MODE) $(if $(BASE_URL),--base-url "$(BASE_URL)",)

security-redteam: ## Run Adversarial Security Red-Team Suite and log hash-chained attestations
	$(VENV_BIN)/python scripts/security_redteam.py --mode $(DIAMOND_MODE) $(if $(BASE_URL),--base-url "$(BASE_URL)",)

security-audit: ## Run static container hardening, pip-audit dependency scan, and Trivy IaC/config scan
	$(VENV_BIN)/python scripts/check_container_hardening.py
	$(VENV_BIN)/python scripts/render_provision_iac.py --check
	@if command -v uv >/dev/null 2>&1; then uv run --with pip-audit pip-audit --desc on --ignore-vuln CVE-2026-137940; else $(VENV_BIN)/python -m pip_audit --desc on --ignore-vuln CVE-2026-137940; fi
	@if command -v trivy >/dev/null 2>&1; then trivy config --severity CRITICAL,HIGH --exit-code 1 deploy; else echo "NOTE: trivy CLI not installed locally (enforced in GitHub Actions security-scan job)."; fi

IMAGE_TAG ?= 0.5.0-rc.4
verify-supply-chain: ## Verify signed GHCR OCI image provenance (cosign) and SPDX SBOM artifacts
	@if command -v cosign >/dev/null 2>&1; then \
		for img in eduoss-app eduoss-superset eduoss-vscodium; do \
			cosign verify --certificate-identity-regexp="https://github.com/division-labs/edu-oss/.*" --certificate-oidc-issuer="https://token.actions.githubusercontent.com" "ghcr.io/division-labs/$${img}:$(IMAGE_TAG)"; \
		done; \
	else \
		echo "NOTE: cosign CLI not installed locally (Tier 3 release gate)."; \
	fi
	@if command -v syft >/dev/null 2>&1; then syft dir:. -o spdx-json=data/exports/eduoss-sbom.spdx.json; fi

smoke-test: ## Health-check live local consoles (:8088, :8502, :8089, :3080, :3000, :8585, :9000) & EduAI RLS
	@$(VENV_BIN)/python scripts/eduoss_cli.py smoke-test

vscode-setup: ## Pre-install VS Code extensions (dbt, SQLFluff, Ruff, Python) and local ~/.pgpass
	$(VENV_BIN)/python scripts/setup_vscode_workbench.py

pdf: ## Render edu-oss-playbook.pdf from docs/edu-oss-playbook.html via cross-platform headless browser
	$(VENV_BIN)/python scripts/render_pdf.py $(if $(EDGE_BIN),--browser "$(EDGE_BIN)",)

clean: ## Remove local Python, dbt, and test caches
	@$(VENV_BIN)/python scripts/eduoss_cli.py clean
