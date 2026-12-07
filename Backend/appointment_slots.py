from datetime import date, datetime, time, timedelta
from typing import Any

import psycopg2

from Database.seed_catalog import ensure_default_working_hours
from Database.warranty_service import get_simulated_date


def _to_minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _format_time_12h(value: time) -> str:
    return value.strftime("%I:%M %p").lstrip("0")


def _load_day_hours(
    conn: psycopg2.extensions.connection, target_date: date
) -> tuple[bool, time | None, time | None]:
    ensure_default_working_hours(conn)
    weekday = target_date.strftime("%A").lower()
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT data FROM business_data
            WHERE record_type = 'today' AND record_key = 'current';
            """
        )
        today_row = cursor.fetchone()
        if today_row and isinstance(today_row[0], dict):
            today_data = today_row[0]
            if str(today_data.get("business_date") or "")[:10] == target_date.isoformat():
                details = today_data.get("details") if isinstance(today_data.get("details"), dict) else {}
                if details.get("closed"):
                    return True, None, None
                open_raw = today_data.get("opening_time")
                close_raw = today_data.get("closing_time")
                if open_raw and close_raw:
                    return (
                        False,
                        time.fromisoformat(str(open_raw)[:5]),
                        time.fromisoformat(str(close_raw)[:5]),
                    )

        cursor.execute(
            """
            SELECT data FROM business_data
            WHERE record_type = 'working_hours' AND record_key = 'weekly';
            """
        )
        weekly_row = cursor.fetchone()
    schedule = (
        weekly_row[0].get("schedule", {})
        if weekly_row and isinstance(weekly_row[0], dict)
        else {}
    )
    day_info = schedule.get(weekday) if isinstance(schedule, dict) else None
    if not isinstance(day_info, dict):
        return False, time(11, 0), time(20, 0)
    if day_info.get("closed"):
        return True, None, None
    open_str = str(day_info.get("opening_time") or "11:00")[:5]
    close_str = str(day_info.get("closing_time") or "20:00")[:5]
    return False, time.fromisoformat(open_str), time.fromisoformat(close_str)


def _booked_minutes_for_date(
    conn: psycopg2.extensions.connection, target_date: date
) -> list[int]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT preferred_time
            FROM appointments
            WHERE preferred_date = %s
              AND status <> 'rejected'
            ORDER BY preferred_time ASC;
            """,
            (target_date,),
        )
        rows = cursor.fetchall()
    return [_to_minutes(row[0]) for row in rows if row and row[0] is not None]


def _suggest_open_slots(
    conn: psycopg2.extensions.connection,
    start_date: date,
    preferred_minutes: int,
) -> list[dict[str, str]]:
    suggestions: list[dict[str, str]] = []
    for offset in range(4):
        day = start_date + timedelta(days=offset)
        closed, open_t, close_t = _load_day_hours(conn, day)
        if closed or open_t is None or close_t is None:
            continue
        booked = _booked_minutes_for_date(conn, day)
        open_m = _to_minutes(open_t)
        close_m = _to_minutes(close_t)
        candidates: list[int] = []
        cursor_m = open_m
        while cursor_m <= close_m - 30:
            if all(abs(cursor_m - b) >= 30 for b in booked):
                candidates.append(cursor_m)
            cursor_m += 30
        candidates.sort(key=lambda m: (abs(m - preferred_minutes), m))
        for mins in candidates[:3]:
            slot_time = time(mins // 60, mins % 60)
            suggestions.append(
                {
                    "date": day.isoformat(),
                    "display_date": day.strftime("%d/%m/%Y"),
                    "time": slot_time.strftime("%H:%M"),
                    "display_time": _format_time_12h(slot_time),
                }
            )
        if len(suggestions) >= 3:
            break
    return suggestions[:3]


def check_slot_availability(
    conn: psycopg2.extensions.connection,
    preferred_date: date,
    preferred_time: time,
) -> dict[str, Any]:
    """Validate that a requested date/time is not past, in shop hours, and unbooked."""
    sim_date = get_simulated_date(conn)
    if preferred_date < sim_date:
        suggestions = _suggest_open_slots(conn, sim_date, _to_minutes(preferred_time))
        return {
            "available": False,
            "reason": "past_date",
            "message": (
                f"{preferred_date.strftime('%d/%m/%Y')} is in the past "
                f"(today is {sim_date.strftime('%d/%m/%Y')})."
            ),
            "suggested_slots": suggestions,
        }

    if preferred_time.hour == 0 and preferred_time.minute == 0:
        suggestions = _suggest_open_slots(conn, preferred_date, 11 * 60)
        return {
            "available": False,
            "reason": "midnight_placeholder",
            "message": "12:00 AM is outside shop hours. Please ask the customer for a daytime appointment time.",
            "suggested_slots": suggestions,
        }

    closed, open_t, close_t = _load_day_hours(conn, preferred_date)
    req_m = _to_minutes(preferred_time)
    if closed or open_t is None or close_t is None:
        suggestions = _suggest_open_slots(conn, preferred_date + timedelta(days=1), req_m)
        return {
            "available": False,
            "reason": "shop_closed",
            "message": f"The shop is closed on {preferred_date.strftime('%A, %d/%m/%Y')}.",
            "suggested_slots": suggestions,
        }

    open_m = _to_minutes(open_t)
    close_m = _to_minutes(close_t)
    if req_m < open_m or req_m > close_m:
        suggestions = _suggest_open_slots(conn, preferred_date, req_m)
        return {
            "available": False,
            "reason": "outside_hours",
            "message": (
                f"{_format_time_12h(preferred_time)} is outside shop hours "
                f"({_format_time_12h(open_t)} to {_format_time_12h(close_t)}) "
                f"on {preferred_date.strftime('%d/%m/%Y')}."
            ),
            "suggested_slots": suggestions,
        }

    booked = _booked_minutes_for_date(conn, preferred_date)
    if any(abs(req_m - b) < 30 for b in booked):
        suggestions = _suggest_open_slots(conn, preferred_date, req_m)
        return {
            "available": False,
            "reason": "slot_taken",
            "message": (
                f"Another customer already has an appointment near "
                f"{_format_time_12h(preferred_time)} on {preferred_date.strftime('%d/%m/%Y')}."
            ),
            "suggested_slots": suggestions,
        }

    return {
        "available": True,
        "preferred_date": preferred_date.isoformat(),
        "preferred_time": preferred_time.strftime("%H:%M"),
        "display_date": preferred_date.strftime("%d/%m/%Y"),
        "display_time": _format_time_12h(preferred_time),
        "suggested_slots": [],
    }
