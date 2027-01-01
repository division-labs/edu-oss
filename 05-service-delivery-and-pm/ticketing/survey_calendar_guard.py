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
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day, last_day))


def _nth_weekday(year: int, month: int, weekday_iso: int, nth: int) -> date:
    if nth > 0:
        first = date(year, month, 1)
        offset = (weekday_iso - first.isoweekday() + 7) % 7 + (nth - 1) * 7
        return first + timedelta(days=offset)
    last = date(year, month, calendar.monthrange(year, month)[1])
    offset = (last.isoweekday() - weekday_iso + 7) % 7
    return last - timedelta(days=offset)


def _fallback_term_milestones(
    year: int,
    calendar_system: str = "SEMESTER",
) -> dict[str, dict[str, date]]:
    """Compute baseline academic term milestones when DuckDB ref_term_calendar is absent."""
    cal = calendar_system.strip().upper() or "SEMESTER"
    spring_start = _nth_weekday(year, 1, 1, 2)
    summer_start = _nth_weekday(year, 5, 1, 3)
    fall_start = _nth_weekday(year, 8, 1, 4)
    specs: dict[str, tuple[date, int]] = {
        "SPRING": (spring_start, 105),
        "SUMMER": (summer_start, 70),
        "FALL": (fall_start, 105),
    }
    if cal == "QUARTER":
        specs["WINTER"] = (spring_start, 75)
    out: dict[str, dict[str, date]] = {}
    for season, (s_dt, eot_days) in specs.items():
        out[season] = {
            "START": s_dt,
            "ADD_DROP": s_dt + timedelta(days=7),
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
    """Evaluate seed_institutional_planning_events.csv directly when DuckDB is absent."""
    if not seed_path.is_file():
        return []
    tz_name = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"
    today_yr = datetime.now(ZoneInfo(tz_name)).date().year
    y0 = min_year if min_year is not None else today_yr - 1
    y1 = max_year if max_year is not None else today_yr + 3
    eff_cal = calendar_system.strip().upper() or "SEMESTER"
    out: list[dict[str, object]] = []
    with seed_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if str(row.get("is_active", "true")).strip().lower() != "true":
                continue
            row_cal = str(row.get("calendar_system") or "*").strip().upper() or "*"
            if row_cal not in {"*", eff_cal}:
                continue
            rule = str(row.get("rule_type", "")).strip()
            eff_from = int(row["effective_from_year"]) if row.get("effective_from_year") else None
            eff_to = int(row["effective_to_year"]) if row.get("effective_to_year") else None
            cooldown_days = int(row["cooldown_days"] or 0)
            base = {
                "event_id": row["event_id"],
                "event_category": row["event_category"],
                "event_name": row["event_name"],
                "event_owner": row["event_owner"],
                "instrument_code": row.get("instrument_code") or None,
                "career_code": row.get("career_code") or "*",
                "cooldown_days": cooldown_days,
                "accreditation_ref": row.get("accreditation_ref") or None,
                "notes": row.get("notes") or "",
            }
            if rule == "FIXED_DATE" and row.get("fixed_start_date") and row.get("fixed_end_date"):
                s_dt = date.fromisoformat(row["fixed_start_date"])
                e_dt = date.fromisoformat(row["fixed_end_date"])
                out.append(
                    {
                        **base,
                        "start_date": s_dt.isoformat(),
                        "end_date": e_dt.isoformat(),
                        "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                    }
                )
            elif rule == "ANNUAL_MONTH_DAY":
                sm, sd = int(row["start_month"]), int(row["start_day"])
                em, ed = int(row["end_month"]), int(row["end_day"])
                crosses = str(row.get("year_crosses", "false")).strip().lower() == "true"
                for yr in range(y0, y1 + 1):
                    if (eff_from and yr < eff_from) or (eff_to and yr > eff_to):
                        continue
                    s_dt = _clamp_month_day(yr, sm, sd)
                    e_dt = _clamp_month_day(yr + 1 if crosses else yr, em, ed)
                    out.append(
                        {
                            **base,
                            "start_date": s_dt.isoformat(),
                            "end_date": e_dt.isoformat(),
                            "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                        }
                    )
            elif rule == "NTH_WEEKDAY":
                sm = int(row["start_month"])
                wd = int(row["weekday_iso"])
                nth = int(row["nth_occurrence"])
                dur = int(row["duration_days"] or 1)
                for yr in range(y0, y1 + 1):
                    if (eff_from and yr < eff_from) or (eff_to and yr > eff_to):
                        continue
                    s_dt = _nth_weekday(yr, sm, wd, nth)
                    e_dt = s_dt + timedelta(days=max(0, dur - 1))
                    out.append(
                        {
                            **base,
                            "start_date": s_dt.isoformat(),
                            "end_date": e_dt.isoformat(),
                            "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                        }
                    )
            elif rule == "TERM_RELATIVE":
                season_sel = str(row.get("anchor_term_season") or "*").strip().upper()
                milestone = str(row.get("anchor_milestone") or "EOT").strip().upper()
                off_s = int(row["offset_start_days"] or 0)
                off_e = int(row["offset_end_days"] or 0)
                for yr in range(y0, y1 + 1):
                    if (eff_from and yr < eff_from) or (eff_to and yr > eff_to):
                        continue
                    term_map = _fallback_term_milestones(yr, calendar_system=eff_cal)
                    for season_name, ms_dates in term_map.items():
                        if season_sel == "MAJOR" and season_name == "SUMMER":
                            continue
                        if season_sel not in {"*", "MAJOR", season_name}:
                            continue
                        anchor = ms_dates.get(milestone) or ms_dates["EOT"]
                        s_dt = anchor + timedelta(days=off_s)
                        e_dt = anchor + timedelta(days=off_e)
                        out.append(
                            {
                                **base,
                                "start_date": s_dt.isoformat(),
                                "end_date": e_dt.isoformat(),
                                "cooldown_end_date": (e_dt + timedelta(days=cooldown_days)).isoformat() if cooldown_days > 0 else None,
                            }
                        )

    for yr in range(y0, y1 + 1):
        for season_name, ms_dates in _fallback_term_milestones(yr, calendar_system=eff_cal).items():
            for ms_key in ("CENSUS", "EOT"):
                m_dt = ms_dates[ms_key]
                out.append(
                    {
                        "event_id": f"ACAD_{ms_key}_{yr}_{season_name}_UG",
                        "event_category": "ACADEMIC",
                        "event_name": f"UG {season_name.title()} {yr} {ms_key}",
                        "event_owner": "University_Registrar",
                        "instrument_code": None,
                        "career_code": "UG",
                        "cooldown_days": 0,
                        "accreditation_ref": "IPEDS_EF",
                        "notes": "",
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
    """Validate a proposed campus survey against active surveys, 30-day cooldowns, breaks, and census/EOT blackouts."""
    p_start = date.fromisoformat(proposed_start_date) if isinstance(proposed_start_date, str) else proposed_start_date
    p_end = date.fromisoformat(proposed_end_date) if isinstance(proposed_end_date, str) else proposed_end_date
    if p_end < p_start:
        raise ValueError("proposed_end_date must be >= proposed_start_date")
    if cooldown_window_days < 30:
        raise ValueError("Campus human-subjects surveys require cooldown_window_days >= 30.")

    # Post-survey cooldown spans 30 post-survey days (end_date, end_date + cooldown_window_days], matching dim_institutional_calendar.sql.
    p_cooldown_end = p_end + timedelta(days=cooldown_window_days)
    conflicts: list[dict[str, str]] = []

    events: list[dict[str, object]] = []
    if duckdb_path.is_file():
        con = connect_duckdb(duckdb_path, read_only=True)
        try:
            tbl_exists = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
            ).fetchone()
            if tbl_exists and tbl_exists[0] > 0:
                rows = con.execute(
                    """
                    SELECT event_id, event_category, event_name, instrument_code,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE event_category IN ('SURVEY_IRB', 'BREAK_CLOSURE', 'ACADEMIC')
                    """
                ).fetchall()
                for eid, ecat, ename, icode, sdt, edt, cdt in rows:
                    events.append(
                        {
                            "event_id": eid,
                            "event_category": ecat,
                            "event_name": ename,
                            "instrument_code": icode,
                            "start_date": sdt,
                            "end_date": edt,
                            "cooldown_end_date": cdt,
                        }
                    )
        finally:
            con.close()

    if not events:
        events = load_planning_events_fallback(seed_path=seed_path, min_year=p_start.year - 1, max_year=p_end.year + 1)

    for ev in events:
        ecat = str(ev["event_category"])
        eid = str(ev["event_id"])
        ename = str(ev["event_name"])
        s_dt = date.fromisoformat(str(ev["start_date"]))
        e_dt = date.fromisoformat(str(ev["end_date"]))
        c_dt = date.fromisoformat(str(ev["cooldown_end_date"])) if ev.get("cooldown_end_date") else e_dt

        if ecat == "SURVEY_IRB":
            if p_start <= c_dt and s_dt <= p_cooldown_end:
                conflicts.append(
                    {
                        "conflict_type": "SURVEY_COOLDOWN_COLLISION",
                        "event_id": eid,
                        "event_name": ename,
                        "window": f"{s_dt.isoformat()} .. {c_dt.isoformat()}",
                    }
                )
        elif ecat == "BREAK_CLOSURE":
            if p_start <= e_dt and s_dt <= p_end:
                conflicts.append(
                    {
                        "conflict_type": "CAMPUS_BREAK_OVERLAP",
                        "event_id": eid,
                        "event_name": ename,
                        "window": f"{s_dt.isoformat()} .. {e_dt.isoformat()}",
                    }
                )
        elif (
            ecat == "ACADEMIC"
            and eid.startswith(("ACAD_CENSUS", "ACAD_EOT"))
            and p_start <= e_dt
            and s_dt <= p_end
        ):
            conflicts.append(
                {
                    "conflict_type": "ACADEMIC_BLACKOUT_OVERLAP",
                    "event_id": eid,
                    "event_name": ename,
                    "window": f"{s_dt.isoformat()} .. {e_dt.isoformat()}",
                }
            )

    return {
        "instrument_code": instrument_code,
        "proposed_start_date": p_start.isoformat(),
        "proposed_end_date": p_end.isoformat(),
        "cooldown_end_date": p_cooldown_end.isoformat(),
        "is_approved": len(conflicts) == 0,
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }
