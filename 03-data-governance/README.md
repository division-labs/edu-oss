# Phase 3: Data Governance, Fragmented Data Systems & Compliance

- **Tick-Tock Cadence:** Term 3 (`Tock` — Shadow Signoff)
- **Phase Milestone:** `phase-3-governance-openmetadata`
- **Architectural & Operational Rationale:** Even the cleanest ELT pipeline fails if administrative offices guard separate definitions of institutional truth. When the Registrar, Bursar, and Institutional Research bring different numbers to the same leadership meeting, confidence in every downstream chart erodes. Grounded in higher-education coupling research (*Trinidad et al., 2024*) and integrated planning principles of **horizontal alignment** (*"Alignment Up, Down, and Sideways"*; SCUP, 2024), taking stock of cross-unit data silos and pairing OpenMetadata column-level lineage with shared glossary variants and orthogonal Sensitivity (`L1`–`L4`) and FERPA (`T1`–`T4`) tags turns quiet data silos into transparent, campus-wide agreements.

---

## Directory Layout

```text
03-data-governance/
├── README.md                                  # This guide & deliverable checklist
├── Data-Governance-Charter-and-FERPA-Policy.md # Executive Charter, L1-L4 Sensitivity & AI guardrails
├── openmetadata/
│   └── governance-sync                        # OpenMetadata runs in deploy/docker-compose.prod.yml (/governance/)
├── scripts/
│   ├── load_openmetadata_governance.py        # Syncs Stewards, Glossary, Lineage, DQ, APIs & Users
│   ├── om_http_client.py                      # Reusable OpenMetadata REST client & auth helper
│   ├── om_profiler_and_dq.py                  # OpenMetadata test definitions, DQ suites & MAD drift sync
│   └── sync_column_governance.py              # Syncs column-level classification & dbt governance metadata
├── glossary/
│   ├── column_governance_catalog.yaml         # Governed column-level descriptions & classification catalog
│   ├── higher_ed_business_glossary.yaml       # Governed institutional definitions + variants & owners
│   └── ferpa_classification_tags.yaml         # Orthogonal L1-L4 Sensitivity & T1-T4 FERPA taxonomy
└── tests/
    └── test_glossary_semantic_parity.py       # Glossary-to-Semantic-Layer CI parity gate
```

---

## Deliverables Checklist

- [x] **OpenMetadata Deployment, Ownership & Automated Lineage (`openmetadata/` + `scripts/load_openmetadata_governance.py`):**
  - Unified OpenMetadata OSS deployment in `deploy/docker-compose.prod.yml` (behind Caddy + `oauth2-proxy` at `/governance/` with automatic `openmetadata-migrate` pre-start and ephemeral `eduoss-bootstrap seed-openmetadata`), plus full REST governance sync registering Domain Steward teams as OpenMetadata `owners`, `ir_analyst` as glossary `reviewers`, Domains, Data Products, Postgres OLTP + Bronze `raw_external` + dbt Medallion lineage, Superset charts/dashboards, governed queries, and external APIs.
- [x] **Higher-Ed Business Glossary & All-Gold/Semantic CI Parity Gate (`glossary/` + `tests/test_glossary_semantic_parity.py`):** Published governed institutional definitions with explicit named variants (`headcount_by_student_campus` vs. `sch_by_class_campus`, `headcount_primary_plan` vs. `headcount_all_plans_duplicated`, `amended_grade` vs. `final_grade`, `UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW` aid), formulas, snapshot rules, `ferpa_tier`, `sensitivity_level`, and canonical Domain Owners in `glossary/higher_ed_business_glossary.yaml` (extensible as campus governance grows), enforced by CI parity across **all** Gold (`ir`, `federal`, `cds`) and `semantic` models.
- [x] **Dual-Axis Classification (`Sensitivity` `L1`–`L4` + Orthogonal `FERPA` `T1`–`T4`) (`glossary/ferpa_classification_tags.yaml`):**
  - Enforces mutually exclusive 4-level statute-agnostic `Sensitivity` (`L1_Public`, `L2_Internal`, `L3_Confidential`, `L4_Restricted`) alongside orthogonal 4-tier statutory `FERPA` tags (`T1_Non_FERPA`, `T2_Deidentified_Suppressed`, `T3_Directory_Info`, `T4_FERPA_Record`, with `has_ferpa_directory_opt_out` reverting `T3` to `T4_FERPA_Record` and escalating Sensitivity to `L3_Confidential`), propagated into dbt `schema.yml`, OpenMetadata (including column-level `T3_Directory_Info` on `sis_person_identity` & `stg_sis__students`), Superset, and EduAI.
- [x] **Cross-Silo Governance Charter (`Data-Governance-Charter-and-FERPA-Policy.md`):** Established Executive Data Committee, Owner/Steward/Custodian RACI boundaries, Dual-Axis Classification standard, escalation paths, dual-control snapshot restatement policy, and metadata-only AI/LLM guardrails.

---

## Research Foundations & Stakeholder Alignment

- **Research & Frameworks:** Trinidad et al. (2024) *Simultaneous Tight and Loose Coupling in Higher Education Data Use*; EDUCAUSE (2023) *Data Governance Action Plan*; AIR (2016) *Statement of Aspirational Practice*; SCUP (2024) *Hallmarks of Integrated Planning* (horizontal & vertical alignment).
- **Stakeholder Value:**
  - **Provost, Deans & Faculty:** Establishes a governed Higher-Ed Business Glossary reconciling conflicting campus definitions.
  - **CIO & Central IT:** Provides OpenMetadata column-level lineage and orthogonal `Sensitivity` (`L1`–`L4`) + `FERPA` (`T1`–`T4`) classification tags.
