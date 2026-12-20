# Third-Party Open-Source Software Notices

`edu-oss` is licensed under the **Apache License, Version 2.0** (see [`LICENSE`](./LICENSE) and [`NOTICE`](./NOTICE)).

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
| `psycopg2-binary` | psycopg | **LGPL-3.0-or-later** (with OpenSSL exception) |
| `faker`, `markdown-it-py` | Community | MIT |
| `python-dotenv`, `jupyterlab`, `ipykernel` | Community / Project Jupyter | BSD-3-Clause |
| `libgomp1`, `libpq5`, `curl` | Debian OS packages | GPL-3.0-with-GCC-exception / PostgreSQL / curl (MIT-like) |

### `eduoss-superset` (`deploy/superset.Dockerfile`)
*Institutional BI & Dashboards*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `apache/superset:4.1.1` | Apache Software Foundation | Apache-2.0 |
| `duckdb`, `duckdb-engine` | DuckDB / Mause | MIT |
| `psycopg2-binary` | psycopg | **LGPL-3.0-or-later** (with OpenSSL exception) |
| `pillow` | Python Imaging Library / Pillow | HPND |

### `eduoss-mlflow` (`deploy/mlflow.Dockerfile`)
*Optional ML Experiment Tracking & Model Registry (`--profile ml`)*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `python:3.12-slim` + `uv` | Debian / PSF / Astral | PSF-2.0 / Apache-2.0 OR MIT |
| `mlflow` | LF AI & Data / MLflow | Apache-2.0 |
| `pyarrow`, `boto3` | Apache Arrow / AWS | Apache-2.0 |
| `psycopg2-binary` | psycopg | **LGPL-3.0-or-later** (with OpenSSL exception) |
| `gunicorn` | Benoît Chesneau | MIT |

### `eduoss-vscodium` (`deploy/vscodium.Dockerfile`)
*Browser-Accessible Analytics, dbt & ML Workbench (`--profile ide`)*

| Component | Upstream Project | License (SPDX) |
| :--- | :--- | :--- |
| `vscodium-reh-web` (`1.143.17232`) | VSCodium (`github.com/VSCodium/vscodium`) | MIT |
| `samuelcolvin.jinjahtml` | Open-VSX | MIT |
| `sqlfluff.vscode-sqlfluff`, `sqlfluff` | SQLFluff | MIT |
| `charliermarsh.ruff`, `ruff` | Astral | MIT |
| `ms-python.python` | Microsoft (Open-VSX release) | MIT |
| `ms-toolsai.jupyter` | Microsoft (Open-VSX release) | MIT |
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

These images are pulled directly from their upstream registries during `make demo-up` / `make prod-up` and are **not** modified or republished by `edu-oss`:

| Compose Service(s) | Upstream Image | License (SPDX) |
| :--- | :--- | :--- |
| `sis-postgres`, `superset-db`, `om-postgres`, `mlflow-db` | `postgres:16-alpine` | PostgreSQL |
| `sis-pgbouncer` | `edoburu/pgbouncer` | ISC |
| `minio` | `cgr.dev/chainguard/minio` | Apache-2.0 |
| `openmetadata-server`, `openmetadata-migrate`, `openmetadata-mysql` | `docker.io/openmetadata/server:1.5.10`, `openmetadata/db:1.5.10` | Apache-2.0 |
| `openmetadata-elasticsearch` | `docker.io/opensearchproject/opensearch:2.15.0` | Apache-2.0 |
| `superset-redis`, `om-redis`, `frappe-redis-*` | `redis:7-alpine` | BSD-3-Clause / RSALv2 / SSPLv1 (upstream Redis 7) |
| `frappe-mariadb` | `mariadb:11.8` | **GPL-2.0-only** |
| `frappe-*` | `ghcr.io/frappe/helpdesk` | **AGPL-3.0-only** (Frappe Framework GPL-3.0) |
| `dex` | `ghcr.io/dexidp/dex` | Apache-2.0 |
| `oauth2-proxy` | `quay.io/oauth2-proxy/oauth2-proxy:v7.8.1` | MIT |
| `caddy` | `caddy:2.9.1-alpine` | Apache-2.0 |
| `ollama` | `ollama/ollama:0.6.8` | MIT |
| `volume-backup` | `offen/docker-volume-backup` | MPL-2.0 |
| `whodb` | `clidey/whodb` | Apache-2.0 |

---

## 3. Copyleft, Base OS Source Availability & SBOMs

1. **LGPL Components (`psycopg2-binary`):** `psycopg2` is dynamically imported as a Python module under the GNU Lesser General Public License v3.0 (LGPL-3.0) with the OpenSSL linking exception. Upstream source is published at <https://github.com/psycopg/psycopg2>.
2. **GPL / AGPL Upstream Services (`mariadb`, `frappe/helpdesk`):** `edu-oss` does not fork, compile, or republish `mariadb` or `frappe/helpdesk`; `deploy/docker-compose.prod.yml` references their official upstream digests/tags directly over network APIs. Upstream sources are hosted at <https://github.com/MariaDB/server> and <https://github.com/frappe/helpdesk>.
3. **Debian & Alpine Base Packages:** Custom images built atop `python:3.12-slim` (Debian) and `nginxinc/nginx-unprivileged:1.27-alpine` (Alpine) contain standard OS shared libraries (`glibc`, `libgomp1`, `libpq5`, `openssl`, `musl`, `busybox`). Corresponding Debian source packages are available via `https://deb.debian.org/debian` (and `snapshot.debian.org`), and Alpine source APKs via `https://gitlab.alpinelinux.org/alpine/aports`.
4. **Software Bills of Materials (SBOMs):** Every multi-arch GHCR release image published by [`.github/workflows/ghcr_images.yml`](./.github/workflows/ghcr_images.yml) embeds OCI SPDX SBOM and SLSA provenance attestations (`sbom: true`, `provenance: true`) and uploads downloadable `sbom-*.spdx.json` workflow artifacts.
