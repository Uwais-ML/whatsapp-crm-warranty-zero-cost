from datetime import date, datetime
from typing import Any

from Backend.templates_service import render_template


def _first_val(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    return next((mapping[k] for k in keys if mapping.get(k) not in (None, "")), None)


def _first_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    val = _first_val(mapping, keys)
    return str(val).strip() if val is not None else ""


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _format_date(value: Any) -> str | None:
    parsed = _parse_date(value)
    return parsed.strftime("%d/%m/%Y") if parsed else None


def _warranty_summary(profile: dict[str, Any], active_date: date) -> tuple[str, str] | None:
    expiry = _parse_date(profile.get("warranty_expires_at"))
    if expiry is None:
        return None
    days_remaining = (expiry - active_date).days
    expiry_str = expiry.strftime("%d/%m/%Y")
    if days_remaining >= 0:
        unit = "day" if days_remaining == 1 else "days"
        return f"ACTIVE ({days_remaining} {unit} remaining)", expiry_str
    days_ago = abs(days_remaining)
    unit = "day" if days_ago == 1 else "days"
    return f"EXPIRED ({days_ago} {unit} ago)", expiry_str


def _format_purchase_summary(last_purchase: Any) -> str:
    if not isinstance(last_purchase, dict):
        return str(last_purchase).strip()
    item = _first_str(last_purchase, ("item_name", "item_or_device", "device_model", "laptop_model", "item", "model")) or "Laptop"
    meta: list[str] = []
    date_str = _format_date(_first_val(last_purchase, ("invoice_date", "date", "purchased_at", "created_at")))
    if date_str:
        meta.append(f"on {date_str}")
    invoice_no = _first_str(last_purchase, ("invoice_no", "invoice_number"))
    if invoice_no:
        meta.append(f"invoice {invoice_no}")
    amount = _first_val(last_purchase, ("total_amount", "amount"))
    if amount is not None:
        meta.append(f"INR {amount}")
    return f"{item} ({', '.join(meta)})" if meta else item


def _format_repair_summary(last_repair: Any) -> str:
    if not isinstance(last_repair, dict):
        return str(last_repair).strip()
    device = _first_str(last_repair, ("device_model", "item_name", "item_or_device", "device", "laptop_model", "model")) or "Laptop"
    issue = _first_str(last_repair, ("issue", "issue_summary", "problem", "notes"))
    status = _first_str(last_repair, ("status",))
    date_str = _format_date(_first_val(last_repair, ("repaired_at", "repair_date", "date", "updated_at", "created_at")))
    head = f"{device} - {issue}" if issue else device
    meta = [x for x in (f"status: {status}" if status else "", f"on {date_str}" if date_str else "") if x]
    return f"{head} ({', '.join(meta)})" if meta else head


def build_crm_prompt_context(profile: dict[str, Any] | None, active_date: date) -> str:
    """Build CRM profile, warranty status, and create_crm_lead instructions."""
    parts: list[str] = []
    if isinstance(profile, dict) and profile:
        scalar_bits = [
            f"{k}={profile[k]}"
            for k in ("customer_name", "phone", "device_model", "sales_stage", "repair_stage")
            if profile.get(k) not in (None, "") and not isinstance(profile[k], (dict, list))
        ]
        if not profile.get("phone") and profile.get("phone_number"):
            scalar_bits.append(f"phone={profile['phone_number']}")
        if scalar_bits:
            parts.append("Known customer on file: " + ", ".join(scalar_bits) + ".")
        if profile.get("last_purchase"):
            parts.append(f"Latest purchase: {_format_purchase_summary(profile['last_purchase'])}.")
        if profile.get("last_repair"):
            parts.append(f"Latest repair: {_format_repair_summary(profile['last_repair'])}.")
        warranty = _warranty_summary(profile, active_date)
        if warranty is not None:
            status_text, expiry_display = warranty
            parts.append(
                f"Warranty expiry: {expiry_display} — Status: {status_text}. "
                "When the customer mentions any repair complaint or issue (e.g. 'screen is not working'), "
                "automatically check this warranty status first, state whether warranty is ACTIVE or EXPIRED "
                "with the DD/MM/YYYY expiry date, and guide them accordingly."
            )
        else:
            parts.append(
                "When the customer reports a repair complaint (e.g. 'screen is not working'), "
                "check their warranty status on file first before suggesting paid repair."
            )
        parts.append(
            "You already have the known profile details above (phone, name, device_model if shown)—"
            "do NOT ask again for fields already on file when calling book_appointment or create_crm_lead."
        )

    parts.append(
        "CRM lead rules (create_crm_lead): ONLY invoke create_crm_lead when the customer "
        "explicitly asks to talk to the store/owner (lead_type='talk_to_owner', trigger_reason='talk_to_owner'), "
        "finalises buying a laptop (lead_type='sales', trigger_reason='finalise_buying'), "
        "or finalises repairing a device (lead_type='repair', trigger_reason='finalise_repairing'). "
        "Do NOT call create_crm_lead on casual greetings or general Q&A. "
        "If the user is a Guest missing customer_name or phone, ask for their name and phone number first."
    )
    return " ".join(parts)


def build_personalized_greeting(
    profile: dict[str, Any] | None, active_date: date
) -> tuple[str, list[dict[str, str]]] | None:
    """Return a personalized welcome + 3 quick replies for returning customers, or None for Guests."""
    if not isinstance(profile, dict) or not (
        profile.get("last_purchase") or profile.get("last_repair") or profile.get("device_model")
    ):
        return None

    name = _first_str(profile, ("customer_name",)) or "there"
    history_lines: list[str] = []
    if profile.get("last_purchase"):
        history_lines.append(f"Last purchase: {_format_purchase_summary(profile['last_purchase'])}")
    if profile.get("last_repair"):
        history_lines.append(f"Last repair: {_format_repair_summary(profile['last_repair'])}")
    if not profile.get("last_purchase") and not profile.get("last_repair") and profile.get("device_model"):
        history_lines.append(f"Device on file: {str(profile['device_model']).strip()}")

    warranty = _warranty_summary(profile, active_date)
    if warranty is not None:
        status_text, expiry_display = warranty
        warranty_line = f"Warranty status: {status_text} (expires {expiry_display})."
    else:
        warranty_line = "Warranty status: No active warranty on file."

    text, buttons = render_template(
        "returning_greeting",
        {
            "customer_name": name,
            "history_lines": "\n".join(history_lines),
            "warranty_line": warranty_line,
        },
    )
    cleaned = "\n".join(line for line in text.splitlines() if line.strip())
    return cleaned, buttons


def validate_crm_lead_args(
    arguments: dict[str, Any], profile: dict[str, Any] | None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Autofill customer_name & phone from profile; require valid name and >=5-digit phone."""
    prof = profile if isinstance(profile, dict) else {}
    customer_name = str(arguments.get("customer_name") or "").strip() or _first_str(prof, ("customer_name",))
    phone = str(arguments.get("phone") or "").strip() or _first_str(prof, ("phone", "phone_number"))
    digits = "".join(ch for ch in phone if ch.isdigit())
    missing = [f for f, bad in (("customer_name", not customer_name), ("phone", not phone or len(digits) < 5)) if bad]
    if missing:
        return None, {
            "status": "missing_information",
            "missing_fields": missing,
            "message": "Ask the customer for their name and phone number (at least 5 digits) first before calling create_crm_lead.",
        }
    lead_type = str(arguments.get("lead_type") or "").strip()
    trigger_reason = str(arguments.get("trigger_reason") or "").strip()
    if lead_type not in {"sales", "repair", "talk_to_owner"} or trigger_reason not in {"finalise_buying", "finalise_repairing", "talk_to_owner"}:
        return None, {
            "status": "invalid_arguments",
            "message": "lead_type must be 'sales', 'repair', or 'talk_to_owner' and trigger_reason must be 'finalise_buying', 'finalise_repairing', or 'talk_to_owner'.",
        }
    raw_budget = arguments.get("estimated_budget")
    estimated_budget: int | None = None
    if raw_budget is not None and raw_budget != "" and not isinstance(raw_budget, bool):
        try:
            estimated_budget = int(float(raw_budget))
        except (TypeError, ValueError):
            estimated_budget = None
    return {
        "customer_name": customer_name, "phone": phone,
        "lead_type": lead_type, "trigger_reason": trigger_reason,
        "summary": str(arguments.get("summary") or "").strip(),
        "device_or_item": str(arguments.get("device_or_item") or "").strip(),
        "estimated_budget": estimated_budget,
    }, None
