# Certified SQL & Analytics Cookbook

Test. All SQL recipes in this section run **directly against the Certified BI DuckDB snapshot** (`data/bi/university_lakehouse_bi.duckdb` / Superset connection `eduoss_duckdb_bi`) or via **EduAI** (`/eduai/`). Every table here is **`L1_Public`** or **`L2_Internal`**, excludes `L3`/`L4` student PII, and enforces `n < 10` FERPA small-cell masking. For read-only IR Analyst unit-record work (`eduoss_duckdb_analyst`: `main_snapshots` frozen milestones + `main_silver` overnight Silver), see [Superset BI & RLS](superset-bi-and-rls.md); for zero-download Tabularis → Zstd Parquet (`/exports/ml`) → VSCodium handoffs, see [Engineer Onboarding](../onboarding/new-analytics-engineer.md).

## Term Codes, Campuses & Colleges Reference

| Dimension | Valid Values in `edu-oss` | Notes |
| :--- | :--- | :--- |
| **Term Code (`YYYY[1|2|3]`)** | `1` = Spring, `2` = Summer, `3` = Fall | Example: **`20253`** = Fall 2025, `20261` = Spring 2026 |
| **Campus Codes** | `CAMP_01`, `CAMP_02`, `CAMP_03`, `CAMP_ONL` | `CAMP_01` (Main), `CAMP_02` (North), `CAMP_03` (South), `CAMP_ONL` (Online) |
| **College Codes** | `ARTS`, `BUS`, `EDU`, `ENG`, `HLTH` | Enforced by Superset & EduAI RLS for Dean roles (`ENG`, `ARTS`) |
| **Snapshot Rule** | `snapshot_type = 'census'`, `snapshot_version = 1` | Always filter `snapshot_type = 'census'` for official reporting |

<div class="grid cards" markdown>

-   :lucide-bar-chart-2:{ .lg .middle } **Enrollment, SCH & Census Totals**

    ---

    Unduplicated headcount by student campus, instructional SCH by class campus, and CDS C1 admissions funnel.

    [Open Enrollment Recipes](enrollment-and-census-sql.md)

-   :lucide-git-compare:{ .lg .middle } **Retention, Grad & Equity Gaps**

    ---

    FTFT retention by college & Pell status, 150% 6-year graduation, and reading `suppression_status`.

    [Open Retention Recipes](retention-and-grad-sql.md)

-   :lucide-sliders-horizontal:{ .lg .middle } **Gateway DFW & Net Tuition**

    ---

    Course-level DFW bottlenecks (`MATH`, `CHEM`, `ENGL`) and Net Tuition Revenue (`UNRESTRICTED_OP` vs `RESTRICTED_ENDOW`).

    [Open DFW & NTR Recipes](dfw-and-net-tuition-sql.md)

-   :lucide-shield:{ .lg .middle } **Superset BI & Role-Level Security**

    ---

    Explore the 6-tab Executive Dashboard, 6 SQL Lab Saved Queries, and Dean RLS boundaries.

    [Open Superset BI Guide](superset-bi-and-rls.md)

</div>

Card GridEdit cards inline · syncs live with Split & Markdown+ Add Card×DescriptionUnduplicated headcount by student campus, instructional SCH by class campus, and CDS C1 admissions funnel.Footer LinksIcon Token×DescriptionFTFT retention by college & Pell status, 150% 6-year graduation, and reading `suppression_status`.Footer LinksIcon Token×DescriptionCourse-level DFW bottlenecks (`MATH`, `CHEM`, `ENGL`) and Net Tuition Revenue (`UNRESTRICTED_OP` vs `RESTRICTED_ENDOW`).Footer LinksIcon Token×DescriptionExplore the 6-tab Executive Dashboard, 6 SQL Lab Saved Queries, and Dean RLS boundaries.Footer LinksIcon Token
