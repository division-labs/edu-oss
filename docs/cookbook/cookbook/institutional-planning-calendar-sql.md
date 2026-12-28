---
brief: Certified DuckDB SQL recipes querying dim_institutional_calendar and sem_institutional_calendar
  across academic, fiscal, and statutory cycles.
owner: Institutional Research & Strategic Planning
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# SQL Cookbook: Integrated Institutional Planning Calendar

`main_gold.dim_institutional_calendar` and `main_semantic.sem_institutional_calendar` extend `dim_academic_calendar` into a future-ready **Integrated Planning Driver** joinable by `calendar_date`, `term_code`, `calendar_quarter`, `fiscal_quarter`, `fiscal_year` (standard NACUBO/IPEDS ending-year convention: `Jul 2025 – Jun 2026` = `2026` / `FY26`), and `planning_cycle_code`.

!!! info "Rule-Driven Future Flexibility, Semester/Quarter/Trimester & Leap-Year Safety"
    `fct_institutional_planning_events` evaluates 4 declarative rule modes from `seed_institutional_planning_events.csv` (`ANNUAL_MONTH_DAY` with month-end leap-year clamping, `NTH_WEEKDAY` for floating holidays like MLK/Memorial/Labor/Thanksgiving, `TERM_RELATIVE` using semantic `FALL`/`WINTER`/`SPRING`/`SUMMER`/`MAJOR` season tokens + `calendar_system` (`SEMESTER`, `QUARTER`, `TRIMESTER`) matching `seed_fte_rules`, and `FIXED_DATE` for multi-year accreditation visits or Board votes). Override `--vars '{"calendar_system": "QUARTER", "fiscal_year_start_month": 9}'` in dbt for quarter/trimester or custom fiscal calendars without SQL changes.

## Copy-Paste DuckDB Recipes

=== "Where Are We Now? (Today / Any Date)"

    ```sql
    SELECT
        calendar_date,
        term_code,
        term_phase_code,
        days_from_census,
        calendar_quarter_label,
        fiscal_year_label,
        fiscal_quarter_label,
        planning_cycle_code,
        is_leap_year,
        is_campus_break_or_closure,
        survey_admin_instruments,
        survey_cooldown_instruments,
        active_planning_events_summary
    FROM main_semantic.sem_institutional_calendar
    WHERE calendar_date = CURRENT_DATE;
    ```

=== "Overlapping Events by Quarter or Planning Cycle"

    ```sql
    SELECT
        event_category,
        event_name,
        event_owner,
        start_date,
        end_date,
        cooldown_end_date,
        term_code,
        calendar_quarter_label,
        fiscal_quarter_label,
        planning_cycle_code
    FROM main_gold.fct_institutional_planning_events
    WHERE calendar_quarter_label = '2026-Q1'
       OR fiscal_quarter_label = 'FY26-Q3'
    ORDER BY start_date, event_category;
    ```

=== "Survey Frame & 30-Day Cooldown Conflict Check"

    ```sql
    SELECT
        instrument_code,
        term_code,
        start_date,
        end_date,
        cooldown_end_date,
        total_frame_n,
        eligible_sample_n,
        respondent_n,
        conflict_count,
        has_survey_cooldown_collision,
        has_break_overlap,
        conflict_details
    FROM main_gold.fct_survey_calendar_conflicts
    ORDER BY start_date DESC;
    ```

=== "Join Finance & Advancement on Unified Fiscal Year"

    ```sql
    SELECT
        c.fiscal_year,
        c.fiscal_year_label,
        f.campus_code,
        ROUND(
            SUM(CASE WHEN f.is_revenue THEN f.total_amount_usd ELSE 0 END),
            2
        ) AS total_revenue_usd
    FROM main_gold.mart_ipeds_finance_summary AS f
    INNER JOIN (
        SELECT DISTINCT fiscal_year, fiscal_year_label
        FROM main_gold.dim_institutional_calendar
    ) AS c
        ON f.fiscal_year = c.fiscal_year
    GROUP BY 1, 2, 3
    ORDER BY c.fiscal_year DESC, f.campus_code;
    ```
