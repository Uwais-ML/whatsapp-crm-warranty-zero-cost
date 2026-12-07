from datetime import date, datetime, timedelta
import re
from typing import Any, Callable

from Backend.templates_service import render_template


def appointment_summary_buttons() -> list[dict[str, str]]:
    """Return interactive Yes / Edit / Cancel quick-reply buttons."""
    _, buttons = render_template("appointment_summary", {})
    return buttons or [
        {"id": "confirm_appointment", "title": "✅ Yes, Confirm"},
        {"id": "edit_appointment", "title": "✏️ Edit"},
        {"id": "cancel_appointment", "title": "❌ Cancel"},
    ]


def validate_time_and_slot(
    appointment: dict[str, str],
    slot_checker: Callable[[str, str], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Reject midnight placeholder times and check shop hours / slot conflicts."""
    pref_time = (appointment.get("preferred_time") or "").strip()
    if pref_time in ("00:00", "0:00", "24:00"):
        return (
            {"status": "missing_time"},
            "Please share a preferred time during shop hours (for example, 11:30 AM or 6:00 PM).",
        )
    if slot_checker is None:
        return None
    try:
        availability = slot_checker(appointment["preferred_date"], pref_time)
    except Exception:
        return None
    if not isinstance(availability, dict) or availability.get("available", True):
        return None

    reason_msg = str(availability.get("message") or "That appointment time is not available.")
    suggestions = availability.get("suggested_slots") or []
    if isinstance(suggestions, list) and suggestions:
        opts = ", ".join(
            f"{s['display_date']} at {s['display_time']}"
            for s in suggestions[:3]
            if isinstance(s, dict) and s.get("display_date") and s.get("display_time")
        )
        if opts:
            reason_msg = f"{reason_msg} Open slots: {opts}. Please reply with another time or date."
    return (
        {"status": "slot_unavailable", "reason": availability.get("reason", "unavailable")},
        reason_msg,
    )


def is_fake_booking_or_confirmation_claim(response: str) -> bool:
    """Detect hallucinated appointment booking/confirmation text when book_appointment was not called."""
    pattern = (
        r"(?:✅\s*)?\b(?:"
        r"(?:your|the)\s+(?:[\w-]+\s+){0,3}appointment\s+(?:is\s+(?:now\s+)?|has\s+been\s+)?(?:confirmed|booked|locked\s+in|scheduled)"
        r"|i(?:'ve| have)\s+(?:penciled\s+in|booked|confirmed|scheduled|locked\s+in)\s+(?:a|an|your)"
        r"|i\s+can\s+book\s+(?:a|an|your)\b.{0,60}\bjust\s+let\s+me\s+know\s+if\s+that\s+works"
        r")"
    )
    return bool(re.search(pattern, response or "", re.IGNORECASE))


def parse_natural_time(text: str, *, allow_bare_hour: bool = False) -> str | None:
    """Parse 12-hour ('6 pm', '6:30pm'), 24-hour ('18:00'), or bare shop hours ('7')."""
    match_12 = re.search(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b", text, re.IGNORECASE)
    if match_12:
        hour = int(match_12.group(1))
        minute = int(match_12.group(2) or "0")
        meridiem = match_12.group(3).lower()
        if meridiem == "pm" and hour != 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        return f"{hour:02d}:{minute:02d}"

    match_24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    if match_24:
        return f"{int(match_24.group(1)):02d}:{int(match_24.group(2)):02d}"

    if allow_bare_hour:
        bare = re.fullmatch(r"\s*(1[0-2]|[1-9])\s*(?:baje)?\s*", text, re.IGNORECASE)
        if bare:
            hour = int(bare.group(1))
            if 1 <= hour <= 8:
                hour += 12
            return f"{hour:02d}:00"
    return None


def parse_natural_date(text: str, active_date: date) -> str | None:
    """Parse common date expressions ('today', 'tomorrow', DD/MM/YYYY, YYYY-MM-DD)."""
    lowered = text.lower()
    if re.search(r"\btomorrow\b", lowered):
        return (active_date + timedelta(days=1)).isoformat()
    if re.search(r"\btoday\b", lowered):
        return active_date.isoformat()

    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso_match:
        try:
            return datetime.strptime(iso_match.group(1), "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass

    dmy_match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", text)
    if dmy_match:
        day, month, year = int(dmy_match.group(1)), int(dmy_match.group(2)), int(dmy_match.group(3))
        if year < 100:
            year += 2000
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            pass

    month_pat = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    md_match = re.search(rf"\b(\d{{1,2}})\s+({month_pat})\b|\b({month_pat})\s+(\d{{1,2}})\b", lowered)
    if md_match:
        day_s = md_match.group(1) or md_match.group(4)
        mon_s = (md_match.group(2) or md_match.group(3))[:3]
        try:
            month_num = datetime.strptime(mon_s, "%b").month
            return date(active_date.year, month_num, int(day_s)).isoformat()
        except ValueError:
            pass
    return None


def apply_inline_edit(
    pending: dict[str, str], prompt: str, active_date: date
) -> tuple[dict[str, str], list[str]]:
    """Apply natural field edits ('6 pm', 'tomorrow at 5 pm', 'laptop: ...') to pending."""
    updated = dict(pending)
    changed: list[str] = []

    new_time = parse_natural_time(prompt, allow_bare_hour=True)
    if new_time is not None:
        updated["preferred_time"] = new_time
        changed.append("preferred_time")

    new_date = parse_natural_date(prompt, active_date)
    if new_date is not None:
        updated["preferred_date"] = new_date
        changed.append("preferred_date")

    field_patterns = (
        ("laptop_model", r"(?:change\s+)?(?:laptop|device|model)\s*(?:to|:|=)\s*(.+)$"),
        ("issue", r"(?:change\s+)?(?:issue|problem)\s*(?:to|:|=)\s*(.+)$"),
        ("phone", r"(?:change\s+)?(?:phone|number)\s*(?:to|:|=)\s*(.+)$"),
        ("customer_name", r"(?:change\s+)?name\s*(?:to|:|=)\s*(.+)$"),
    )
    for field, pattern in field_patterns:
        match = re.search(pattern, prompt.strip(), re.IGNORECASE)
        if match and match.group(1).strip():
            updated[field] = match.group(1).strip()
            changed.append(field)

    return updated, changed


def handle_pending_edit_or_control(
    prompt: str,
    pending: dict[str, str],
    active_date: date,
    format_summary: Callable[[dict[str, str]], str],
    slot_checker: Callable[[str, str], dict[str, Any]] | None = None,
) -> tuple[str, dict[str, str], list[dict[str, str]]]:
    """Handle 'edit' button/text, inline field edits, or fallback prompt."""
    normalized = " ".join(prompt.strip().casefold().split())
    edit_triggers = {"edit", "edit_appointment", "✏️ edit", "change", "modify"}
    if normalized in edit_triggers:
        text, buttons = render_template("appointment_edit_prompt", {})
        return text, pending, buttons

    updated, changed = apply_inline_edit(pending, prompt, active_date)
    if changed:
        slot_error = validate_time_and_slot(updated, slot_checker)
        if slot_error is not None:
            return slot_error[1], pending, appointment_summary_buttons()
        return format_summary(updated), updated, appointment_summary_buttons()

    return (
        "Nothing has been submitted. Reply exactly 'yes' to submit this request, "
        "'edit' to change details, or 'no' to cancel it.",
        pending,
        appointment_summary_buttons(),
    )
