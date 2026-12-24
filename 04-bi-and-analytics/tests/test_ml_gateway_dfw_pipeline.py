"""Unit & guardrail tests for Unified Disk Space, --profile ml MLflow & XGBoost DFW pipeline (#123)."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

import duckdb
import pyarrow.parquet as pq
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_DIR = REPO_ROOT / "04-bi-and-analytics"
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

from ml.gateway_dfw_xgboost import (
    FORBIDDEN_PII_COLUMNS,
    extract_l2_feature_table,
    run_gateway_dfw_pipeline,
)


def _create_synthetic_l2_duckdb(db_path: Path) -> None:
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA main_gold")
        con.execute(
            """
            CREATE TABLE main_gold.mart_ipeds_retention (
                cohort_term_code VARCHAR,
                entry_college_code VARCHAR,
                is_entry_pell_eligible BOOLEAN,
                cohort_n_suppressed BIGINT,
                retention_rate_pct DOUBLE
            )
            """
        )
        con.execute(
            """
            INSERT INTO main_gold.mart_ipeds_retention VALUES
            ('20243', 'ENG', TRUE, 80, 82.5),
            ('20243', 'ENG', FALSE, 220, 88.0),
            ('20243', 'ARTS', TRUE, 140, 72.0),
            ('20243', 'ARTS', FALSE, 160, 77.5),
            ('20243', 'BUS', TRUE, 90, 79.0),
            ('20243', 'BUS', FALSE, 180, 84.5)
            """
        )
        con.execute(
            """
            CREATE TABLE main_gold.dim_institutional_calendar (
                term_code VARCHAR,
                term_seq INTEGER,
                term_season_name VARCHAR
            )
            """
        )
        con.execute(
            """
            INSERT INTO main_gold.dim_institutional_calendar VALUES
            ('20243', 10, 'FALL'),
            ('20251', 11, 'SPRING'),
            ('20252', 12, 'SUMMER'),
            ('20253', 13, 'FALL')
            """
        )
        con.execute(
            """
            CREATE TABLE main_gold.mart_course_bottlenecks (
                term_code VARCHAR,
                class_campus_code VARCHAR,
                college_code VARCHAR,
                dept_code VARCHAR,
                subject_code VARCHAR,
                course_number VARCHAR,
                course_title VARCHAR,
                is_gateway_course BOOLEAN,
                is_developmental BOOLEAN,
                enrollment_n BIGINT,
                sch_by_class_campus DOUBLE,
                dfw_n BIGINT,
                dfw_rate_pct DOUBLE
            )
            """
        )
        rows = []
        terms = ("20243", "20251", "20252", "20253")
        specs = [
            ("CAMP_01", "ENG", "CS", "CSCI", "1100", "Intro Programming", True, False, 160, 26.5),
            ("CAMP_01", "ENG", "MATH", "MATH", "0950", "Algebra Foundations", False, True, 95, 33.0),
            ("CAMP_01", "ENG", "CS", "CSCI", "3400", "Operating Systems", False, False, 70, 9.5),
            ("CAMP_02", "ARTS", "ENGL", "ENGL", "1010", "College Composition", True, False, 140, 22.0),
            ("CAMP_02", "ARTS", "HIST", "HIST", "2100", "Modern World", False, False, 85, 8.0),
            ("CAMP_01", "BUS", "ACCT", "ACCT", "2010", "Financial Accounting", True, False, 130, 24.0),
        ]
        for t in terms:
            for idx, (camp, col, dept, subj, num, title, gw, dev, enr, base_dfw) in enumerate(specs):
                dfw_pct = base_dfw + (1.5 if t == "20252" else 0.0) - (0.5 * (idx % 2))
                rows.append(
                    (
                        t,
                        camp,
                        col,
                        dept,
                        subj,
                        num,
                        title,
                        gw,
                        dev,
                        enr,
                        float(enr * 3),
                        round(enr * dfw_pct / 100.0),
                        dfw_pct,
                    )
                )
        con.executemany(
            "INSERT INTO main_gold.mart_course_bottlenecks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    finally:
        con.close()


def test_xgboost_quantiledmatrix_shap_fairness_and_low_ram_fallback(tmp_path: Path) -> None:
    db_path = tmp_path / "lakehouse.duckdb"
    export_dir = tmp_path / "exports_ml"
    _create_synthetic_l2_duckdb(db_path)

    metrics = run_gateway_dfw_pipeline(
        duckdb_path=db_path,
        export_dir=export_dir,
        write_to_duckdb=True,
        upload_to_minio=False,
        mlflow_tracking_uri="http://127.0.0.1:59999",
    )

    assert metrics.row_count == 24
    assert 0.0 <= metrics.roc_auc <= 1.0
    assert 0.0 <= metrics.brier_score <= 1.0
    assert 0.0 <= metrics.expected_calibration_error <= 1.0
    assert 0.0 <= metrics.demographic_parity_diff <= 1.0
    assert metrics.mlflow_logged is False
    assert Path(metrics.features_parquet_path).is_file()
    assert Path(metrics.predictions_parquet_path).is_file()
    assert Path(metrics.model_card_path).is_file()

    feat_tbl = pq.read_table(metrics.features_parquet_path)
    assert not FORBIDDEN_PII_COLUMNS.intersection({c.lower() for c in feat_tbl.column_names})

    card = json.loads(Path(metrics.model_card_path).read_text(encoding="utf-8"))
    assert card["sensitivity_level"] == "L2_Internal"
    assert len(card["global_shap_mean_abs"]) == 8

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute(
            "SELECT risk_tier, top_shap_drivers, model_version FROM main_gold.mart_ml_gateway_dfw_risk"
        ).fetchall()
        assert len(rows) == 24
        for risk_tier, shap_json, model_ver in rows:
            assert risk_tier in {"HIGH", "MODERATE", "LOW"}
            parsed = json.loads(shap_json)
            assert isinstance(parsed, dict) and len(parsed) == 3
            assert model_ver == metrics.run_id
    finally:
        con.close()


def test_extract_l2_feature_table_blocks_pii_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "bad_lakehouse.duckdb"
    _create_synthetic_l2_duckdb(db_path)
    con = duckdb.connect(str(db_path))
    try:
        con.execute("ALTER TABLE main_gold.mart_course_bottlenecks ADD COLUMN person_id VARCHAR DEFAULT 'P1'")
    finally:
        con.close()
    # Select explicitly ignores person_id unless joined; verify extracted schema stays PII-free
    tbl = extract_l2_feature_table(db_path)
    assert "person_id" not in {c.lower() for c in tbl.column_names}


def test_dagster_ml_asset_and_openmetadata_mlmodel_lineage() -> None:
    elt_dir = str(REPO_ROOT / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from orchestration.definitions import defs, intraday_bi_refresh_job

    graph = defs.resolve_asset_graph()
    defs.get_repository_def().load_all_definitions()
    keys = {k.to_user_string() for k in graph.get_all_asset_keys()}
    assert "ml_gateway_dfw_scoring" in keys
    selected = {k.to_user_string() for k in intraday_bi_refresh_job.selection.resolve(graph)}
    assert "ml_gateway_dfw_scoring" in selected
    assert "bi_duckdb_snapshot" in selected

    loader = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_put(_hdrs: dict[str, str], path: str, payload: dict[str, object]) -> dict[str, object]:
        calls.append((path, payload))
        return {"id": f"id-{payload.get('name', 'edge')}"}

    owners = {
        "IR_Director": {"id": "team-ir", "type": "team"},
        "Provost_Academic_Affairs": {"id": "team-provost", "type": "team"},
    }
    model_ids = {
        "mart_course_bottlenecks": "tbl-bottlenecks",
        "mart_ipeds_retention": "tbl-retention",
        "mart_ml_gateway_dfw_risk": "tbl-ml-risk",
    }
    with patch.dict(loader["load_ml_models"].__globals__, {"om_put": fake_put}):
        loader["load_ml_models"]({}, owners, model_ids)

    svc_calls = [p for path, p in calls if path == "/services/mlmodelServices"]
    assert len(svc_calls) == 1 and svc_calls[0]["serviceType"] == "Mlflow"
    ml_calls = [p for path, p in calls if path == "/mlmodels"]
    assert len(ml_calls) == 1
    assert ml_calls[0]["algorithm"] == "XGBoost"
    assert ml_calls[0]["mlStore"] == {"storage": "s3://lakehouse-ml-models/gateway_dfw/"}
    edges = [
        (p["edge"]["fromEntity"]["id"], p["edge"]["toEntity"]["id"])
        for path, p in calls
        if path == "/lineage"
    ]
    assert ("tbl-bottlenecks", "id-gateway_dfw_risk_xgboost") in edges
    assert ("tbl-retention", "id-gateway_dfw_risk_xgboost") in edges
    assert ("id-gateway_dfw_risk_xgboost", "tbl-ml-risk") in edges


def test_unified_storage_ml_profile_and_caddy_isolation() -> None:
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert "mlflow" in services and "mlflow-db" in services
    assert services["mlflow"]["profiles"] == ["ml"]
    assert services["mlflow-db"]["profiles"] == ["ml"]
    assert "ports" not in services["mlflow"]
    assert "ports" not in services["mlflow-db"]

    # Enforce storage-isolation allowlists across ALL services in deploy/docker-compose.prod.yml
    full_data_mount_services: set[str] = set()
    bi_dir_services: dict[str, str] = {}
    analyst_dir_services: dict[str, str] = {}
    audit_dir_services: dict[str, str] = {}
    unscoped_exports_services: set[str] = set()
    l2_ml_exports_services: set[str] = set()
    full_workspace_services: set[str] = set()
    sql_workspace_services: dict[str, str] = {}
    for svc_name, svc_cfg in services.items():
        vols = [str(v) for v in (svc_cfg.get("volumes") or [])]
        for v in vols:
            src, _, rest = v.partition(":")
            mode = rest.rsplit(":", 1)[-1] if ":" in rest else ""
            assert "university_lakehouse.duckdb" not in src, f"{svc_name} must not mount L3/L4 lakehouse directly"
            if src == "../data":
                full_data_mount_services.add(svc_name)
                if svc_name not in {"dagster-webserver", "dagster-daemon"}:
                    assert mode == "ro", f"{svc_name} must mount ../data read-only"
            elif src == "../data/bi":
                bi_dir_services[svc_name] = mode
            elif src == "../data/analyst":
                analyst_dir_services[svc_name] = mode
            elif src == "../data/audit":
                audit_dir_services[svc_name] = mode
            elif src == "../data/exports":
                unscoped_exports_services.add(svc_name)
            elif src == "../data/exports/ml":
                l2_ml_exports_services.add(svc_name)
            elif src == "../workspace":
                full_workspace_services.add(svc_name)
            elif src == "../workspace/sql":
                sql_workspace_services[svc_name] = mode

    assert full_data_mount_services == {
        "dagster-webserver",
        "dagster-daemon",
        "volume-backup",
    }
    assert bi_dir_services == {
        "superset": "ro",
        "eduai": "ro",
        "vscodium": "ro",
        "workspace-broker": "ro",
        "tabularis": "ro",
        "tabularis-analyst": "ro",
    }
    assert analyst_dir_services == {"superset": "ro"}
    assert audit_dir_services == {"eduai": "rw"}
    assert unscoped_exports_services == set()
    assert l2_ml_exports_services == {"vscodium", "tabularis", "tabularis-analyst"}
    assert full_workspace_services == {
        "dagster-webserver",
        "dagster-daemon",
        "volume-backup",
        "vscodium",
    }
    assert sql_workspace_services == {"tabularis": "rw", "tabularis-analyst": "ro"}

    vsc_vols = "\n".join(services["vscodium"]["volumes"])
    assert "../workspace:/home/eduoss/workspace/projects:rw" in vsc_vols
    assert "../data/exports/ml:/home/eduoss/workspace/exports:rw" in vsc_vols
    assert "../data/exports/ml:/app/data/exports/ml:rw" in vsc_vols
    assert "../data/bi:/app/data/bi:ro" in vsc_vols
    assert services["vscodium"]["environment"]["DUCKDB_PATH"] == "/app/data/bi/university_lakehouse_bi.duckdb"
    assert services["eduai"]["environment"]["DUCKDB_PATH"] == "/app/data/bi/university_lakehouse_bi.duckdb"
    assert not (REPO_ROOT / "workspace/scratch/.gitkeep").exists()
    vsc_settings = json.loads((REPO_ROOT / "deploy/vscodium/settings.json").read_text(encoding="utf-8"))
    assert vsc_settings["files.exclude"]["university_analytics/target"] is True
    vsc_df = (REPO_ROOT / "deploy/vscodium.Dockerfile").read_text(encoding="utf-8")
    assert 'cp /opt/eduoss-vscodium/default-settings.json "$machine_cfg"' in vsc_df
    assert r'printf "{}\\n" > "$user_cfg"' in vsc_df
    for tab_svc, sql_mode in (("tabularis", "rw"), ("tabularis-analyst", "ro")):
        tab_vols = "\n".join(services[tab_svc]["volumes"])
        assert "../data/bi:/ro-data:ro" in tab_vols
        assert "../data/exports/ml:/exports/ml:rw" in tab_vols
        assert f"../workspace/sql:/workspace/sql:{sql_mode}" in tab_vols
    assert (REPO_ROOT / "workspace/sql/01_gateway_bottlenecks_to_parquet.sql").is_file()

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    caddy_sub = (REPO_ROOT / "deploy/Caddyfile.subdomains").read_text(encoding="utf-8")
    assert "handle /mlflow*" in caddy
    assert "reverse_proxy mlflow:5000" in caddy
    assert "mlflow.{$EDUOSS_DOMAIN:eduoss.local}" in caddy_sub

    iam_mod = runpy.run_path(str(REPO_ROOT / "scripts/provision_minio_iam.py"))
    policies = iam_mod["build_iam_policies"]()
    assert "ml-pipeline-rw" in policies
    resources = policies["ml-pipeline-rw"]["Statement"][1]["Resource"]
    assert "arn:aws:s3:::lakehouse-ml-features/*" in resources
    assert "arn:aws:s3:::lakehouse-ml-models/*" in resources


def test_grouped_temporal_split_prevents_course_and_term_leakage(tmp_path: Path) -> None:
    """Verify #220 ML train/calibration/test split uses temporal or course-group holdout without leakage."""
    db_path = tmp_path / "lakehouse_split.duckdb"
    _create_synthetic_l2_duckdb(db_path)
    feat_tbl = extract_l2_feature_table(db_path)
    ml_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ml/gateway_dfw_xgboost.py"))
    _, y_vec = ml_mod["_build_feature_matrix"](feat_tbl)
    idx_train, idx_cal, idx_test = ml_mod["_split_grouped_temporal_train_cal_test"](feat_tbl, y_vec)
    assert set(idx_train).isdisjoint(set(idx_cal))
    assert set(idx_train).isdisjoint(set(idx_test))
    term_seqs = feat_tbl.column("term_seq_num").to_pylist()
    assert max(term_seqs[i] for i in idx_train) < min(term_seqs[i] for i in [*idx_cal, *idx_test])

