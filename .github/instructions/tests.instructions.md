---
applyTo: "**/tests/**/*.py,eduoss/verify/*.py"
---

# Modular Test & Real-Workflow Simulation Guidelines

- **Mimic Actual Workflows:** Design tests to exercise real end-to-end operator and user workflows instead of isolated mock-only assertions:
  - **CLI & Pipelines:** Invoke real `python -m eduoss`, `eduoss.governance.reconcile`, `dbt`, or `dlt` commands against temp DuckDB/SQLite/CSV fixtures or active Compose stacks.
  - **Browser UI:** Drive real multi-step Playwright clicks, form edits, toggle saves, and page reloads via `python -m eduoss.verify.portal_e2e` across personas and viewports.
  - **Email & Alerts:** Send real SMTP messages to `mailpit:1025`, verify Frappe `HD Ticket` creation and Dagster sensor roundtrips via `python -m eduoss.verify.diamond_e2e`, and assert `standup` rejects `mailpit_demo`.
- **Assert Invariants, Not Mutable Counts:** Never pin tests to exact table, model, entity, or asset counts (`== 12`, `== 36`) that break as the framework grows. Assert monotonicity (`t1 < t2 < t3`), schema/parity contracts, and behavioral outcomes instead.
- **Domain-Scoped Modular Files:** Keep test suites split cleanly by domain and extract shared fixtures/helpers rather than letting a single test file bloat across unrelated subsystems.
- **No Issue-Number Pins:** Keep test names, docstrings, and comments decoupled from GitHub issue numbers.
