import calendar
import re
from datetime import date
from typing import Any


def phone_lookup_variants(phone: str | None) -> list[str]:
    """Return deduplicated phone lookup variants for matching CRM and WhatsApp records."""
    raw = str(phone or "").strip()
    if raw.lower().startswith("whatsapp:"):
        raw = raw.split(":", 1)[1].strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return []
    variants: list[str] = []

    def _add(val: str) -> None:
        if val and val not in variants:
            variants.append(val)

    _add(digits)
    if len(digits) == 10:
        _add(f"91{digits}")
    elif len(digits) == 11 and digits.startswith("0"):
        _add(digits[1:])
        _add(f"91{digits[1:]}")
    elif len(digits) == 12 and digits.startswith("91"):
        _add(digits[2:])
    elif len(digits) > 10:
        _add(digits[-10:])
    if raw and raw not in variants:
        _add(raw)
    return variants


def canonical_whatsapp_phone(phone: str | None) -> str:
    """Return canonical digits-only WhatsApp phone (prefixing 91 for 10-digit Indian numbers)."""
    raw = str(phone or "").strip()
    if raw.lower().startswith("whatsapp:"):
        raw = raw.split(":", 1)[1].strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    if len(digits) == 10:
        return f"91{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        return f"91{digits[1:]}"
    return digits


def compute_stages(
    closed_sales: int,
    has_sales_lead: bool,
    closed_repairs: int,
    has_repair_lead: bool,
) -> tuple[str, str]:
    """Compute (sales_stage, repair_stage) from closed counts and lead flags."""
    def _stage(closed: int, has_lead: bool) -> str:
        if closed >= 2:
            return "repeat"
        if closed == 1:
            return "closed"
        if has_lead:
            return "lead"
        return "none"

    return _stage(int(closed_sales or 0), bool(has_sales_lead)), _stage(
        int(closed_repairs or 0), bool(has_repair_lead)
    )


def add_months(base_date: date, months: int) -> date:
    """Add calendar months to base_date, clamping day to the target month's length."""
    if months <= 0:
        return base_date
    total_months = (base_date.year * 12 + (base_date.month - 1)) + months
    year, month_idx = divmod(total_months, 12)
    month = month_idx + 1
    day = min(base_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def detect_warranty_months(
    text: str | None,
    explicit_months: int | None = None,
    deal_type: str = "sale",
) -> int:
    """Detect warranty duration in months from an explicit value or item/notes text."""
    if explicit_months is not None:
        return max(0, int(explicit_months))

    cleaned = str(text or "").strip()
    if cleaned:
        if re.search(r"\b(?:no|without|zero)\s+warranty\b", cleaned, re.IGNORECASE):
            return 0
        year_match = re.search(r"\b(\d{1,2})\s*(?:years?|yrs?|yr)\b", cleaned, re.IGNORECASE)
        if year_match:
            return int(year_match.group(1)) * 12
        month_match = re.search(
            r"\b(\d{1,2})\s*(?:months?|mos?)\b", cleaned, re.IGNORECASE
        )
        if month_match:
            return int(month_match.group(1))
        short_match = re.search(
            r"(?:^|\W)(\d{1,2})\s*m(?=\s*(?:warranty|wty|$|,|\)|\]))",
            cleaned,
            re.IGNORECASE,
        )
        if short_match:
            return int(short_match.group(1))

    return 6 if str(deal_type or "sale").strip().lower() == "sale" else 0


def recompute_customer_stages(cursor: Any, customer_id: int) -> tuple[str, str]:
    """Recompute and persist sales_stage and repair_stage for a customer."""
    cursor.execute(
        "SELECT sales_lead_at, repair_lead_at FROM customers WHERE id = %s;",
        (customer_id,),
    )
    row = cursor.fetchone()
    if row is None:
        return ("none", "none")
    sales_lead_at, repair_lead_at = row

    cursor.execute(
        "SELECT COUNT(*) FROM crm_invoices WHERE customer_id = %s AND deal_type = 'sale';",
        (customer_id,),
    )
    closed_sales = int((cursor.fetchone() or (0,))[0] or 0)

    cursor.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE status = 'completed'),
            COUNT(*) FILTER (WHERE status IN ('pending', 'in_progress'))
        FROM crm_repairs
        WHERE customer_id = %s;
        """,
        (customer_id,),
    )
    repair_counts = cursor.fetchone() or (0, 0)
    closed_repairs = int(repair_counts[0] or 0)
    open_repairs = int(repair_counts[1] or 0)

    cursor.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE lead_type = 'sales' AND status = 'open'),
            COUNT(*) FILTER (WHERE lead_type = 'repair' AND status = 'open')
        FROM crm_leads
        WHERE customer_id = %s;
        """,
        (customer_id,),
    )
    lead_counts = cursor.fetchone() or (0, 0)

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM appointments
        WHERE customer_id = %s AND status IN ('requested', 'confirmed');
        """,
        (customer_id,),
    )
    open_appts = int((cursor.fetchone() or (0,))[0] or 0)

    has_sales_lead = sales_lead_at is not None or int(lead_counts[0] or 0) > 0
    has_repair_lead = (
        repair_lead_at is not None
        or int(lead_counts[1] or 0) > 0
        or open_repairs > 0
        or open_appts > 0
    )
    sales_stage, repair_stage = compute_stages(
        closed_sales, has_sales_lead, closed_repairs, has_repair_lead
    )
    cursor.execute(
        """
        UPDATE customers
        SET sales_stage = %s, repair_stage = %s, updated_at = now()
        WHERE id = %s;
        """,
        (sales_stage, repair_stage, customer_id),
    )
    return sales_stage, repair_stage
