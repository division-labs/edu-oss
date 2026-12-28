"""Unit & guardrail tests for Unified Disk Space, --profile ml MLflow & XGBoost DFW pipeline (#123)."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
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
from ml.student_retention_lifecycle_xgboost import (
    MILESTONE_FEATURES,
    PROTECTED_ATTRIBUTES,
    assert_no_direct_pii,
    run_student_retention_lifecycle_pipeline,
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
                if svc_name not in {"dagster-webserver", "dagster-daemon", "bootstrap"}:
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
        "bootstrap",
        "dagster-webserver",
        "dagster-daemon",
        "volume-backup",
    }
    assert str(services["bootstrap"].get("restart") or "").lower() == "no"
    assert services["bootstrap"].get("profiles") == ["bootstrap"]
    assert bi_dir_services == {
        "superset": "ro",
        "eduai": "ro",
        "vscodium": "ro",
        "workspace-broker": "ro",
        "tabularis": "ro",
        "tabularis-analyst": "ro",
    }
    assert analyst_dir_services == {
        "superset": "ro",
        "tabularis": "ro",
        "tabularis-analyst": "ro",
    }
    assert "vscodium" not in analyst_dir_services and "eduai" not in analyst_dir_services
    assert audit_dir_services == {"eduai": "rw", "authz-pdp": "rw"}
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
    assert "dvirtz.parquet-viewer" in vsc_df
    assert "redhat.vscode-yaml" in vsc_df
    assert "mechatroner.rainbow-csv" not in vsc_df
    for tab_svc, sql_mode in (("tabularis", "rw"), ("tabularis-analyst", "ro")):
        tab_vols = "\n".join(services[tab_svc]["volumes"])
        assert "../data/bi:/ro-data:ro" in tab_vols
        assert "../data/analyst:/ro-analyst:ro" in tab_vols
        assert "../data/exports/ml:/exports/ml:rw" in tab_vols
        assert f"../workspace/sql:/workspace/sql:{sql_mode}" in tab_vols
    assert (REPO_ROOT / "workspace/sql/01_gateway_bottlenecks_to_parquet.sql").is_file()
    assert (REPO_ROOT / "workspace/sql/02_student_retention_lifecycle_to_parquet.sql").is_file()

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


def test_student_retention_lifecycle_parquet_xgboost_fairlearn_and_pii_guard(tmp_path: Path) -> None:
    """Verify individual-level Parquet -> XGBoost (adm->cen->mid->eot) -> Fairlearn + statsmodels pipeline."""
    # 1. Hard PII guard rejects direct student identifiers, protected attributes never enter features,
    # and pre-college background (hs_gpa, sat_superscore) retires cleanly after the `adm` stage
    with pytest.raises(ValueError, match="Direct PII"):
        assert_no_direct_pii(["student_key", "legal_first_name", "hs_gpa"])
    for feats in MILESTONE_FEATURES.values():
        assert PROTECTED_ATTRIBUTES.isdisjoint(set(feats))
    assert {"hs_gpa", "sat_superscore"}.issubset(set(MILESTONE_FEATURES["adm"]))
    assert "weekly_contact_hours" not in MILESTONE_FEATURES["adm"]
    assert {"weekly_contact_hours", "in_person_contact_hours"}.issubset(set(MILESTONE_FEATURES["cen"]))
    for post_adm in ("cen", "mid", "eot"):
        assert {"hs_gpa", "sat_superscore"}.isdisjoint(set(MILESTONE_FEATURES[post_adm]))
    assert {"midterm_dfw_n", "midterm_dfw_rate"}.isdisjoint(set(MILESTONE_FEATURES["eot"]))

    # 2. Build a realistic pseudonymized individual-level Parquet extract (mirroring Tabularis COPY TO)
    rng = np.random.default_rng(7)
    n = 420
    years = rng.choice([2019, 2020, 2021, 2022, 2023, 2024], size=n)
    admit = rng.choice(["FTFT", "TRNS"], size=n, p=[0.7, 0.3])
    campus = rng.choice(["CAMP_01", "CAMP_02", "CAMP_ONL"], size=n, p=[0.6, 0.2, 0.2])
    college = rng.choice(["ENG", "ARTS", "BUS", "HLTH"], size=n)
    residency = rng.choice(["IN", "OUT"], size=n, p=[0.75, 0.25])
    load = rng.choice(["FT", "PT"], size=n, p=[0.8, 0.2])
    is_pell = rng.binomial(1, 0.38, size=n)
    is_fg = rng.binomial(1, 0.34, size=n)
    hs_gpa = np.clip(rng.normal(3.2, 0.45, size=n), 2.0, 4.0)
    sat = np.clip(rng.normal(1140, 140, size=n), 820, 1580)
    housing = rng.binomial(1, 0.55, size=n)
    # Latent stopout signal grows stronger as midterm and EOT performance arrive
    base_risk = 0.28 - 0.14 * (hs_gpa - 3.0) - 0.08 * housing + 0.06 * (campus == "CAMP_ONL")
    attrited = rng.binomial(1, np.clip(base_risk, 0.05, 0.85))
    mid_dfw = np.clip(rng.poisson(0.3 + 1.4 * attrited), 0, 4)
    term_gpa = np.clip(3.25 - 1.15 * attrited + rng.normal(0, 0.35, size=n), 0.5, 4.0)
    eot_dfw = np.clip(mid_dfw + rng.poisson(0.2 + 0.9 * attrited), 0, 4)
    comp_ratio = np.clip(1.0 - 0.22 * eot_dfw, 0.0, 1.0)
    weekly_ch = np.clip(12.5 - 4.0 * attrited + rng.normal(0, 2.0, size=n), 0.0, 18.0)
    in_person_ch = np.where(campus == "CAMP_ONL", 0.0, np.clip(weekly_ch * 0.85, 0.0, 18.0))

    in_pq = tmp_path / "student_retention_lifecycle.parquet"
    tbl = pa.table(
        {
            "student_key": [f"stu_{i:05d}" for i in range(n)],
            "cohort_year": years.tolist(),
            "cohort_term_code": [f"{int(y)}3" for y in years],
            "cohort_admit_type_code": admit.tolist(),
            "entry_campus_code": campus.tolist(),
            "entry_college_code": college.tolist(),
            "residency_code": residency.tolist(),
            "enrollment_load_code": load.tolist(),
            "is_first_gen": is_fg.tolist(),
            "is_pell": is_pell.tolist(),
            "ipeds_race_ethnicity_code": rng.choice(["WHITE", "HISP", "BLACK", "ASIAN"], size=n).tolist(),
            "sex_code": rng.choice(["F", "M"], size=n).tolist(),
            "hs_gpa": hs_gpa.tolist(),
            "sat_superscore": sat.tolist(),
            "on_campus_housing": housing.tolist(),
            "transfer_credits_accepted": np.where(admit == "TRNS", 24.0, 0.0).tolist(),
            "attempted_credits": np.where(load == "FT", 15.0, 9.0).tolist(),
            "n_courses": np.where(load == "FT", 4, 3).tolist(),
            "gateway_n": rng.integers(0, 3, size=n).tolist(),
            "dev_n": rng.integers(0, 2, size=n).tolist(),
            "online_course_share": np.where(campus == "CAMP_ONL", 1.0, 0.25).tolist(),
            "weekly_contact_hours": weekly_ch.tolist(),
            "in_person_contact_hours": in_person_ch.tolist(),
            "midterm_dfw_n": mid_dfw.tolist(),
            "term_gpa": term_gpa.tolist(),
            "credit_completion_ratio": comp_ratio.tolist(),
            "eot_dfw_n": eot_dfw.tolist(),
            "is_sap_early_warning": (term_gpa < 2.0).astype(int).tolist(),
            "attrited_y2": attrited.tolist(),
        }
    )
    pq.write_table(tbl, in_pq, compression="zstd")

    export_dir = tmp_path / "out_ml"
    report = run_student_retention_lifecycle_pipeline(
        parquet_path=in_pq,
        export_dir=export_dir,
        use_tomek_links=True,
        upload_to_minio=False,
        mlflow_tracking_uri="http://127.0.0.1:59999",
    )

    assert report.row_count == n
    assert report.source_kind.startswith("parquet:")
    assert set(report.milestones.keys()) == {"adm", "cen", "mid", "eot"}
    assert report.milestones["eot"].roc_auc > report.milestones["adm"].roc_auc
    assert report.logit_baseline_auc > 0.70 and len(report.logit_top_odds_ratios) >= 1
    assert set(report.milestones["eot"].fairlearn_pell_by_group.keys()) == {"Pell", "Non-Pell"}
    assert Path(report.predictions_parquet_path).is_file()
    assert Path(report.model_card_path).is_file()
    for png_name in (
        "student_retention_eot_confusion_matrix.png",
        "student_retention_eot_calibration_curve.png",
        "student_retention_eot_precision_recall_gains.png",
        "student_retention_eot_threshold_tradeoff.png",
        "student_retention_eot_shap_drivers.png",
        "student_retention_eot_shap_beeswarm.png",
        "student_retention_eot_shap_dependence.png",
        "student_retention_eot_shap_waterfall.png",
        "student_retention_eot_fairlearn_subgroups.png",
        "student_retention_lifecycle_progression.png",
        "student_retention_confusion_matrix_by_stage.png",
    ):
        png_path = export_dir / png_name
        assert png_path.is_file() and png_path.read_bytes().startswith(b"\x89PNG")
    pred_tbl = pq.read_table(report.predictions_parquet_path)
    assert pred_tbl.num_rows == n
    assert "student_key" in pred_tbl.column_names and "legal_first_name" not in pred_tbl.column_names


