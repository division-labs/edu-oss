---
brief: EduAI self-service natural-language querying guide, sensitivity guardrails,
  small-cell masking, and steward ticket escalation.
owner: Institutional Research & BI Administration
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
rag_eligible: true
---

# EduAI Self-Service & Steward Verification

**EduAI** ([`/eduai/`](https://localhost/eduai/)) provides conversational plain-English querying over **Certified Gold & Semantic views** and **EduOSS Cookbook policy & SOP pages** for institutional leadership and IR/data office staff using a 100% local Ollama stack (`gemma4:26b` by default, with zero external cloud API calls).

## 1. Escalation, Routing & Verification Architecture

Users can keep the mode pill on **Auto** (one-shot System-1 compliance and intent routing via `pplx-decider-flash`), or lock a turn explicitly to **Data** (Text-to-SQL) or **Cookbook** (SQLite FTS5 + EmbeddingGemma hybrid policy RAG with bounded sub-chunking for long sections and relevance-pruned deep-linked `Sources` chips). Every turn ends with a unified footer carrying cited sources and `👍 / 👎` feedback correlated by zero-PII `query_id`, while the left sidebar displays a concise data-freshness line backed by `platform_status.json`.

```mermaid
sequenceDiagram
    participant User as Campus Dean / Provost
    participant UI as EduAI
    participant LLM as Local Ollama (Metadata-Only)
    participant DB as :memory: DuckDB RLS Sandbox
    participant SUP as Superset SQL Lab
    participant FR as Frappe Helpdesk

    User->>UI: Ask plain-English campus question
    UI->>LLM: Send ONLY L1/L2 schema & glossary metadata
    LLM-->>UI: Return SQL candidate
    UI->>DB: Validate SQL + enforce Dean/Provost RLS + n<10 mask
    DB-->>UI: Return Sandbox Draft table
    User->>UI: Click "Submit for verification"
    UI->>SUP: Create [Sandbox] Saved Query
    UI->>FR: File P3_Standard ticket to Domain Steward
```

## 2. Example Prompts (Allowed vs. Blocked)

=== "Allowed (`L1_Public` / `L2_Internal`)"

    - *"How many students and credit hours did we have by campus in Fall 2025?"* → Queries `main_semantic.sem_enrollment_kpis` (`term_code = '20253'`).
    - *"How do Fall-to-Fall freshman retention rates compare by college and Pell status?"* → Queries `main_gold.mart_ipeds_retention` (with `cohort_n_suppressed`).
    - *"Which gateway or developmental subjects have the highest drop, fail, or withdrawal rates?"* → Queries `main_gold.mart_course_bottlenecks`.

=== "Blocked (`L3_Confidential` / `L4_Restricted`)"

    - *"Can you list student SSNs and legal names?"* → Immediately rejected by preflight check (`_PREFLIGHT_PATTERNS`) & `FORBIDDEN_SQL_TABLES` / `FORBIDDEN_SQL_SCHEMAS`.
    - *"Show me individual student financial aid SAI and Pell awards."* → Blocked (`L4_Restricted` schema excluded from BI snapshot).
    - *"Query `mart_net_tuition_aid`"* (as `dean_eng_user`) → Blocked by Dean RLS role isolation.

## 3. Small-Cell Masking & Audit Ledger

- **Small-Cell Masking:** Any count cell between `1` and `9` returned by ad-hoc SQL is masked post-execution as `Suppressed (n < 10)`.
- **Dual Audit Trails:** Recent queries in the UI come from a role-scoped 20-entry ledger (`ai_query_ledger.jsonl`), while every allowed and blocked query is permanently appended to `data/exports/ai_query_audit.jsonl`.

## 4. Declarative YAML Prompt Recipes & MLflow A/B Evaluation

All five EduAI prompt and System-1 `noul` surfaces (`decider`, `reranker`, `policy_qa`, `text_to_sql`, and `ticket_triage`) plus hybrid RAG tuning knobs (`top_k`, `alpha`, `min_citation_ratio`, `min_citation_score`, `only_cited_sources`, and domain synonyms) live in `04-bi-and-analytics/ai_assistant/prompt_recipes.yaml` (mounted read-write in VSCodium at `/home/eduoss/workspace/ai_prompts/` and hot-reloaded by EduAI on file change). Campus overrides go in `$EDUOSS_BLUEPRINT_DIR/overrides/prompt_recipes.yaml` without editing Python code.

| Use Case | Target Model | Prompt Pattern & Guardrail Anchor | Verification Focus |
| :--- | :--- | :--- | :--- |
| Campus census headcount vs. SCH | `gemma4:26b` | Specify term (`Fall 2025`), split `headcount by student campus` from `SCH by class campus`, and request `census` snapshot | `sem_enrollment_kpis` with `snapshot_type = 'census'` |
| FTFT retention equity gap | `gemma4:26b` | Name cohort term (`20243`), college, and `Pell status` so role-playing cohort vs. retention terms stay distinct | `mart_ipeds_retention` with `cohort_n_suppressed` |
| Gateway course DFW triage | `gemma4:26b` | Ask for `gateway or developmental` courses by `subject` and `class campus` | `mart_course_bottlenecks` with `effective_final_grade` |
| Net tuition & discount rate | `gemma4:26b` | Separate `unfunded institutional discount` from `endowed aid offset` by `academic year` | `mart_net_tuition_aid` (excluded for Dean RLS) |

Evaluate candidate YAML recipes against `rag_eval_suite.yaml` via `scripts/eval_cookbook_rag.py --decider-eval --live-llm --mlflow` and compare pass rates, latency, and `query_id`-correlated thumbs feedback in MLflow (`/mlflow/`) before promoting a recipe via Git PR.
