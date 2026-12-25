.DEFAULT_GOAL := help

ifeq ($(OS),Windows_NT)
PYTHON ?= python
VENV_BIN ?= .venv/Scripts
VENV_PY := $(VENV_BIN)/python.exe
else
PYTHON ?= python3
VENV_BIN ?= .venv/bin
VENV_PY := $(VENV_BIN)/python
endif
PY_OR_SYS := $(if $(wildcard $(VENV_PY)),$(VENV_PY),$(PYTHON))

EDGE_BIN ?=
V ?= 0
VERBOSE ?= 0
PULL ?= 0
EDUOSS_PULL_POLICY ?=
GHCR_IMAGES := eduoss-app eduoss-superset eduoss-cookbook eduoss-mlflow eduoss-tabularis eduoss-vscodium

ifneq ($(filter 1 true yes,$(V) $(VERBOSE)),)
export EDUOSS_VERBOSE := 1
endif
ifneq ($(strip $(EDUOSS_PULL_POLICY)),)
export EDUOSS_PULL_POLICY
endif

.PHONY: help bootstrap demo-up demo-pull prod-up stop down reset clean distclean \
        init-campus purge-synthetic transition-standup transition-email export-ca doctor validate-env break-glass \
        seed dbt-build reconcile bronze-contract-check audit iac \
        backup-worm-init restore-drill deploy-upgrade rollback restore-live \
        lint test verify security pdf vscode-setup \
        quickstart start phase1 minio-init eduai dagster

help: ## Show grouped edu-oss commands
	@awk 'BEGIN {FS = ":.*##"; printf "\n\033[1medu-oss — Higher-Education Data & Analytics Stack Commands\033[0m\n"} \
		/^##@/ { printf "\n\033[1;33m%s\033[0m\n", substr($$0, 5) } \
		/^[a-zA-Z0-9_-]+:.*?##/ { printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2 } \
		END { printf "\n  Global options: V=1 (raw logs), PULL=1 (force-pull GHCR), CONFIRM=1 (destructive guards).\n\n" }' $(MAKEFILE_LIST)

##@ Turnkey Lifecycle & Cleanup

bootstrap: ## Create Python 3.12 .venv (via uv) and copy .env.example -> .env
	@$(PYTHON) scripts/eduoss_cli.py bootstrap

DEMO_SCALE ?= full
PROVISION_CONFIG ?=
BUILD ?=
demo-up: ## Launch turnkey Portal stack (DEMO_SCALE=full|ci, PULL=1, BUILD=1, PROVISION_CONFIG=..., V=1)
	@$(VENV_PY) scripts/demo_stack.py up --scale $(DEMO_SCALE) $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),) $(if $(filter 1 true yes,$(BUILD)),--build,) $(if $(filter 1 true yes,$(PULL)),--pull-policy always,)

demo-pull: ## Pull latest prebuilt multi-arch GHCR & upstream container images
	@$(VENV_PY) scripts/demo_stack.py pull $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),)

prod-up: ## Launch unified standup/production stack (validates .env & internal TLS)
	@$(VENV_PY) scripts/eduoss_cli.py prod-up

stop: ## Pause all Compose stacks & local Dagster/EduAI processes (preserves state & volumes)
	@$(PY_OR_SYS) scripts/stop_stack.py stop

down: ## Remove all Compose containers & networks across profiles (preserves volumes & data/)
	@$(PY_OR_SYS) scripts/stop_stack.py down

ROTATE_CA ?= 0
reset: ## Factory reset: remove containers, Docker volumes, data/, and logs/ (keeps .venv/.env; ROTATE_CA=1)
	@$(PY_OR_SYS) scripts/eduoss_cli.py reset $(if $(filter 1 true yes,$(ROTATE_CA)),--rotate-ca,)

clean: ## Remove local Python, ruff, pytest, and dbt caches
	@$(PY_OR_SYS) scripts/eduoss_cli.py clean

CONFIRM ?= 0
distclean: ## Restore repo to exact fresh git-clone state (reset + git clean -fdx; pass CONFIRM=1, dry-run otherwise)
	@$(PY_OR_SYS) scripts/eduoss_cli.py distclean $(if $(filter 1 true yes,$(CONFIRM)),--confirm,)

##@ Campus Operations & Cutover

CONFIG ?=
init-campus: ## Progressive Tier 1-3 campus onboarding & seed crosswalk wizard (CONFIG=...)
	$(VENV_PY) scripts/init_campus.py $(if $(CONFIG),--config $(CONFIG),)

purge-synthetic: ## Clean-wipe synthetic SIS/DuckDB/MinIO/demo tickets & stamp .campus_initialized
	$(VENV_PY) scripts/init_campus.py --purge-synthetic

transition-standup: ## Promote domain, TLS, OIDC & email across demo -> pilot -> standup (CONFIG=...)
	$(VENV_PY) scripts/transition_standup.py promote --config "$(CONFIG)"

transition-email: ## Configure or transition Frappe Email-to-Ticket from Mailpit demo to campus IMAP/SMTP relay
	$(VENV_PY) 05-service-delivery-and-pm/ticketing/configure_email.py

export-ca: ## Export Caddy internal Root CA certificate for LAN/client trust
	$(VENV_PY) scripts/transition_standup.py export-ca

WATCH ?= 0
DOCTOR_INTERVAL ?= 30
DOCTOR_ITERATIONS ?= 0
doctor: ## Read-only preflight & health diagnostic (WATCH=1 for continuous soak polling)
	$(VENV_PY) scripts/doctor.py $(if $(filter 1 true yes,$(WATCH)),--watch --interval $(DOCTOR_INTERVAL) --iterations $(DOCTOR_ITERATIONS) --notify,)

validate-env: ## Validate .env secrets and OIDC preflight via Pydantic
	$(VENV_PY) scripts/validate_env.py

BREAK_GLASS_REASON ?=
break-glass: ## Issue an audited local break-glass emergency token during IdP outages (BREAK_GLASS_REASON="...")
	$(VENV_PY) scripts/break_glass.py --confirm --reason "$(BREAK_GLASS_REASON)"

##@ Data Pipeline, Governance & IaC

SCALE ?= full
seed: ## Load deterministic synthetic SIS dataset (SCALE=full|ci, default full)
	$(VENV_PY) 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale $(SCALE) --seed 42

dbt-build: ## Install dbt packages, run unified dbt Core build, and generate catalog.json
	$(VENV_PY) scripts/eduoss_cli.py dbt-build

reconcile: ## Run dbt-audit-helper parallel-run shadow reconciliation across Gold marts
	$(VENV_PY) scripts/eduoss_cli.py reconcile

bronze-contract-check: ## Validate DuckDB Bronze tables & columns against active dbt adapter/staging contracts
	$(VENV_PY) scripts/eduoss_cli.py bronze-contract-check

MODE ?= quarterly
audit: ## Generate governance & compliance reports (MODE=quarterly|signoff|access-review)
	$(VENV_PY) scripts/compliance_audit_report.py $(if $(filter signoff access-review,$(MODE)),--mode $(MODE),)

CHECK ?= 0
iac: ## Render or verify OpenTofu, Ansible CIS, cloud-init-cis & Helm IaC artifacts (CHECK=1 to verify)
	$(VENV_PY) scripts/render_provision_iac.py $(if $(filter 1 true yes,$(CHECK)),--check,) $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),)

##@ Backups, Upgrades & DR

backup-worm-init: ## Enable MinIO Object Lock WORM retention & off-site S3 replication
	$(VENV_PY) scripts/backup_rollback.py worm-init

restore-drill: ## Execute non-destructive backup restore drill into temp volumes & log RPO/RTO
	./scripts/restore_drill.sh

UPGRADE_TAG ?= 0.5.0-rc.4
deploy-upgrade: ## Checkpoint volumes/digests and run atomic upgrade with auto-rollback (UPGRADE_TAG=...)
	$(VENV_PY) scripts/backup_rollback.py deploy-upgrade --target-tag "$(UPGRADE_TAG)"

CHECKPOINT ?=
rollback: ## Roll back images, volumes & DuckDB snapshots to a pre-upgrade checkpoint (CHECKPOINT=...)
	$(VENV_PY) scripts/backup_rollback.py rollback $(if $(CHECKPOINT),--checkpoint "$(CHECKPOINT)",)

restore-live: ## Guarded live destructive restore (requires CONFIRM=1)
	$(VENV_PY) scripts/backup_rollback.py restore-live $(if $(filter 1 true yes,$(CONFIRM)),--confirm,)

##@ Quality, Security & Docs

lint: ## Lint Python (ruff + pyright) and SQL (sqlfluff)
	$(VENV_BIN)/ruff check .
	$(VENV_BIN)/pyright
	$(VENV_BIN)/sqlfluff lint 02-elt-and-orchestration/university_analytics/models
	$(VENV_BIN)/sqlfluff lint --templater jinja 02-elt-and-orchestration/university_analytics/models/adapters

LIVE ?= 0
test: ## Run pytest suite (LIVE=1 runs live PostgreSQL + PgBouncer RLS tests in-network)
ifeq ($(filter 1 true yes,$(LIVE)),)
	$(VENV_BIN)/pytest -n auto
else
	$(VENV_PY) scripts/verify_live_seams.py --only seam_6_postgres_pgbouncer_rls_live
endif

SUITE ?= seams
BASE_URL ?=
DIAMOND_MODE ?= auto
verify: ## Run live cross-service verification (SUITE=seams|diamond|smoke|all, default seams)
ifeq ($(SUITE),seams)
	$(VENV_PY) scripts/verify_live_seams.py
else ifeq ($(SUITE),diamond)
	$(VENV_PY) scripts/verify_diamond_e2e.py --mode $(DIAMOND_MODE) $(if $(BASE_URL),--base-url "$(BASE_URL)",)
else ifeq ($(SUITE),smoke)
	@$(VENV_PY) scripts/eduoss_cli.py smoke-test
else ifeq ($(SUITE),all)
	$(VENV_PY) scripts/verify_live_seams.py
	$(VENV_PY) scripts/verify_diamond_e2e.py --mode $(DIAMOND_MODE) $(if $(BASE_URL),--base-url "$(BASE_URL)",)
	@$(VENV_PY) scripts/eduoss_cli.py smoke-test
else
	$(error Unknown SUITE='$(SUITE)'; expected seams, diamond, smoke, or all)
endif

REDTEAM ?= 0
IMAGE_TAG ?= 0.5.0-rc.4
security: ## Run hardening, IaC parity, pip-audit, Trivy & GHCR supply-chain checks (REDTEAM=1 adds live Red-Team)
	$(VENV_PY) scripts/check_container_hardening.py
	$(VENV_PY) scripts/render_provision_iac.py --check
	@if command -v uv >/dev/null 2>&1; then uv run --with pip-audit pip-audit --desc on --ignore-vuln CVE-2026-137940; else $(VENV_PY) -m pip_audit --desc on --ignore-vuln CVE-2026-137940; fi
	@if command -v trivy >/dev/null 2>&1; then trivy config --severity CRITICAL,HIGH --exit-code 1 deploy; else echo "NOTE: trivy CLI not installed locally (enforced in GitHub Actions security-scan job)."; fi
	@if command -v cosign >/dev/null 2>&1; then \
		for img in $(GHCR_IMAGES); do \
			cosign verify --certificate-identity-regexp="https://github.com/division-labs/edu-oss/.*" --certificate-oidc-issuer="https://token.actions.githubusercontent.com" "ghcr.io/division-labs/$${img}:$(IMAGE_TAG)"; \
		done; \
	else \
		echo "NOTE: cosign CLI not installed locally (Tier 3 release gate)."; \
	fi
	@if command -v syft >/dev/null 2>&1; then syft dir:. -o spdx-json=data/exports/eduoss-sbom.spdx.json; fi
ifneq ($(filter 1 true yes,$(REDTEAM)),)
	$(VENV_PY) scripts/security_redteam.py --mode $(DIAMOND_MODE) $(if $(BASE_URL),--base-url "$(BASE_URL)",)
endif

pdf: ## Render edu-oss-playbook.pdf from docs/edu-oss-playbook.html via headless browser
	$(VENV_PY) scripts/render_pdf.py $(if $(EDGE_BIN),--browser "$(EDGE_BIN)",)

vscode-setup: ## Pre-install VS Code extensions (dbt, SQLFluff, Ruff, Python) and local ~/.pgpass
	$(VENV_PY) scripts/setup_vscode_workbench.py

##@ Local Host-Mode Dev (Optional)

FULL ?= 0
quickstart: ## Host-mode core stack (FULL=1 adds OpenMetadata, Superset, Frappe, Dagster & EduAI)
	./scripts/quickstart.sh $(if $(filter 1 true yes,$(FULL)),--full,)

CORE ?= 0
start: ## Fast-resume initialized host-mode stack after stop/down (CORE=1 for Phase 1 + Dagster + EduAI)
	$(VENV_PY) scripts/start_stack.py $(if $(filter 1 true yes,$(CORE)),--core,)

ACTION ?= up
phase1: ## Start or stop Phase 1 containers only (ACTION=up|down, default up)
ifeq ($(ACTION),up)
	docker compose -f 01-oltp-olap-and-dba/docker-compose.yml --profile phase1 up -d
else ifeq ($(ACTION),down)
	docker compose -f 01-oltp-olap-and-dba/docker-compose.yml --profile phase1 down
else
	$(error Unknown ACTION='$(ACTION)'; expected up or down)
endif

minio-init: ## Create versioned MinIO lakehouse & L2 ML buckets
	$(VENV_PY) scripts/eduoss_cli.py minio-init

eduai: ## Start standalone EduAI sensitivity-gated chat UI on http://127.0.0.1:8502
	$(VENV_PY) 04-bi-and-analytics/ai_assistant/web_app.py

dagster: ## Start standalone Dagster UI on http://127.0.0.1:3000
	$(VENV_PY) -c "import os, subprocess; from pathlib import Path; r=Path.cwd(); d=r/'.dagster'; d.mkdir(exist_ok=True); env={**os.environ, 'DAGSTER_HOME': str(d), 'DUCKDB_PATH': str(r/'data/university_lakehouse.duckdb'), 'PYTHONPATH': str(r/'02-elt-and-orchestration')}; subprocess.run([str(r/'$(VENV_BIN)'/('dagster.exe' if os.name=='nt' else 'dagster')), 'dev', '-f', 'orchestration/definitions.py', '-h', '127.0.0.1', '-p', '3000'], cwd=r/'02-elt-and-orchestration', env=env, check=True)"
