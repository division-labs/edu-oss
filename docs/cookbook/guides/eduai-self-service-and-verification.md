# EduAI Self-Service & Steward Verification

**EduAI** ([`http://127.0.0.1:8502/`](http://127.0.0.1:8502/)) provides conversational plain-English querying over **Certified Gold & Semantic views** using a 100% local Ollama LLM (`gemma4:26b` by default — zero external cloud API calls).

## 1. Escalation & Verification Architecture

```mermaid
sequenceDiagram
    actor User as Campus Dean / Provost
    participant UI as EduAI (:8502)
    participant LLM as Local Ollama (Metadata-Only)
    participant DB as :memory: DuckDB RLS Sandbox
    participant SUP as Superset SQL Lab (:8088)
    participant FR as Frappe Helpdesk (:8089)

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
