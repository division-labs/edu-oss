# Phase 5: Service Delivery (ITSM), Knowledge Bases & Agile PM

- **Tick-Tock Cadence:** Term 2 (`Tock` — Stand-Up Signoff) → Term 4 (`Assess` — Operations & SLA Signoff)
- **Architectural & Operational Rationale:** Even the strongest data warehouse stalls when an IR team's weekly capacity is consumed by unscheduled ad-hoc data pulls. Clear SLA tiers, structured intake forms, a searchable Zensical knowledge base addressing recurring questions upfront (such as why certified census figures differ from live Banner screens), and Kanban WIP limits protect both statutory deadlines and analyst focus.

---

## Directory Layout

```text
05-service-delivery-and-pm/
├── README.md                                  # This guide, 4-Tier SLA Matrix & deliverable checklist
├── ticketing/
│   ├── intake_schemas.yaml                    # Frappe Helpdesk structured intake & SLA schemas
│   ├── frappe_client.py                       # Shared fail-closed Frappe REST client (tickets, comments, upserts)
│   ├── frappe_webhook_router.py               # Dagster quarantine & restatement ticket router
│   ├── configure_email.py                     # Frappe inbound/outbound SMTP & FERPA intake risk screening
│   ├── configure_oidc.py                      # Frappe Social Login Key / OIDC SSO provisioning
│   ├── survey_calendar_guard.py               # 30-day Campus Human-Subjects Survey cooldown & blackout guard
│   ├── build_cookbook.py                      # Builds Zensical Data Cookbook (/cookbook/) from kb-sops/ & glossary
│   ├── cookbook_builder/                      # Modular Cookbook site builder package
│   │   ├── assets.py                          # Assembles brand-token CSS & JS editor partials
│   │   ├── manifests.py                       # Editable/generated page allowlists, custom tabs & slot limits
│   │   ├── markdown_utils.py                  # Shared fence-aware section, checklist, table-cap & Mermaid helpers
│   │   ├── site.py                            # Input fingerprinting (recursive templates/) & atomic Zensical build
│   │   └── templates/                         # Ordered CSS (css/) & JS (js/) partials + zensical.toml.tmpl
│   ├── kb_desk_loader.py                      # Pydantic v2 Helpdesk KB loader, per-file campus overlay & TipTap HTML renderer
│   ├── kb_templates/                          # Version-controlled 4-category Helpdesk KB policies & 1-click Saved Replies
│   └── seed_frappe_helpdesk.py                # Provisions teams, users, SLAs, 4-category KB, Saved Replies, Kanban & PM Dashboard
├── kb-sops/
│   ├── SOP-01-IPEDS-Fall-Enrollment.md        # Annual IPEDS Fall Enrollment runbook
│   ├── Policy-Data-Request-Prioritization.md  # Public campus prioritization & SLA policy
│   ├── Onboarding-New-Analytics-Engineer.md   # 30-60-90 day onboarding checklist
│   └── FAQ-Census-vs-Live-Data.md             # Deflection guide for Banner vs. dashboard deltas
└── roadmap/
    └── campus_source_onboarding_roadmap.md    # Scrumban WIP board & vendor-neutral source onboarding template
```

---

## 4-Tier SLA Matrix

| Priority Tier | Request Category | First Response | Target Resolution | Approval / Escalation |
| :--- | :--- | :--- | :--- | :--- |
| **P1 – Critical** | Pipeline outage during registration/census; FERPA data exposure | ≤ 1 Business Hr | ≤ 4 Business Hrs | Auto-page Director & ISO |
| **P2 – Urgent** | President/Board/Provost briefing or statutory federal/state deadline | ≤ 4 Business Hrs | 1–2 Business Days | Director triage & WIP swap |
| **P3 – Standard** | Ad-hoc departmental pull; grant support; dashboard access | ≤ 1 Business Day | 5–7 Business Days | Data Steward FERPA sign-off |
| **P4 – Strategic** | New SaaS integration, enterprise dashboard, predictive model | Scheduled Intake | Quarterly / Sprint Roadmap | Executive Data Committee |

---

## Projects & SOP Cycle Workflow (`/projects/`)

`/projects/` connects strategic Epics, recurring statutory SOP cycles, daily Frappe / Kanban tickets, and Cookbook runbooks into one bidirectional loop without adding another container.

1. **Plan & Schedule (`Roadmap`):** Create Epics manually (`+ New Epic`) or launch a recurring runbook from `SOP Cycles`. Epics group by academic term on the date-aligned Timeline alongside institutional calendar milestones, support drag/resize rescheduling (syncing `custom_start_date` and `custom_due_date` back to linked Frappe tickets), and track prerequisite dependencies with cycle detection.
2. **Execute Across Consoles (`Frappe`, `Kanban`, `Cookbook`):** Launching a cycle from either `/projects/` (`SOP Cycles`) or `/cookbook/` (`Start Cycle Run`) produces the same idempotent triplet: one Epic, one Frappe / Kanban tracking ticket stamped with `custom_epic_id`, and one `cycle_runs` audit record. Analysts work tickets in Frappe / Kanban (any ticket carrying `custom_epic_id` auto-surfaces on its Epic) and check off SOP steps in-place via per-Epic SQLite state (`epic_checklist_state`) so shared Cookbook templates stay clean for future cycles.
3. **Collaborate Safely (Edit Locks & Custody):** Opening an Epic drawer to read takes no lock. Editing lazily acquires a shared SQLite WAL lease (`window.EduOssEditLock`, reused across Projects and Cookbook) that releases automatically after 60 seconds of inactivity. If another person saves while you stepped away, clean drawers refresh quietly in place, while drawers with unsaved edits preserve your text and offer `Copy mine & refresh` or `Refresh` without forced reloads. Admins can take over abandoned locks, `statutory_permanent` Epics are archive-only (`403` on hard delete), deleting non-statutory Epics unlinks Frappe tickets non-destructively (`custom_epic_id = ""`), and `EDUOSS_STATE_MODE=gitops_locked` enforces read-only UI custody while keeping JSON/CSV exports open.
4. **Calibrate & Report (`Work Report`, `Effort Scales`):** `Work Report` aggregates flow-derived active time, on-hold wait time, category FTE share, and requesting-unit volume across `Month`, `Term`, `Fiscal Qtr`, and `Fiscal Year` slices with small-bucket grouping and zero individual rankings (exportable as CSV or hash-chained JSON snapshot). Admins customize opt-in effort bands, units, governed tags, and cross-office/vendor coordination buffers inline under `Effort Scales`.

---

## Deliverables Checklist

- [x] **Ticketing, Intake Triage, Helpdesk Policy Desk & Zensical Cookbook Synergy (`ticketing/`):** Declarative YAML/JSON schemas (`ticketing/intake_schemas.yaml`), unified `deploy/docker-compose.prod.yml` **Frappe Helpdesk `v16.4.0`** (`redis:8-alpine` RediSearch, `/help/` Customer Portal + `/helpdesk/` Agent Desk + `/kanban/` Kanban v2) + **Zensical Cookbook** (`/cookbook/`), version-controlled Helpdesk policy and response desk (`ticketing/kb_templates/` + `ticketing/kb_desk_loader.py`) separating Data Reference (`/cookbook/`) from Service Desk Craft (4 structured Frappe KB categories, TipTap-clean HTML rendering, per-file `EDUOSS_BLUEPRINT_DIR` overlays, `ui_managed` non-clobbering sync, and 1-click `HD Saved Reply` templates grounded in AIR, FERPA, GLBA/FTI, Common Rule, FOIA, and ITIL 4), `build_cookbook.py` Data Cookbook generator, `seed_frappe_helpdesk.py`, and Dagster `quarantine_*` webhook router (`ticketing/frappe_webhook_router.py`).
- [x] **Team & Campus Knowledge Base (`kb-sops/`):** Authored production-ready Markdown SOPs committed in Git, built into the **Zensical Data Cookbook (`/cookbook/`)** and cross-linked from Frappe Helpdesk KB deflection articles:
  - [`kb-sops/SOP-01-IPEDS-Fall-Enrollment.md`](./kb-sops/SOP-01-IPEDS-Fall-Enrollment.md)
  - [`kb-sops/Policy-Data-Request-Prioritization.md`](./kb-sops/Policy-Data-Request-Prioritization.md)
  - [`kb-sops/Onboarding-New-Analytics-Engineer.md`](./kb-sops/Onboarding-New-Analytics-Engineer.md)
  - [`kb-sops/FAQ-Census-vs-Live-Data.md`](./kb-sops/FAQ-Census-vs-Live-Data.md)
- [x] **Scrumban, Projects Workspace & Onboarding Template (`roadmap/`, `/projects/`):** Authored [`roadmap/campus_source_onboarding_roadmap.md`](./roadmap/campus_source_onboarding_roadmap.md) with Kanban WIP limits (`WIP Limit: 2/analyst`), configurable work-day effort bands, and a vendor-neutral source onboarding template, paired with the native zero-extra-container **Projects** workspace (`/projects/`, `04-bi-and-analytics/ai_assistant/projects_{store,api,ui}.py`) unifying Epics, date-aligned term-card Gantt timelines, declarative `sop_specs.yaml` SOP Cycles, linked Frappe tickets, in-place Cookbook SOP checkboxes, pluggable effort scales, and zero-blame executive Work Reports.
- [x] **7-Day Kanban Sweep, 365-Day SQL/WORM Archive & Statutory Retention Engine (`deploy/retention_policy.json`, `scripts/retention_engine.py`):** Daily Dagster sweep (`0 2 * * *`) moves `Closed` tickets untouched for 7 days to Frappe's warm `Archived` status (preserving `Frappe Kanban`'s exact 5 columns and resetting the clock on reopen), followed by a 365-day lossless sweep into `archive_itsm.{tickets,communications,attachments}` DuckDB/Parquet + MinIO WORM with SHA-256 parity and annual FY-close Disposition Review Manifests (`report_only` default, unconditional `FRCP 37(e)` / `34 CFR 99.10(e)` / `34 CFR 668.24(e)(3)` Legal Holds, and dual-control hash-chained NIST SP 800-88 Certificates of Destruction).

---

## Reference Frameworks & Stakeholder Alignment

- **Frameworks & Texts:** DeGrandis (2022) *Making Work Visible*; Fournier (2017) *The Manager's Path* (Ch. 6–8); ITIL 4 & Atlassian ITSM Practice Guides.
- **Stakeholder Value (IR & Technical Staff):** Demonstrates how WIP limits, structured intake, and Zensical Data Cookbook self-service deflect unplanned work and protect analytical focus.
