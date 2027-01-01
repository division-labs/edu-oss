"""Workflow tests for database-agnostic IDE schema discovery, stdio MCP server, and A/B harness."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.contracts.schema_discovery import SchemaDiscoveryConfig
from eduoss.core.clients import open_duckdb
from eduoss.core.schema_discovery import (
    build_schema_discovery_config_from_env,
    describe_dataset,
    discover_datasets_with_meta,
    render_static_schema_catalog,
)
from eduoss.ops.ide_schema_mcp import MCP_PROTOCOL_VERSION, McpSurfaceMode, build_mcp_tools, serve_stdio
from eduoss.verify.eval_ide_schema import run_ab_evaluation


def _seed_lakehouse_workspace(tmp_path: Path) -> tuple[SchemaDiscoveryConfig, Path, Path]:
    """Create a zero-Postgres `:ro` DuckDB snapshot + Parquet export directory with restricted schemas."""
    db_path = tmp_path / "bi.duckdb"
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)

    with open_duckdb(db_path, read_only=False) as con:
        con.execute("CREATE SCHEMA main_gold")
        con.execute("CREATE SCHEMA raw_sis")
        con.execute(
            "CREATE TABLE main_gold.mart_course_bottlenecks (term_code VARCHAR, class_campus_code VARCHAR, enrollment_n BIGINT)"
        )
        con.execute("INSERT INTO main_gold.mart_course_bottlenecks VALUES ('202510', 'MAIN', 420)")
        con.execute("CREATE TABLE raw_sis.sis_person_identity (student_id VARCHAR, ssn_hash VARCHAR)")
        con.execute(
            f"COPY (SELECT 'k1'::VARCHAR AS student_key, 0.85::DOUBLE AS pred_prob) TO '{exports_dir / 'dfw_scores.parquet'}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        con.execute(
            f"COPY (SELECT 'secret'::VARCHAR AS ssn) TO '{outside_dir / 'restricted.parquet'}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    cfg = build_schema_discovery_config_from_env(
        env={
            "DUCKDB_PATH": str(db_path),
            "EDUOSS_WORKSPACE_EXPORTS_DIR": str(exports_dir),
            "EDUOSS_IDE_ALLOWED_SCHEMAS": "gold,raw_sis",
            "EDUOSS_IDE_SCHEMA_DISCOVERY_MODE": "mcp_single",
        },
        workspace_root=tmp_path,
    )
    return cfg, db_path, exports_dir


def test_schema_discovery_metadata_only_confinement_and_zero_postgres(tmp_path: Path) -> None:
    """Verify DuckDB `:ro` + Parquet footer discovery excludes `raw_sis` and confines paths strictly."""
    cfg, _db_path, exports_dir = _seed_lakehouse_workspace(tmp_path)
    assert "raw_sis" not in cfg.allowed_schemas
    assert "main_gold" in cfg.allowed_schemas

    listed = discover_datasets_with_meta(cfg)
    targets = {d.target for d in listed.datasets}
    assert "main_gold.mart_course_bottlenecks" in targets
    assert str((exports_dir / "dfw_scores.parquet").resolve()) in targets
    assert not any("raw_sis" in t for t in targets)

    pq_detail = describe_dataset(cfg, "dfw_scores.parquet")
    assert [c.name for c in pq_detail.columns] == ["student_key", "pred_prob"]
    assert pq_detail.columns[1].data_type == "DOUBLE"
    pq_rel_detail = describe_dataset(cfg, "exports/dfw_scores.parquet")
    assert pq_rel_detail.dataset.target == pq_detail.dataset.target

    duck_detail = describe_dataset(cfg, "main_gold.mart_course_bottlenecks")
    assert [c.name for c in duck_detail.columns] == ["term_code", "class_campus_code", "enrollment_n"]

    with pytest.raises(PermissionError):
        describe_dataset(cfg, "raw_sis.sis_person_identity")
    with pytest.raises(PermissionError):
        describe_dataset(cfg, "../outside/restricted.parquet")

    # Symlink escape inside exports must also fail closed.
    escape_link = exports_dir / "escape.parquet"
    escape_link.symlink_to(tmp_path / "outside" / "restricted.parquet")
    with pytest.raises(PermissionError):
        describe_dataset(cfg, str(escape_link))

    catalog_path = tmp_path / "catalog.md"
    catalog_text = render_static_schema_catalog(cfg, output_path=catalog_path)
    assert catalog_path.is_file()
    assert "mart_course_bottlenecks" in catalog_text
    assert "dfw_scores.parquet" in catalog_text
    assert "raw_sis" not in catalog_text


def test_stdio_mcp_handshake_single_and_split_modes(tmp_path: Path) -> None:
    r"""Drive full Twinny JSON-RPC 2.0 stdio handshake and tool calls in both `single` and `split` modes."""
    cfg, _db_path, _exports_dir = _seed_lakehouse_workspace(tmp_path)

    mode_cases: tuple[tuple[McpSurfaceMode, list[str]], ...] = (
        ("single", ["discover_schema"]),
        ("split", ["list_datasets", "describe_schema"]),
    )
    for mode, expected_names in mode_cases:
        specs = build_mcp_tools(mode)
        assert [t["name"] for t in specs] == expected_names
        assert all(len(str(t["description"])) <= 200 for t in specs)

    requests = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": MCP_PROTOCOL_VERSION}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "discover_schema", "arguments": {"target": "exports"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "discover_schema", "arguments": {"target": "main_gold.mart_course_bottlenecks"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "discover_schema", "arguments": {"target": "../../outside/restricted.parquet"}}}),
        ]
    ) + "\n"
    out_buf = io.StringIO()
    assert serve_stdio(cfg, mode="single", stdin=io.StringIO(requests), stdout=out_buf) == 0

    replies = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5, 6]
    assert replies[0]["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert replies[1]["result"] == {}
    assert [t["name"] for t in replies[2]["result"]["tools"]] == ["discover_schema"]

    exports_payload = json.loads(replies[3]["result"]["content"][0]["text"])
    assert exports_payload["count"] == 1
    assert "dfw_scores.parquet" in exports_payload["datasets"][0]["dataset_name"]

    schema_payload = json.loads(replies[4]["result"]["content"][0]["text"])
    assert [c["name"] for c in schema_payload["columns"]] == ["term_code", "class_campus_code", "enrollment_n"]

    assert replies[5]["result"]["isError"] is True


def test_offline_ab_schema_evaluation_invariants() -> None:
    """Verify the reproducible A/B evaluator runs cleanly offline across all 3 arms."""
    summaries = run_ab_evaluation(live_llm=False, prefer_real=False)
    by_arm = {s.arm: s for s in summaries}
    assert set(by_arm.keys()) == {"static_catalog", "mcp_single", "mcp_split"}
    assert by_arm["mcp_single"].mcp_tool_count == 1
    assert by_arm["mcp_split"].mcp_tool_count == 2
    assert by_arm["mcp_single"].tool_schema_chars < by_arm["mcp_split"].tool_schema_chars
    assert by_arm["mcp_single"].exec_pass_count == by_arm["mcp_single"].cases_total
    assert by_arm["mcp_split"].exec_pass_count == by_arm["mcp_split"].cases_total
    # Static startup catalog misses the mid-session fresh Parquet export.
    assert by_arm["static_catalog"].exec_pass_count < by_arm["static_catalog"].cases_total
