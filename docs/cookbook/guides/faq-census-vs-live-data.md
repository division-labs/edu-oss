# FAQ: Why Doesn't This Dashboard Match Banner / Live SIS Today?

> **Audience:** Campus Leadership, Deans, Advisors, Budget Officers  
> **Owner:** Institutional Research & University Registrar  
> **Scope:** Census freezes vs. live transactional SIS screens

## Short Answer

Certified IR dashboards intentionally use **point-in-time Census Snapshots** or **overnight lakehouse refreshes** rather than live transactional queries against registration tables.

## Common Reasons Numbers Differ

1. **10th-Day Census Freeze vs. Live Enrollment:** Official enrollment, retention, and IPEDS/state numbers freeze on census day so retroactive drops or late major changes do not rewrite history.
2. **Nightly Batch Refresh Timing:** Operational dashboards reflect data as of the prior night's ELT run (`updated_at` watermark).
3. **Metric Variant Differences:** Confirm whether you are comparing *IPEDS Official Census Headcount*, *State Funding Headcount*, or *Daily Operational Headcount* in the OpenMetadata Business Glossary.
4. **Small-Cell Suppression (`n < 10`):** Subgroup totals below 10 are suppressed in public/broad views to comply with FERPA.
