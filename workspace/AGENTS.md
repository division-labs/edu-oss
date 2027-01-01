# AGENTS.md: Analyst Workspace (`workspace/` / `projects/`)

Applies to SQL recipes, notebooks, and algorithm plugins in this folder (`projects/` in `/ide/`, `workspace/` on host).

## Rules
- `sql/`: write lowercase DuckDB SQL (`.sqlfluff`, max line length `120`). Export slices as Zstd Parquet (`COPY (WITH ... SELECT ...) TO '/exports/ml/<name>.parquet' (FORMAT PARQUET, COMPRESSION ZSTD)` for Tabularis or `/home/eduoss/workspace/exports/<name>.parquet` in the IDE, keeping `WITH` inside `COPY (...)`). Omit small-cell suppression (`n < 10`) unless building a public statutory publication.
- `notebooks/`: read Zstd Parquet or read-only DuckDB (`DUCKDB_PATH`), enforce temporal train/holdout splits without future leakage, calibrate probabilities, and evaluate Fairlearn parity without passing protected attributes as features.
- `algorithms/`: keep `chunk_section`, `fuse_candidates`, `rerank_hits`, and `pack_context` in plain JSON-serializable Python (`dict` / `list[dict]`). Never fabricate `page_path`, `anchor`, `url`, or content.

## Verify
- SQL lint (from this directory): `sqlfluff lint --templater raw --config .sqlfluff <sql_file>`
- Python lint (from this directory): `ruff check algorithms/`
- Offline RAG benchmark (Compose with `/app/eduoss` mounted or host repo): `python -m eduoss.verify.eval_rag --stage <stage> --plugin <plugin_path> --mlflow`
