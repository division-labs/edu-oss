## Summary

- **Phase:** <!-- e.g., Phase 2: ELT & Orchestration -->
- **Related Milestone / Issue:**

## Changes Made

-

## Verification & Quality Gates

- [ ] Target issue body and all harmonization/UX comments reviewed before implementation (`gh issue view <num> --comments`)
- [ ] SQL linted (`sqlfluff`)
- [ ] dbt models and schema/singular tests pass (`dbt build`)
- [ ] FERPA / RLS / small-cell suppression rules verified where applicable
- [ ] Governance metadata or SOPs updated (if definitions or pipelines changed)
- [ ] Single source of truth used (shared contracts, registries, tokens, and secret/env helpers without duplicated constants)
- [ ] Post-PR consistency and Pydantic v2 composability reviewed against sibling modules
- [ ] Database and tier portability preserved (`INGESTION_TARGET=lakehouse` remains Postgres-free and Tier 1/2 builds pass without Tier 3 sources)
- [ ] Multi-calendar and multi-UNITID neutrality checked (no `%3`, raw `term_seq` offsets, `SEMESTER`-only joins, or single-`UNITID` assumptions)
- [ ] Official tool and vendor documentation verified for new connector, SQL macro, or export plumbing
- [ ] Actual workflow simulation verified where applicable (real CLI command sequence, Playwright UI click/save/reload flow, or Mailpit email roundtrip) with modular, domain-scoped test files
