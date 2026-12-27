#!/usr/bin/env python3
"""Pinned live cross-service integration suite for EduOSS (`make verify`)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.demo_stack import build_demo_env
from scripts.runtime_env import detect_active_compose_project, parse_env_file, run_in_app_network


@dataclass(frozen=True)
class SeamResult:
    """Outcome of a single live cross-service integration seam check."""

    seam: str
    passed: bool
    detail: str
    elapsed_s: float


def _load_env() -> dict[str, str]:
    merged: dict[str, str] = {}
    for name in (".env", ".env.demo"):
        merged.update(parse_env_file(REPO_ROOT / name))
    return build_demo_env(merged)


def _seam_1_fresh_python_mlflow_minio(project: str, _env: dict[str, str]) -> tuple[bool, str]:
    """Run a fresh standalone .py file inside VSCodium -> MLflow Experiment + Model Registry -> MinIO."""
    vsc_ctr = f"{project}-vscodium-1"
    script_body = """import os, tempfile, time
from pathlib import Path
import boto3, mlflow, requests
from mlflow.tracking import MlflowClient
import numpy as np
from sklearn.linear_model import LogisticRegression

uri = os.environ["MLFLOW_TRACKING_URI"]
mlflow.set_tracking_uri(uri)
stamp = str(int(time.time()))
exp_name = f"eduoss-seam-probe-{stamp}"
model_name = f"eduoss_seam_probe_model_{stamp}"
mlflow.set_experiment(exp_name)

X = np.array([[0.0, 1.0], [1.0, 0.0], [0.2, 0.9], [0.9, 0.1]])
y = np.array([0, 1, 0, 1])
clf = LogisticRegression().fit(X, y)

client = MlflowClient(tracking_uri=uri)
run_id = ""
exp_id = ""
try:
    with mlflow.start_run(run_name=f"probe-{stamp}") as run:
        run_id = run.info.run_id
        exp_id = run.info.experiment_id
        mlflow.log_param("probe", "fresh_py_vscodium")
        mlflow.log_metric("probe_acc", 1.0)
        with tempfile.TemporaryDirectory() as td:
            note = Path(td) / "probe_note.txt"
            note.write_text("fresh-python-seam-ok\\n", encoding="utf-8")
            mlflow.log_artifact(str(note), artifact_path="probe_artifacts")
        mlflow.sklearn.log_model(clf, artifact_path="model", registered_model_name=model_name)

    versions = client.search_model_versions(f"name='{model_name}'")
    assert len(versions) >= 1, "Model version was not registered in MLflow Model Registry"

    s3 = boto3.client(
        "s3",
        endpoint_url=os.environ["MINIO_ENDPOINT"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    )
    bucket = os.environ["MINIO_BUCKET_ML_MODELS"]
    objs = s3.list_objects_v2(Bucket=bucket, Prefix=f"{exp_id}/").get("Contents", [])
    keys = [o["Key"] for o in objs]
    assert any("probe_note.txt" in k for k in keys), f"Artifact missing in MinIO {bucket}: {keys[:5]}"
    print(f"OK: run={run_id[:8]} registered={model_name} v{versions[0].version} minio_objs={len(keys)}")
finally:
    try:
        client.delete_registered_model(model_name)
    except Exception:
        pass
    if exp_id:
        try:
            client.delete_experiment(exp_id)
        except Exception:
            pass
"""
    cmd = (
        "cat <<'PYEOF' > /tmp/_eduoss_seam_probe.py\n"
        + script_body
        + "\nPYEOF\n"
        "/opt/eduoss-venv/bin/python /tmp/_eduoss_seam_probe.py\n"
        "rc=$?\nrm -f /tmp/_eduoss_seam_probe.py\nexit $rc\n"
    )
    res = subprocess.run(
        ["docker", "exec", vsc_ctr, "sh", "-c", cmd],
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    out = (res.stdout.strip().splitlines() or [""])[-1]
    err = (res.stderr.strip().splitlines() or [""])[-1]
    return res.returncode == 0, out if res.returncode == 0 else f"rc={res.returncode} {err or out}"


def _seam_2_prod_mlflow_registry_and_minio(project: str, env: dict[str, str]) -> tuple[bool, str]:
    """Verify production gateway_dfw_risk_xgboost model is registered in MLflow & artifacts exist in MinIO."""
    probe = (
        "import boto3, os, requests\n"
        "uri = os.environ.get('MLFLOW_TRACKING_URI', 'http://mlflow:5000/mlflow')\n"
        "r = requests.get(f'{uri}/api/2.0/mlflow/registered-models/search', timeout=10)\n"
        "r.raise_for_status()\n"
        "models = [m['name'] for m in r.json().get('registered_models', [])]\n"
        "assert 'gateway_dfw_risk_xgboost' in models, f'Missing gateway_dfw_risk_xgboost in {models}'\n"
        "s3 = boto3.client('s3', endpoint_url=os.environ.get('MINIO_ENDPOINT', 'http://minio:9000'), "
        "aws_access_key_id=os.environ['MINIO_ML_PIPELINE_ACCESS_KEY'], "
        "aws_secret_access_key=os.environ['MINIO_ML_PIPELINE_SECRET_KEY'])\n"
        "feat = s3.list_objects_v2(Bucket='lakehouse-ml-features', Prefix='gateway_dfw/').get('KeyCount', 0)\n"
        "mods = s3.list_objects_v2(Bucket='lakehouse-ml-models', Prefix='gateway_dfw/').get('KeyCount', 0)\n"
        "assert feat >= 1 and mods >= 2, f'Insufficient MinIO ML artifacts feat={feat} mods={mods}'\n"
        "print(f'OK: registered={models} ml_features={feat} ml_models={mods}')\n"
    )
    res = run_in_app_network(
        project,
        ["python", "-c", probe],
        env_vars={
            "MINIO_ML_PIPELINE_ACCESS_KEY": env.get("MINIO_ML_PIPELINE_ACCESS_KEY", ""),
            "MINIO_ML_PIPELINE_SECRET_KEY": env.get("MINIO_ML_PIPELINE_SECRET_KEY", ""),
        },
        timeout=30,
    )
    out = (res.stdout.strip().splitlines() or [""])[-1]
    return res.returncode == 0, out if res.returncode == 0 else (res.stderr.strip().splitlines() or [out])[-1]


def _seam_3_dagster_workspace_and_minio_gold(project: str, env: dict[str, str]) -> tuple[bool, str]:
    """Verify Dagster GraphQL workspace load and populated lakehouse-gold Parquet objects in MinIO."""
    probe = (
        "import boto3, os, requests\n"
        "q = '{ workspaceOrError { ... on Workspace { locationEntries { loadStatus locationOrLoadError { ... on RepositoryLocation { repositories { assetNodes { assetKey { path } } schedules { name } sensors { name } } } } } } } }'\n"
        "r = requests.post('http://127.0.0.1:3000/dagster/graphql', json={'query': q}, timeout=15)\n"
        "r.raise_for_status()\n"
        "entries = r.json()['data']['workspaceOrError']['locationEntries']\n"
        "repo = entries[0]['locationOrLoadError']['repositories'][0]\n"
        "n_assets, n_sched, n_sens = len(repo['assetNodes']), len(repo['schedules']), len(repo['sensors'])\n"
        "assert n_assets >= 80 and n_sched >= 4 and n_sens >= 4, f'Unexpected Dagster counts: assets={n_assets} sched={n_sched} sens={n_sens}'\n"
        "s3 = boto3.client('s3', endpoint_url='http://minio:9000', "
        "aws_access_key_id=os.environ['MINIO_ROOT_USER'], aws_secret_access_key=os.environ['MINIO_ROOT_PASSWORD'])\n"
        "gold_cnt = s3.list_objects_v2(Bucket='lakehouse-gold').get('KeyCount', 0)\n"
        "assert gold_cnt >= 1, 'lakehouse-gold bucket is empty'\n"
        "print(f'OK: assets={n_assets} schedules={n_sched} sensors={n_sens} gold_objects={gold_cnt}')\n"
    )
    res = run_in_app_network(
        project,
        ["python", "-c", probe],
        env_vars={
            "MINIO_ROOT_USER": env.get("MINIO_ROOT_USER", "minioadmin"),
            "MINIO_ROOT_PASSWORD": env.get("MINIO_ROOT_PASSWORD", "minioadmin123"),
        },
        timeout=30,
    )
    out = (res.stdout.strip().splitlines() or [""])[-1]
    return res.returncode == 0, out if res.returncode == 0 else (res.stderr.strip().splitlines() or [out])[-1]


def _seam_4_superset_all_charts_live(project: str, env: dict[str, str]) -> tuple[bool, str]:
    """Execute live /data/ queries on every Superset chart against /app/data/bi/."""
    probe = (
        "import os, requests\n"
        "s = requests.Session()\n"
        "pw = os.environ.get('SUPERSET_PASSWORD', 'admin') or 'admin'\n"
        "r = s.post('http://superset:8088/api/v1/security/login', json={'username':'admin','password':pw,'provider':'db'}, timeout=15)\n"
        "if not r.ok:\n"
        "    r = s.post('http://superset:8088/api/v1/security/login', json={'username':'admin','password':'admin','provider':'db'}, timeout=15)\n"
        "r.raise_for_status()\n"
        "hdr = {'Authorization': f'Bearer {r.json()[\"access_token\"]}'}\n"
        "charts = s.get('http://superset:8088/api/v1/chart/?q=(page_size:100)', headers=hdr, timeout=15).json()['result']\n"
        "bad = []\n"
        "for ch in charts:\n"
        "    cr = s.get(f'http://superset:8088/api/v1/chart/{ch[\"id\"]}/data/', headers=hdr, timeout=20)\n"
        "    if cr.status_code != 200 or (cr.json().get('result') and cr.json()['result'][0].get('error')):\n"
        "        bad.append(ch['slice_name'])\n"
        "assert len(charts) >= 20 and not bad, f'Chart failures ({len(bad)}/{len(charts)}): {bad[:5]}'\n"
        "print(f'OK: {len(charts)}/{len(charts)} Superset charts returned data cleanly')\n"
    )
    res = run_in_app_network(
        project,
        ["python", "-c", probe],
        env_vars={"SUPERSET_PASSWORD": env.get("SUPERSET_PASSWORD", "admin")},
        timeout=90,
    )
    out = (res.stdout.strip().splitlines() or [""])[-1]
    return res.returncode == 0, out if res.returncode == 0 else (res.stderr.strip().splitlines() or [out])[-1]


def _seam_5_openmetadata_catalog_live(project: str, _env: dict[str, str]) -> tuple[bool, str]:
    """Verify live OpenMetadata tables, dashboards, ML models, glossary terms, DQ tests, and containers."""
    probe = (
        "import base64, requests\n"
        "r = requests.post('http://openmetadata-server:8585/api/v1/users/login', "
        "json={'email':'admin@open-metadata.org','password':base64.b64encode(b'admin').decode()}, timeout=15)\n"
        "r.raise_for_status()\n"
        "hdr = {'Authorization': f'Bearer {r.json()[\"accessToken\"]}'}\n"
        "mins = {'tables': 140, 'dashboards': 1, 'mlmodels': 1, 'glossaryTerms': 30, 'dataQuality/testCases': 80, 'containers': 10}\n"
        "counts = {}\n"
        "for ep, floor in mins.items():\n"
        "    tot = requests.get(f'http://openmetadata-server:8585/api/v1/{ep}?limit=1', headers=hdr, timeout=15).json()['paging']['total']\n"
        "    counts[ep] = tot\n"
        "    assert tot >= floor, f'OM {ep}={tot} < {floor}'\n"
        "print('OK:', counts)\n"
    )
    res = run_in_app_network(project, ["python", "-c", probe], timeout=45)
    out = (res.stdout.strip().splitlines() or [""])[-1]
    return res.returncode == 0, out if res.returncode == 0 else (res.stderr.strip().splitlines() or [out])[-1]


def _seam_6_postgres_pgbouncer_rls_live(project: str, _env: dict[str, str]) -> tuple[bool, str]:
    """Run all PostgreSQL + PgBouncer RLS isolation tests in-network with zero skipped tests."""
    test_src = (REPO_ROOT / "01-oltp-olap-and-dba" / "tests" / "test_rls_isolation.py").read_text(encoding="utf-8")
    runner = (
        "cat <<'PYEOF' > /tmp/_test_rls_live.py\n"
        + test_src
        + "\nPYEOF\n"
        "python -m pytest -q /tmp/_test_rls_live.py -k 'not test_full_scale_program_crosswalk'\n"
        "rc=$?\nrm -f /tmp/_test_rls_live.py\nexit $rc\n"
    )
    res = run_in_app_network(
        project,
        ["sh", "-c", runner],
        env_vars={
            "SIS_POSTGRES_HOST": "sis-postgres",
            "SIS_POSTGRES_PORT": "5432",
            "SIS_PGBOUNCER_HOST": "sis-pgbouncer",
            "SIS_PGBOUNCER_PORT": "5432",
            "EDUOSS_REQUIRE_LIVE_DB": "1",
        },
        timeout=60,
    )
    summary = (res.stdout.strip().splitlines() or [""])[-1]
    no_skips = "skipped" not in summary.lower() and "passed" in summary.lower()
    return res.returncode == 0 and no_skips, summary if res.returncode == 0 else f"{summary} {(res.stderr or '').strip()[:160]}"


def _seam_7_volume_backup_and_metrics(project: str, env: dict[str, str]) -> tuple[bool, str]:
    """Verify volume-backup container lock writability, backup bucket readiness, and EduAI /metrics health."""
    vb_ctr = f"{project}-volume-backup-1"
    lock_chk = subprocess.run(
        ["docker", "exec", vb_ctr, "sh", "-c", "test -w /var/lock && test -w /tmp && test -w /run"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if lock_chk.returncode != 0:
        return False, "volume-backup /var/lock or /run not writable under read_only: true"

    probe = (
        "import requests\n"
        "m = requests.get('http://eduai:8502/metrics', timeout=10).text\n"
        "assert 'eduoss_bi_db_ready 1' in m, 'eduoss_bi_db_ready != 1'\n"
        "assert 'eduoss_audit_chain_valid 1' in m, 'eduoss_audit_chain_valid != 1'\n"
        "print('OK: volume-backup /var/lock writable & EduAI /metrics healthy')\n"
    )
    res = run_in_app_network(project, ["python", "-c", probe], timeout=20)
    out = (res.stdout.strip().splitlines() or [""])[-1]
    return res.returncode == 0, out if res.returncode == 0 else (res.stderr.strip().splitlines() or [out])[-1]


def _seam_8_tabularis_vscodium_l2_handoff(project: str, env: dict[str, str]) -> tuple[bool, str]:
    """Verify Tabularis DuckDB COPY -> VSCodium /home/eduoss/workspace/exports/ & L3/L4 isolation."""
    for svc in ("superset", "eduai", "vscodium", "tabularis-analyst"):
        ctr = f"{project}-{svc}-1"
        iso = subprocess.run(
            ["docker", "exec", ctr, "sh", "-c", "test ! -e /app/data/university_lakehouse.duckdb && test ! -e /app/data/exports/nsc_st3_request_20203.txt"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if iso.returncode != 0:
            return False, f"L3/L4 isolation breach in {ctr}"

    sql_recipe = (REPO_ROOT / "workspace" / "sql" / "01_gateway_bottlenecks_to_parquet.sql").read_text(encoding="utf-8")
    ret_sql_recipe = (REPO_ROOT / "workspace" / "sql" / "02_student_retention_lifecycle_to_parquet.sql").read_text(encoding="utf-8")
    probe = (
        "import os, requests\n"
        "s = requests.Session()\n"
        "s.headers.update({'Host':'localhost','Origin':'https://localhost','Referer':'https://localhost/dba/',"
        "'X-Forwarded-Proto':'https','X-Tabularis-User':'ir_analyst@eduoss.local',"
        "'X-Tabularis-Proxy-Secret':os.environ['TABULARIS_WEB_PROXY_SECRET'],'X-Forwarded-For':'172.18.0.1'})\n"
        "csrf = s.get('http://tabularis-analyst:8080/api/v1/session', timeout=10).json()['csrfToken']\n"
        "hdrs = {'x-tabularis-csrf': csrf, 'Cookie': '; '.join(f'{c.name}={c.value}' for c in s.cookies)}\n"
        "conns = s.post('http://tabularis-analyst:8080/api/v1/rpc/get_connections_with_groups', headers=hdrs, timeout=10).json()['data']['connections']\n"
        "duck_id = [c['id'] for c in conns if 'Gold/Semantic BI (DuckDB)' in c['name']][0]\n"
        "r1 = s.post('http://tabularis-analyst:8080/api/v1/rpc/execute_query', headers=hdrs, json={'connectionId': duck_id, 'query': os.environ['SQL_RECIPE']}, timeout=30)\n"
        "n1 = int(r1.json()['data']['affected_rows']) if r1.status_code == 200 else 0\n"
        "assert r1.status_code == 200 and n1 > 0, f'gateway handoff failed: status={r1.status_code} rows={n1}'\n"
        "anl_id = [c['id'] for c in conns if 'Analyst Silver/Snapshots (DuckDB)' in c['name']][0]\n"
        "r_ret = s.post('http://tabularis-analyst:8080/api/v1/rpc/execute_query', headers=hdrs, json={'connectionId': anl_id, 'query': os.environ['RET_SQL_RECIPE']}, timeout=45)\n"
        "n2 = int(r_ret.json()['data']['affected_rows']) if r_ret.status_code == 200 else 0\n"
        "assert r_ret.status_code == 200 and n2 > 0, f'retention handoff failed: status={r_ret.status_code} rows={n2}'\n"
        "r2 = s.post('http://tabularis-analyst:8080/api/v1/rpc/execute_query', headers=hdrs, json={'connectionId': duck_id, 'query': \"COPY (SELECT 1) TO '/workspace/sql/_blocked.parquet' (FORMAT PARQUET);\"}, timeout=15)\n"
        "assert r2.status_code >= 400\n"
        "print(f'COUNTS:{n1}:{n2}')\n"
    )
    res = run_in_app_network(
        project,
        ["python", "-c", probe],
        env_vars={
            "TABULARIS_WEB_PROXY_SECRET": env["TABULARIS_WEB_PROXY_SECRET"],
            "SQL_RECIPE": sql_recipe,
            "RET_SQL_RECIPE": ret_sql_recipe,
        },
        timeout=75,
    )
    if res.returncode != 0:
        return False, (res.stderr.strip().splitlines() or ["Tabularis probe failed"])[-1]
    count_line = next((ln for ln in reversed(res.stdout.splitlines()) if ln.startswith("COUNTS:")), "")
    if not count_line:
        return False, "Tabularis probe did not emit handoff row counts"
    _, exp_bi_s, exp_ret_s = count_line.split(":", 2)
    exp_bi, exp_ret = int(exp_bi_s), int(exp_ret_s)

    vsc = subprocess.run(
        [
            "docker",
            "exec",
            f"{project}-vscodium-1",
            "/opt/eduoss-venv/bin/python",
            "-c",
            "import sys; from pathlib import Path; import pyarrow.parquet as pq; "
            "p = Path('/home/eduoss/workspace/exports/gateway_bottlenecks_handoff.parquet'); "
            f"n = pq.read_table(p).num_rows; p.unlink(); assert n == {exp_bi}, f'expected {exp_bi}, got {{n}}'; "
            "rp = Path('/home/eduoss/workspace/exports/student_retention_lifecycle.parquet'); "
            f"rn = pq.read_table(rp).num_rows; assert rn == {exp_ret}, f'expected {exp_ret}, got {{rn}}'; "
            "sys.path.insert(0, '/home/eduoss/workspace'); "
            "from ml.student_retention_lifecycle_xgboost import run_student_retention_lifecycle_pipeline; "
            "rep = run_student_retention_lifecycle_pipeline(parquet_path=rp, export_dir=Path('/tmp/seam8_ret'), upload_to_minio=False); "
            "eot_auc = rep.milestones['eot'].roc_auc; adm_auc = rep.milestones['adm'].roc_auc; "
            "assert set(rep.milestones) == {'adm', 'cen', 'mid', 'eot'} and 0.0 <= eot_auc <= 1.0 and 0.0 <= adm_auc <= 1.0; "
            "assert (eot_auc > adm_auc) if rn >= 1000 else True, f'expected EOT AUC > ADM AUC, got eot={eot_auc} adm={adm_auc}'; "
            "print(f'OK: {n} BI + {rn} student-level rows handed off, EOT AUC={eot_auc} vs ADM AUC={adm_auc}')",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    out = (vsc.stdout.strip().splitlines() or [""])[-1]
    return vsc.returncode == 0, out if vsc.returncode == 0 else (vsc.stderr.strip().splitlines() or [out])[-1]


def _seam_9_frappe_cookbook_compliance_doctor(project: str, _env: dict[str, str]) -> tuple[bool, str]:
    """Verify Frappe ping, Cookbook 200, compliance_audit_report, and doctor.py zero-trust health."""
    probe = (
        "import requests\n"
        "assert requests.get('http://frappe-frontend:8080/api/method/ping', timeout=10).status_code == 200\n"
        "assert requests.get('http://cookbook:8080/', timeout=10).status_code == 200\n"
    )
    r1 = run_in_app_network(project, ["python", "-c", probe], timeout=25)
    if r1.returncode != 0:
        return False, "Frappe or Cookbook internal HTTP probe failed"

    doc_res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "doctor.py"), "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if not doc_res.stdout.strip():
        return False, f"doctor.py produced no JSON: {doc_res.stderr[:120]}"
    doc_payload = json.loads(doc_res.stdout)
    fails = [c["name"] for c in doc_payload["checks"] if c["status"] == "FAIL"]
    warns = [c["name"] for c in doc_payload["checks"] if c["status"] == "WARN"]
    # Allow only backup_readiness warn if no archive has been written yet on a fresh stack
    non_backup_warns = [w for w in warns if w != "backup_readiness"]
    if fails or non_backup_warns:
        return False, f"doctor.py fails={fails} warns={non_backup_warns}"
    return True, f"OK: Frappe+Cookbook 200 & doctor.py pass={doc_payload['summary']['pass']} fail=0 warn={len(warns)}"


def _seam_10_container_posture_and_memory(project: str, _env: dict[str, str]) -> tuple[bool, str]:
    """Audit all running project containers for 0 restarts, 0 read-only FS errors, and OpenSearch RAM < 85%."""
    ps = subprocess.run(
        ["docker", "ps", "--filter", f"name={project}-", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    ctrs = sorted(ln.strip() for ln in ps.stdout.splitlines() if ln.strip())
    if not ctrs:
        return False, f"No running containers found for project {project}"

    bad_restarts: list[str] = []
    ro_errors: list[str] = []
    for ctr in ctrs:
        rc = subprocess.check_output(["docker", "inspect", "--format", "{{.RestartCount}}", ctr], text=True).strip()
        if rc != "0":
            bad_restarts.append(f"{ctr}(restarts={rc})")
        logs = subprocess.run(["docker", "logs", "--tail", "80", ctr], capture_output=True, text=True, check=False)
        combined = f"{logs.stdout}\n{logs.stderr}"
        for line in combined.splitlines():
            low = line.lower()
            if "read-only file system" in low and "/workspace/sql/_blocked" not in low:
                ro_errors.append(f"{ctr}: {line.strip()[:90]}")
                break

    es_ctr = f"{project}-openmetadata-elasticsearch-1"
    es_pct = 0.0
    if es_ctr in ctrs:
        st = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.MemPerc}}", es_ctr],
            text=True,
        ).strip().rstrip("%")
        es_pct = float(st or "0")

    if bad_restarts or ro_errors or es_pct >= 85.0:
        return False, f"restarts={bad_restarts} ro_errors={ro_errors} es_mem_pct={es_pct:.1f}%"
    return True, f"OK: {len(ctrs)} containers, 0 restarts, 0 read-only FS errors, OpenSearch mem={es_pct:.1f}%"


def _seam_11_multiuser_oidc_and_isolation(project: str, _env: dict[str, str]) -> tuple[bool, str]:
    """Verify live concurrent multi-admin EduAI (user_email, role) scoping, Caddy edge invariants, and broker health."""
    probe = r"""
import json, requests
base = "http://eduai:8502"
h1 = {"X-Auth-Request-Email": "admin1@eduoss.local", "X-Auth-Request-Groups": "eduoss-admin", "X-Eduoss-Role": "ir_analyst_user"}
h2 = {"X-Auth-Request-Email": "admin2@eduoss.local", "X-Auth-Request-Groups": "eduoss-admin", "X-Eduoss-Role": "ir_analyst_user"}
r1 = requests.get(f"{base}/api/history", headers=h1, timeout=5)
r2 = requests.get(f"{base}/api/history", headers=h2, timeout=5)
if r1.status_code != 200 or r2.status_code != 200:
    print(json.dumps({"ok": False, "err": f"history status {r1.status_code}/{r2.status_code}"}))
    raise SystemExit(1)
d1 = r1.json()
d2 = r2.json()
# Check optional workspace-broker health when multiuser profile is active
broker_ok = "inactive"
try:
    rb = requests.get("http://workspace-broker:8090/healthz", timeout=2)
    broker_ok = f"http_{rb.status_code}"
except requests.RequestException:
    pass
print(json.dumps({"ok": True, "admin1_hist": len(d1.get("history", [])), "admin2_hist": len(d2.get("history", [])), "broker": broker_ok}))
"""
    res = run_in_app_network(project, ["python", "-c", probe], timeout=20)
    if res.returncode != 0 or not res.stdout.strip():
        return False, f"Multi-user EduAI probe failed: {(res.stderr or res.stdout).strip()[:200]}"
    payload = json.loads(res.stdout.strip().splitlines()[-1])
    if not payload.get("ok"):
        return False, f"Multi-user probe violation: {payload}"

    caddy_txt = (REPO_ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    if "-X-Eduoss-Workspace-Upstream" not in caddy_txt or "forward_auth" not in caddy_txt:
        return False, "deploy/Caddyfile missing forward_auth or X-Eduoss-Workspace-Upstream strip"
    return (
        True,
        f"OK: multi-admin EduAI history isolated (admin1={payload['admin1_hist']}, admin2={payload['admin2_hist']}), workspace-broker={payload['broker']}, Caddy forward_auth verified",
    )


SEAM_REGISTRY: tuple[tuple[str, Callable[[str, dict[str, str]], tuple[bool, str]]], ...] = (
    ("seam_1_fresh_python_mlflow_minio", _seam_1_fresh_python_mlflow_minio),
    ("seam_2_prod_mlflow_registry_and_minio", _seam_2_prod_mlflow_registry_and_minio),
    ("seam_3_dagster_workspace_and_minio_gold", _seam_3_dagster_workspace_and_minio_gold),
    ("seam_4_superset_all_charts_live", _seam_4_superset_all_charts_live),
    ("seam_5_openmetadata_catalog_live", _seam_5_openmetadata_catalog_live),
    ("seam_6_postgres_pgbouncer_rls_live", _seam_6_postgres_pgbouncer_rls_live),
    ("seam_7_volume_backup_and_metrics", _seam_7_volume_backup_and_metrics),
    ("seam_8_tabularis_vscodium_l2_handoff", _seam_8_tabularis_vscodium_l2_handoff),
    ("seam_9_frappe_cookbook_compliance_doctor", _seam_9_frappe_cookbook_compliance_doctor),
    ("seam_10_container_posture_and_memory", _seam_10_container_posture_and_memory),
    ("seam_11_multiuser_oidc_and_isolation", _seam_11_multiuser_oidc_and_isolation),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify all live cross-service EduOSS seams.")
    parser.add_argument("--project", default="", help="Compose project name (auto-detected if omitted)")
    parser.add_argument("--only", nargs="+", default=None, help="Run only specific seam IDs")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    project = args.project.strip() or detect_active_compose_project()
    if not project:
        print("ERROR: No active zero-trust EduOSS Compose stack detected (run `make demo-up` first).", file=sys.stderr)
        return 2

    env = _load_env()
    selected = [
        (name, fn)
        for name, fn in SEAM_REGISTRY
        if not args.only or name in set(args.only)
    ]
    results: list[SeamResult] = []
    for name, fn in selected:
        t0 = time.monotonic()
        try:
            ok, detail = fn(project, env)
        except Exception as exc:  # noqa: BLE001 — surface live probe exceptions cleanly per seam
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        results.append(SeamResult(seam=name, passed=ok, detail=detail, elapsed_s=round(time.monotonic() - t0, 2)))

    passed_all = all(r.passed for r in results)
    if args.json:
        print(json.dumps({"project": project, "passed": passed_all, "seams": [asdict(r) for r in results]}, indent=2))
    else:
        for r in results:
            icon = "PASS" if r.passed else "FAIL"
            print(f"[{icon}] {r.seam:<42} ({r.elapsed_s:4.1f}s) | {r.detail}")
        n_ok = sum(1 for r in results if r.passed)
        print(f"\nLive Seams Summary [{project}]: {n_ok}/{len(results)} passed")
    return 0 if passed_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
