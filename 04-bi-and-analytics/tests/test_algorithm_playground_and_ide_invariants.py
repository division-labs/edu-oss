"""Pinned invariant tests for the Algorithm Playground, system_baseline evals, VSCodium parity, and RBAC."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import mlflow
import pandas as pd
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (
    REPO_ROOT,
    REPO_ROOT / "scripts",
    REPO_ROOT / "02-elt-and-orchestration" / "ingestion",
    REPO_ROOT / "04-bi-and-analytics",
    REPO_ROOT / "04-bi-and-analytics" / "ai_assistant",
    REPO_ROOT / "04-bi-and-analytics" / "ml",
    REPO_ROOT / "modules" / "public-collector",
):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from eduoss.verify import eval_rag as eval_cookbook_rag
from algorithm_sandbox import (
    PluginValidationError,
    StagePluginBinding,
    execute_chunk_plugin,
    execute_fuse_plugin,
    execute_pack_plugin,
    execute_rerank_plugin,
    load_stage_plugin,
)
from pandera_contracts import validate_ml_feature_dataframe
from eduoss.contracts.provision import EduossProvisionConfig, RoleDefinition, WorkflowGatesMatrix, default_rbac_starter_templates
from eduoss.authz.store import _merge_permissions, has_capability


def _sample_candidate(chunk_id: str, score: float = 0.75) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "page_path": "guides/faq-census-vs-live-data.md",
        "anchor": "quick-comparison-live-sis-vs-overnight-refresh-vs-census-freeze",
        "url": "/cookbook/guides/faq-census-vs-live-data/#quick-comparison-live-sis-vs-overnight-refresh-vs-census-freeze",
        "page_title": "FAQ: Census vs Live Data",
        "section_title": "Quick Comparison",
        "office_id": "",
        "sop_id": "SOP-01",
        "score": score,
        "term_coverage": 0.6,
        "snippet": "Frozen 10th-day census snapshot.",
        "content": "Frozen 10th-day census snapshot versus overnight refresh and live Banner SIS.",
        "retrieval_mode": "fts5",
    }


def test_algorithm_sandbox_host_boundary_invariants_and_provenance_enforcement(tmp_path: Path) -> None:
    r"""Verify plain-Python execution across all 4 stages and strict Pydantic/provenance rejection of malformed plugins."""
    # 1. Starter templates in workspace/algorithms/ load cleanly and obey stage contracts.
    chunker = StagePluginBinding(
        stage="chunk",
        plugin_path=REPO_ROOT / "workspace" / "algorithms" / "starter_overlap_chunker.py",
        params={"window_chars": 320, "overlap_chars": 80},
    )
    long_text = "\n\n".join(f"Paragraph {i}: official IPEDS census snapshot freeze rules apply." for i in range(12))
    chunk_specs = execute_chunk_plugin(
        chunker.fn,
        text=long_text,
        meta={"section_title": "Census Freeze", "anchor": "census-freeze"},
        params=chunker.params,
    )
    assert len(chunk_specs) >= 2
    assert all(len(c.content) <= 420 for c in chunk_specs)

    reranker = StagePluginBinding(
        stage="rerank",
        plugin_path=REPO_ROOT / "workspace" / "algorithms" / "starter_acronym_reranker.py",
    )
    c1 = _sample_candidate("c1", score=0.50)
    c2 = _sample_candidate("c2", score=0.52)
    c2["sop_id"] = ""
    c2["section_title"] = "General Notes"
    c1["section_title"] = "IPEDS Census SOP-01"
    reranked = execute_rerank_plugin(reranker.fn, query="IPEDS SOP-01 census", candidates=[c2, c1], params={})
    assert reranked[0].chunk_id == "c1"
    assert reranked[0].score > 0.50

    # 2. Valid fuse and pack plain-Python plugins pass with provenance intact.
    fused = execute_fuse_plugin(
        lambda bm25, vec, _p: [{**bm25[0], "score": 0.91}, {**vec[0], "score": 0.44}],
        bm25_hits=[c1],
        vec_hits=[c2],
    )
    assert [h.chunk_id for h in fused] == ["c1", "c2"]

    packed = execute_pack_plugin(
        lambda _q, hits, _p: {
            "context_text": f"[1] {hits[0]['snippet']}",
            "used_chunk_ids": [hits[0]["chunk_id"]],
        },
        query="census",
        hits=[c1, c2],
        max_chars=500,
    )
    assert packed.used_chunk_ids == ["c1"]
    assert packed.char_count == len(packed.context_text)

    # 3. Host rejects NaN/inf scores, fabricated chunk IDs, altered provenance URLs/anchors, fabricated content, and oversize packs.
    with pytest.raises(PluginValidationError, match="finite"):
        execute_rerank_plugin(lambda _q, cs, _p: [{**cs[0], "score": math.nan}], query="q", candidates=[c1])

    with pytest.raises(PluginValidationError, match="finite"):
        execute_rerank_plugin(lambda _q, cs, _p: [{**cs[0], "score": math.inf}], query="q", candidates=[c1])

    with pytest.raises(PluginValidationError, match="fabricated unknown chunk_id"):
        execute_rerank_plugin(
            lambda _q, cs, _p: [{**cs[0], "chunk_id": "invented_chunk"}],
            query="q",
            candidates=[c1],
        )

    with pytest.raises(PluginValidationError, match="altered provenance field 'page_path'"):
        execute_rerank_plugin(
            lambda _q, cs, _p: [{**cs[0], "page_path": "guides/fabricated.md"}],
            query="q",
            candidates=[c1],
        )

    with pytest.raises(PluginValidationError, match="altered provenance field 'anchor'"):
        execute_rerank_plugin(
            lambda _q, cs, _p: [{**cs[0], "anchor": "fabricated-anchor"}],
            query="q",
            candidates=[c1],
        )

    with pytest.raises(PluginValidationError, match="fabricated content"):
        execute_rerank_plugin(
            lambda _q, cs, _p: [{**cs[0], "content": "Unverified hallucinated university policy."}],
            query="q",
            candidates=[c1],
        )

    with pytest.raises(PluginValidationError, match="exceeding max_k"):
        execute_rerank_plugin(lambda _q, cs, _p: cs, query="q", candidates=[c1, c2], max_k=1)

    with pytest.raises(PluginValidationError, match="unknown chunk_id"):
        execute_pack_plugin(
            lambda _q, _hs, _p: {"context_text": "ok", "used_chunk_ids": ["ghost"]},
            query="q",
            hits=[c1],
        )

    with pytest.raises(PluginValidationError, match="exceeds max_chars"):
        execute_pack_plugin(
            lambda _q, hs, _p: {"context_text": "x" * 250, "used_chunk_ids": [hs[0]["chunk_id"]]},
            query="q",
            hits=[c1],
            max_chars=100,
        )

    # Missing entrypoint fails with a single-line actionable error.
    bad_plugin = tmp_path / "missing_fn.py"
    bad_plugin.write_text("def wrong_name():\n    return []\n", encoding="utf-8")
    with pytest.raises(PluginValidationError, match="must define callable `rerank_hits"):
        load_stage_plugin(bad_plugin, "rerank")


def test_eval_cookbook_rag_system_baseline_plugin_campus_suite_and_draft_recipes(tmp_path: Path) -> None:
    """Verify system_baseline is always evaluated, campus suites auto-discover, and plugins/drafts log to MLflow."""
    # 1. Auto-discovery of campus-overrides/rag_eval_suite.yaml.
    fake_repo = tmp_path / "campus_repo"
    campus_suite_path = fake_repo / "campus-overrides" / "rag_eval_suite.yaml"
    campus_suite_path.parent.mkdir(parents=True)
    campus_suite_doc = {
        "version": 1,
        "experiment_name": "campus_custom_rag_eval",
        "default_ab_matrix": {"include_system_baseline": True, "modes": ["fts5"], "chunk_modes": ["section"]},
        "retrieval_queries": [
            {
                "qid": "CQ01",
                "category": "policy_qa",
                "query": "Why doesn't this dashboard match Banner or live SIS today?",
                "expected_pages": ["guides/faq-census-vs-live-data.md"],
            },
            {
                "qid": "CQ02",
                "category": "policy_qa",
                "query": "What is our 30-day IRB survey cooldown policy?",
                "expected_pages": ["governance/survey-governance-and-cooldown.md", "governance/business-glossary-and-metrics.md"],
            },
        ],
        "out_of_scope_queries": ["What is the Saturday visitor parking garage fee?"],
    }
    campus_suite_path.write_text(yaml.safe_dump(campus_suite_doc, sort_keys=False), encoding="utf-8")
    loaded_suite = eval_cookbook_rag.load_eval_suite(repo_root=fake_repo)
    assert loaded_suite.experiment_name == "campus_custom_rag_eval"
    assert [q.qid for q in loaded_suite.retrieval_queries] == ["CQ01", "CQ02"]

    # 2. Plugin evaluation always anchors against certified system_baseline and computes deltas + MLflow runs.
    report = eval_cookbook_rag.run_benchmark(
        modes=("fts5",),
        chunk_modes=("section",),
        suite=loaded_suite,
        plugin_stage="rerank",
        plugin_path=REPO_ROOT / "workspace" / "algorithms" / "starter_acronym_reranker.py",
    )
    runs = report["runs"]
    assert isinstance(runs, list) and len(runs) == 2
    assert runs[0]["variant"] == "system_baseline"
    assert runs[0]["is_system_baseline"] is True
    assert runs[0]["production_postfilter"] is True
    assert str(runs[1]["variant"]).startswith("plugin:rerank:starter_acronym_reranker@")
    assert runs[1]["all_anchors_valid"] is True
    comp = report["plugin_comparison"]
    assert isinstance(comp, dict) and "deltas" in comp
    assert "delta_mrr_at_3" in comp["deltas"] and "delta_cite_precision" in comp["deltas"]

    # 3. Draft --recipes YAML overlay benchmarks cleanly against system_baseline without mutating global config.
    draft_recipes = tmp_path / "draft_prompt_recipes.yaml"
    draft_recipes.write_text(
        yaml.safe_dump({"rag_config": {"default_mode": "fts5", "top_k": 2}}, sort_keys=False),
        encoding="utf-8",
    )
    draft_report = eval_cookbook_rag.run_benchmark(
        modes=("fts5",),
        chunk_modes=("section",),
        suite=loaded_suite,
        recipes_override_path=draft_recipes,
    )
    d_runs = draft_report["runs"]
    assert isinstance(d_runs, list) and len(d_runs) == 2
    assert d_runs[0]["variant"] == "system_baseline"
    assert d_runs[1]["variant"] == "recipes:draft_prompt_recipes"

    # 4. Log baseline + plugin comparison into local MLflow SQLite tracking store.
    prev_uri = mlflow.get_tracking_uri()
    try:
        uri = f"sqlite:///{tmp_path / 'algo_eval.db'}"
        run_ids = eval_cookbook_rag.log_report_to_mlflow(
            report,
            tracking_uri=uri,
            experiment_name="test_algorithm_playground_ab",
        )
        assert len(run_ids) == 2
        mlflow.set_tracking_uri(uri)
        df_runs = mlflow.search_runs(experiment_names=["test_algorithm_playground_ab"])
        assert len(df_runs) == 2
        assert "true" in set(df_runs["params.is_system_baseline"].astype(str))
        assert "rerank" in set(df_runs["params.plugin_stage"].astype(str))
    finally:
        mlflow.set_tracking_uri(prev_uri)


def test_vscodium_container_mounts_internal_git_and_tabularis_parquet_handoff(tmp_path: Path) -> None:
    """Pin VSCodium security/runtime mounts, read-only live prompts, internal Git config, and Tabularis Parquet export."""
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    vsc = compose["services"]["vscodium"]
    vols = [str(v) for v in vsc["volumes"]]
    vol_set = set(vols)

    # Certified prompt YAML is strictly :ro in VSCodium (never hot-mutating live eduai).
    assert "../04-bi-and-analytics/ai_assistant/prompt_recipes.yaml:/home/eduoss/workspace/ai_prompts/prompt_recipes.yaml:ro" in vol_set
    assert "../04-bi-and-analytics/ai_assistant/rag_eval_suite.yaml:/home/eduoss/workspace/ai_prompts/rag_eval_suite.yaml:ro" in vol_set

    # Raw analyst DuckDB and audit logs are never mounted into VSCodium.
    assert not any("data/analyst" in v for v in vols)
    assert not any("data/audit" in v for v in vols)

    # Hidden read-only /app/ mounts expose Pandera contracts, eval scripts, and Cookbook corpus natively in /ide/.
    for expected_ro in (
        "../eduoss:/app/eduoss:ro",
        "../04-bi-and-analytics/ai_assistant:/app/04-bi-and-analytics/ai_assistant:ro",
        "../02-elt-and-orchestration/ingestion:/app/02-elt-and-orchestration/ingestion:ro",
        "../contracts:/app/contracts:ro",
        "../05-service-delivery-and-pm/ticketing/cookbook_builder:/app/05-service-delivery-and-pm/ticketing/cookbook_builder:ro",
        "../docs/cookbook:/app/docs/cookbook:ro",
    ):
        assert expected_ro in vol_set

    # Zero-container internal Git origin volume is mounted and included in volume-backup.
    assert "vscodium_git_origin:/home/eduoss/git-origin:rw" in vol_set
    backup_vols = {str(v) for v in compose["services"]["volume-backup"]["volumes"]}
    assert "vscodium_git_origin:/backup/vscodium_git_origin:ro" in backup_vols

    # Dockerfile sets GIT_CONFIG_GLOBAL inside tmpfs (/home/eduoss/.config/git/config), preserves venv PATH & PYTHONPATH in login shells.
    vsc_df = (REPO_ROOT / "deploy" / "vscodium.Dockerfile").read_text(encoding="utf-8")
    assert "GIT_CONFIG_GLOBAL=/home/eduoss/.config/git/config" in vsc_df
    assert "/etc/profile.d/eduoss-venv.sh" in vsc_df
    assert 'PYTHONPATH="/app:/app/02-elt-and-orchestration:/app/02-elt-and-orchestration/ingestion:' in vsc_df
    assert "safe.directory" in vsc_df
    assert "git init --bare" in vsc_df
    assert 'scratch_repo="/home/eduoss/workspace/scratch"' in vsc_df
    vsc_settings = json.loads((REPO_ROOT / "deploy" / "vscodium" / "settings.json").read_text(encoding="utf-8"))
    assert vsc_settings.get("git.autoRepositoryDetection") == "subFolders"
    assert "/home/eduoss/workspace" in (vsc_settings.get("git.ignoredRepositories") or [])

    # Workspace SQL exports remain calendar- and ERP-term-code-neutral (no hardcoded Banner '3' suffixes).
    for sql_name in ("02_student_retention_lifecycle_to_parquet.sql", "08_higher_ed_assessment_to_parquet.sql"):
        sql_txt = (REPO_ROOT / "workspace" / "sql" / sql_name).read_text(encoding="utf-8")
        assert "RIGHT(" not in sql_txt and "LEFT(" not in sql_txt
        assert "dim_academic_calendar" in sql_txt

    # Tabularis/Dagster SQL handoff exports 5 pseudonymized zero-PII Parquet datasets via materialize_workspace_sql_exports.
    analyst_db = REPO_ROOT / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
    if analyst_db.is_file():
        from superset.duckdb_snapshots import materialize_workspace_sql_exports

        exported_files = materialize_workspace_sql_exports(source_duckdb=analyst_db, exports_dir=tmp_path)
        exported_names = {p.name for p in exported_files}
        for fname in (
            "student_retention_lifecycle.parquet",
            "assessment_survival_cohort.parquet",
            "assessment_entry_cohort.parquet",
            "assessment_probation_rd.parquet",
            "assessment_gateway_sections.parquet",
            "assessment_transfer_momentum.parquet",
        ):
            assert fname in exported_names, f"Missing exported Parquet: {fname}"
            df_out = pd.read_parquet(tmp_path / fname)
            assert len(df_out) > 0
            validate_ml_feature_dataframe(df_out, required_columns=tuple(df_out.columns))

    # Notebook 03 strictly reads Parquet exports (zero direct DuckDB/analyst DB access inside VSCodium).
    nb03_txt = (REPO_ROOT / "workspace" / "notebooks" / "03_higher_ed_assessment_survival_and_what_if.ipynb").read_text(encoding="utf-8")
    assert "pd.read_parquet(" in nb03_txt
    assert "duckdb.connect" not in nb03_txt


def test_rbac_ai_algorithms_sandbox_author_capability_and_schema_parity() -> None:
    """Verify ai_algorithms.sandbox_author capability composition, default persona boundaries, and JSON Schema parity."""
    roles = {r.role_id: r for r in default_rbac_starter_templates()}

    assert has_capability(roles["admin"].permissions, "ai_algorithms.sandbox_author") is True
    assert has_capability(roles["ir_analyst_user"].permissions, "ai_algorithms.sandbox_author") is False
    assert has_capability(roles["provost_user"].permissions, "ai_algorithms.sandbox_author") is False
    assert has_capability(roles["dean_eng_user"].permissions, "ai_algorithms.sandbox_author") is False

    # Composable role union grants capability when an institution attaches a custom ML/AI engineering role.
    custom_ai_eng = RoleDefinition(
        role_id="ai_sandbox_engineer",
        display_name="AI Sandbox Engineer",
        permissions=roles["ir_analyst_user"].permissions.model_copy(
            update={
                "workflows": WorkflowGatesMatrix(ai_algorithms_sandbox_author=True),
            }
        ),
    )
    merged = _merge_permissions([roles["ir_analyst_user"], custom_ai_eng], [])
    assert has_capability(merged, "ai_algorithms.sandbox_author") is True
    assert has_capability(merged, "unknown.capability") is False

    # Provision JSON Schema stays synchronized with Pydantic models.
    schema_on_disk = json.loads((REPO_ROOT / "deploy" / "schemas" / "eduoss.provision.schema.json").read_text(encoding="utf-8"))
    wf_props = schema_on_disk["$defs"]["WorkflowGatesMatrix"]["properties"]
    assert "ai_algorithms_sandbox_author" in wf_props
    assert EduossProvisionConfig.model_json_schema()["$defs"]["WorkflowGatesMatrix"]["properties"]["ai_algorithms_sandbox_author"] == wf_props["ai_algorithms_sandbox_author"]
