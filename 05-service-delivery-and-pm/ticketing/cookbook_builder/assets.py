"""Static CSS, JavaScript editor, and Zensical TOML asset renderers for the EduOSS Cookbook."""

from __future__ import annotations

import json

from scripts.brand_tokens import (
    BRAND_PALETTE,
    FIELD_RADIUS,
    FLAT_PILL_BUTTONS,
    FONT_DISPLAY,
    FONT_MONO,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
)


def render_extra_css() -> str:
    """Render unified macOS monochrome + pastel ``extra.css`` aligned with Portal, EduAI & Kanban.

    Returns:
        Interpolated CSS stylesheet string substituting design-system tokens from
        ``scripts/brand_tokens.py``.
    """
    # Resolve Kanban severity pill & flat pill button color tuples from shared tokens.
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_high = KANBAN_STATUS_PILLS["high"]
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    # Neutral pill and primary/standard/quiet flat pill button styles.
    p_neu = KANBAN_STATUS_PILLS["neutral"]
    btn_pri = FLAT_PILL_BUTTONS["primary"]
    btn_std = FLAT_PILL_BUTTONS["standard"]
    btn_q = FLAT_PILL_BUTTONS["quiet"]
    # Substitute `__TOKEN__` placeholders into the static CSS template below.
    extra_css_text = (
        """/* Unified macOS Monochrome + Pastel Theme aligned 1:1 with Portal, EduAI, Cookbook & Kanban */
html {
  font-size: 16px !important;
  font-family: __FONT_SANS__;
}

:root > *,
[data-md-color-scheme="default"] {
  --md-primary-fg-color: __INK__;
  --md-primary-fg-color--light: __TEXT__;
  --md-primary-fg-color--dark: __INK__;
  --md-accent-fg-color: __ACCENT__;
  --md-accent-fg-color--transparent: __PMED_BG__;
  --md-typeset-a-color: __ACCENT__;
  --md-default-bg-color: __BG__;
  --md-code-bg-color: __SURFACE_SUBTLE__;
  --md-text-font: __FONT_SANS__;
  --md-code-font: __FONT_MONO__;
}

[data-md-color-scheme="slate"] {
  --md-hue: 222;
  --md-primary-fg-color: __INK__;
  --md-accent-fg-color: #60a5fa;
  --md-text-font: __FONT_SANS__;
  --md-code-font: __FONT_MONO__;
}

body,
input,
textarea,
button,
.md-header,
.md-tabs,
.md-nav,
.md-typeset {
  font-family: __FONT_SANS__;
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}

code,
pre,
kbd,
.md-typeset code,
.md-typeset pre > code {
  font-family: __FONT_MONO__ !important;
}

/* Flush 1220px unified grid across header, tabs, left rail & content */
.md-grid,
.md-header__inner,
.md-tabs__inner,
.md-main__inner {
  max-width: 1220px !important;
}

.md-header__inner,
.md-tabs__inner,
.md-main__inner {
  padding-left: 28px !important;
  padding-right: 28px !important;
}

.md-header__inner {
  height: 48px !important;
  min-height: 48px !important;
}

.md-header__button.md-logo {
  display: none !important;
}

.md-header__title,
.md-header__topic {
  margin-left: 0 !important;
  padding-left: 0 !important;
  font-family: __FONT_DISPLAY__ !important;
  font-size: 16.5px !important;
  font-weight: 600 !important;
  letter-spacing: -0.02em !important;
  color: __INK__ !important;
}

.md-search {
  margin-left: auto !important;
  padding-right: 0 !important;
}

.md-search__form {
  border-radius: __FIELD_RADIUS__ !important;
}

/* Calm light header without noisy GitHub stars/forks pill */
.md-header__source,
a.md-content__button[title*="View"] {
  display: none !important;
}

[data-md-color-scheme="default"] .md-header,
[data-md-color-scheme="default"] .md-tabs {
  background-color: #ffffff;
  color: __INK__;
  border-bottom: 1px solid __BORDER__;
  box-shadow: none;
}

[data-md-color-scheme="default"] .md-header__button,
[data-md-color-scheme="default"] .md-tabs__link {
  color: __MUTED__;
  font-weight: 500;
}

[data-md-color-scheme="default"] .md-tabs__link--active {
  color: __ACCENT__;
  font-weight: 600;
}

[data-md-color-scheme="default"] .md-tabs__link:hover {
  color: __ACCENT__;
}

/* Non-scrolling top tab bar with uniform 24px spacing & left-pinned + circle */
.md-tabs__list {
  display: flex !important;
  align-items: center !important;
  gap: 24px !important;
  overflow: hidden !important;
  white-space: nowrap !important;
  padding-left: 0 !important;
  padding-right: 24px !important;
  margin-left: 0 !important;
}

.md-tabs__item {
  padding-left: 0 !important;
  padding-right: 0 !important;
  height: auto !important;
}

.md-tabs__link {
  margin-top: 0 !important;
  padding: 0.65rem 0.1rem !important;
}

[data-md-color-scheme="default"] .md-search__input {
  background-color: #f5f5f7;
  color: __INK__;
  border: 1px solid __BORDER__;
  border-radius: __FIELD_RADIUS__;
}

[data-md-color-scheme="default"] .md-search__input::placeholder,
[data-md-color-scheme="default"] .md-search__icon {
  color: __MUTED__;
}

/* Shared 24x24 symmetrical circular + button & inline creation field */
.edu-circle-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  flex-shrink: 0;
  border-radius: 999px;
  background: __PNEU_BG__;
  border: 1px solid __PNEU_BORDER__;
  color: __PNEU_FG__;
  cursor: pointer;
  transition: background 140ms ease, border-color 140ms ease, color 140ms ease;
}

.edu-circle-icon:hover {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-inline-create {
  display: inline-flex;
  align-items: center;
}

.edu-inline-create-input {
  width: 176px;
  height: 26px;
  border: 1px solid rgba(37, 99, 235, 0.45);
  border-radius: __FIELD_RADIUS__;
  padding: 0 9px;
  font-size: 12.5px;
  background: #ffffff;
  color: #111827;
  outline: none;
}

.edu-rail-top {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: 4px 8px 10px;
}

.edu-btn-danger {
  background: #ffffff;
  border-color: rgba(185, 28, 28, 0.25);
  color: #b91c1c;
}

.edu-btn-danger:hover {
  background: #fef2f2;
  border-color: rgba(185, 28, 28, 0.42);
  color: #991b1b;
}

.md-tabs__item.edu-custom-tab-item {
  position: relative !important;
  display: inline-flex !important;
  align-items: center !important;
}

.edu-tab-del {
  position: absolute;
  left: calc(100% + 4px);
  top: 50%;
  transform: translateY(-50%);
}

.edu-tab-del,
.edu-rail-del {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: #9ca3af;
  cursor: pointer;
  flex-shrink: 0;
  opacity: 0;
  transition: opacity 140ms ease, background 140ms ease, color 140ms ease;
}

.md-tabs__item.edu-custom-tab-item:hover .edu-tab-del,
.md-tabs__item.edu-custom-tab-item:focus-within .edu-tab-del,
.edu-rail-item-row:hover .edu-rail-del,
.edu-rail-item-row:focus-within .edu-rail-del {
  opacity: 1;
}

.edu-tab-del:hover,
.edu-rail-del:hover {
  background: #fef2f2;
  color: #b91c1c;
}

.edu-rail-item-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}

.edu-rail-item-row > .md-nav__link {
  flex: 1;
  min-width: 0;
}

/* Hide redundant TOC right rail & footer on card-enhanced pages so viewport fits cleanly */
.edu-page-enhanced .md-sidebar--secondary,
.edu-page-enhanced .md-footer {
  display: none;
}

.edu-page-enhanced .md-main__inner {
  margin-top: 0.7rem;
}

.edu-page-enhanced .md-content__inner {
  margin-bottom: 0;
  padding-bottom: 0.4rem;
}

.edu-page-enhanced .md-typeset {
  max-width: none;
}

/* EduAI-parity flat 999px pill buttons (0 shadows, 0 gradients, 0 shine) */
.edu-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 30px;
  background: __BTN_STD_BG__;
  border: 1px solid __BTN_STD_BORDER__;
  border-radius: 999px;
  padding: 0 13px;
  font-size: 0.77rem;
  font-weight: 500;
  color: __BTN_STD_FG__;
  box-shadow: none;
  text-decoration: none;
  white-space: nowrap;
  cursor: pointer;
  box-sizing: border-box;
  transition: background 140ms ease;
}

.edu-btn:hover {
  background: __BTN_STD_HOVER__;
}

.edu-btn-primary {
  background: __BTN_PRI_BG__;
  border-color: __BTN_PRI_BORDER__;
  color: __BTN_PRI_FG__;
}

.edu-btn-primary:hover {
  background: __BTN_PRI_HOVER__;
}

.edu-btn-primary:disabled {
  opacity: 0.45;
  cursor: default;
}

.edu-btn-quiet {
  background: __BTN_Q_BG__;
  border-color: __BTN_Q_BORDER__;
  color: __BTN_Q_FG__;
}

.edu-btn-quiet:hover {
  background: __BTN_Q_HOVER__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-field {
  border: 1px solid rgba(15, 23, 42, 0.11);
  border-radius: __FIELD_RADIUS__;
  height: 30px;
  padding: 0 10px;
  font-size: 12.5px;
  line-height: 28px;
  background: #ffffff;
  color: #111827;
  box-sizing: border-box;
}

.edu-page-head-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.edu-page-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  margin-top: 2px;
}

/* Direct interactive on-page filter bar & Option-A collapsible card stack */
.edu-filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: #ffffff;
  border: 1px solid __BORDER__;
  border-radius: 14px;
  padding: 10px 22px;
  margin-bottom: 16px;
}

.edu-filter-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.edu-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 30px;
  font-size: 12px;
  font-weight: 600;
  padding: 0 12px;
  border-radius: 999px;
  background: __PNEU_BG__;
  border: 1px solid __PNEU_BORDER__;
  color: __PNEU_FG__;
  cursor: pointer;
  box-sizing: border-box;
  transition: background 140ms ease, border-color 140ms ease, color 140ms ease;
}

.edu-chip:hover {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-chip.active {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-bar-sep {
  width: 1px;
  height: 16px;
  align-self: center;
  background: rgba(15, 23, 42, 0.1);
  margin: 0 2px;
}

.edu-cards-stage {
  position: relative;
}

.edu-cards-scroll {
  max-height: clamp(280px, calc(100vh - 280px), 760px);
  overflow-y: auto;
  scrollbar-width: none;
  padding-top: 4px;
  padding-bottom: 44px;
}

.edu-cards-scroll::-webkit-scrollbar {
  display: none;
}

.edu-cards-stage[data-scroll-top="0"][data-scroll-bottom="1"] .edu-cards-scroll {
  -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
  mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
}

.edu-cards-stage[data-scroll-top="1"][data-scroll-bottom="0"] .edu-cards-scroll {
  -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%);
  mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%);
}

.edu-cards-stage[data-scroll-top="1"][data-scroll-bottom="1"] .edu-cards-scroll {
  -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
  mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
}

.eduoss-scroll-btn {
  position: absolute;
  left: 50%;
  bottom: 10px;
  transform: translateX(-50%);
  width: 26px;
  height: 26px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  color: #4b5563;
  box-shadow: none;
  display: none;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  z-index: 4;
  padding: 0;
}

.edu-cards-stage[data-scroll-bottom="1"] .eduoss-scroll-btn {
  display: inline-flex;
}

.edu-rcard {
  background: #ffffff;
  border: 1px solid __BORDER__;
  border-radius: 14px;
  padding: 18px 22px;
  margin-bottom: 16px;
}

.edu-rcard-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 18px;
}

.edu-rcard-title {
  font-size: 15.5px;
  font-weight: 600;
  color: __INK__;
  letter-spacing: -0.015em;
  margin-bottom: 4px;
}

.edu-rcard-summary {
  font-size: 13px;
  color: __MUTED__;
  line-height: 1.5;
}

.edu-rcard-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.edu-rcard-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  font-family: __FONT_MONO__;
  font-size: 11px;
  color: __MUTED__;
}

.edu-meta-pill {
  font-family: __FONT_SANS__;
  font-size: 11px;
  font-weight: 600;
  padding: 0.14rem 0.54rem;
  border-radius: 999px;
  background: __PNEU_BG__;
  border: 1px solid __PNEU_BORDER__;
  color: __PNEU_FG__;
}

.edu-meta-pill.l1 {
  background: __PLOW_BG__;
  border-color: __PLOW_BORDER__;
  color: __PLOW_FG__;
}

.edu-meta-pill.l2 {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-meta-pill.l3 {
  background: __PHIGH_BG__;
  border-color: __PHIGH_BORDER__;
  color: __PHIGH_FG__;
}

.edu-meta-pill.l4 {
  background: __PURG_BG__;
  border-color: __PURG_BORDER__;
  color: __PURG_FG__;
}

.edu-rcard-body {
  margin-top: 14px;
}

.edu-rcard.is-collapsed .edu-rcard-body {
  display: none;
}

/* Unified editorial masthead */
.edu-masthead {
  padding-bottom: 18px;
  margin-bottom: 24px;
  border-bottom: 1px solid __BORDER__;
}

.edu-masthead-kicker {
  font-family: __FONT_MONO__;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.07em;
  color: __ACCENT__;
  text-transform: uppercase;
  margin-bottom: 7px;
}

.edu-masthead h1 {
  margin: 0 0 7px 0;
  font-family: __FONT_DISPLAY__;
  font-size: 30px;
  line-height: 1.15;
  font-weight: 700;
  letter-spacing: -0.025em;
  color: __INK__;
}

[data-md-color-scheme="slate"] .edu-masthead {
  border-bottom-color: #334155;
}

[data-md-color-scheme="slate"] .edu-masthead-kicker {
  color: #93c5fd;
}

[data-md-color-scheme="slate"] .edu-masthead h1 {
  color: #f8fafc;
}

.edu-masthead-sub {
  margin: 0;
  color: #6b7280;
  font-size: 14.5px;
  line-height: 1.5;
  max-width: 68ch;
}

[data-md-color-scheme="slate"] .edu-masthead-sub {
  color: #94a3b8;
}

.edu-kpi-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 720px) {
  .edu-kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

.edu-kpi {
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 13px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}

.edu-kpi span {
  display: block;
  font-family: __FONT_MONO__;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: #6b7280;
}

.edu-kpi strong {
  display: block;
  margin-top: 3px;
  font-size: 18px;
  font-weight: 600;
  color: #111827;
}

[data-md-color-scheme="slate"] .edu-kpi {
  background: rgba(30, 41, 59, 0.55);
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-kpi strong {
  color: #f8fafc;
}

/* Unified macOS typography scale (aligned with Portal 16px root), cards & tables */
.md-tabs__link,
.md-nav__link {
  font-size: 13.5px;
  letter-spacing: -0.008em;
}

.md-typeset {
  font-size: 14px;
  line-height: 1.62;
  max-width: 72ch;
}

.md-typeset h1 {
  font-size: 27px;
  letter-spacing: -0.025em;
  font-weight: 700;
}

.md-typeset h2 {
  font-size: 18.5px;
  letter-spacing: -0.018em;
  font-weight: 600;
  margin-top: 1.5em;
  margin-bottom: 0.65em;
}

.md-typeset h3 {
  font-size: 15.5px;
  letter-spacing: -0.012em;
  font-weight: 600;
}

[data-md-color-scheme="default"] .md-typeset .grid.cards > ul > li,
[data-md-color-scheme="default"] .md-typeset .grid.cards > ol > li {
  background: #ffffff;
  border-radius: 14px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  padding: 18px 20px;
  transition: border-color 160ms ease;
}

.md-typeset .grid.cards > ul > li > p:first-child,
.md-typeset .grid.cards > ol > li > p:first-child {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.md-typeset .grid.cards > ul > li > p:not(:first-child),
.md-typeset .grid.cards > ol > li > p:not(:first-child) {
  font-size: 13.25px;
  line-height: 1.5;
  color: #6b7280;
}

[data-md-color-scheme="default"] .md-typeset .grid.cards > ul > li:hover,
[data-md-color-scheme="default"] .md-typeset .grid.cards > ol > li:hover {
  background: #ffffff;
  border-color: rgba(15, 23, 42, 0.16);
}

.md-typeset .grid.cards .lg.middle {
  color: #2563eb;
}

[data-md-color-scheme="slate"] .md-typeset .grid.cards .lg.middle {
  color: #60a5fa;
}

[data-md-color-scheme="default"] .md-typeset table:not([class]) {
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 12px;
  font-size: 13px;
}

[data-md-color-scheme="default"] .md-typeset table:not([class]) th {
  background: #fafafa;
  color: #111827;
  font-weight: 600;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}

[data-md-color-scheme="default"] .md-typeset code:not(pre code) {
  background: rgba(15, 23, 42, 0.05);
  color: #111827;
  border-radius: 6px;
}

/* Refined Pop-Up Sheet Cookbook Editor (visual-guide-cookbook-editor.png) */
.edu-edit-modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.28);
  backdrop-filter: blur(4px);
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 28px 36px;
}

.edu-edit-modal {
  width: min(1120px, 95vw);
  height: min(760px, 88vh);
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.16);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  font-family: __FONT_SANS__;
}

.edu-edit-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 22px;
  background: #ffffff;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  gap: 16px;
  flex-shrink: 0;
}

.edu-edit-title-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.edu-edit-title-main {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.edu-edit-title-path {
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #6b7280;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.edu-edit-sheet-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 215px 1fr;
}

.edu-edit-rail {
  background: #fafafa;
  border-right: 1px solid rgba(15, 23, 42, 0.07);
  padding: 16px 14px;
  overflow-y: auto;
}

.edu-edit-rail-link {
  display: block;
  width: 100%;
  text-align: left;
  border: 0;
  background: transparent;
  padding: 8px 11px;
  border-radius: 9px;
  font-size: 12.5px;
  color: #4b5563;
  margin-bottom: 4px;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.edu-edit-rail-link:hover {
  background: rgba(15, 23, 42, 0.04);
  color: #111827;
}

.edu-edit-rail-link.active {
  background: rgba(37, 99, 235, 0.08);
  color: #1d4ed8;
  font-weight: 600;
}

.edu-edit-main {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #ffffff;
  position: relative;
}

.edu-edit-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 24px;
  background: #ffffff;
  border-bottom: 1px solid rgba(15, 23, 42, 0.06);
  flex-shrink: 0;
}

.edu-edit-tools-row {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-wrap: wrap;
}

.edu-tool-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 7px;
  padding: 0;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid transparent;
  background: transparent;
  color: #4b5563;
  transition: background 120ms ease, color 120ms ease;
}

.edu-tool-btn.wide {
  width: auto;
  padding: 0 9px;
}

.edu-tool-btn:hover {
  background: #f3f4f6;
  color: #111827;
}

.edu-tool-btn.active {
  background: #f3f4f6;
  color: #111827;
}

.edu-tool-svg {
  width: 14px;
  height: 14px;
  flex-shrink: 0;
}

.edu-tool-h2 { font-size: 11.5px; font-weight: 700; letter-spacing: -0.02em; }
.edu-tool-h3 { font-size: 11.5px; font-weight: 600; color: #64748b; }

.edu-tool-sep {
  width: 1px;
  height: 14px;
  background: rgba(15, 23, 42, 0.09);
  margin: 0 5px;
}

.edu-edit-hint {
  font-size: 11px;
  color: #9ca3af;
  white-space: nowrap;
}

.edu-edit-segmented {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  background: #f3f4f6;
}

.edu-seg-btn {
  border: 1px solid transparent;
  background: transparent;
  color: #4b5563;
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.edu-seg-btn.active {
  background: #ffffff;
  color: #111827;
  font-weight: 600;
  border-color: rgba(15, 23, 42, 0.07);
}

.edu-edit-icon-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: transparent;
  color: #64748b;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.edu-edit-icon-close:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.edu-edit-modal :is(button, input, select, textarea):focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 1px;
}

.edu-edit-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 1fr 1fr;
}

.edu-edit-body.mode-markdown { grid-template-columns: 1fr; }
.edu-edit-body.mode-markdown .edu-edit-preview { display: none; }
.edu-edit-body.mode-visual { grid-template-columns: 1fr; }
.edu-edit-body.mode-visual .edu-edit-textarea { display: none; }

.edu-edit-textarea {
  width: 100%;
  height: 100%;
  padding: 24px 26px;
  border: 0;
  border-right: 1px solid rgba(15, 23, 42, 0.08);
  outline: none;
  resize: none;
  font-family: __FONT_MONO__;
  font-size: 13px;
  line-height: 1.6;
  color: #111827;
  background: #ffffff;
}

.edu-edit-preview {
  height: 100%;
  overflow-y: auto;
  padding: 24px 30px 36px;
  background: #ffffff;
  font-size: 14.5px;
  line-height: 1.65;
  color: #111827;
  outline: none;
}

.edu-edit-preview h1 { font-size: 24px; font-weight: 700; margin: 0 0 16px; letter-spacing: -0.02em; }
.edu-edit-preview h2 { font-size: 18.5px; font-weight: 700; margin: 24px 0 12px; letter-spacing: -0.02em; }
.edu-edit-preview h3 { font-size: 15.5px; font-weight: 600; margin: 18px 0 8px; }
.edu-edit-preview ul, .edu-edit-preview ol { padding-left: 22px; margin: 10px 0; }
.edu-edit-preview li { margin: 4px 0; }
.edu-edit-preview p { margin: 10px 0; }
.edu-edit-preview blockquote {
  margin: 14px 0;
  padding: 4px 14px;
  border-left: 3px solid rgba(15, 23, 42, 0.16);
  color: #4b5563;
}
.edu-edit-preview hr {
  border: 0;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  margin: 20px 0;
}

.edu-edit-code-wrap {
  position: relative;
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 13px 15px;
  margin: 12px 0;
}

.edu-edit-code-wrap pre {
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  font-size: 12px;
  line-height: 1.56;
  overflow-x: auto;
}

.edu-edit-lang-pill {
  position: absolute;
  top: 8px;
  right: 10px;
  font-family: __FONT_MONO__;
  font-size: 10.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.09);
  color: #4b5563;
  cursor: pointer;
}

.edu-edit-raw-card {
  background: #f8fafc;
  border: 1px dashed rgba(37, 99, 235, 0.35);
  border-radius: 10px;
  padding: 12px 16px;
  margin: 14px 0;
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #475569;
  white-space: pre-wrap;
}

.edu-edit-preview pre {
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 13px 15px;
  margin: 12px 0;
  overflow-x: auto;
  font-size: 12px;
  line-height: 1.56;
}

.edu-edit-preview table {
  border-collapse: collapse;
  width: 100%;
  margin: 12px 0;
  font-size: 13px;
}

.edu-edit-preview th,
.edu-edit-preview td {
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  padding: 9px 12px;
  text-align: left;
}

.edu-edit-preview th {
  background: #fafafa;
  font-size: 11.5px;
  font-weight: 600;
  color: #6b7280;
}

.edu-edit-callout,
.edu-edit-details-block {
  position: relative;
  background: #eff6ff;
  border-left: 3px solid #2563eb;
  border-radius: 10px;
  padding: 13px 16px;
  margin: 14px 0;
  font-size: 13px;
}

.edu-edit-details-block {
  background: #f8fafc;
  border-left-color: #64748b;
}

.edu-edit-callout-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: #1d4ed8;
  margin-bottom: 8px;
}

.edu-edit-math-block {
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 12px 15px;
  margin: 14px 0;
  font-family: __FONT_MONO__;
  font-size: 12.5px;
}

.edu-edit-block-select {
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 7px;
  padding: 3px 9px;
  font-size: 12px;
  font-weight: 600;
  background: #ffffff;
  color: #0f172a;
}

.edu-edit-block-input {
  flex: 1;
  min-width: 140px;
  max-width: 520px;
  border: 1px solid transparent;
  border-radius: 7px;
  padding: 3px 8px;
  font-size: 13px;
  font-weight: 600;
  background: transparent;
  color: #0f172a;
}

.edu-edit-block-input:hover,
.edu-edit-block-input:focus {
  background: #ffffff;
  border-color: rgba(15, 23, 42, 0.14);
}

.edu-edit-block-remove {
  margin-left: auto;
  border: 0;
  background: transparent;
  color: #64748b;
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
  padding: 2px 5px;
  border-radius: 5px;
  opacity: 0.5;
}

.edu-edit-callout:hover .edu-edit-block-remove,
.edu-edit-details-block:hover .edu-edit-block-remove,
.edu-edit-tab-block:hover .edu-edit-block-remove {
  opacity: 1;
}

.edu-edit-block-remove:hover {
  background: rgba(15, 23, 42, 0.08);
  color: #dc2626;
}

.edu-edit-tab-block {
  position: relative;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 12px;
  padding: 15px 18px;
  margin: 16px 0;
  background: #fbfbfd;
}

.edu-edit-tab-badge {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  padding: 0 0 8px 0;
  margin-bottom: 12px;
}

.edu-edit-tab-pill {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  background: #e2e8f0;
  color: #475569;
  padding: 2px 7px;
  border-radius: 5px;
}

.edu-edit-meta-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 0 0 12px;
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #6b7280;
}

.edu-edit-meta-chip {
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px dashed rgba(37, 99, 235, 0.28);
  background: rgba(37, 99, 235, 0.03);
  color: #334155;
  font-family: __FONT_MONO__;
  font-size: 11.5px;
}

.edu-edit-inline-form {
  display: none;
  align-items: center;
  gap: 10px;
  padding: 10px 22px;
  background: #fafafa;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  font-size: 12.5px;
}

.edu-edit-inline-form.open {
  display: flex;
  flex-wrap: wrap;
}

.edu-edit-slug-preview {
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #64748b;
}

.edu-edit-inline-input,
.edu-edit-inline-select {
  border: 1px solid rgba(15, 23, 42, 0.14);
  border-radius: __FIELD_RADIUS__;
  padding: 6px 10px;
  font-size: 12.5px;
  background: #ffffff;
  color: #111827;
}

.edu-edit-table-tools {
  display: none;
  align-items: center;
  gap: 3px;
  margin-left: auto;
}

.edu-edit-table-tools.open {
  display: inline-flex;
}

.edu-edit-slash-menu {
  position: absolute;
  z-index: 20;
  width: 230px;
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 12px;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.12);
  padding: 6px;
  display: none;
}

.edu-edit-slash-menu.open {
  display: block;
}

.edu-slash-item {
  display: flex;
  width: 100%;
  border: 0;
  background: transparent;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  border-radius: 8px;
  font-size: 12.5px;
  color: #1f2937;
  cursor: pointer;
}

.edu-slash-item:hover {
  background: #f3f4f6;
}

.edu-slash-code {
  font-family: __FONT_MONO__;
  font-size: 10.5px;
  color: #9ca3af;
}

[data-md-color-scheme="slate"] .edu-edit-modal {
  background: #0f172a;
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-header,
[data-md-color-scheme="slate"] .edu-edit-toolbar,
[data-md-color-scheme="slate"] .edu-edit-inline-form,
[data-md-color-scheme="slate"] .edu-edit-rail {
  background: #1e293b;
  border-color: #334155;
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-edit-segmented {
  background: #0f172a;
}

[data-md-color-scheme="slate"] .edu-seg-btn {
  color: #94a3b8;
}

[data-md-color-scheme="slate"] .edu-seg-btn.active {
  background: #334155;
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-tool-sep {
  background: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-textarea,
[data-md-color-scheme="slate"] .edu-edit-preview {
  background: #0f172a;
  color: #f1f5f9;
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-preview pre,
[data-md-color-scheme="slate"] .edu-edit-code-wrap,
[data-md-color-scheme="slate"] .edu-edit-tab-block,
[data-md-color-scheme="slate"] .edu-edit-details-block,
[data-md-color-scheme="slate"] .edu-edit-math-block,
[data-md-color-scheme="slate"] .edu-edit-raw-card {
  background: #1e293b;
  border-color: #334155;
  color: #e2e8f0;
}

[data-md-color-scheme="slate"] .edu-edit-callout {
  background: rgba(37, 99, 235, 0.16);
  color: #e2e8f0;
}

[data-md-color-scheme="slate"] .edu-tool-btn {
  background: transparent;
  color: #cbd5e1;
}

[data-md-color-scheme="slate"] .edu-tool-btn:hover,
[data-md-color-scheme="slate"] .edu-tool-btn.active {
  background: rgba(248, 250, 252, 0.08);
  color: #f8fafc;
}
"""
        # Replace placeholder CSS variables with shared `brand_tokens` values.
        .replace("__FONT_SANS__", FONT_SANS)
        .replace("__FONT_DISPLAY__", FONT_DISPLAY)
        .replace("__FONT_MONO__", FONT_MONO)
        # Core monochrome ink, text, muted, accent, background, and border colors.
        .replace("__INK__", BRAND_PALETTE["ink"])
        .replace("__TEXT__", BRAND_PALETTE["text"])
        .replace("__MUTED__", BRAND_PALETTE["muted"])
        .replace("__ACCENT__", BRAND_PALETTE["accent"])
        # Surface and border palette entries.
        .replace("__BG__", BRAND_PALETTE["bg"])
        .replace("__SURFACE_SUBTLE__", BRAND_PALETTE["surface_subtle"])
        .replace("__BORDER__", BRAND_PALETTE["border"])
        # Medium-severity pastel pill tokens (blue).
        .replace("__PMED_BG__", p_med.bg)
        .replace("__PMED_BORDER__", p_med.border)
        .replace("__PMED_FG__", p_med.fg)
        # Low-severity pastel pill tokens (green).
        .replace("__PLOW_BG__", p_low.bg)
        .replace("__PLOW_BORDER__", p_low.border)
        .replace("__PLOW_FG__", p_low.fg)
        # High-severity pastel pill tokens (amber).
        .replace("__PHIGH_BG__", p_high.bg)
        .replace("__PHIGH_BORDER__", p_high.border)
        .replace("__PHIGH_FG__", p_high.fg)
        # Urgent-severity pastel pill tokens (red).
        .replace("__PURG_BG__", p_urg.bg)
        .replace("__PURG_BORDER__", p_urg.border)
        .replace("__PURG_FG__", p_urg.fg)
        # Neutral pill tokens and shared input field corner radius.
        .replace("__PNEU_BG__", p_neu.bg)
        .replace("__PNEU_BORDER__", p_neu.border)
        .replace("__PNEU_FG__", p_neu.fg)
        .replace("__FIELD_RADIUS__", FIELD_RADIUS)
        # Primary flat pill button states.
        .replace("__BTN_PRI_BG__", btn_pri.bg)
        .replace("__BTN_PRI_HOVER__", btn_pri.hover_bg)
        .replace("__BTN_PRI_BORDER__", btn_pri.border)
        .replace("__BTN_PRI_FG__", btn_pri.fg)
        # Standard flat pill button states.
        .replace("__BTN_STD_BG__", btn_std.bg)
        .replace("__BTN_STD_HOVER__", btn_std.hover_bg)
        .replace("__BTN_STD_BORDER__", btn_std.border)
        .replace("__BTN_STD_FG__", btn_std.fg)
        # Quiet ghost pill button states.
        .replace("__BTN_Q_BG__", btn_q.bg)
        .replace("__BTN_Q_HOVER__", btn_q.hover_bg)
        .replace("__BTN_Q_BORDER__", btn_q.border)
        # Apply quiet button foreground text color and return rendered CSS.
        .replace("__BTN_Q_FG__", btn_q.fg)
    )
    return extra_css_text


def render_editor_js(
    editable_set: set[str],
    tab_summary: dict[str, object],
) -> str:
    """Render the shared Pop-Up Sheet Editor & card-stack fade ``cookbook-editor.js``.

    Args:
        editable_set: Set of relative Markdown paths editable through the UI.
        tab_summary: Active tab inventory and slot budget dict from
            ``get_cookbook_tab_summary``.

    Returns:
        Rendered JavaScript bundle string with JSON manifests embedded.
    """
    # Serialize editable page list and tab budget JSON for client-side injection.
    extra_editable_json = json.dumps(sorted(editable_set))
    tab_summary_json = json.dumps(tab_summary)
    # Substitute JSON payloads into the self-executing JS editor bundle template.
    editor_js_text = (
        r"""(function () {
  var canEdit = false;
  var tabSummary = __TAB_SUMMARY__;
  var editablePages = new Set(__EDITABLE_PAGES__);
  var PLUS_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>';
  var DELETE_SVG = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12"/></svg>';
  var SCROLL_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>';

  function customTabSlugSet() {
    return new Set((tabSummary && tabSummary.custom_tabs) || []);
  }

  function customPagePathSet() {
    return new Set((tabSummary && tabSummary.custom_pages) || []);
  }

  function deleteCustomTab(slug, title) {
    if (!window.confirm('Delete custom tab "' + (title || slug) + '" and its custom pages?')) return;
    fetch("/cookbook-api/delete-tab", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slug: slug })
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(function (res) { window.location.href = res.redirect_url || "/cookbook/"; })
      .catch(function (err) { alert(err.message); });
  }

  function deleteCustomPage(mdPath, title) {
    if (!window.confirm('Delete custom page "' + (title || mdPath) + '"?')) return;
    fetch("/cookbook-api/delete-page", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: mdPath })
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(function (res) { window.location.href = res.redirect_url || "/cookbook/"; })
      .catch(function (err) { alert(err.message); });
  }

  function resolveCurrentMarkdownPath() {
    var rel = window.location.pathname.replace(/^\/cookbook\/?/, "").replace(/\/$/, "");
    if (!rel) return "index.md";
    if (rel.endsWith(".html")) rel = rel.slice(0, -5);
    var direct = rel + ".md";
    if (editablePages.has(direct)) return direct;
    var idx = rel + "/index.md";
    if (editablePages.has(idx)) return idx;
    return null;
  }

  function resolveActiveSectionSlug() {
    var mdPath = resolveCurrentMarkdownPath() || "cookbook/index.md";
    var prefix = mdPath.split("/")[0];
    if (prefix === "architecture") return mdPath.indexOf("medallion") !== -1 ? "governance" : "runbooks";
    if (prefix === "strategy" || prefix === "onboarding") return "guides";
    if (prefix === "index.md") return "cookbook";
    return prefix;
  }

  function escHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function splitMarkdownTableRow(ln) {
    var s = String(ln || "").trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    var cells = [];
    var cur = "";
    var inCode = false;
    for (var i = 0; i < s.length; i++) {
      var ch = s[i];
      if (ch === "\\" && i + 1 < s.length) {
        cur += ch + s[i + 1];
        i++;
        continue;
      }
      if (ch === "`") {
        inCode = !inCode;
        cur += ch;
        continue;
      }
      if (ch === "|" && !inCode) {
        cells.push(cur.trim());
        cur = "";
        continue;
      }
      cur += ch;
    }
    cells.push(cur.trim());
    return cells;
  }

  function inlineMd(s) {
    var codeTokens = [];
    var masked = String(s || "").replace(/`([^`]+)`/g, function (_m, inner) {
      var idx = codeTokens.length;
      codeTokens.push('<code spellcheck="false">' + escHtml(inner) + "</code>");
      return "\u0000EDU_CODE_" + idx + "\u0000";
    });
    var out = escHtml(masked);
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2">$1</a>');
    out = out.replace(/\u0000EDU_CODE_(\d+)\u0000/g, function (_m, idx) {
      return codeTokens[Number(idx)] || "";
    });
    return out;
  }

  function buildCodeBlockHtml(lang, codeText) {
    var cleanLang = (lang || "sql").trim().toLowerCase() || "text";
    var langs = ["sql", "bash", "python", "yaml", "json", "mermaid", "text"];
    if (langs.indexOf(cleanLang) === -1) langs.unshift(cleanLang);
    var opts = langs.map(function (l) {
      return '<option value="' + escHtml(l) + '"' + (l === cleanLang ? " selected" : "") + ">" + escHtml(l) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-code-wrap" data-lang="' + escHtml(cleanLang) + '">' +
      '<select class="edu-edit-lang-pill" contenteditable="false" aria-label="Code language">' + opts + "</select>" +
      '<pre data-lang="' + escHtml(cleanLang) + '" spellcheck="false"><code spellcheck="false">' + escHtml(codeText) + "</code></pre>" +
      "</div>"
    );
  }

  function buildCalloutHtml(admHead, innerHtml) {
    var m = String(admHead || 'info "Note"').match(/^([a-zA-Z0-9_-]+)\s*(?:"([\s\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "info";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["info", "warning", "tip", "note", "danger"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-callout" data-admonition-head="' + escHtml(admHead) + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<select class="edu-edit-block-select" aria-label="Callout type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Callout title" aria-label="Callout title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove callout" aria-label="Remove callout">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-callout-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function buildDetailsHtml(detHead, openByDefault, innerHtml) {
    var m = String(detHead || 'note "Details"').match(/^([a-zA-Z0-9_-]+)\s*(?:"([\s\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "note";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["note", "info", "example", "tip", "warning"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-details-block" data-details-head="' + escHtml(detHead) + '" data-details-open="' + (openByDefault ? "1" : "0") + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Detail</span>' +
      '<select class="edu-edit-block-select" aria-label="Detail type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Collapsible detail title" aria-label="Collapsible detail title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove detail block" aria-label="Remove detail block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-details-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function buildTabBlockHtml(tabTitle, innerHtml) {
    return (
      '<div class="edu-edit-tab-block" data-tab-title="' + escHtml(tabTitle) + '">' +
      '<div class="edu-edit-tab-badge" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Tab</span>' +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(tabTitle) + '" placeholder="Tab title" aria-label="Tab title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove tab block" aria-label="Remove tab block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-tab-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function renderMarkdownPreview(md) {
    var lines = String(md || "").split(/\r?\n/);
    var html = [];
    var inCode = false;
    var codeLang = "";
    var codeBuf = [];
    var inMath = false;
    var mathBuf = [];
    var inTable = false;
    var listKind = "";
    var inRawGrid = false;
    var rawGridBuf = [];

    function closeLists() {
      if (listKind === "ul") { html.push("</ul>"); listKind = ""; }
      else if (listKind === "ol") { html.push("</ol>"); listKind = ""; }
    }

    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (!inCode && !inMath && /^<div class="grid cards"/.test(ln.trim())) {
        closeLists();
        if (inTable) { html.push("</tbody></table>"); inTable = false; }
        inRawGrid = true;
        rawGridBuf = [ln];
        continue;
      }
      if (inRawGrid) {
        rawGridBuf.push(ln);
        if (ln.trim() === "</div>") {
          inRawGrid = false;
          html.push('<div class="edu-edit-raw-card" contenteditable="false" data-raw-md="' + escHtml(rawGridBuf.join("\n")) + '">Card Grid Block (edit in Split/Markdown)</div>');
        }
        continue;
      }
      if (!inCode && /^\s*\$\$\s*$/.test(ln)) {
        closeLists();
        if (inTable) { html.push("</tbody></table>"); inTable = false; }
        if (!inMath) {
          inMath = true;
          mathBuf = [];
        } else {
          inMath = false;
          html.push('<div class="edu-edit-math-block" data-math-block="1">' + escHtml(mathBuf.join("\n")) + "</div>");
        }
        continue;
      }
      if (inMath) {
        mathBuf.push(ln);
        continue;
      }
      if (/^\s*```/.test(ln)) {
        if (!inCode) {
          closeLists();
          if (inTable) { html.push("</tbody></table>"); inTable = false; }
          inCode = true;
          codeLang = ln.replace(/^\s*```/, "").trim();
          codeBuf = [];
        } else {
          inCode = false;
          html.push(buildCodeBlockHtml(codeLang, codeBuf.join("\n")));
        }
        continue;
      }
      if (inCode) {
        codeBuf.push(ln);
        continue;
      }
      if (/^\s*\|.+\|\s*$/.test(ln)) {
        closeLists();
        var cells = splitMarkdownTableRow(ln);
        if (cells.every(function (c) { return /^:?--+?:?$/.test(c); })) continue;
        if (!inTable) {
          inTable = true;
          html.push("<table><thead><tr>" + cells.map(function (c) { return "<th>" + inlineMd(c) + "</th>"; }).join("") + "</tr></thead><tbody>");
        } else {
          html.push("<tr>" + cells.map(function (c) { return "<td>" + inlineMd(c) + "</td>"; }).join("") + "</tr>");
        }
        continue;
      }
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (/^[-*]\s+\[( |x|X)\]\s+/.test(ln)) {
        if (listKind !== "ul") { closeLists(); html.push('<ul class="edu-task-list">'); listKind = "ul"; }
        var checked = /^[-*]\s+\[(x|X)\]/.test(ln);
        var taskTxt = ln.replace(/^[-*]\s+\[( |x|X)\]\s+/, "");
        html.push('<li data-task="1"><input type="checkbox"' + (checked ? " checked" : "") + ' /> ' + inlineMd(taskTxt) + "</li>");
        continue;
      }
      if (/^[-*]\s+/.test(ln)) {
        if (listKind !== "ul") { closeLists(); html.push("<ul>"); listKind = "ul"; }
        html.push("<li>" + inlineMd(ln.replace(/^[-*]\s+/, "")) + "</li>");
        continue;
      }
      if (/^\d+\.\s+/.test(ln)) {
        if (listKind !== "ol") { closeLists(); html.push("<ol>"); listKind = "ol"; }
        html.push("<li>" + inlineMd(ln.replace(/^\d+\.\s+/, "")) + "</li>");
        continue;
      }
      closeLists();
      if (/^---\s*$/.test(ln)) { html.push("<hr />"); continue; }
      if (/^###\s+/.test(ln)) { html.push("<h3>" + inlineMd(ln.replace(/^###\s+/, "")) + "</h3>"); continue; }
      if (/^##\s+/.test(ln)) { html.push("<h2>" + inlineMd(ln.replace(/^##\s+/, "")) + "</h2>"); continue; }
      if (/^#\s+/.test(ln)) { html.push("<h1>" + inlineMd(ln.replace(/^#\s+/, "")) + "</h1>"); continue; }
      if (/^!!!\s+/.test(ln)) {
        var admHead = ln.replace(/^!!!\s+/, "").trim();
        var admBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          admBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var admInner = admBodyLines.length ? renderMarkdownPreview(admBodyLines.join("\n")) : "<p></p>";
        html.push(buildCalloutHtml(admHead, admInner));
        continue;
      }
      if (/^\?\?\?\+?\s+/.test(ln)) {
        var openByDef = /^\?\?\?\+/.test(ln);
        var detHead = ln.replace(/^\?\?\?\+?\s+/, "").trim();
        var detBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          detBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var detInner = detBodyLines.length ? renderMarkdownPreview(detBodyLines.join("\n")) : "<p></p>";
        html.push(buildDetailsHtml(detHead, openByDef, detInner));
        continue;
      }
      if (/^===\s+/.test(ln)) {
        var tabTitle = ln.replace(/^===\s+/, "").trim().replace(/^"(.*)"$/, "$1");
        var tabBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          tabBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var tabInner = tabBodyLines.length ? renderMarkdownPreview(tabBodyLines.join("\n")) : "<p></p>";
        html.push(buildTabBlockHtml(tabTitle, tabInner));
        continue;
      }
      if (/^>\s+/.test(ln)) { html.push("<blockquote>" + inlineMd(ln.replace(/^>\s+/, "")) + "</blockquote>"); continue; }
      if (!ln.trim()) continue;
      html.push("<p>" + inlineMd(ln) + "</p>");
    }
    if (inCode) html.push(buildCodeBlockHtml(codeLang, codeBuf.join("\n")));
    if (inMath) html.push('<div class="edu-edit-math-block" data-math-block="1">' + escHtml(mathBuf.join("\n")) + "</div>");
    closeLists();
    if (inTable) html.push("</tbody></table>");
    return html.join("\n");
  }

  function inlineNodeToMd(node) {
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    var tag = node.tagName.toLowerCase();
    if (tag === "input" && node.type === "checkbox") return "";
    var inner = Array.prototype.map.call(node.childNodes, inlineNodeToMd).join("");
    if (tag === "strong" || tag === "b") return "**" + inner + "**";
    if (tag === "em" || tag === "i") return "*" + inner + "*";
    if (tag === "code") return "`" + inner + "`";
    if (tag === "a") return "[" + inner + "](" + (node.getAttribute("href") || "") + ")";
    if (tag === "br") return " ";
    return inner;
  }

  function htmlToMarkdown(root) {
    var blocks = [];
    Array.prototype.forEach.call(root.childNodes, function (node) {
      if (node.nodeType === 3) {
        var txt = (node.nodeValue || "").trim();
        if (txt) blocks.push(txt);
        return;
      }
      if (node.nodeType !== 1) return;
      if (node.dataset && node.dataset.rawMd) {
        blocks.push(node.dataset.rawMd);
        return;
      }
      var tag = node.tagName.toLowerCase();
      if (tag === "h1") { blocks.push("# " + inlineNodeToMd(node).trim()); }
      else if (tag === "h2") { blocks.push("## " + inlineNodeToMd(node).trim()); }
      else if (tag === "h3") { blocks.push("### " + inlineNodeToMd(node).trim()); }
      else if (tag === "h4") { blocks.push("=== " + inlineNodeToMd(node).trim()); }
      else if (tag === "hr") { blocks.push("---"); }
      else if (tag === "blockquote") { blocks.push("> " + inlineNodeToMd(node).trim()); }
      else if (tag === "ul") {
        var items = Array.prototype.map.call(node.children, function (li) {
          var cb = li.querySelector('input[type="checkbox"]');
          if (cb) return "- [" + (cb.checked ? "x" : " ") + "] " + inlineNodeToMd(li).trim();
          return "- " + inlineNodeToMd(li).trim();
        });
        if (items.length) blocks.push(items.join("\n"));
      } else if (tag === "ol") {
        var oitems = Array.prototype.map.call(node.children, function (li, idx) {
          return (idx + 1) + ". " + inlineNodeToMd(li).trim();
        });
        if (oitems.length) blocks.push(oitems.join("\n"));
      } else if (node.classList && node.classList.contains("edu-edit-code-wrap")) {
        var preEl = node.querySelector("pre");
        var selEl = node.querySelector(".edu-edit-lang-pill");
        var lang = (selEl ? selEl.value : (preEl ? preEl.getAttribute("data-lang") : "")) || "";
        var codeText = ((preEl ? preEl.textContent : "") || "").replace(/\n+$/, "");
        blocks.push("```" + lang + "\n" + codeText + "\n```");
      } else if (tag === "pre") {
        var plang = node.getAttribute("data-lang") || "";
        var pcode = (node.textContent || "").replace(/\n+$/, "");
        blocks.push("```" + plang + "\n" + pcode + "\n```");
      } else if (node.classList && node.classList.contains("edu-edit-math-block")) {
        blocks.push("$$\n" + (node.textContent || "").trim() + "\n$$");
      } else if (tag === "table") {
        var rows = [];
        var ths = Array.prototype.map.call(node.querySelectorAll("thead th"), function (th) { return inlineNodeToMd(th).trim(); });
        if (ths.length) {
          rows.push("| " + ths.join(" | ") + " |");
          rows.push("| " + ths.map(function () { return ":---"; }).join(" | ") + " |");
        }
        Array.prototype.forEach.call(node.querySelectorAll("tbody tr"), function (tr) {
          var tds = Array.prototype.map.call(tr.querySelectorAll("td"), function (td) { return inlineNodeToMd(td).trim(); });
          if (tds.length) rows.push("| " + tds.join(" | ") + " |");
        });
        if (rows.length) blocks.push(rows.join("\n"));
      } else if (node.classList && node.classList.contains("edu-edit-callout")) {
        var admHead = node.getAttribute("data-admonition-head") || 'info "Note"';
        var admBodyEl = node.querySelector(".edu-edit-callout-body") || node;
        var admMd = htmlToMarkdown(admBodyEl).trim();
        var admIndented = admMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push("!!! " + admHead + (admIndented ? "\n" + admIndented : ""));
      } else if (node.classList && node.classList.contains("edu-edit-details-block")) {
        var detHead = node.getAttribute("data-details-head") || 'note "Details"';
        var detPrefix = node.getAttribute("data-details-open") === "1" ? "???+ " : "??? ";
        var detBodyEl = node.querySelector(".edu-edit-details-body") || node;
        var detMd = htmlToMarkdown(detBodyEl).trim();
        var detIndented = detMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push(detPrefix + detHead + (detIndented ? "\n" + detIndented : ""));
      } else if (node.classList && node.classList.contains("edu-edit-tab-block")) {
        var tabT = node.getAttribute("data-tab-title") || "Recipe";
        var tabBodyEl = node.querySelector(".edu-edit-tab-body") || node;
        var tabMd = htmlToMarkdown(tabBodyEl).trim();
        var tabIndented = tabMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push('=== "' + tabT + '"\n\n' + tabIndented);
      } else {
        var p = inlineNodeToMd(node).trim();
        if (p) blocks.push(p);
      }
    });
    return blocks.join("\n\n") + "\n";
  }

  function wrapOrInsert(ta, before, after, placeholder) {
    var start = ta.selectionStart || 0;
    var end = ta.selectionEnd || 0;
    var selected = ta.value.slice(start, end) || placeholder;
    var replacement = before + selected + after;
    ta.value = ta.value.slice(0, start) + replacement + ta.value.slice(end);
    ta.focus();
    ta.selectionStart = start + before.length;
    ta.selectionEnd = start + before.length + selected.length;
    ta.dispatchEvent(new Event("input"));
  }

  function openEditor(mdPath, openWithNewSection) {
    fetch("/cookbook-api/page?path=" + encodeURIComponent(mdPath), { credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok) throw new Error("Unable to load page (" + r.status + ")");
        return r.json();
      })
      .then(function (data) {
        var raw = data.content || "";
        var prefix = "";
        var bodyText = raw;
        var mastMatch = raw.match(/^(<div class="edu-masthead"[\s\S]*?<\/div>\s*\n*)/);
        if (mastMatch) {
          prefix = mastMatch[1];
          bodyText = raw.slice(prefix.length);
        }

        var backdrop = document.createElement("div");
        backdrop.className = "edu-edit-modal-backdrop";
        var modal = document.createElement("div");
        modal.className = "edu-edit-modal";
        modal.setAttribute("role", "dialog");
        modal.setAttribute("aria-modal", "true");
        modal.setAttribute("aria-label", "Cookbook Editor for " + mdPath);

        var isDirty = false;
        function beforeUnloadGuard(ev) {
          if (!isDirty) return;
          ev.preventDefault();
          ev.returnValue = "";
        }
        window.addEventListener("beforeunload", beforeUnloadGuard);
        function cleanupModal() {
          window.removeEventListener("beforeunload", beforeUnloadGuard);
          document.removeEventListener("selectionchange", updateActiveTools);
          document.removeEventListener("keydown", onModalKeydown);
          backdrop.remove();
        }
        function tryClose() {
          if (isDirty && !window.confirm("Discard unsaved Cookbook edits?")) return;
          cleanupModal();
        }
        backdrop.addEventListener("click", function (ev) {
          if (ev.target === backdrop) tryClose();
        });

        var header = document.createElement("div");
        header.className = "edu-edit-header";
        var titleWrap = document.createElement("div");
        titleWrap.className = "edu-edit-title-wrap";
        var h1Text = ((document.querySelector(".md-typeset h1") || {}).textContent || mdPath).replace(/¶$/, "").trim();
        var titleMain = document.createElement("span");
        titleMain.className = "edu-edit-title-main";
        titleMain.textContent = h1Text;
        var titlePath = document.createElement("span");
        titlePath.className = "edu-edit-title-path";
        titlePath.textContent = mdPath;
        titleWrap.appendChild(titleMain);
        titleWrap.appendChild(titlePath);

        var rightGroup = document.createElement("div");
        rightGroup.style.display = "flex";
        rightGroup.style.gap = "8px";
        rightGroup.style.alignItems = "center";

        var body = document.createElement("div");
        body.className = "edu-edit-body mode-visual";
        var currentMode = "visual";

        var segWrap = document.createElement("div");
        segWrap.className = "edu-edit-segmented";
        segWrap.setAttribute("role", "tablist");
        var modeBtns = [];
        [["visual", "Visual"], ["split", "Split"], ["markdown", "Markdown"]].forEach(function (pair) {
          var b = document.createElement("button");
          b.className = "edu-seg-btn" + (pair[0] === "visual" ? " active" : "");
          b.type = "button";
          b.textContent = pair[1];
          b.onclick = function () {
            currentMode = pair[0];
            modeBtns.forEach(function (x) { x.classList.remove("active"); });
            b.classList.add("active");
            body.className = "edu-edit-body mode-" + pair[0];
            updateActiveTools();
          };
          modeBtns.push(b);
          segWrap.appendChild(b);
        });
        rightGroup.appendChild(segWrap);

        if (data.is_generated) {
          var resetBtn = document.createElement("button");
          resetBtn.className = "edu-btn edu-btn-quiet";
          resetBtn.type = "button";
          resetBtn.textContent = "Reset";
          resetBtn.title = "Restore generated Markdown from dbt / glossary YAML";
          resetBtn.onclick = function () {
            if (!window.confirm("Reset this page back to the dbt/YAML generated source?")) return;
            fetch("/cookbook-api/reset", {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: mdPath })
            })
              .then(function (r) { return r.json(); })
              .then(function (res) {
                if (res && typeof res.content === "string") {
                  ta.value = res.content;
                  preview.innerHTML = renderMarkdownPreview(ta.value);
                  rebuildSectionRail();
                  isDirty = false;
                  saveBtn.disabled = true;
                }
              });
          };
          rightGroup.appendChild(resetBtn);
        }

        var discardBtn = document.createElement("button");
        discardBtn.className = "edu-btn";
        discardBtn.type = "button";
        discardBtn.textContent = "Discard";
        discardBtn.onclick = tryClose;
        rightGroup.appendChild(discardBtn);

        var saveBtn = document.createElement("button");
        saveBtn.className = "edu-btn edu-btn-primary";
        saveBtn.type = "button";
        saveBtn.textContent = "Publish";
        saveBtn.disabled = true;
        rightGroup.appendChild(saveBtn);

        header.appendChild(titleWrap);
        header.appendChild(rightGroup);

        var sheetBody = document.createElement("div");
        sheetBody.className = "edu-edit-sheet-body";

        var rail = document.createElement("aside");
        rail.className = "edu-edit-rail";
        var railTop = document.createElement("div");
        railTop.className = "edu-rail-top";
        var railAddBtn = document.createElement("button");
        railAddBtn.className = "edu-circle-icon";
        railAddBtn.type = "button";
        railAddBtn.title = "New section or SQL recipe";
        railAddBtn.setAttribute("aria-label", "New section or SQL recipe");
        railAddBtn.innerHTML = PLUS_SVG;
        railTop.appendChild(railAddBtn);
        var railList = document.createElement("div");
        rail.appendChild(railTop);
        rail.appendChild(railList);

        var mainPane = document.createElement("div");
        mainPane.className = "edu-edit-main";

        var inlineForm = document.createElement("div");
        inlineForm.className = "edu-edit-inline-form";

        var ta = document.createElement("textarea");
        ta.className = "edu-edit-textarea";
        ta.spellcheck = false;
        ta.value = bodyText;

        var preview = document.createElement("div");
        preview.className = "edu-edit-preview";
        preview.contentEditable = "true";
        preview.spellcheck = true;
        preview.innerHTML = renderMarkdownPreview(bodyText);

        function rebuildSectionRail() {
          railList.innerHTML = "";
          var headings = preview.querySelectorAll("h2");
          headings.forEach(function (h2, idx) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "edu-edit-rail-link" + (idx === 0 ? " active" : "");
            btn.textContent = (h2.textContent || "").trim() || ("Section " + (idx + 1));
            btn.onclick = function () {
              railList.querySelectorAll(".edu-edit-rail-link").forEach(function (x) { x.classList.remove("active"); });
              btn.classList.add("active");
              h2.scrollIntoView({ behavior: "smooth", block: "start" });
            };
            railList.appendChild(btn);
          });
        }
        rebuildSectionRail();

        function insertNewSectionBlock() {
          var isSql = mdPath.indexOf("cookbook/") === 0;
          var htmlSnippet = isSql
            ? '<h2>New SQL Recipe</h2>' + buildCodeBlockHtml("sql", "SELECT term_code, student_campus_code\nFROM main_semantic.sem_enrollment_kpis\nWHERE term_code = '20253' AND snapshot_type = 'census' AND snapshot_version = 1;")
            : '<h2>New Governance or Runbook Section</h2><p>Document the canonical rule, steward, or operational step here.</p>';
          if (currentMode === "markdown") {
            var mdSnippet = isSql
              ? "\n\n## New SQL Recipe\n\n```sql\nSELECT term_code, student_campus_code\nFROM main_semantic.sem_enrollment_kpis\nWHERE term_code = '20253' AND snapshot_type = 'census' AND snapshot_version = 1;\n```\n"
              : "\n\n## New Governance or Runbook Section\n\nDocument the canonical rule, steward, or operational step here.\n";
            ta.value = ta.value.replace(/\s*$/, "") + mdSnippet;
            ta.dispatchEvent(new Event("input"));
          } else {
            var tmp = document.createElement("div");
            tmp.innerHTML = htmlSnippet;
            var firstInserted = tmp.firstElementChild;
            while (tmp.firstChild) preview.appendChild(tmp.firstChild);
            preview.dispatchEvent(new Event("input"));
            rebuildSectionRail();
            if (firstInserted) firstInserted.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        }
        railAddBtn.onclick = insertNewSectionBlock;

        preview.addEventListener("input", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-input")) {
            var tabBlk = tgt.closest(".edu-edit-tab-block");
            if (tabBlk) tabBlk.setAttribute("data-tab-title", tgt.value || "Recipe");
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {
              var sel = callBlk.querySelector(".edu-edit-block-select");
              callBlk.setAttribute("data-admonition-head", (sel ? sel.value : "info") + ' "' + (tgt.value || "") + '"');
            }
            var detBlk = tgt.closest(".edu-edit-details-block");
            if (detBlk) {
              var dsel = detBlk.querySelector(".edu-edit-block-select");
              detBlk.setAttribute("data-details-head", (dsel ? dsel.value : "note") + ' "' + (tgt.value || "") + '"');
            }
          }
        });
        preview.addEventListener("change", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-select")) {
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {
              var inp = callBlk.querySelector(".edu-edit-block-input");
              callBlk.setAttribute("data-admonition-head", tgt.value + ' "' + (inp ? inp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }
            var detBlk = tgt.closest(".edu-edit-details-block");
            if (detBlk) {
              var dinp = detBlk.querySelector(".edu-edit-block-input");
              detBlk.setAttribute("data-details-head", tgt.value + ' "' + (dinp ? dinp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.classList && tgt.classList.contains("edu-edit-lang-pill")) {
            var wrap = tgt.closest(".edu-edit-code-wrap");
            if (wrap) {
              wrap.setAttribute("data-lang", tgt.value);
              var pre = wrap.querySelector("pre");
              if (pre) pre.setAttribute("data-lang", tgt.value);
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.type === "checkbox") {
            preview.dispatchEvent(new Event("input"));
          }
        });
        preview.addEventListener("click", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-remove")) {
            var blk = tgt.closest(".edu-edit-callout, .edu-edit-details-block, .edu-edit-tab-block");
            if (blk) {
              blk.remove();
              preview.dispatchEvent(new Event("input"));
            }
          }
        });

        function markDirty() {
          if (!isDirty) {
            isDirty = true;
            saveBtn.disabled = false;
            saveBtn.textContent = "Publish ●";
          }
        }

        var syncing = false;
        ta.addEventListener("input", function () {
          markDirty();
          if (syncing) return;
          syncing = true;
          preview.innerHTML = renderMarkdownPreview(ta.value);
          rebuildSectionRail();
          syncing = false;
        });
        preview.addEventListener("input", function () {
          markDirty();
          if (syncing) return;
          syncing = true;
          ta.value = htmlToMarkdown(preview);
          rebuildSectionRail();
          syncing = false;
        });

        var savedRange = null;
        function saveSelection() {
          var sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && preview.contains(sel.anchorNode)) {
            savedRange = sel.getRangeAt(0).cloneRange();
          }
        }

        var svgUndo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M9 15 3 9m0 0 6-6M3 9h12a6 6 0 0 1 0 12h-3"/></svg>';
        var svgRedo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="m15 15 6-6m0 0-6-6m6 6H9a6 6 0 0 0 0 12h3"/></svg>';
        var svgBold = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 12h9a4 4 0 0 1 0 8H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h7a4 4 0 0 1 0 8"/></svg>';
        var svgItalic = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><line x1="19" y1="4" x2="10" y2="4"/><line x1="14" y1="20" x2="5" y2="20"/><line x1="15" y1="4" x2="9" y2="20"/></svg>';
        var svgCode = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
        var svgLink = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
        var svgUl = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/></svg>';
        var svgOl = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M10 6h10M10 12h10M10 18h10"/><path d="M4 6h1v4M4 10h2M4 15.5a1.5 1.5 0 0 1 3 0c0 1-3 2-3 3h3" stroke-width="1.6"/></svg>';
        var svgCheck = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="6" height="6" rx="1.2"/><path d="m5 7.5 1.2 1.2 2-2.2M13 7.5h7.5M3.5 14.5h6v6h-6zM13 17.5h7.5"/></svg>';
        var svgTable = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M3 9.5h18M9.5 9.5V20M15 9.5V20"/></svg>';
        var svgSql = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m8 10 3 2.5L8 15M13 15h3"/></svg>';
        var svgCallout = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11.5v5M12 8h.01"/></svg>';
        var svgDetails = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="m8 10 4 4 4-4"/></svg>';
        var svgMermaid = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3.5" width="7" height="5" rx="1.2"/><rect x="14" y="3.5" width="7" height="5" rx="1.2"/><rect x="8.5" y="15.5" width="7" height="5" rx="1.2"/><path d="M6.5 8.5v3h11v-3M12 11.5v4"/></svg>';
        var svgMath = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M18 5H7l6 7-6 7h11"/></svg>';
        var svgQuote = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6v12M9 8h11M9 12h11M9 16h7"/></svg>';
        var svgHr = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round"><path d="M4 12h16"/></svg>';

        function openLinkForm() {
          saveSelection();
          inlineForm.innerHTML = "";
          inlineForm.dataset.kind = "link";
          inlineForm.className = "edu-edit-inline-form open";
          var dlId = "edu-cookbook-pages-dl";
          var dl = document.getElementById(dlId);
          if (!dl) {
            dl = document.createElement("datalist");
            dl.id = dlId;
            Array.from(editablePages).sort().forEach(function (pg) {
              var opt = document.createElement("option");
              opt.value = "/cookbook/" + (pg === "index.md" ? "" : pg.replace(/\.md$/, "/"));
              dl.appendChild(opt);
            });
            modal.appendChild(dl);
          }
          var urlInp = document.createElement("input");
          urlInp.className = "edu-edit-inline-input";
          urlInp.setAttribute("list", dlId);
          urlInp.placeholder = "Pick a Cookbook page or paste URL...";
          urlInp.value = "/cookbook/";
          urlInp.style.minWidth = "300px";
          var applyLink = document.createElement("button");
          applyLink.className = "edu-btn edu-btn-primary";
          applyLink.type = "button";
          applyLink.textContent = "Insert Link";
          var cancelLink = document.createElement("button");
          cancelLink.className = "edu-edit-icon-close";
          cancelLink.type = "button";
          cancelLink.innerHTML = "&times;";
          cancelLink.setAttribute("aria-label", "Dismiss link bar");
          cancelLink.onclick = function () { inlineForm.className = "edu-edit-inline-form"; };
          function submitLink() {
            var u = urlInp.value.trim();
            if (!u) return;
            inlineForm.className = "edu-edit-inline-form";
            if (currentMode === "markdown") {
              wrapOrInsert(ta, "[", "](" + u + ")", "Link text");
            } else {
              preview.focus();
              if (savedRange) {
                var s = window.getSelection();
                s.removeAllRanges();
                s.addRange(savedRange);
              }
              document.execCommand("createLink", false, u);
              preview.dispatchEvent(new Event("input"));
            }
          }
          applyLink.onclick = submitLink;
          urlInp.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter") { ev.preventDefault(); submitLink(); }
          });
          inlineForm.appendChild(urlInp);
          inlineForm.appendChild(applyLink);
          inlineForm.appendChild(cancelLink);
          urlInp.focus();
          urlInp.select();
        }

        var toolbar = document.createElement("div");
        toolbar.className = "edu-edit-toolbar";
        var toolsRow = document.createElement("div");
        toolsRow.className = "edu-edit-tools-row";

        var tools = [
          [svgUndo, "", "", "", function () { document.execCommand("undo"); }, null, "Undo (Cmd/Ctrl+Z)"],
          [svgRedo, "", "", "", function () { document.execCommand("redo"); }, null, "Redo (Cmd/Ctrl+Shift+Z)"],
          "sep",
          ["<span class='edu-tool-h2'>H2</span>", "## ", "", "Section Heading", function () { document.execCommand("formatBlock", false, "h2"); }, "h2", "Section Heading (H2)"],
          ["<span class='edu-tool-h3'>H3</span>", "### ", "", "Subsection Heading", function () { document.execCommand("formatBlock", false, "h3"); }, "h3", "Subsection Heading (H3)"],
          "sep",
          [svgBold, "**", "**", "bold text", function () { document.execCommand("bold"); }, "bold", "Bold (Cmd/Ctrl+B)"],
          [svgItalic, "*", "*", "italic text", function () { document.execCommand("italic"); }, "italic", "Italic (Cmd/Ctrl+I)"],
          [svgCode, "`", "`", "column_name", function () { document.execCommand("insertHTML", false, '<code spellcheck="false">' + escHtml(window.getSelection().toString() || "column_name") + "</code>"); }, "code", "Inline Code (Cmd/Ctrl+E)"],
          [svgLink, "[", "](/cookbook/)", "Link text", openLinkForm, "link", "Insert Link (Cmd/Ctrl+K)"],
          "sep",
          [svgUl, "- ", "", "List item", function () { document.execCommand("insertUnorderedList"); }, "list", "Bulleted List"],
          [svgOl, "1. ", "", "Step", function () { document.execCommand("insertOrderedList"); }, "ol", "Numbered List"],
          [svgCheck, "- [ ] ", "", "Checklist item", function () { document.execCommand("insertHTML", false, '<ul class="edu-task-list"><li data-task="1"><input type="checkbox" /> Checklist item</li></ul><p></p>'); }, "task", "Checklist (- [ ])"],
          "sep",
          [svgTable, "\n| Column | Rule |\n| :--- | :--- |\n| ", " | Description |\n", "term_code", function () { document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }, null, "Table"],
          [svgSql, "\n```sql\n", "\n```\n", "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("sql", "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;") + "<p></p>"); }, null, "Code Block"],
          [svgCallout, '\n!!! info "Note"\n    ', "\n", "Add guidance for analysts here.", function () { document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Add guidance for analysts here.</p>") + "<p></p>"); }, null, "Callout (!!!)"],
          [svgDetails, '\n??? note "Details"\n    ', "\n", "Expandable details here.", function () { document.execCommand("insertHTML", false, buildDetailsHtml('note "Details"', false, "<p>Expandable details here.</p>") + "<p></p>"); }, null, "Collapsible Detail (???)"],
          [svgMermaid, "\n```mermaid\n", "\n```\n", "flowchart LR\n  A[Source] --> B[Gold]", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("mermaid", "flowchart LR\n  A[Source] --> B[Gold]") + "<p></p>"); }, null, "Mermaid Diagram"],
          [svgMath, "\n$$\n", "\n$$\n", "z = 0.6745 \\cdot \\frac{x - \\tilde{x}}{\\mathrm{MAD}}", function () { document.execCommand("insertHTML", false, '<div class="edu-edit-math-block" data-math-block="1">z = 0.6745 \\cdot \\frac{x - \\tilde{x}}{\\mathrm{MAD}}</div><p></p>'); }, null, "Math Block ($$)"],
          [svgQuote, "> ", "", "Quotation or governing note", function () { document.execCommand("formatBlock", false, "blockquote"); }, null, "Blockquote"],
          [svgHr, "\n---\n", "", "", function () { document.execCommand("insertHTML", false, "<hr /><p></p>"); }, null, "Divider (---)"]
        ];
        var toolBtnMap = {};
        tools.forEach(function (t) {
          if (t === "sep") {
            var sep = document.createElement("span");
            sep.className = "edu-tool-sep";
            toolsRow.appendChild(sep);
            return;
          }
          var btn = document.createElement("button");
          btn.className = "edu-tool-btn";
          btn.type = "button";
          btn.innerHTML = t[0];
          if (t[6]) {
            btn.title = t[6];
            btn.setAttribute("aria-label", t[6]);
          }
          if (t[5]) toolBtnMap[t[5]] = btn;
          btn.onclick = function () {
            if (t[5] === "link") {
              t[4]();
              return;
            }
            if (currentMode === "markdown") {
              wrapOrInsert(ta, t[1], t[2], t[3]);
            } else {
              preview.focus();
              t[4]();
              preview.dispatchEvent(new Event("input"));
            }
          };
          toolsRow.appendChild(btn);
        });

        var tableTools = document.createElement("div");
        tableTools.className = "edu-edit-table-tools";
        var activeTable = null;
        var activeRow = null;
        [["+ Row", function () {
          if (!activeTable) return;
          var tbody = activeTable.querySelector("tbody") || activeTable;
          var cols = (activeTable.querySelector("tr") || { cells: [] }).cells.length || 2;
          var tr = document.createElement("tr");
          for (var c = 0; c < cols; c++) {
            var td = document.createElement("td");
            td.textContent = "Value";
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
          preview.dispatchEvent(new Event("input"));
        }], ["+ Col", function () {
          if (!activeTable) return;
          Array.prototype.forEach.call(activeTable.querySelectorAll("tr"), function (tr) {
            var isHead = tr.parentNode && tr.parentNode.tagName.toLowerCase() === "thead";
            var cell = document.createElement(isHead ? "th" : "td");
            cell.textContent = isHead ? "Column" : "Value";
            tr.appendChild(cell);
          });
          preview.dispatchEvent(new Event("input"));
        }], ["− Row", function () {
          if (activeRow && activeRow.parentNode && activeRow.parentNode.tagName.toLowerCase() === "tbody") {
            activeRow.remove();
            preview.dispatchEvent(new Event("input"));
          }
        }]].forEach(function (pair) {
          var tb = document.createElement("button");
          tb.type = "button";
          tb.className = "edu-tool-btn wide";
          tb.textContent = pair[0];
          tb.onclick = pair[1];
          tableTools.appendChild(tb);
        });

        var hintEl = document.createElement("span");
        hintEl.className = "edu-edit-hint";
        hintEl.textContent = "Cmd/Ctrl+S · Type /";
        toolbar.appendChild(toolsRow);
        toolbar.appendChild(tableTools);
        toolbar.appendChild(hintEl);

        var slashMenu = document.createElement("div");
        slashMenu.className = "edu-edit-slash-menu";
        [
          ["SQL Recipe", "## + sql", function () { insertNewSectionBlock(); }],
          ["Table", "| col |", function () { document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }],
          ["Code Block", "```sql", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("sql", "SELECT 1;") + "<p></p>"); }],
          ["Callout", "!!! info", function () { document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Guidance</p>") + "<p></p>"); }],
          ["Collapsible Detail", "??? note", function () { document.execCommand("insertHTML", false, buildDetailsHtml('note "Details"', false, "<p>Details</p>") + "<p></p>"); }],
          ["Mermaid Diagram", "```mermaid", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("mermaid", "flowchart LR\n  A --> B") + "<p></p>"); }],
          ["Checklist", "- [ ]", function () { document.execCommand("insertHTML", false, '<ul class="edu-task-list"><li data-task="1"><input type="checkbox" /> Task</li></ul><p></p>'); }],
          ["Math Block", "$$ ... $$", function () { document.execCommand("insertHTML", false, '<div class="edu-edit-math-block" data-math-block="1">x = y</div><p></p>'); }]
        ].forEach(function (item) {
          var sb = document.createElement("button");
          sb.type = "button";
          sb.className = "edu-slash-item";
          sb.innerHTML = "<span>" + item[0] + '</span><span class="edu-slash-code">' + item[1] + "</span>";
          sb.onclick = function () {
            slashMenu.classList.remove("open");
            var sel = window.getSelection();
            if (sel && sel.anchorNode && sel.anchorNode.nodeType === 3 && /^\s*\/\s*$/.test(sel.anchorNode.nodeValue || "")) {
              sel.anchorNode.nodeValue = "";
            }
            item[2]();
            preview.dispatchEvent(new Event("input"));
          };
          slashMenu.appendChild(sb);
        });
        mainPane.appendChild(slashMenu);

        preview.addEventListener("keyup", function () {
          if (currentMode === "markdown") return;
          var sel = window.getSelection();
          var txt = sel && sel.anchorNode && sel.anchorNode.nodeType === 3 ? (sel.anchorNode.nodeValue || "").trim() : "";
          if (txt === "/") {
            var rect = sel.getRangeAt(0).getBoundingClientRect();
            var paneRect = mainPane.getBoundingClientRect();
            slashMenu.style.top = Math.max(46, rect.bottom - paneRect.top + 6) + "px";
            slashMenu.style.left = Math.max(24, rect.left - paneRect.left) + "px";
            slashMenu.classList.add("open");
          } else {
            slashMenu.classList.remove("open");
          }
        });

        function updateActiveTools() {
          if (currentMode === "markdown") {
            tableTools.classList.remove("open");
            return;
          }
          try {
            if (toolBtnMap.bold) toolBtnMap.bold.classList.toggle("active", document.queryCommandState("bold"));
            if (toolBtnMap.italic) toolBtnMap.italic.classList.toggle("active", document.queryCommandState("italic"));
            if (toolBtnMap.list) toolBtnMap.list.classList.toggle("active", document.queryCommandState("insertUnorderedList"));
            if (toolBtnMap.ol) toolBtnMap.ol.classList.toggle("active", document.queryCommandState("insertOrderedList"));
            var blk = String(document.queryCommandValue("formatBlock") || "").toLowerCase();
            if (toolBtnMap.h2) toolBtnMap.h2.classList.toggle("active", blk === "h2");
            if (toolBtnMap.h3) toolBtnMap.h3.classList.toggle("active", blk === "h3");
            var sel = window.getSelection();
            var anchorEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            activeTable = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("table") : null;
            activeRow = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("tr") : null;
            tableTools.classList.toggle("open", Boolean(activeTable));
          } catch (_e) {}
        }
        document.addEventListener("selectionchange", updateActiveTools);

        body.appendChild(ta);
        body.appendChild(preview);

        function doSave() {
          if (!isDirty) return;
          saveBtn.disabled = true;
          saveBtn.textContent = "Publishing...";
          fetch("/cookbook-api/save", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: mdPath, content: prefix + ta.value })
          })
            .then(function (resp) {
              if (!resp.ok) return resp.text().then(function (t) { throw new Error(t || resp.statusText); });
              return resp.json();
            })
            .then(function () {
              isDirty = false;
              saveBtn.textContent = "Published ✓";
              setTimeout(function () {
                cleanupModal();
                window.location.reload();
              }, 200);
            })
            .catch(function (err) {
              alert("Publish error: " + err.message);
              saveBtn.disabled = false;
              saveBtn.textContent = isDirty ? "Publish ●" : "Publish";
            });
        }
        saveBtn.onclick = doSave;

        function onModalKeydown(ev) {
          var mod = ev.metaKey || ev.ctrlKey;
          var k = ev.key.toLowerCase();
          if (mod && k === "s") {
            ev.preventDefault();
            doSave();
          } else if (mod && k === "b" && toolBtnMap.bold) {
            ev.preventDefault();
            toolBtnMap.bold.click();
          } else if (mod && k === "i" && toolBtnMap.italic) {
            ev.preventDefault();
            toolBtnMap.italic.click();
          } else if (mod && k === "e" && toolBtnMap.code) {
            ev.preventDefault();
            toolBtnMap.code.click();
          } else if (mod && k === "k" && toolBtnMap.link) {
            ev.preventDefault();
            toolBtnMap.link.click();
          } else if (ev.key === "Tab") {
            var sel = window.getSelection();
            var selEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            var inPre = currentMode !== "markdown" && Boolean(selEl && preview.contains(selEl) && selEl.closest && selEl.closest("pre"));
            if (document.activeElement === ta) {
              ev.preventDefault();
              wrapOrInsert(ta, "  ", "", "");
            } else if (inPre) {
              ev.preventDefault();
              document.execCommand("insertText", false, "  ");
              preview.dispatchEvent(new Event("input"));
            }
          } else if (ev.key === "Escape") {
            if (slashMenu.classList.contains("open")) {
              ev.preventDefault();
              slashMenu.classList.remove("open");
            } else if (inlineForm.classList.contains("open")) {
              ev.preventDefault();
              inlineForm.className = "edu-edit-inline-form";
            } else {
              ev.preventDefault();
              tryClose();
            }
          }
        }
        document.addEventListener("keydown", onModalKeydown);

        mainPane.appendChild(inlineForm);
        mainPane.appendChild(toolbar);
        mainPane.appendChild(body);
        sheetBody.appendChild(rail);
        sheetBody.appendChild(mainPane);
        modal.appendChild(header);
        modal.appendChild(sheetBody);
        backdrop.appendChild(modal);
        document.body.appendChild(backdrop);
        if (openWithNewSection) {
          insertNewSectionBlock();
        } else {
          preview.focus();
        }
      })
      .catch(function (err) {
        alert(err.message);
      });
  }

  function mountInlineCircleCreator(container, placeholder, maxLen, onSubmit) {
    if (!container || container.querySelector(".edu-circle-icon")) return;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "edu-circle-icon";
    btn.innerHTML = PLUS_SVG;
    btn.title = placeholder;
    btn.setAttribute("aria-label", placeholder);
    btn.onclick = function () {
      var wrap = document.createElement("span");
      wrap.className = "edu-inline-create";
      var inp = document.createElement("input");
      inp.type = "text";
      inp.className = "edu-inline-create-input";
      inp.placeholder = placeholder;
      if (maxLen) inp.maxLength = maxLen;
      var cancelled = false;
      function restore() {
        if (wrap.parentNode) wrap.replaceWith(btn);
      }
      inp.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") {
          cancelled = true;
          restore();
        } else if (ev.key === "Enter") {
          ev.preventDefault();
          var v = inp.value.trim();
          if (!v) { restore(); return; }
          inp.disabled = true;
          onSubmit(v, function (errMsg) {
            inp.disabled = false;
            if (errMsg) { alert(errMsg); inp.focus(); }
            else restore();
          });
        }
      });
      inp.addEventListener("blur", function () {
        if (!cancelled && !inp.disabled && !inp.value.trim()) restore();
      });
      wrap.appendChild(inp);
      btn.replaceWith(wrap);
      inp.focus();
    };
    container.appendChild(btn);
  }

  function injectTopTabPlus() {
    var list = document.querySelector(".md-tabs__list");
    if (!list || !canEdit) return;
    var existing = list.querySelector(".edu-top-plus-slot");
    if (existing) existing.remove();
    list.querySelectorAll(".edu-tab-del").forEach(function (el) { el.remove(); });
    var cTabs = customTabSlugSet();
    Array.prototype.slice.call(list.querySelectorAll(".md-tabs__item")).forEach(function (item) {
      var a = item.querySelector("a.md-tabs__link");
      if (!a) return;
      var href = a.getAttribute("href") || "";
      var seg = href.replace(/^https?:\/\/[^/]+/, "").replace(/^\/cookbook\/?/, "").replace(/\/.*$/, "");
      if (seg && cTabs.has(seg)) {
        item.classList.add("edu-custom-tab-item");
        var delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "edu-tab-del";
        delBtn.innerHTML = DELETE_SVG;
        delBtn.title = "Delete tab";
        delBtn.setAttribute("aria-label", "Delete tab " + (a.textContent || seg).trim());
        delBtn.onclick = function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          deleteCustomTab(seg, (a.textContent || "").trim());
        };
        item.appendChild(delBtn);
      }
    });
    if (tabSummary && tabSummary.tab_count >= tabSummary.max_tabs) return;
    var li = document.createElement("li");
    li.className = "md-tabs__item edu-top-plus-slot";
    mountInlineCircleCreator(li, "New tab name...", (tabSummary && tabSummary.max_tab_title_len) || 22, function (title, done) {
      fetch("/cookbook-api/create-tab", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: title })
      })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
        .then(function (res) { window.location.href = res.url || ("/cookbook/" + res.slug + "/"); })
        .catch(function (err) { done(err.message); });
    });
    list.insertBefore(li, list.firstChild);
  }

  function injectRailPagePlus() {
    var nav = document.querySelector(".md-sidebar--primary .md-nav--primary");
    if (!nav || !canEdit) return;
    var oldTop = nav.querySelector(".edu-rail-top");
    if (oldTop) oldTop.remove();
    nav.querySelectorAll(".edu-rail-del").forEach(function (el) { el.remove(); });
    var cPages = customPagePathSet();
    Array.prototype.slice.call(nav.querySelectorAll("a.md-nav__link")).forEach(function (a) {
      var href = a.getAttribute("href") || "";
      var rel = "";
      try {
        rel = new URL(href, window.location.href).pathname.replace(/^\/cookbook\/?/, "").replace(/\/$/, "");
      } catch (_e) {
        rel = "";
      }
      if (!rel) return;
      var cand = rel.endsWith(".html") ? rel.slice(0, -5) + ".md" : rel + ".md";
      if (!cPages.has(cand)) return;
      var parentItem = a.closest(".md-nav__item");
      if (!parentItem) return;
      var row = a.parentElement;
      if (!row || !row.classList.contains("edu-rail-item-row")) {
        row = document.createElement("div");
        row.className = "edu-rail-item-row";
        a.parentNode.insertBefore(row, a);
        row.appendChild(a);
      }
      var delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "edu-rail-del";
      delBtn.innerHTML = DELETE_SVG;
      delBtn.title = "Delete page";
      delBtn.setAttribute("aria-label", "Delete page " + (a.textContent || cand).trim());
      delBtn.onclick = function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        deleteCustomPage(cand, (a.textContent || "").trim());
      };
      row.appendChild(delBtn);
    });
    var mdPath = resolveCurrentMarkdownPath();
    if (!mdPath || mdPath === "index.md") return;
    var top = document.createElement("div");
    top.className = "edu-rail-top";
    mountInlineCircleCreator(top, "Page title...", 60, function (title, done) {
      fetch("/cookbook-api/create", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ section: resolveActiveSectionSlug(), title: title })
      })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
        .then(function (res) { window.location.href = "/cookbook/" + res.path.replace(/\.md$/, "/"); })
        .catch(function (err) { done(err.message); });
    });
    nav.insertBefore(top, nav.firstChild);
  }

  function upgradePageCardsAndHeader(mdPath) {
    var article = document.querySelector(".md-content__inner.md-typeset");
    if (!article) return;
    var h1 = article.querySelector("h1");
    if (h1 && !article.querySelector(".edu-page-head-row")) {
      var headRow = document.createElement("div");
      headRow.className = "edu-page-head-row";
      var leftBox = document.createElement("div");
      h1.parentNode.insertBefore(headRow, h1);
      leftBox.appendChild(h1);
      headRow.appendChild(leftBox);
      if (canEdit && mdPath) {
        var acts = document.createElement("div");
        acts.className = "edu-page-actions";
        var edBtn = document.createElement("button");
        edBtn.type = "button";
        edBtn.className = "edu-btn";
        edBtn.textContent = "Edit Page";
        edBtn.onclick = function () { openEditor(mdPath, false); };
        var addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "edu-btn edu-btn-primary";
        addBtn.textContent = "+ Add Recipe";
        addBtn.onclick = function () { openEditor(mdPath, true); };
        acts.appendChild(edBtn);
        acts.appendChild(addBtn);
        var cPages = customPagePathSet();
        var cTabs = customTabSlugSet();
        var tabSlug = mdPath.endsWith("/index.md") ? mdPath.slice(0, -"/index.md".length) : "";
        if (cPages.has(mdPath)) {
          var delPageBtn = document.createElement("button");
          delPageBtn.type = "button";
          delPageBtn.className = "edu-btn edu-btn-danger";
          delPageBtn.textContent = "Delete Page";
          delPageBtn.onclick = function () { deleteCustomPage(mdPath, (h1.textContent || "").trim()); };
          acts.appendChild(delPageBtn);
        } else if (tabSlug && cTabs.has(tabSlug)) {
          var delTabBtn = document.createElement("button");
          delTabBtn.type = "button";
          delTabBtn.className = "edu-btn edu-btn-danger";
          delTabBtn.textContent = "Delete Tab";
          delTabBtn.onclick = function () { deleteCustomTab(tabSlug, (h1.textContent || "").trim()); };
          acts.appendChild(delTabBtn);
        }
        headRow.appendChild(acts);
      }
    }

    if (!mdPath || mdPath === "index.md" || article.querySelector(".edu-cards-stage")) return;
    Array.prototype.slice.call(article.querySelectorAll(".tabbed-set")).forEach(function (tset) {
      var labels = Array.prototype.slice.call(tset.querySelectorAll(":scope > .tabbed-labels > label"));
      var blocks = Array.prototype.slice.call(tset.querySelectorAll(":scope > .tabbed-content > .tabbed-block"));
      if (labels.length >= 2 && labels.length === blocks.length) {
        var frag = document.createDocumentFragment();
        labels.forEach(function (lbl, i) {
          var nh2 = document.createElement("h2");
          nh2.textContent = (lbl.textContent || "").trim();
          frag.appendChild(nh2);
          while (blocks[i].firstChild) frag.appendChild(blocks[i].firstChild);
        });
        tset.replaceWith(frag);
      }
    });
    var h2s = Array.prototype.slice.call(article.children).filter(function (el) { return el.tagName === "H2"; });
    if (h2s.length < 2) return;
    if (h2s.length >= 3 && (h2s[0].textContent || "").trim().toLowerCase().indexOf("recipes") !== -1) {
      var nextEl = h2s[0].nextElementSibling;
      if (nextEl && nextEl.tagName === "H2") {
        h2s[0].remove();
        h2s.shift();
      }
    }

    document.body.classList.add("edu-page-enhanced");
    var filterBar = document.createElement("div");
    filterBar.className = "edu-filter-bar";
    var searchInp = document.createElement("input");
    searchInp.type = "search";
    searchInp.className = "edu-field";
    searchInp.style.width = "260px";
    searchInp.placeholder = mdPath.indexOf("cookbook/") === 0 ? "Search recipes on this page..." : "Search sections on this page...";
    var chipsWrap = document.createElement("div");
    chipsWrap.className = "edu-filter-chips";
    filterBar.appendChild(searchInp);
    filterBar.appendChild(chipsWrap);

    var stage = document.createElement("div");
    stage.className = "edu-cards-stage";
    var scroller = document.createElement("div");
    scroller.className = "edu-cards-scroll";
    var scrollBtn = document.createElement("button");
    scrollBtn.type = "button";
    scrollBtn.className = "eduoss-scroll-btn";
    scrollBtn.title = "Scroll down";
    scrollBtn.innerHTML = SCROLL_SVG;
    scrollBtn.onclick = function () { scroller.scrollBy({ top: 220, behavior: "smooth" }); };
    stage.appendChild(scroller);
    stage.appendChild(scrollBtn);

    h2s[0].parentNode.insertBefore(filterBar, h2s[0]);
    h2s[0].parentNode.insertBefore(stage, h2s[0]);

    var cards = [];
    for (var idx = 0; idx < h2s.length; idx++) {
      var h2 = h2s[idx];
      var nextH2 = h2s[idx + 1] || null;
      var collected = [];
      var cur = h2.nextSibling;
      while (cur && cur !== nextH2) {
        var nxt = cur.nextSibling;
        collected.push(cur);
        cur = nxt;
      }
      var card = document.createElement("div");
      card.className = "edu-rcard" + (idx > 0 ? " is-collapsed" : "");
      var top = document.createElement("div");
      top.className = "edu-rcard-top";
      var info = document.createElement("div");
      var cTitle = document.createElement("div");
      cTitle.className = "edu-rcard-title";
      cTitle.textContent = (h2.textContent || "").replace(/¶$/, "").trim();
      var firstP = collected.find(function (n) { return n.nodeType === 1 && n.tagName === "P"; });
      var cSum = document.createElement("div");
      cSum.className = "edu-rcard-summary";
      cSum.textContent = firstP ? (firstP.textContent || "").trim().slice(0, 180) : "";
      info.appendChild(cTitle);
      if (cSum.textContent) info.appendChild(cSum);

      var cardBody = document.createElement("div");
      cardBody.className = "edu-rcard-body";
      collected.forEach(function (n) { cardBody.appendChild(n); });
      h2.remove();

      var codeEl = cardBody.querySelector("pre code");
      var sqlText = codeEl ? (codeEl.textContent || "").trim() : "";
      var hasSql = Boolean(sqlText) && (mdPath.indexOf("cookbook/") === 0 || /\bSELECT\b/i.test(sqlText));
      var tblMatch = sqlText.match(/\b(?:FROM|JOIN)\s+([a-z0-9_]+\.[a-z0-9_]+)/i);
      var rawText = (cTitle.textContent + " " + cardBody.textContent);
      var layerKey = /\bL4_Restricted\b/i.test(rawText) ? "L4_Restricted" : (/\bL3_Confidential\b/i.test(rawText) ? "L3_Confidential" : (/\bL2_Internal\b/i.test(rawText) ? "L2_Internal" : (hasSql ? "L1_Public" : "")));
      if (layerKey || tblMatch) {
        var metaLine = document.createElement("div");
        metaLine.className = "edu-rcard-meta";
        if (layerKey) {
          var lPill = document.createElement("span");
          lPill.className = "edu-meta-pill " + layerKey.slice(0, 2).toLowerCase();
          lPill.textContent = layerKey;
          metaLine.appendChild(lPill);
        }
        if (tblMatch) {
          var tSpan = document.createElement("span");
          tSpan.textContent = tblMatch[1];
          metaLine.appendChild(tSpan);
        }
        if (hasSql && /snapshot_type\s*=\s*'census'/i.test(sqlText)) {
          var sSpan = document.createElement("span");
          sSpan.textContent = "· Snapshot: census";
          metaLine.appendChild(sSpan);
        }
        info.appendChild(metaLine);
      }

      var cardActs = document.createElement("div");
      cardActs.className = "edu-rcard-actions";
      if (hasSql) {
        var copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "edu-btn";
        copyBtn.textContent = "Copy SQL";
        copyBtn.onclick = (function (txt, btn) {
          return function () {
            if (navigator.clipboard) navigator.clipboard.writeText(txt);
            btn.textContent = "Copied ✓";
            setTimeout(function () { btn.textContent = "Copy SQL"; }, 1200);
          };
        })(sqlText, copyBtn);
        cardActs.appendChild(copyBtn);
      }
      var togBtn = document.createElement("button");
      togBtn.type = "button";
      togBtn.className = "edu-btn edu-btn-quiet";
      togBtn.textContent = idx === 0 ? "Collapse" : "Expand";
      togBtn.onclick = (function (c, b) {
        return function () {
          var collapsed = c.classList.toggle("is-collapsed");
          b.textContent = collapsed ? "Expand" : "Collapse";
          syncFade();
        };
      })(card, togBtn);
      cardActs.appendChild(togBtn);

      top.appendChild(info);
      top.appendChild(cardActs);
      card.appendChild(top);
      card.appendChild(cardBody);
      scroller.appendChild(card);
      cards.push({ el: card, title: cTitle.textContent, text: (cTitle.textContent + " " + cardBody.textContent).toLowerCase(), btn: togBtn });
    }

    var allChip = document.createElement("button");
    allChip.type = "button";
    allChip.className = "edu-chip active";
    allChip.textContent = "All (" + cards.length + ")";
    chipsWrap.appendChild(allChip);

    var sep = document.createElement("span");
    sep.className = "edu-bar-sep";
    chipsWrap.appendChild(sep);

    var expAllBtn = document.createElement("button");
    expAllBtn.type = "button";
    expAllBtn.className = "edu-chip";
    expAllBtn.textContent = "Expand All";
    var allExpanded = false;
    expAllBtn.onclick = function () {
      allExpanded = !allExpanded;
      expAllBtn.textContent = allExpanded ? "Collapse All" : "Expand All";
      cards.forEach(function (c) {
        c.el.classList.toggle("is-collapsed", !allExpanded);
        c.btn.textContent = allExpanded ? "Collapse" : "Expand";
      });
      syncFade();
    };
    chipsWrap.appendChild(expAllBtn);

    function syncFade() {
      var topY = stage.getBoundingClientRect().top;
      if (topY > 0 && window.innerHeight > topY + 220) {
        scroller.style.maxHeight = Math.floor(window.innerHeight - topY - 18) + "px";
      }
      var hasOverflow = scroller.scrollHeight > scroller.clientHeight + 6;
      var atTop = scroller.scrollTop > 6;
      var atBot = hasOverflow && (scroller.scrollTop + scroller.clientHeight < scroller.scrollHeight - 6);
      stage.setAttribute("data-scroll-top", atTop ? "1" : "0");
      stage.setAttribute("data-scroll-bottom", atBot ? "1" : "0");
    }
    scroller.addEventListener("scroll", syncFade, { passive: true });
    window.addEventListener("resize", syncFade, { passive: true });
    setTimeout(syncFade, 60);

    searchInp.addEventListener("input", function () {
      var q = searchInp.value.trim().toLowerCase();
      cards.forEach(function (c) {
        var match = !q || c.text.indexOf(q) !== -1;
        c.el.style.display = match ? "" : "none";
        if (q && match) {
          c.el.classList.remove("is-collapsed");
          c.btn.textContent = "Collapse";
        }
      });
      syncFade();
    });
  }

  function wireEditButtons() {
    var mdPath = resolveCurrentMarkdownPath();
    var editLinks = document.querySelectorAll('a.md-content__button[title*="Edit"]');
    editLinks.forEach(function (el) {
      el.style.display = "none";
      if (!canEdit || !mdPath || el.dataset.eduWired) return;
      el.dataset.eduWired = "1";
      el.addEventListener("click", function (ev) {
        ev.preventDefault();
        openEditor(mdPath, false);
      });
    });
    injectTopTabPlus();
    injectRailPagePlus();
    upgradePageCardsAndHeader(mdPath);
  }

  function refreshSession() {
    fetch("/cookbook-api/session", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : { can_edit: false }; })
      .then(function (s) {
        canEdit = Boolean(s && s.can_edit);
        if (s && typeof s.tab_count === "number") tabSummary = s;
        wireEditButtons();
      })
      .catch(function () {
        canEdit = false;
        wireEditButtons();
      });
  }

  if (typeof document$ !== "undefined" && document$.subscribe) {
    document$.subscribe(refreshSession);
  } else {
    document.addEventListener("DOMContentLoaded", refreshSession);
  }
})();
"""
        # Inject sorted editable paths and active tab inventory into JS bundle.
        .replace("__EDITABLE_PAGES__", extra_editable_json)
        .replace("__TAB_SUMMARY__", tab_summary_json)
    )
    return editor_js_text


def render_zensical_toml(
    cookbook_url: str,
    custom_tabs: list[dict[str, str]],
    custom_pages: list[dict[str, str]],
    allowed_custom_sections: dict[str, str],
) -> str:
    r"""Render ``zensical.toml`` navigation and theme configuration.

    Args:
        cookbook_url: Public Cookbook root URL written to ``site_url``.
        custom_tabs: User-created top-level tab descriptors.
        custom_pages: User-created Markdown page descriptors.
        allowed_custom_sections: Mapping of valid section slugs to display titles.

    Returns:
        Rendered TOML configuration string for Zensical static site builds.
    """
    # Alias parameters locally so the TOML f-string mirrors module-level names.
    COOKBOOK_URL = cookbook_url
    ALLOWED_CUSTOM_SECTIONS = allowed_custom_sections
    custom_nav_lines: dict[str, list[str]] = {sec: [] for sec in ALLOWED_CUSTOM_SECTIONS}
    # Append custom pages into their owning built-in section's navigation block.
    for cp in custom_pages:
        if cp["section"] in custom_nav_lines:
            custom_nav_lines[cp["section"]].append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
    # Join custom sub-page TOML lines for SQL Cookbook and Governance tabs.
    nav_cookbook_extra = "\n".join(custom_nav_lines["cookbook"])
    nav_gov_extra = "\n".join(custom_nav_lines["governance"])
    # Join custom Operations (`runbooks`) and Guides (`guides`) navigation entries.
    nav_run_extra = "\n".join(custom_nav_lines["runbooks"])
    nav_guide_extra = "\n".join(custom_nav_lines["guides"])

    # Build top-level TOML nav arrays for each user-created custom tab and its pages.
    custom_tab_nav_blocks: list[str] = []
    for ct in custom_tabs:
        ct_pages = [f'    {{ "{ct["title"]}" = "{ct["path"]}" }},']
        # Collect any custom pages filed under this custom tab's slug.
        for cp in custom_pages:
            if cp["section"] == ct["slug"]:
                ct_pages.append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
        # Format TOML nested array block for this custom top tab.
        custom_tab_nav_blocks.append(f'  {{ "{ct["title"]}" = [\n' + "\n".join(ct_pages) + "\n  ] },")
    nav_custom_tabs = "\n".join(custom_tab_nav_blocks)

    # Interpolate site URL, custom navigation entries, theme features, and extensions.
    zensical_toml = f"""[project]
site_name = "EduOSS Cookbook"
site_url = "{COOKBOOK_URL}/"
site_description = "Higher-Education Institutional Research, Governance, SQL Cookbook, and Analytics Knowledge Base"
repo_url = "https://github.com/division-labs/edu-oss"
repo_name = "division-labs/edu-oss"
edit_uri = "edit/main/docs/cookbook/"
docs_dir = "docs"
site_dir = "site_stage"
extra_css = ["stylesheets/extra.css"]
extra_javascript = ["javascripts/cookbook-editor.js"]

nav = [
  {{ "Home" = "index.md" }},
  {{ "SQL Cookbook" = [
    {{ "Overview & Term Codes" = "cookbook/index.md" }},
    {{ "Enrollment, SCH & Census" = "cookbook/enrollment-and-census-sql.md" }},
    {{ "Retention, Grad & DFW" = "cookbook/retention-and-grad-sql.md" }},
    {{ "DFW & Net Tuition SQL" = "cookbook/dfw-and-net-tuition-sql.md" }},
    {{ "Superset BI & RLS" = "cookbook/superset-bi-and-rls.md" }},
    {{ "Planning Calendar SQL" = "cookbook/institutional-planning-calendar-sql.md" }},
    {{ "Refresh Calendar SQL" = "cookbook/data-refresh-calendar-sql.md" }},
{nav_cookbook_extra}
  ] }},
  {{ "Governance" = [
    {{ "Business Glossary" = "governance/business-glossary-and-metrics.md" }},
    {{ "Medallion Data Catalog" = "architecture/medallion-data-catalog.md" }},
    {{ "Sensitivity & FERPA" = "governance/data-classification-and-ferpa.md" }},
    {{ "Column Classification QA" = "governance/column-classification-qa.md" }},
    {{ "Survey IRB & Cooldown" = "governance/survey-governance-and-cooldown.md" }},
    {{ "Stewards & RACI" = "governance/steward-directory-and-raci.md" }},
{nav_gov_extra}
  ] }},
  {{ "Operations" = [
    {{ "Dual-Server Lakehouse" = "architecture/dual-server-lakehouse.md" }},
    {{ "Snapshots & Restatements" = "architecture/snapshot-and-restatement.md" }},
    {{ "Overnight ELT & Drift" = "architecture/dagster-orchestration-and-drift.md" }},
    {{ "SOP-01: IPEDS Filing" = "runbooks/sop-01-ipeds-fall-enrollment.md" }},
    {{ "SOP-02: SLDS & NSC" = "runbooks/sop-02-state-slds-and-nsc-exchange.md" }},
    {{ "Quarantine & Drift Triage" = "runbooks/incident-quarantine-and-drift-triage.md" }},
    {{ "SEM Forecast & HLC" = "runbooks/sem-forecast-and-accreditation.md" }},
{nav_run_extra}
  ] }},
  {{ "Guides & Strategy" = [
    {{ "Campus Data Literacy" = "guides/campus-data-literacy.md" }},
    {{ "EduAI Self-Service" = "guides/eduai-self-service-and-verification.md" }},
    {{ "FAQ: Census vs. Banner" = "guides/faq-census-vs-live-data.md" }},
    {{ "Request Intake & SLAs" = "guides/policy-data-request-prioritization.md" }},
    {{ "Engineer Onboarding" = "onboarding/new-analytics-engineer.md" }},
    {{ "Modernization & 5-Yr TCO" = "strategy/modernization-and-tco.md" }},
    {{ "HECVAT 4 & RFP Rubric" = "strategy/hecvat-4-rfp-rubric.md" }},
    {{ "Master Reporting Calendar" = "strategy/master-reporting-calendar.md" }},
{nav_guide_extra}
  ] }},
{nav_custom_tabs}
]

[project.theme]
language = "en"
features = [
  "content.action.edit",
  "content.action.view",
  "content.code.copy",
  "content.tabs.link",
  "content.tooltips",
  "navigation.instant",
  "navigation.instant.prefetch",
  "navigation.path",
  "navigation.sections",
  "navigation.tabs",
  "navigation.tabs.sticky",
  "navigation.top",
  "navigation.tracking",
  "search.highlight",
]

[project.theme.icon]
logo = "lucide/book-open"

[[project.theme.palette]]
scheme = "default"
primary = "custom"
accent = "custom"
toggle.icon = "lucide/moon"
toggle.name = "Switch to dark mode"

[[project.theme.palette]]
scheme = "slate"
toggle.icon = "lucide/sun"
toggle.name = "Switch to light mode"

[project.markdown_extensions]
admonition = {{}}
attr_list = {{}}
md_in_html = {{}}
toc.permalink = true
pymdownx.arithmatex.generic = true
pymdownx.details = {{}}
pymdownx.emoji.emoji_generator = "zensical.extensions.emoji.to_svg"
pymdownx.emoji.emoji_index = "zensical.extensions.emoji.twemoji"
pymdownx.inlinehilite = {{}}
pymdownx.magiclink = {{}}
pymdownx.superfences.custom_fences = [
  {{ name = "mermaid", class = "mermaid", format = "pymdownx.superfences.fence_code_format" }},
]
pymdownx.tabbed.alternate_style = true
pymdownx.tasklist.custom_checkbox = true
"""
    return zensical_toml
