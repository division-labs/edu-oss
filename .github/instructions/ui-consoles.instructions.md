---
applyTo: "04-bi-and-analytics/ai_assistant/*_ui.py,05-service-delivery-and-pm/ticketing/cookbook_builder/**,eduoss/core/brand_tokens.py"
---

# UI Console & Design System Guidelines

- **Single Token Source:** Pull palette colors, status indicators, and shell geometry from `eduoss/core/brand_tokens.py` (`BRAND_PALETTE`, `render_workspace_shell_css`, `render_health_dot_css`, `render_corner_trigger_css`) rather than duplicating hex values or layout rules per console.
- **Service URL Resolution:** Build all console, ticket, and email links with `eduoss/core/urls.py` (`resolve_service_url(service, path, context="browser"|"ticket"|"email")`) so path-mode browser links stay strictly root-relative (`/sso/frappe?rd=...`, `/cookbook/...`, `/superset/...`, `/sqllab/...`) and never leak `https://localhost/...` or double subpaths onto LAN/remote browsers.
- **Flat Matte & Zero-Jitter UX:** Keep status dots flat and matte (no gloss, glow, or shadow), use `font-variant-numeric: tabular-nums` with locked alignment for dynamic values/clocks, and avoid hover changes that alter font weight, borders, or padding.
- **Verify Live Geometry:** Check rendered layout, overflow, and zero-jitter bounding boxes in Playwright (`channel='msedge'` on macOS) across laptop (`1440x800`) and desktop viewports before merging UI changes.
