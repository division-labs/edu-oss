# Third-Party Open-Source Software Notices

`edu-oss` is licensed under the Apache License, Version 2.0 (see [`LICENSE`](./LICENSE) and [`NOTICE`](./NOTICE)).

This repository and its container images package and orchestrate third-party open-source components. Each component remains subject to its own upstream license. Full license texts and source-availability information are detailed below and bundled inside every custom `eduoss-*` container image under `/usr/share/licenses/edu-oss/`.

---

## 1. Custom `edu-oss` Container Images (`ghcr.io/division-labs/eduoss-*`)

### `eduoss-app` (`deploy/Dockerfile`)
*Orchestration, ELT, Governance Sync, ML Training, and EduAI Portal/Assistant*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| Python 3.12 Slim Base | Debian GNU/Linux & Python Software Foundation | PSF-2.0 / Debian Free Software Guidelines (GPL/LGPL/MIT/BSD) |
| `uv` | Astral (`ghcr.io/astral-sh/uv`) | Apache-2.0 OR MIT |
| `dagster`, `dagster-dbt`, `dagster-webserver` | Dagster Labs | Apache-2.0 |
| `dbt-core`, `dbt-duckdb` | dbt Labs / duckdb-dbt | Apache-2.0 |
| `dlt` | dltHub | Apache-2.0 |
| `duckdb` | DuckDB Foundation | MIT |
| `pyarrow` | Apache Arrow | Apache-2.0 |
| `xgboost` | XGBoost / DMLC | Apache-2.0 |
| `shap` | SHAP Contributors | MIT |
| `scikit-learn`, `pandas`, `numpy` | Scientific Python Ecosystem | BSD-3-Clause |
| `mlflow` | LF AI & Data / MLflow | Apache-2.0 |
| `boto3`, `minio` | AWS / MinIO | Apache-2.0 |
| `psycopg2-binary` | psycopg | LGPL-3.0-or-later (with OpenSSL exception) |
| `certifi`, `pathspec`, `fqdn`, `tqdm` | Python Packaging / Community | MPL-2.0 (or MPL-2.0 / MIT dual) |
| `oracledb`, `pymssql`, `paramiko` *(optional `[campus]` extra)* | Oracle / pymssql / Paramiko | UPL-1.0 OR Apache-2.0 (`oracledb`) / LGPL-2.1 (`pymssql`, `paramiko`) |
| `faker`, `markdown-it-py`, `mermaid` | Community / Mermaid.js | MIT |
| `python-dotenv`, `jupyterlab`, `ipykernel` | Community / Project Jupyter | BSD-3-Clause |
| `fonts-inter` | Rasmus Andersson (Debian) | OFL-1.1 |
| `libgomp1`, `libpq5`, `curl` | Debian OS packages | GPL-3.0-with-GCC-exception / PostgreSQL / curl (MIT-like) |

### `eduoss-bootstrap` (`deploy/bootstrap.Dockerfile`)
*Ephemeral Control-Plane Provisioner & Console Blueprint Seeder (`restart: "no"`)*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `python:3.12-slim` + `[phase1]` (`duckdb`, `psycopg2-binary`, `minio`, `faker`, `pyarrow`, `cryptography`) | See `eduoss-app` above | Same as `eduoss-app` |
| `requests`, `PyYAML`, `python-dotenv`, `markdown-it-py` | PSF / PyYAML / Python-Dotenv / ExecutableBooks | Apache-2.0 / MIT / BSD-3-Clause |

### `eduoss-superset` (`deploy/superset.Dockerfile`)
*Institutional BI & Dashboards*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `apache/superset:4.1.1` | Apache Software Foundation | Apache-2.0 |
| `duckdb`, `duckdb-engine` | DuckDB / Mause | MIT |
| `psycopg2-binary` | psycopg | LGPL-3.0-or-later (with OpenSSL exception) |
| `pillow` | Python Imaging Library / Pillow | HPND |

### `eduoss-mlflow` (`deploy/mlflow.Dockerfile`)
*Optional ML Experiment Tracking & Model Registry (`--profile ml`)*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `python:3.12-slim` + `uv` | Debian / PSF / Astral | PSF-2.0 / Apache-2.0 OR MIT |
| `mlflow` | LF AI & Data / MLflow | Apache-2.0 |
| `pyarrow`, `boto3` | Apache Arrow / AWS | Apache-2.0 |
| `psycopg2-binary` | psycopg | LGPL-3.0-or-later (with OpenSSL exception) |
| `gunicorn` | Benoît Chesneau | MIT |

### `eduoss-vscodium` (`deploy/vscodium.Dockerfile`)
*Browser-Accessible Analytics, dbt & ML Workbench (`--profile ide`)*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `vscodium-reh-web` (`1.143.17232`) | VSCodium (`github.com/VSCodium/vscodium`) | MIT |
| `samuelcolvin.jinjahtml` | Open-VSX | MIT |
| `sqlfluff.vscode-sqlfluff`, `sqlfluff` | SQLFluff | MIT |
| `charliermarsh.ruff`, `ruff` | Astral | MIT |
| `redhat.vscode-yaml` | Red Hat (Open-VSX) | MIT |
| `dvirtz.parquet-viewer` | Open-VSX | MIT |
| `ms-python.python` | Microsoft (Open-VSX release) | MIT |
| `ms-toolsai.jupyter` | Microsoft (Open-VSX release) | MIT |
| `fonts-inter` | Rasmus Andersson (Debian) | OFL-1.1 |
| `python:3.12-slim` + `[phase1,phase2,phase5,phase6,ml]` | See `eduoss-app` above | Same as `eduoss-app` |

> **Modification Notice (`eduoss-vscodium`):** At container build time, [`deploy/vscodium/patch_webview.py`](./deploy/vscodium/patch_webview.py) modifies the stock VSCodium `reh-web` static assets (`product.json`, `server-main.js`, `workbench.js`, `vs/workbench/contrib/webview/browser/pre/index.html`) to serve notebook and Markdown preview webviews from the same HTTPS reverse-proxy origin (`/ide/`), add a `/remote-fs/` path handler for relative ES module imports, and recompute the inline CSP `sha256` hash.

### `eduoss-cookbook` (`deploy/cookbook.Dockerfile`)
*Static Data Cookbook Documentation Site*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `nginxinc/nginx-unprivileged:1.27-alpine` | NGINX / Alpine Linux | BSD-2-Clause (NGINX) / Alpine OS licenses |
| `zensical` | Zensical | MIT |
| `pyyaml`, `python-dotenv` | Community | MIT / BSD-3-Clause |

### `eduoss-tabularis` (`deploy/tabularis.Dockerfile`)
*Database Administration & Analyst SQL Workbench (`--profile admin`)*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `ghcr.io/tabularisdb/tabularis` | TabularisDB | MIT / Apache-2.0 |
| `tabularis-postgresql-plugin` (`v1.0.0-rc.17`) | TabularisDB | MIT / Apache-2.0 |
| `tabularis-duckdb-plugin` (`v0.4.0`) | TabularisDB | MIT / Apache-2.0 |
| `unzip` | Info-ZIP (Debian) | Info-ZIP |

---

## 2. Upstream Runtime Images Referenced by `deploy/docker-compose.prod.yml`

These images are pulled directly from their upstream registries during `make demo-up` / `make prod-up` and are not modified or republished by `edu-oss`:

| Compose Service(s) | Upstream Image | License (SPDX) |
| :--- | :--- | :--- |
| `sis-postgres`, `superset-db`, `om-postgres`, `mlflow-db` | `postgres:16-alpine` | PostgreSQL |
| `sis-pgbouncer` | `edoburu/pgbouncer` | ISC |
| `minio` | `cgr.dev/chainguard/minio` (and `minio/minio` in Helm) | AGPL-3.0-only (MinIO Server; Python SDK is Apache-2.0) |
| `openmetadata-server`, `openmetadata-migrate`, `openmetadata-mysql` | `docker.io/openmetadata/server:1.5.10`, `openmetadata/db:1.5.10` | Apache-2.0 |
| `openmetadata-elasticsearch` | `docker.io/opensearchproject/opensearch:2.15.0` | Apache-2.0 |
| `superset-redis`, `om-redis`, `frappe-redis-queue` | `redis:7-alpine` | BSD-3-Clause / RSALv2 / SSPLv1 (upstream Redis 7; `valkey/valkey:8-alpine` BSD-3-Clause is a drop-in OSI alternative) |
| `frappe-redis-cache` | `redis:8-alpine` (with RediSearch module) | AGPL-3.0-or-later / RSALv2 / SSPLv1 (upstream Redis 8) |
| `frappe-mariadb` | `mariadb:11.8` | GPL-2.0-only |
| `frappe-*` | `ghcr.io/frappe/helpdesk` | AGPL-3.0-only (Frappe Framework GPL-3.0) |
| `dex` | `ghcr.io/dexidp/dex` | Apache-2.0 |
| `keycloak` *(optional `--profile keycloak`)* | `quay.io/keycloak/keycloak:26.8` | Apache-2.0 |
| `oauth2-proxy` | `quay.io/oauth2-proxy/oauth2-proxy:v7.15.6` | MIT |
| `caddy` | `caddy:2.9.1-alpine` | Apache-2.0 |
| `mailpit` *(optional `--profile mail-demo`)* | `axllent/mailpit:v1.35.1` | MIT |
| `docker-socket-proxy` | `tecnativa/docker-socket-proxy:lts` | Apache-2.0 |
| `ollama` | `ollama/ollama:0.40.25` | MIT |
| `volume-backup` | `offen/docker-volume-backup` | MPL-2.0 |

---

## 3. Copyleft, Model Weights, Institutional ERP Contracts & SBOMs

1. **LGPL / MPL Python Components (`psycopg2-binary`, `pymssql`, `paramiko`, `certifi`, `pathspec`, `fqdn`, `tqdm`):** Dynamically imported as Python modules under LGPL-3.0 (with OpenSSL exception), LGPL-2.1, or MPL-2.0 without static linking or modification. Upstream sources are hosted at <https://github.com/psycopg/psycopg2>, <https://github.com/pymssql/pymssql>, and <https://github.com/paramiko/paramiko>.
2. **GPL / AGPL Upstream Services (`mariadb`, `frappe/helpdesk`, `minio`):** `edu-oss` does not fork, compile, or republish `mariadb`, `frappe/helpdesk`, or `minio`; `deploy/docker-compose.prod.yml` references their official upstream digests/tags directly over network APIs. Upstream sources are hosted at <https://github.com/MariaDB/server>, <https://github.com/frappe/helpdesk>, and <https://github.com/minio/minio>.
3. **Local LLM Weights (`gemma4` Default via Ollama):** `edu-oss` does not bundle or redistribute AI model weights. Campuses pull models directly via Ollama (`EDUAI_MODEL`). Google Gemma weights are governed by the Gemma Terms of Use (permits academic and commercial campus use with acceptable-use restrictions); campuses requiring strictly OSI-licensed weights can substitute Apache-2.0 models via `EDUAI_MODEL` without code changes.
4. **Institutional ERP Database Licensing (`sql_sis.py` vs. `ethos.py`):** While `dlt` (Apache-2.0), `oracledb` (UPL-1.0 / Apache-2.0), `pymssql` (LGPL-2.1), and `psycopg2` (LGPL-3.0) carry no open-source restriction on higher-ed analytics use, campuses connecting [`02-elt-and-orchestration/ingestion/connectors/sql_sis.py`](./02-elt-and-orchestration/ingestion/connectors/sql_sis.py) directly to vendor databases (such as Ellucian Banner on Oracle) should confirm direct SQL read eligibility under their institutional ERP/database license agreement (e.g., Oracle Restricted-Use vs. Full-Use) or use [`ethos.py`](./02-elt-and-orchestration/ingestion/connectors/ethos.py) REST APIs instead.
5. **Debian & Alpine Base Packages:** Custom images built atop `python:3.12-slim` (Debian) and `nginxinc/nginx-unprivileged:1.27-alpine` (Alpine) contain standard OS shared libraries (`glibc`, `libgomp1`, `libpq5`, `openssl`, `musl`, `busybox`). Corresponding Debian source packages are available via `https://deb.debian.org/debian` (and `snapshot.debian.org`), and Alpine source APKs via `https://gitlab.alpinelinux.org/alpine/aports`.
6. **Software Bills of Materials (SBOMs):** Every multi-arch GHCR release image published by [`.github/workflows/ghcr_images.yml`](./.github/workflows/ghcr_images.yml) embeds OCI SPDX SBOM and SLSA provenance attestations (`sbom: true`, `provenance: true`) and uploads downloadable `sbom-*.spdx.json` workflow artifacts.
