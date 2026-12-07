from datetime import date, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from Database.crm_stage_utils import canonical_whatsapp_phone, phone_lookup_variants


def _to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _matches_conversation(conversation_id: str, *phones: str | None) -> bool:
    for phone in phones:
        for variant in phone_lookup_variants(phone):
            if str(uuid5(NAMESPACE_URL, f"whatsapp:{variant}")) == conversation_id:
                return True
    return False


def _find_customer_and_warranty(
    cursor: Any, conv_id: str, candidate_phone: str | None
) -> tuple[tuple[Any, ...] | None, tuple[Any, ...] | None]:
    cust: tuple[Any, ...] | None = None
    uw: tuple[Any, ...] | None = None
    cust_cols = "id, phone, normalized_phone, customer_name, sales_stage, repair_stage, bot_auto_reply"
    uw_cols = "phone_number, customer_name, device_model, warranty_expires_at, customer_id"

    if candidate_phone:
        variants = phone_lookup_variants(candidate_phone)
        if variants:
            cursor.execute(f"SELECT {cust_cols} FROM customers WHERE normalized_phone = ANY(%s) OR phone = ANY(%s) ORDER BY id ASC LIMIT 1;", (variants, variants))
            cust = cursor.fetchone()
            cust_id = int(cust[0]) if cust else None
            cursor.execute(f"SELECT {uw_cols} FROM user_warranties WHERE customer_id = %s OR phone_number = ANY(%s) ORDER BY updated_at DESC LIMIT 1;", (cust_id, variants))
            return cust, cursor.fetchone()

    cursor.execute(f"SELECT {cust_cols} FROM customers ORDER BY id ASC;")
    for row in cursor.fetchall():
        if _matches_conversation(conv_id, row[1], row[2]):
            cust = row
            break

    if cust is not None:
        variants = phone_lookup_variants(cust[1]) or phone_lookup_variants(cust[2])
        cursor.execute(f"SELECT {uw_cols} FROM user_warranties WHERE customer_id = %s OR phone_number = ANY(%s) ORDER BY updated_at DESC LIMIT 1;", (int(cust[0]), variants or [""]))
        return cust, cursor.fetchone()

    cursor.execute(f"SELECT {uw_cols} FROM user_warranties ORDER BY updated_at DESC;")
    for row in cursor.fetchall():
        if _matches_conversation(conv_id, row[0]):
            uw = row
            break
    if uw is not None and uw[4] is not None:
        cursor.execute(f"SELECT {cust_cols} FROM customers WHERE id = %s;", (int(uw[4]),))
        cust = cursor.fetchone()
    return cust, uw


def enrich_conversation_state(
    conn: Any,
    conversation_id: UUID | str,
    state: dict[str, Any] | None,
    sim_date: date,
    phone_hint: str | None = None,
) -> dict[str, Any]:
    """Load CRM profile, latest purchase/repair, warranty status, and bot_auto_reply into state."""
    base_state = dict(state) if isinstance(state, dict) else {"messages": [], "pending_appointment": None}
    profile = dict(base_state.get("customer_profile") or {})
    active_date = _to_date(sim_date) or date.today()
    candidate_phone = phone_hint or profile.get("phone") or profile.get("canonical_phone")

    with conn.cursor() as cursor:
        cust, uw = _find_customer_and_warranty(cursor, str(conversation_id), str(candidate_phone) if candidate_phone else None)
        last_purchase: dict[str, Any] | None = None
        last_repair: dict[str, Any] | None = None
        if cust is not None:
            cid = int(cust[0])
            cursor.execute(
                "SELECT id, invoice_number, invoice_date, item_name, total_amount, warranty_months, warranty_expires_at "
                "FROM crm_invoices WHERE customer_id = %s AND deal_type = 'sale' ORDER BY invoice_date DESC, id DESC LIMIT 1;",
                (cid,),
            )
            inv = cursor.fetchone()
            if inv:
                last_purchase = {
                    "id": int(inv[0]), "invoice_number": inv[1], "invoice_date": inv[2].isoformat() if inv[2] else None,
                    "item_name": inv[3], "total_amount": float(inv[4]), "warranty_months": int(inv[5]),
                    "warranty_expires_at": inv[6].isoformat() if inv[6] else None,
                }
            cursor.execute(
                "SELECT id, device_model, issue, status, amount, repaired_at, warranty_months, warranty_expires_at "
                "FROM crm_repairs WHERE customer_id = %s ORDER BY repaired_at DESC, id DESC LIMIT 1;",
                (cid,),
            )
            rep = cursor.fetchone()
            if rep:
                last_repair = {
                    "id": int(rep[0]), "device_model": rep[1], "issue": rep[2], "status": rep[3], "amount": float(rep[4]),
                    "repaired_at": rep[5].isoformat() if rep[5] else None, "warranty_months": int(rep[6]),
                    "warranty_expires_at": rep[7].isoformat() if rep[7] else None,
                }

    if cust is not None:
        profile.update({
            "customer_id": int(cust[0]),
            "phone": cust[1] or profile.get("phone"),
            "canonical_phone": canonical_whatsapp_phone(cust[1] or cust[2]),
            "sales_stage": cust[4] or "none",
            "repair_stage": cust[5] or "none",
            "bot_auto_reply": bool(cust[6]),
        })
        if cust[3]:
            profile["customer_name"] = cust[3]
    elif uw is not None:
        profile["phone"] = uw[0]
        profile["canonical_phone"] = canonical_whatsapp_phone(uw[0])
        if uw[1]:
            profile["customer_name"] = uw[1]
        profile.setdefault("sales_stage", "none")
        profile.setdefault("repair_stage", "none")
        profile.setdefault("bot_auto_reply", bool(base_state.get("bot_auto_reply", True)))
    elif phone_hint:
        profile["phone"] = phone_hint
        profile["canonical_phone"] = canonical_whatsapp_phone(phone_hint)

    if last_purchase is not None:
        profile["last_purchase"] = last_purchase
    if last_repair is not None:
        profile["last_repair"] = last_repair

    device_model = (uw[2] if uw and uw[2] else None) or (last_purchase["item_name"] if last_purchase else None) or (last_repair["device_model"] if last_repair else None) or profile.get("device_model")
    if device_model:
        profile["device_model"] = device_model

    exp_date = (
        _to_date(uw[3] if uw else None)
        or _to_date(last_purchase["warranty_expires_at"] if last_purchase else None)
        or _to_date(last_repair["warranty_expires_at"] if last_repair else None)
        or _to_date(profile.get("warranty_expires_at"))
    )
    if exp_date is not None:
        days_remaining = (exp_date - active_date).days
        profile["warranty_expires_at"] = exp_date.isoformat()
        profile["warranty_status"] = "active" if days_remaining >= 0 else "expired"
        profile["days_remaining"] = days_remaining
        profile["warranty_days_remaining"] = days_remaining

    if profile:
        base_state["customer_profile"] = profile
    base_state["bot_auto_reply"] = bool(profile.get("bot_auto_reply", base_state.get("bot_auto_reply", True)))
    return base_state
