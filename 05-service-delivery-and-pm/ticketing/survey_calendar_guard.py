"""Institutional Planning Calendar & 30-day IRB survey conflict guard for Frappe intake (#121)."""

from __future__ import annotations

import calendar
import csv
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DUCKDB_PATH = REPO_ROOT / "data" / "university_lakehouse.duckdb"
DEFAULT_SEED_PATH = (
    REPO_ROOT
    / "02-elt-and-orchestration"
    / "university_analytics"
    / "seeds"
    / "seed_institutional_planning_events.csv"
)


def _clamp_month_day(year: int, month: int, day: int) -> date:
    """Return ``datetime.date(year, month, day)`` clamped to the last valid day of ``month``.

    Args:
        year: Four-digit calendar year.
        month: Calendar month (1–12).
        day: Desired day of month (e.g. 29 for Feb 29).

    Returns:
        Valid ``datetime.date`` clamped to ``calendar.monthrange(year, month)[1]``.
    """
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day, last_day))


def _nth_weekday(year: int, month: int, weekday_iso: int, nth: int) -> date:
    """Return the ``nth`` occurrence of ``weekday_iso`` (1=Mon..7=Sun) in ``year``/``month``.

    Args:
        year: Four-digit calendar year.
        month: Calendar month (1–12).
        weekday_iso: ISO weekday number (1=Monday .. 7=Sunday).
        nth: Positive 1-based occurrence (e.g., ``2`` for 2nd Monday), or
            negative/zero to resolve the last occurrence in the month.

    Returns:
        Resolved ``datetime.date`` for the requested weekday occurrence.
    """
    if nth > 0:
        # Step forward from the 1st of the month by modular weekday delta + `(nth-1)` weeks.
        first = date(year, month, 1)
        offset = (weekday_iso - first.isoweekday() + 7) % 7 + (nth - 1) * 7
        return first + timedelta(days=offset)
    # Step backward from the final day of the month to find the last matching weekday.
    last = date(year, month, calendar.monthrange(year, month)[1])
    offset = (last.isoweekday() - weekday_iso + 7) % 7
    return last - timedelta(days=offset)


def _fallback_term_milestones(
    year: int,
    calendar_system: str = "SEMESTER",
) -> dict[str, dict[str, date]]:
    """Compute synthetic term milestones when DuckDB ``ref_term_calendar`` is absent.

    Used by ``load_planning_events_fallback()`` before DuckDB has been seeded,
    ensuring ``TERM_RELATIVE`` IRB survey blackout windows and campus breaks still
    resolve cleanly.

    Args:
        year: Four-digit calendar year for the term start anchor.
        calendar_system: Academic calendar system (``SEMESTER``, ``QUARTER``, or
            ``TRIMESTER``); ``QUARTER`` adds a ``WINTER`` term key.

    Returns:
        Nested dict ``{season_name: {milestone_code: date}}``.
    """
    cal = calendar_system.strip().upper() or "SEMESTER"
    # Anchor Spring to 2nd Monday of Jan, Summer to 3rd Monday of May, Fall to 4th Monday of Aug.
    spring_start = _nth_weekday(year, 1, 1, 2)
    summer_start = _nth_weekday(year, 5, 1, 3)
    fall_start = _nth_weekday(year, 8, 1, 4)
    specs: dict[str, tuple[date, int]] = {
        # Standard term lengths in days from start_date to End-of-Term (EOT).
        "SPRING": (spring_start, 105),
        "SUMMER": (summer_start, 70),
        "FALL": (fall_start, 105),
    }
    # Quarter-calendar schools also emit a `WINTER` milestone anchor.
    if cal == "QUARTER":
        specs["WINTER"] = (spring_start, 75)
    out: dict[str, dict[str, date]] = {}
    for season, (s_dt, eot_days) in specs.items():
        # Derive Add/Drop (+7d), Census (+14d), Midterm (+52d), and EOT milestones.
        out[season] = {
            "START": s_dt,
            "ADD_DROP": s_dt + timedelta(days=7),
            # 14-day Census and ~mid-semester checkpoints relative to term start.
            "CENSUS": s_dt + timedelta(days=14),
            "MIDTERM": s_dt + timedelta(days=52),
            "EOT": s_dt + timedelta(days=eot_days),
        }
    return out


def load_planning_events_fallback(
    seed_path: Path = DEFAULT_SEED_PATH,
    min_year: int | None = None,
    max_year: int | None = None,
    calendar_system: str = "SEMESTER",
) -> list[dict[str, object]]:
    """Evaluate ``seed_institutional_planning_events.csv`` directly without DuckDB.

    Expands ``FIXED_DATE``, ``ANNUAL_MONTH_DAY``, ``NTH_WEEKDAY``, and
    ``TERM_RELATIVE`` rules across ``[min_year, max_year]`` so Portal/Frappe
    calendar guards function cleanly even during cold boot before ``dbt build``.

    Args:
        seed_path: Path to ``seed_institutional_planning_events.csv``.
        min_year: Earliest calendar year to expand (defaults to current year - 1).
        max_year: Latest calendar year to expand (defaults to current year + 3).
        calendar_system: Active institutional calendar system filter.

    Returns:
        List of expanded planning event dictionaries including computed
        ``start_date``, ``end_date``, and ``cooldown_end_date`` ISO strings.
    """
    # Return empty list cleanly if seed CSV does not exist yet.
    if not seed_path.is_file():
        return []
    tz_name = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"
    today_yr = datetime.now(ZoneInfo(tz_name)).date().year
    # Default expansion window covers prior year through +3 academic planning years.
    y0 = min_year if min_year is not None else today_yr - 1
    y1 = max_year if max_year is not None else today_yr + 3
    eff_cal = calendar_system.strip().upper() or "SEMESTER"
    # Accumulate expanded calendar event dicts across all matching CSV rows.
    out: list[dict[str, object]] = []
    with seed_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            # Skip inactive rows and rules scoped to a different calendar system.
            if str(row.get("is_active", "true")).strip().lower() != "true":
                continue
            # Match wildcard `*` rules or those matching `calendar_system`.
            row_cal = str(row.get("calendar_system") or "*").strip().upper() or "*"
            if row_cal not in {"*", eff_cal}:
                continue
            # Parse rule classification, active year bounds, and survey cooldown days.
            rule = str(row.get("rule_type", "")).strip()
            eff_from = int(row["effective_from_year"]) if row.get("effective_from_year") else None
            eff_to = int(row["effective_to_year"]) if row.get("effective_to_year") else None
            cooldown_days = int(row["cooldown_days"] or 0)
            # Shared metadata template copied onto every expanded calendar instance.
            base = {
                # Core planning event identifier, category, and human-readable label.
                "event_id": row["event_id"],
                "event_category": row["event_category"],
                "event_name": row["event_name"],
                # Include owner, survey instrument code, career scope, and accreditation ref.
                "event_owner": row["event_owner"],
                "instrument_code": row.get("instrument_code") or None,
                "career_code": row.get("career_code") or "*",
                "cooldown_days": cooldown_days,
                # Attach optional accreditation tag and free-text notes.
                "accreditation_ref": row.get("accreditation_ref") or None,
                "notes": row.get("notes") or "",
            }
            if rule == "FIXED_DATE" and row.get("fixed_start_date") and row.get("fixed_end_date"):
                # Expand one-off fixed ISO date ranges verbatim.
                s_dt = date.fromisoformat(row["fixed_start_date"])
                e_dt = date.fromisoformat(row["fixed_end_date"])
                # Emit one fixed-window event dict with optional cooldown boundary.
                out.append(
                    {
                        # Copy shared event attributes and parsed ISO start/end dates.
                        **base,
                        "start_date": s_dt.isoformat(),
                        "end_date": e_dt.isoformat(),
                        # Compute post-survey fatigue cooldown end date when `cooldown_days > 0`.
                        "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                    }
                )
            elif rule == "ANNUAL_MONTH_DAY":
                # Expand recurring month/day windows (supporting Dec->Jan `year_crosses`).
                sm, sd = int(row["start_month"]), int(row["start_day"])
                em, ed = int(row["end_month"]), int(row["end_day"])
                crosses = str(row.get("year_crosses", "false")).strip().lower() == "true"
                # Loop across `[y0, y1]` applying effective year bounds and Feb-29 clamping.
                for yr in range(y0, y1 + 1):
                    # Respect optional effective year window (`effective_from_year..to`).
                    if (eff_from and yr < eff_from) or (eff_to and yr > eff_to):
                        continue
                    # Clamp month/day bounds and advance end year when wrapping Dec->Jan.
                    s_dt = _clamp_month_day(yr, sm, sd)
                    e_dt = _clamp_month_day(yr + 1 if crosses else yr, em, ed)
                    # Emit expanded annual instance with optional cooldown window.
                    out.append(
                        {
                            # Copy base fields plus resolved annual ISO dates.
                            **base,
                            "start_date": s_dt.isoformat(),
                            "end_date": e_dt.isoformat(),
                            # Compute cooldown end date only when `cooldown_days > 0`.
                            "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                        }
                    )
            elif rule == "NTH_WEEKDAY":
                # Expand nth-weekday holidays/milestones (e.g., 4th Thursday of Nov).
                sm = int(row["start_month"])
                wd = int(row["weekday_iso"])
                nth = int(row["nth_occurrence"])
                dur = int(row["duration_days"] or 1)
                # Loop across `[y0, y1]` skipping years outside effective bounds.
                for yr in range(y0, y1 + 1):
                    if (eff_from and yr < eff_from) or (eff_to and yr > eff_to):
                        continue
                    # Compute start date and span `duration_days - 1` inclusive days.
                    s_dt = _nth_weekday(yr, sm, wd, nth)
                    e_dt = s_dt + timedelta(days=max(0, dur - 1))
                    # Emit expanded nth-weekday event dict with optional cooldown boundary.
                    out.append(
                        {
                            # Copy base fields plus resolved nth-weekday ISO dates.
                            **base,
                            "start_date": s_dt.isoformat(),
                            "end_date": e_dt.isoformat(),
                            # Attach survey cooldown end date if configured.
                            "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                        }
                    )
            elif rule == "TERM_RELATIVE":
                # Expand milestones anchored relative to synthetic term CENSUS/EOT dates.
                season_sel = str(row.get("anchor_term_season") or "*").strip().upper()
                milestone = str(row.get("anchor_milestone") or "EOT").strip().upper()
                off_s = int(row["offset_start_days"] or 0)
                off_e = int(row["offset_end_days"] or 0)
                # Iterate years and term seasons matching `season_sel` (`*` / `MAJOR` / specific).
                for yr in range(y0, y1 + 1):
                    if (eff_from and yr < eff_from) or (eff_to and yr > eff_to):
                        continue
                    # Expand matching term seasons (`MAJOR` skips Summer; `*` matches all).
                    term_map = _fallback_term_milestones(yr, calendar_system=eff_cal)
                    for season_name, ms_dates in term_map.items():
                        # Skip non-matching seasons according to rule selector.
                        if season_sel == "MAJOR" and season_name == "SUMMER":
                            continue
                        if season_sel not in {"*", "MAJOR", season_name}:
                            continue
                        # Offset start/end days relative to the resolved term anchor date.
                        anchor = ms_dates.get(milestone) or ms_dates["EOT"]
                        s_dt = anchor + timedelta(days=off_s)
                        e_dt = anchor + timedelta(days=off_e)
                        # Emit expanded term-relative event dict with optional cooldown.
                        out.append(
                            {
                                # Copy base fields plus shifted term-relative ISO dates.
                                **base,
                                "start_date": s_dt.isoformat(),
                                "end_date": e_dt.isoformat(),
                                # Compute survey cooldown boundary from `end_date`.
                                "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                            }
                        )

    # Also synthesize UG Census and EOT blackout days per term across `[y0, y1]`.
    for yr in range(y0, y1 + 1):
        for season_name, ms_dates in _fallback_term_milestones(yr, calendar_system=eff_cal).items():
            for ms_key in ("CENSUS", "EOT"):
                m_dt = ms_dates[ms_key]
                # Emit `ACAD_CENSUS_*` and `ACAD_EOT_*` events for survey conflict checks.
                out.append(
                    {
                        # Synthetic academic blackout ID, category, and human-readable label.
                        "event_id": f"ACAD_{ms_key}_{yr}_{season_name}_UG",
                        "event_category": "ACADEMIC",
                        "event_name": f"UG {season_name.title()} {yr} {ms_key}",
                        # Tag Registrar ownership and IPEDS_EF reference.
                        "event_owner": "University_Registrar",
                        "instrument_code": None,
                        "career_code": "UG",
                        "cooldown_days": 0,
                        # Single-day milestone has `start_date == end_date` and no cooldown.
                        "accreditation_ref": "IPEDS_EF",
                        "notes": "",
                        # Record identical ISO start/end dates and empty cooldown.
                        "start_date": m_dt.isoformat(),
                        "end_date": m_dt.isoformat(),
                        "cooldown_end_date": None,
                    }
                )
    return out


def check_survey_window_conflicts(
    instrument_code: str,
    proposed_start_date: str | date,
    proposed_end_date: str | date,
    cooldown_window_days: int = 30,
    duckdb_path: Path = DEFAULT_DUCKDB_PATH,
    seed_path: Path = DEFAULT_SEED_PATH,
) -> dict[str, object]:
    """Validate a proposed campus survey against active surveys, 30-day cooldowns, breaks, and census/EOT blackouts.

    Args:
        instrument_code: Survey instrument identifier (e.g., ``"NSSE"``).
        proposed_start_date: Proposed survey launch date (ISO string or ``date``).
        proposed_end_date: Proposed survey close date (ISO string or ``date``).
        cooldown_window_days: Mandatory post-survey fatigue cooldown (minimum ``30``).
        duckdb_path: Path to DuckDB lakehouse containing ``fct_institutional_planning_events``.
        seed_path: Fallback CSV path when DuckDB is uninitialized.

    Returns:
        Approval report dict with ``is_approved``, ``conflict_count``, and
        ``conflicts`` list.

    Raises:
        ValueError: If ``proposed_end_date < proposed_start_date`` or
            ``cooldown_window_days < 30``.
    """
    # Normalize ISO date strings and validate date ordering + >=30d cooldown policy.
    p_start = date.fromisoformat(proposed_start_date) if isinstance(proposed_start_date, str) else proposed_start_date
    p_end = date.fromisoformat(proposed_end_date) if isinstance(proposed_end_date, str) else proposed_end_date
    # Enforce end >= start and minimum 30-day survey fatigue cooldown.
    if p_end < p_start:
        raise ValueError("proposed_end_date must be >= proposed_start_date")
    if cooldown_window_days < 30:
        raise ValueError("Campus human-subjects surveys require cooldown_window_days >= 30.")

    # Post-survey cooldown spans 30 post-survey days (end_date, end_date + cooldown_window_days], matching dim_institutional_calendar.sql.
    p_cooldown_end = p_end + timedelta(days=cooldown_window_days)
    conflicts: list[dict[str, str]] = []

    # Query authoritative planning events from DuckDB when built; else expand CSV.
    events: list[dict[str, object]] = []
    if duckdb_path.is_file():
        con = connect_duckdb(duckdb_path, read_only=True)
        try:
            # Guard query against unbuilt DuckDB files lacking planning fact table.
            tbl_exists = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
            ).fetchone()
            # Fetch active survey, break, and academic events when table exists.
            if tbl_exists and tbl_exists[0] > 0:
                # Load survey, break/closure, and academic milestone windows.
                rows = con.execute(
                    """
                    SELECT event_id, event_category, event_name, instrument_code,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE event_category IN ('SURVEY_IRB', 'BREAK_CLOSURE', 'ACADEMIC')
                    """
                ).fetchall()
                # Convert positional DuckDB rows to normalized event dictionaries.
                for eid, ecat, ename, icode, sdt, edt, cdt in rows:
                    events.append(
                        {
                            # Event identifier, category, display title, and survey instrument.
                            "event_id": eid,
                            "event_category": ecat,
                            "event_name": ename,
                            "instrument_code": icode,
                            # ISO window boundaries and post-survey cooldown end date.
                            "start_date": sdt,
                            "end_date": edt,
                            "cooldown_end_date": cdt,
                        }
                    )
        finally:
            con.close()

    # Fall back to deterministic CSV rule expansion if DuckDB had no events.
    if not events:
        events = load_planning_events_fallback(seed_path=seed_path, min_year=p_start.year - 1, max_year=p_end.year + 1)

    for ev in events:
        # Parse event window `[s_dt, e_dt]` and optional post-survey cooldown `[s_dt, c_dt]`.
        ecat = str(ev["event_category"])
        eid = str(ev["event_id"])
        ename = str(ev["event_name"])
        s_dt = date.fromisoformat(str(ev["start_date"]))
        # Cooldown extends beyond `end_date` for `SURVEY_IRB` windows.
        e_dt = date.fromisoformat(str(ev["end_date"]))
        c_dt = date.fromisoformat(str(ev["cooldown_end_date"])) if ev.get("cooldown_end_date") else e_dt

        if ecat == "SURVEY_IRB":
            # Reject if proposed survey+cooldown `[p_start, p_cooldown_end]` overlaps `[s_dt, c_dt]`.
            if p_start <= c_dt and s_dt <= p_cooldown_end:
                # Record statutory Census/EOT blackout conflict against proposed window.
                conflicts.append(
                    {
                        # Flag 30-day IRB survey fatigue collision with overlapping window.
                        "conflict_type": "SURVEY_COOLDOWN_COLLISION",
                        "event_id": eid,
                        "event_name": ename,
                        # Include inclusive `[start, cooldown_end]` range in conflict output.
                        "window": f"{s_dt.isoformat()} .. {c_dt.isoformat()}",
                    }
                )
        elif ecat == "BREAK_CLOSURE":
            # Reject active survey fielding overlapping official campus breaks/holidays.
            if p_start <= e_dt and s_dt <= p_end:
                conflicts.append(
                    {
                        # Flag campus break/closure overlap against `[p_start, p_end]`.
                        "conflict_type": "CAMPUS_BREAK_OVERLAP",
                        "event_id": eid,
                        "event_name": ename,
                        # Include inclusive `[start, end]` range of the campus break.
                        "window": f"{s_dt.isoformat()} .. {e_dt.isoformat()}",
                    }
                )
        elif (
            # Reject active fielding overlapping Registrar Census Day or EOT finals blackout.
            ecat == "ACADEMIC"
            and eid.startswith(("ACAD_CENSUS", "ACAD_EOT"))
            # Overlap holds when proposed `[p_start, p_end]` intersects `[s_dt, e_dt]`.
            and p_start <= e_dt
            and s_dt <= p_end
        ):
            conflicts.append(
                {
                    # Flag statutory Census/EOT academic blackout conflict.
                    "conflict_type": "ACADEMIC_BLACKOUT_OVERLAP",
                    "event_id": eid,
                    "event_name": ename,
                    # Include exact ISO milestone window `[start, end]` in conflict entry.
                    "window": f"{s_dt.isoformat()} .. {e_dt.isoformat()}",
                }
            )

    # Approve proposed window only when zero cooldown, break, or census/EOT conflicts exist.
    return {
        # Echo normalized proposed survey coordinates and cooldown window.
        "instrument_code": instrument_code,
        "proposed_start_date": p_start.isoformat(),
        "proposed_end_date": p_end.isoformat(),
        # Surface effective cooldown end date, boolean approval, and conflict list.
        "cooldown_end_date": p_cooldown_end.isoformat(),
        "is_approved": len(conflicts) == 0,
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }
