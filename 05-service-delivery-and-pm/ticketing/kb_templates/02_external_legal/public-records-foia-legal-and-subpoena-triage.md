---
title: "Public Records (FOIA / Sunshine Laws), Legal & Subpoena Triage"
order: 1
visibility: "Private"
---

Public records requests, subpoenas, and legal inquiries carry strict statutory timelines and legal review obligations. Institutional Research partners closely with the **Office of General Counsel** and the **Public Records Office** to support timely, accurate, and legally compliant responses.

## Immediate Routing Rule

Do not fulfill a public records request, FOIA/Sunshine Law inquiry, attorney letter, or subpoena directly from a Helpdesk ticket.

1. **Preserve the Statutory Clock:** Log the exact date and time the request arrived and route it immediately to the **Public Records Office / Office of General Counsel** (`{{PUBLIC_RECORDS_EMAIL}}`).
2. **Send a Courteous Handoff Reply:** Let the requester know their message has been forwarded to the university's Public Records Office so their statutory clock is honored from the day of receipt.
3. **Notify the IR Director:** Escalate the ticket to `P2_Urgent` and tag the owning Domain Steward so we stand ready once General Counsel confirms scope.

## Key Principles for Staff Preparing Records

| Principle | Practical Guidance |
| :--- | :--- |
| Existing Records vs. New Analysis | Public records laws generally cover existing records rather than requiring staff to create brand-new statistical studies. Confirm exact scope with General Counsel before writing new queries. |
| FERPA Redaction Before Release | Personally identifiable student information (`34 CFR Part 99`) and small cells (`n < 10`, including complementary cells) must be reviewed and redacted as required by law before release. |
| Official Frozen Snapshots | When responsive records reflect institutional enrollment or outcomes, cite the official `snapshot_version` and census date rather than ad-hoc live extracts. |
| Preservation Holds | If a legal hold or subpoena is received, immediately preserve relevant snapshots, manifests, and audit logs without altering historical records. |

## Local Customization Checklist

Campuses deploying EduOSS should update the bracketed contacts in this article and the matching Saved Reply (`External Routing: Public Records (FOIA)`) under `05-service-delivery-and-pm/ticketing/kb_templates/` to reflect:

- Local Public Records / FOIA Officer name, email, and intake portal URL
- State statutory acknowledgment and fulfillment deadlines (for example, 3 to 5 business days)
- Office of General Counsel escalation email for subpoenas and litigation holds
