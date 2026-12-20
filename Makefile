.DEFAULT_GOAL := help

PYTHON ?= python3
VENV_BIN ?= .venv/bin
EDGE_BIN ?= /Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge

.PHONY: help bootstrap quickstart quickstart-full demo-up demo-down demo-reset start start-core prod-up validate-env doctor check-hardening break-glass transition-email transition-standup export-ca compliance-audit restore-drill backup-worm-init deploy-upgrade rollback restore-live stop down reset eduai dagster phase1-up phase1-down minio-init init-campus purge-synthetic bronze-contract-check seed-ci seed-full dbt-build reconcile lint test smoke-test live-e2e vscode-setup pdf clean

help: ## Show available edu-oss starter commands
	@awk 'BEGIN {FS = ":.*##"; printf "\n\033[1medu-oss — Higher-Education Data & Analytics Stack Commands\033[0m\n\n"} /^[a-zA-Z0-9_-]+:.*?##/ {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2} END {print ""}' $(MAKEFILE_LIST)

quickstart: ## One-command fast core quickstart (Postgres, MinIO, dlt, dbt, Phase 6, tests)
	./scripts/quickstart.sh

quickstart-full: ## One-command full stack (+ OpenMetadata, Superset, Frappe Helpdesk, Dagster, EduAI)
	./scripts/quickstart.sh --full

DEMO_SCALE ?= full
PROVISION_CONFIG ?=
BUILD ?=
demo-up: ## One-command turnkey Portal stack (pulls GHCR images first; pass BUILD=1 to rebuild locally)
	@$(VENV_BIN)/python scripts/demo_stack.py up --scale $(DEMO_SCALE) $(if $(PROVISION_CONFIG),--config $(PROVISION_CONFIG),) $(if $(filter 1 true yes,$(BUILD)),--build,)

demo-down: ## Tear down turnkey Portal containers/networks (preserves volumes)
	@$(VENV_BIN)/python scripts/demo_stack.py down

demo-reset: ## Wipe turnkey Portal volumes for a fresh demo re-seed
	@$(VENV_BIN)/python scripts/demo_stack.py reset

start: ## Fast-resume initialized full stack after make stop/down (no re-seeding)
	$(VENV_BIN)/python scripts/start_stack.py

start-core: ## Fast-resume initialized Phase 1 + Dagster + EduAI without re-seeding
	$(VENV_BIN)/python scripts/start_stack.py --core

prod-up: ## Start unified containerized standup/production stack (auto-provisions internal TLS if enabled)
	@$(VENV_BIN)/python scripts/validate_env.py
	@if [ "$${EDUOSS_INTERNAL_TLS:-false}" = "true" ]; then \
		bash deploy/tls/generate_internal_tls.sh deploy/tls/certs; \
		docker compose -f deploy/docker-compose.prod.yml -f deploy/docker-compose.internal-tls.yml up -d --build; \
	else \
		docker compose -f deploy/docker-compose.prod.yml up -d --build; \
	fi

validate-env: ## Validate .env secrets and OIDC preflight via pydantic
	$(VENV_BIN)/python scripts/validate_env.py

doctor: ## Read-only operator preflight & FERPA/ingress/backup health diagnostic
	$(VENV_BIN)/python scripts/doctor.py

check-hardening: ## Audit CIS/NIST container hardening, internal network split, and zero credential broadcast
	$(VENV_BIN)/python scripts/check_container_hardening.py

BREAK_GLASS_REASON ?=
break-glass: ## Issue an audited local break-glass emergency token during IdP outages (pass BREAK_GLASS_REASON="...")
	$(VENV_BIN)/python scripts/break_glass.py --confirm --reason "$(BREAK_GLASS_REASON)"

transition-email: ## Configure or transition Frappe Email-to-Ticket from Mailpit demo to campus IMAP/SMTP relay
	$(VENV_BIN)/python 05-service-delivery-and-pm/ticketing/configure_email.py

transition-standup: ## Promote domain, TLS, OIDC & platform email across demo -> pilot -> standup (pass CONFIG=...)
	$(VENV_BIN)/python scripts/transition_standup.py promote --config "$(CONFIG)"

export-ca: ## Export Caddy internal Root CA certificate for MacBook Pro / Windows / Linux LAN testing
	$(VENV_BIN)/python scripts/transition_standup.py export-ca

compliance-audit: ## Generate quarterly FERPA, pg_roles/pgaudit, Sandbox & EduAI compliance report
	$(VENV_BIN)/python scripts/compliance_audit_report.py

restore-drill: ## Execute non-destructive backup restore drill into temp volumes & log RPO/RTO
	./scripts/restore_drill.sh

backup-worm-init: ## Enable MinIO Object Lock WORM retention & off-site S3 replication
	$(VENV_BIN)/python scripts/backup_rollback.py worm-init

UPGRADE_TAG ?= 0.5.0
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
	mkdir -p .dagster && cd 02-elt-and-orchestration && DAGSTER_HOME="$(CURDIR)/.dagster" DUCKDB_PATH="$(CURDIR)/data/university_lakehouse.duckdb" PYTHONPATH="$$PWD" ../$(VENV_BIN)/dagster dev -f orchestration/definitions.py -h 127.0.0.1 -p 3000

bootstrap: ## Create Python 3.12 venv (via uv when available), install dev tooling, and copy .env
	@test -f .env || cp .env.example .env
	@if command -v uv >/dev/null 2>&1; then \
		if test -f uv.lock; then \
			uv sync --frozen --extra phase1 --extra phase2 --extra phase5 --extra phase6 --extra ml --extra dev; \
		else \
			test -x $(VENV_BIN)/python || uv venv .venv --python 3.12; \
			uv pip install --python $(VENV_BIN)/python -e ".[phase1,phase2,phase5,phase6,ml,dev]"; \
		fi; \
	else \
		test -x $(VENV_BIN)/python || $(PYTHON) -m venv .venv; \
		$(VENV_BIN)/pip install -e ".[phase1,phase2,phase5,phase6,ml,dev]"; \
	fi

phase1-up: ## Start Phase 1 dual-server stack (Postgres 16 + PgBouncer + MinIO)
	docker compose -f 01-oltp-olap-and-dba/docker-compose.yml --profile phase1 up -d

phase1-down: ## Stop active Phase 1 Docker Compose services
	docker compose -f 01-oltp-olap-and-dba/docker-compose.yml --profile phase1 down

stop: ## Pause all local Compose stacks & gracefully stop Dagster (:3000) and EduAI (:8502)
	@$(VENV_BIN)/python scripts/stop_stack.py stop

down: ## Stop Dagster/EduAI and tear down all Compose containers/networks (preserves volumes)
	@$(VENV_BIN)/python scripts/stop_stack.py down

reset: ## Factory reset: stop all services, delete Compose volumes, DuckDB data/ and logs/
	@$(VENV_BIN)/python scripts/stop_stack.py reset
	rm -rf data/*.duckdb data/*.duckdb.wal data/exports logs .dagster
	@echo "Factory reset complete (volumes, DuckDB snapshots, exports, and logs cleared)."

minio-init: ## Create lakehouse-bronze, lakehouse-silver, lakehouse-gold, lakehouse-backups, and L2 ML buckets (versioned) in MinIO
	$(VENV_BIN)/python -c 'import os; from dotenv import load_dotenv; from minio import Minio; from minio.versioningconfig import VersioningConfig, ENABLED; load_dotenv(); c = Minio(os.getenv("MINIO_ENDPOINT", "http://localhost:9000").replace("http://", "").replace("https://", ""), access_key=os.getenv("MINIO_ROOT_USER", "minioadmin"), secret_key=os.getenv("MINIO_ROOT_PASSWORD", "change_me_local_minio"), secure=False); buckets = [os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze"), os.getenv("MINIO_BUCKET_SILVER", "lakehouse-silver"), os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold"), os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"), os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features"), os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models")]; [c.make_bucket(b) for b in buckets if not c.bucket_exists(b)]; [c.set_bucket_versioning(b, VersioningConfig(ENABLED)) for b in buckets[2:]]'

CONFIG ?=
init-campus: ## Interactive/CLI Progressive Tier 1-3 campus onboarding & seed crosswalk wizard
	$(VENV_BIN)/python scripts/init_campus.py $(if $(CONFIG),--config $(CONFIG),)

purge-synthetic: ## Clean-wipe synthetic SIS/DuckDB/MinIO/demo tickets & stamp .campus_initialized
	$(VENV_BIN)/python scripts/init_campus.py --purge-synthetic

bronze-contract-check: ## Validate DuckDB Bronze tables & columns against active dbt adapter/staging contracts
	$(VENV_BIN)/python -c 'import sys; sys.path.insert(0, "02-elt-and-orchestration"); from ingestion.bronze_contract_gate import validate_bronze_schema_contract; r = validate_bronze_schema_contract(); print(f"Bronze contract gate PASSED ({r.checked_tables} tables, {r.checked_columns} columns).")'

seed-ci: ## Load deterministic CI-scale SIS dataset (~1,000 students, seed=42)
	$(VENV_BIN)/python 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale ci --seed 42

seed-full: ## Load full-scale university dataset (~18k Fall headcount / 100k persons / 2M regs)
	$(VENV_BIN)/python 01-oltp-olap-and-dba/scripts/load_synthetic_sis.py --scale full --seed 42

dbt-build: ## Install dbt packages, run unified dbt Core build, and generate catalog.json
	cd 02-elt-and-orchestration/university_analytics && DUCKDB_PATH="$(abspath $(or $(DUCKDB_PATH),data/university_lakehouse.duckdb))" ../../$(VENV_BIN)/dbt deps && DUCKDB_PATH="$(abspath $(or $(DUCKDB_PATH),data/university_lakehouse.duckdb))" ../../$(VENV_BIN)/dbt build && DUCKDB_PATH="$(abspath $(or $(DUCKDB_PATH),data/university_lakehouse.duckdb))" ../../$(VENV_BIN)/dbt docs generate --no-compile

reconcile: ## Run dbt-audit-helper parallel-run shadow reconciliation across Gold marts
	cd 02-elt-and-orchestration/university_analytics && DUCKDB_PATH="$(abspath $(or $(DUCKDB_PATH),data/university_lakehouse.duckdb))" ../../$(VENV_BIN)/dbt deps && DUCKDB_PATH="$(abspath $(or $(DUCKDB_PATH),data/university_lakehouse.duckdb))" ../../$(VENV_BIN)/dbt run-operation compare_all_shadow_marts

lint: ## Lint Python (ruff + pyright) and SQL (sqlfluff)
	$(VENV_BIN)/ruff check .
	$(VENV_BIN)/pyright
	$(VENV_BIN)/sqlfluff lint 02-elt-and-orchestration/university_analytics/models
	$(VENV_BIN)/sqlfluff lint --templater jinja 02-elt-and-orchestration/university_analytics/models/adapters

test: ## Run RLS isolation and State SLDS edit-check tests
	$(VENV_BIN)/pytest

smoke-test: ## Health-check live local consoles (:8088, :8502, :8089, :3080, :3000, :8585, :9000) & EduAI RLS
	@for url in \
		"http://127.0.0.1:9000/minio/health/live" \
		"http://127.0.0.1:8085/health" \
		"https://127.0.0.1:8978/healthz" \
		"http://127.0.0.1:3000/" \
		"http://127.0.0.1:8585/" \
		"http://127.0.0.1:8088/health" \
		"http://127.0.0.1:8089/api/method/ping" \
		"http://127.0.0.1:3080/" \
		"http://127.0.0.1:8502/api/history"; do \
		code=$$(curl -sk -o /dev/null -w "%{http_code}" "$$url" || echo "000"); \
		printf "  %-48s -> HTTP %s\n" "$$url" "$$code"; \
		test "$$code" = "200" -o "$$code" = "302"; \
	done
	@$(VENV_BIN)/python -c 'import urllib.request, json; req = urllib.request.Request("http://127.0.0.1:8502/api/history", headers={"X-Eduoss-Role": "dean_eng_user"}); data = json.loads(urllib.request.urlopen(req, timeout=5).read()); assert isinstance(data.get("starters"), list); print("  EduAI role-scoped /api/history check            -> OK")'

STAGE ?= baseline
live-e2e: ## Run live E2E stage verification & artifact injection (STAGE=baseline|m0.2.1..m0.2.5|m0.3.0)
	$(VENV_BIN)/python scripts/verify_stage_e2e.py --stage $(STAGE)

vscode-setup: ## Pre-install VS Code extensions (dbt, SQLFluff, Ruff, Python) and local ~/.pgpass
	$(VENV_BIN)/python scripts/setup_vscode_workbench.py

pdf: ## Render edu-oss-playbook.pdf from docs/edu-oss-playbook.html via headless Edge
	"$(EDGE_BIN)" --headless --disable-gpu --no-pdf-header-footer \
		--print-to-pdf="$(CURDIR)/edu-oss-playbook.pdf" \
		"file://$(CURDIR)/docs/edu-oss-playbook.html"

clean: ## Remove local Python, dbt, and test caches
	rm -rf .pytest_cache .ruff_cache .mypy_cache \
		02-elt-and-orchestration/university_analytics/target \
		02-elt-and-orchestration/university_analytics/logs
