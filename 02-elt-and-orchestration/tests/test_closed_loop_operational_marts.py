"""End-to-end verification for #287: SCNC near-completers, space optimization, transfer leakage & Program Review packets."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DBT_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
LAKEHOUSE_DB = REPO_ROOT / "data" / "university_lakehouse.duckdb"
COL_CATALOG_PATH = REPO_ROOT / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"

for _p in (REPO_ROOT, REPO_ROOT / "02-elt-and-orchestration", REPO_ROOT / "modules" / "public-collector"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _dbt_bin() -> str:
    venv_dbt = REPO_ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("dbt.exe" if os.name == "nt" else "dbt")
    return str(venv_dbt) if venv_dbt.exists() else "dbt"


def _run_dbt(db_path: Path, select: str, extra_vars: dict[str, object] | None = None) -> None:
    env = {**os.environ, "DUCKDB_PATH": str(db_path)}
    cmd = [
        _dbt_bin(),
        "build",
        "--threads",
        "1",
        "--target-path",
        str(db_path.parent / "dbt_target"),
        "--log-path",
        str(db_path.parent / "dbt_logs"),
        "--project-dir",
        str(DBT_DIR),
        "--profiles-dir",
        str(DBT_DIR),
        "--select",
        select,
    ]
    if extra_vars:
        cmd.extend(["--vars", json.dumps(extra_vars)])
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"dbt build failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_m060_03_scnc_space_transfer_and_program_review_end_to_end(tmp_path: Path) -> None:
    """Verify #287 marts against real DuckDB lakehouse, configurable institutional vars, governance, and PDF packets."""
    assert LAKEHOUSE_DB.is_file(), f"Missing baseline lakehouse: {LAKEHOUSE_DB}"
    db_path = tmp_path / "lakehouse_m060_03.duckdb"
    shutil.copy(LAKEHOUSE_DB, db_path)

    # 1. Seed verified L1_Public benchmarks and build all #287 marts + all 8 Program Review Gold marts.
    from orchestration.assets_public_enrichment import load_verified_public_benchmarks_to_duckdb
    from public_collector.collector import collect_public_enrichment
    from public_collector.contracts import PublicCollectorConfig

    bench_dir = tmp_path / "public_benchmarks"
    collect_public_enrichment(PublicCollectorConfig(mode="cached", output_dir=bench_dir))
    load_verified_public_benchmarks_to_duckdb(bench_dir, db_path)

    _run_dbt(
        db_path,
        "+fct_scnc_outreach_queue +mart_scnc_near_completers +mart_space_utilization "
        "+mart_transfer_articulation +mart_faculty_credentials_roster "
        "+mart_slo_assessment_actions +mart_licensure_outcomes "
        "+mart_program_portfolio_viability +mart_modality_parity "
        "+mart_curricular_bottleneck_network +mart_ml_gateway_dfw_risk",
    )

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # 2. Verify SCNC outreach queue invariants (credit floor, GPA floor, no active enrollees, no local/NSC grads).
        queue_stats = con.execute(
            """
            SELECT
                count(*) AS total_n,
                min(total_earned_credits) AS min_credits,
                min(cum_gpa) AS min_gpa,
                sum(CASE WHEN is_small_balance_blocker THEN 1 ELSE 0 END) AS small_bal_n,
                sum(CASE WHEN has_ferpa_directory_opt_out THEN 1 ELSE 0 END) AS opt_out_n,
                sum(CASE WHEN is_contact_eligible THEN 1 ELSE 0 END) AS eligible_n
            FROM main_gold.fct_scnc_outreach_queue
            """
        ).fetchone()
        assert queue_stats is not None
        total_n, min_credits, min_gpa, small_bal_n, opt_out_n, eligible_n = queue_stats
        assert total_n > 0, "Expected stopped-out near-completers in synthetic lakehouse"
        assert float(min_credits) >= 90.0
        assert float(min_gpa) >= 2.0
        assert eligible_n > 0
        assert small_bal_n >= 0

        # Confirm zero overlap with active latest-term enrollees, local completers, or NSC external graduates.
        overlap_active = con.execute(
            """
            WITH latest AS (SELECT max(major_term_seq) AS m FROM main_silver.int_student_term_cohort WHERE counts_in_census)
            SELECT count(*)
            FROM main_gold.fct_scnc_outreach_queue q
            INNER JOIN main_silver.int_student_term_cohort tc
                ON q.canonical_person_id = tc.canonical_person_id
            CROSS JOIN latest l
            WHERE tc.counts_in_census AND tc.major_term_seq = l.m
            """
        ).fetchone()
        assert overlap_active is not None and overlap_active[0] == 0

        overlap_local_grad = con.execute(
            """
            SELECT count(*)
            FROM main_gold.fct_scnc_outreach_queue q
            INNER JOIN main_silver_staging.stg_sis__completions c
                ON q.canonical_person_id = c.person_id
            """
        ).fetchone()
        assert overlap_local_grad is not None and overlap_local_grad[0] == 0

        overlap_nsc_grad = con.execute(
            """
            SELECT count(*)
            FROM main_gold.fct_scnc_outreach_queue q
            INNER JOIN main_silver_staging.stg_nsc__outcomes n
                ON q.canonical_person_id = n.person_id
            WHERE n.is_external_graduate IS TRUE
            """
        ).fetchone()
        assert overlap_nsc_grad is not None and overlap_nsc_grad[0] == 0

        # Confirm FERPA opt-out students are strictly marked ineligible with reason FERPA_DIR_OPT_OUT.
        bad_opt_out = con.execute(
            """
            SELECT count(*)
            FROM main_gold.fct_scnc_outreach_queue
            WHERE has_ferpa_directory_opt_out IS TRUE
              AND (is_contact_eligible IS TRUE OR outreach_exclusion_reason <> 'FERPA_DIR_OPT_OUT')
            """
        ).fetchone()
        assert bad_opt_out is not None and bad_opt_out[0] == 0

        # Confirm BI summary applies FERPA n < 10 suppression consistently.
        bad_suppression = con.execute(
            """
            SELECT count(*)
            FROM main_gold.mart_scnc_near_completers
            WHERE near_completer_n_suppressed IS NOT NULL AND near_completer_n_suppressed < 10
            """
        ).fetchone()
        assert bad_suppression is not None and bad_suppression[0] == 0

        # 3. Verify Space Optimization prime-time vs. off-peak additive invariants.
        space_check = con.execute(
            """
            SELECT
                count(*) AS total_rows,
                count(CASE WHEN abs((prime_time_hours + off_peak_hours) - weekly_room_hours) > 0.05 THEN 1 END) AS bad_sum,
                count(CASE WHEN space_congestion_band IS NULL THEN 1 END) AS null_band
            FROM main_gold.mart_space_utilization
            """
        ).fetchone()
        assert space_check is not None
        assert space_check[0] > 0
        assert space_check[1] == 0, "prime_time_hours + off_peak_hours must equal weekly_room_hours"
        assert space_check[2] == 0

        # 4. Verify Transfer Articulation credit-loss & next-term persistence invariants.
        transfer_check = con.execute(
            """
            SELECT
                count(*) AS total_rows,
                count(CASE WHEN abs((credits_lost_unaccepted + credits_lost_excess_elective) - total_credits_lost) > 0.05 THEN 1 END) AS bad_loss_sum,
                count(CASE WHEN net_degree_credit_yield_pct < 0 OR net_degree_credit_yield_pct > 100.01 THEN 1 END) AS bad_yield
            FROM main_gold.mart_transfer_articulation
            """
        ).fetchone()
        assert transfer_check is not None
        assert transfer_check[0] > 0
        assert transfer_check[1] == 0, "unaccepted + excess elective losses must equal total_credits_lost"
        assert transfer_check[2] == 0

        # 5. Verify Accreditation Evidence Marts (HLC 3.C / 4.B / 4.C & SACSCOC 6.2a / 8.1 / 8.2a-c).
        cred_check = con.execute(
            """
            SELECT count(*),
                   sum(CASE WHEN meets_accreditor_standard THEN 1 ELSE 0 END),
                   count(DISTINCT qualification_status)
            FROM main_gold.mart_faculty_credentials_roster
            """
        ).fetchone()
        assert cred_check is not None and cred_check[0] > 0 and cred_check[1] > 0

        slo_check = con.execute(
            """
            SELECT count(*),
                   count(DISTINCT assessment_domain),
                   sum(CASE WHEN loop_closed_flag THEN 1 ELSE 0 END)
            FROM main_gold.mart_slo_assessment_actions
            """
        ).fetchone()
        assert slo_check is not None and slo_check[0] >= 8 and slo_check[1] == 3 and slo_check[2] >= 6

        lic_check = con.execute(
            """
            SELECT count(*),
                   sum(CASE WHEN threshold_status IN ('EXCEEDS_ASPIRATIONAL_GOAL', 'MEETS_INSTITUTION_FLOOR') THEN 1 ELSE 0 END),
                   count(DISTINCT exam_code)
            FROM main_gold.mart_licensure_outcomes
            """
        ).fetchone()
        assert lic_check is not None and lic_check[0] >= 9 and lic_check[1] >= 8 and lic_check[2] >= 4

        modality_check = con.execute(
            """
            SELECT count(*),
                   sum(CASE WHEN abs((pass_rate_pct + dfw_rate_pct) - 100.0) > 0.05 THEN 1 ELSE 0 END),
                   sum(CASE WHEN dfw_gap_vs_in_person_pp IS NOT NULL THEN 1 ELSE 0 END)
            FROM main_gold.mart_modality_parity
            """
        ).fetchone()
        assert modality_check is not None and modality_check[0] > 0
        assert modality_check[1] == 0, "pass_rate_pct + dfw_rate_pct must equal 100.0%"
        assert modality_check[2] > 0, "Expected non-null In-Person baseline gaps for INPR cohorts"

        # 6. Verify 100% column governance catalog coverage for all 7 touched Gold models.
        col_catalog = yaml.safe_load(COL_CATALOG_PATH.read_text(encoding="utf-8"))["columns"]
        cols = con.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'main_gold'
              AND table_name IN (
                  'fct_scnc_outreach_queue',
                  'mart_scnc_near_completers',
                  'mart_space_utilization',
                  'mart_transfer_articulation',
                  'mart_faculty_credentials_roster',
                  'mart_slo_assessment_actions',
                  'mart_licensure_outcomes'
              )
            """
        ).fetchall()
        missing_cols = [f"{t}.{c}" for t, c in cols if str(c).lower() not in col_catalog]
        assert not missing_cols, f"Columns missing from column_governance_catalog.yaml: {missing_cols}"
    finally:
        con.close()

    # 6. Verify context flexibility: overriding scnc_min_credits_earned=45 (2-year associate college) expands cohort cleanly.
    _run_dbt(db_path, "fct_scnc_outreach_queue mart_scnc_near_completers", extra_vars={"scnc_min_credits_earned": 45})
    con2 = duckdb.connect(str(db_path), read_only=True)
    try:
        assoc_count = con2.execute("SELECT count(*) FROM main_gold.fct_scnc_outreach_queue").fetchone()
        assert assoc_count is not None and assoc_count[0] >= total_n
    finally:
        con2.close()

    # 7. Verify GovernanceManifest dynamic privacy isolation & Dean RLS registration.
    from eduoss.contracts.governance import load_governance_manifest

    manifest = load_governance_manifest()
    bi_models = manifest.get_bi_eligible_models()
    college_scoped = manifest.get_college_scoped_models()
    assert "main_gold.mart_scnc_near_completers" in bi_models
    assert "main_gold.fct_scnc_outreach_queue" not in bi_models, "L3/T4 outreach queue must stay out of BI/EduAI"
    assert "main_gold.mart_faculty_credentials_roster" in bi_models
    assert "main_gold.mart_slo_assessment_actions" in bi_models
    assert "main_gold.mart_licensure_outcomes" in bi_models
    assert college_scoped.get("main_gold.mart_scnc_near_completers") == "college_code"
    assert college_scoped.get("main_gold.mart_faculty_credentials_roster") == "college_code"
    assert college_scoped.get("main_gold.mart_slo_assessment_actions") == "college_code"
    assert college_scoped.get("main_gold.mart_licensure_outcomes") == "college_code"

    # 8. Verify Automated Per-Department Academic Program Review Packet Generator (HTML + SHA-256 manifest + MLflow card).
    from eduoss.governance.program_review import (
        discover_departments,
        format_ferpa_count,
        generate_program_review_packets,
    )

    assert format_ferpa_count(7) == "< 10 (Suppressed)"
    assert format_ferpa_count(None) == "< 10 (Suppressed)"
    assert format_ferpa_count(12) == "12"

    depts = discover_departments(db_path)
    assert len(depts) > 0, "Expected departments discovered from Gold marts"
    sample_dept = "NUR" if any(d.dept_code == "NUR" for d in depts) else depts[0].dept_code

    mlflow_meta_path = tmp_path / "mlflow_summary.json"
    mlflow_meta_path.write_text(
        json.dumps(
            {
                "run_id": "mlflow-run-test-001",
                "model_name": "gateway_dfw_lightgbm",
                "demographic_parity_diff": 0.0312,
            }
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "program_reviews"
    manifest_path = generate_program_review_packets(
        db_path,
        out_dir,
        dept_codes=[sample_dept],
        mlflow_summary_path=mlflow_meta_path,
        institution_name="Cascadia State <Test> University",
        html_only=True,
    )
    assert manifest_path.is_file()
    pkt_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert pkt_manifest["packet_count"] == 1
    entry = pkt_manifest["packets"][0]
    assert entry["dept_code"] == sample_dept
    html_file = out_dir / entry["html_file"]
    assert html_file.is_file()
    assert hashlib.sha256(html_file.read_bytes()).hexdigest() == entry["html_sha256"]

    html_text = html_file.read_text(encoding="utf-8")
    assert "Cascadia State &lt;Test&gt; University" in html_text, "HTML escaping required on institution name"
    assert "mlflow-run-test-001" in html_text
    assert "0.0312" in html_text
    assert "FERPA Small-Cell Suppression (n &lt; 10)" in html_text
    assert "HLC 3.C / SACSCOC 6.2a" in html_text
    assert "HLC 4.B / SACSCOC 8.2a-c" in html_text
    assert "HLC 4.C / SACSCOC 8.1" in html_text
    if sample_dept == "NUR":
        assert "NCLEX_RN" in html_text
        assert "NUR-SLO-01" in html_text
