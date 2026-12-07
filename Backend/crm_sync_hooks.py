from datetime import date, datetime, timezone
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from psycopg2.extensions import connection as PgConnection

from Backend.database import get_db_connection
from Database.crm_context_loader import enrich_conversation_state
from Database.crm_repository import list_crm_directory, sync_warranty_to_crm
from Database.crm_stage_utils import canonical_whatsapp_phone, recompute_customer_stages
from Database.warranty_service import get_simulated_date


def sync_warranty_safe(
    conn: Any,
    phone_number: str,
    customer_name: str | None,
    device_model: str | None,
    warranty_expires_at: date | str | None,
) -> None:
    """Sync warranty changes to CRM when using a real PostgreSQL connection."""
    if not isinstance(conn, PgConnection):
        return
    sync_warranty_to_crm(conn, phone_number, customer_name, device_model, warranty_expires_at)


def sync_appointment_to_crm_safe(
    conn: Any,
    customer_id: int,
    laptop_model: str,
    issue: str,
    preferred_date: date,
) -> None:
    """Record a repair lead/visit in CRM for booked appointments on real PG connections."""
    if not isinstance(conn, PgConnection):
        return
    visit_ts = datetime.now(timezone.utc)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO crm_repairs (customer_id, device_model, issue, status, amount, repaired_at, source, notes) "
                "VALUES (%s, %s, %s, 'pending', 0, %s, 'appointment', 'Booked via appointment form');",
                (customer_id, laptop_model, issue, preferred_date),
            )
            cursor.execute(
                "INSERT INTO crm_visits (customer_id, visited_at, purpose, source, notes) VALUES (%s, %s, %s, 'appointment', %s);",
                (customer_id, visit_ts, f"Appointment: {laptop_model}", issue),
            )
            cursor.execute(
                "UPDATE customers SET repair_lead_at = COALESCE(repair_lead_at, now()), "
                "last_visited_at = GREATEST(COALESCE(last_visited_at, %s), %s), updated_at = now() WHERE id = %s;",
                (visit_ts, visit_ts, customer_id),
            )
            recompute_customer_stages(cursor, customer_id)


def sync_customer_to_crm_safe(conn: Any, customer_id: int) -> None:
    """Recompute CRM stages after an admin customer upsert on real PG connections."""
    if not isinstance(conn, PgConnection):
        return
    with conn:
        with conn.cursor() as cursor:
            recompute_customer_stages(cursor, customer_id)


def load_enriched_state_and_date(
    conversation_id: UUID,
    base_state: dict[str, Any] | None,
    phone_hint: str | None = None,
) -> tuple[dict[str, Any] | None, date | None, bool]:
    """Enrich conversation state from PostgreSQL if configured; returns (state, sim_date, db_ready)."""
    try:
        conn_iter = get_db_connection()
        conn = next(conn_iter)
    except Exception:
        return base_state, None, False
    try:
        if not isinstance(conn, PgConnection):
            return base_state, None, False
        sim_date = get_simulated_date(conn)
        enriched = enrich_conversation_state(conn, conversation_id, base_state, sim_date, phone_hint=phone_hint)
        return enriched, sim_date, True
    finally:
        conn_iter.close()


def append_paused_user_message(
    state: dict[str, Any] | None,
    content: str,
    *,
    channel: str,
    sim_date: date | None = None,
) -> dict[str, Any]:
    """Append an incoming customer message when bot_auto_reply is paused."""
    updated = dict(state) if isinstance(state, dict) else {"messages": [], "pending_appointment": None}
    messages = list(updated.get("messages") or [])
    entry: dict[str, Any] = {
        "id": str(uuid4()),
        "role": "user",
        "content": content,
        "sender": "customer",
        "channel": channel,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if sim_date is not None:
        entry["simulated_date"] = sim_date.isoformat()
    messages.append(entry)
    updated["messages"] = messages
    return updated


def stamp_exported_messages(
    exported: dict[str, Any],
    prev_len: int,
    *,
    channel: str,
    sim_date: date | None = None,
) -> dict[str, Any]:
    """Stamp id, sender, channel, timestamp, and simulated_date onto newly added messages."""
    messages = exported.get("messages")
    if not isinstance(messages, list):
        return exported
    now_iso = datetime.now(timezone.utc).isoformat()
    stamped: list[Any] = []
    for idx, msg in enumerate(messages):
        if idx >= prev_len and isinstance(msg, dict) and msg.get("role") in ("user", "assistant"):
            item = dict(msg)
            item.setdefault("id", str(uuid4()))
            item.setdefault("sender", "customer" if item["role"] == "user" else "bot")
            item.setdefault("channel", channel)
            item.setdefault("timestamp", now_iso)
            if sim_date is not None:
                item.setdefault("simulated_date", sim_date.isoformat())
            stamped.append(item)
        else:
            stamped.append(msg)
    exported["messages"] = stamped
    return exported


def list_merged_simulator_customers(conn: Any) -> list[dict[str, Any]]:
    """Merge CRM directory customers and user_warranties for the Bot Simulator dropdown."""
    sim_customers: dict[str, dict[str, Any]] = {}
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT phone_number, customer_name, device_model, warranty_expires_at "
            "FROM user_warranties ORDER BY customer_name ASC, phone_number ASC;"
        )
        for phone_num, cust_name, dev_model, exp_at in cursor.fetchall():
            canon = canonical_whatsapp_phone(phone_num) or phone_num
            cid = str(uuid5(NAMESPACE_URL, f"whatsapp:{canon}"))
            sim_customers[cid] = {
                "phone_number": phone_num,
                "canonical_phone": canon,
                "customer_name": cust_name or phone_num,
                "device_model": dev_model or "Laptop",
                "warranty_expires_at": exp_at.isoformat() if exp_at else None,
                "conversation_id": cid,
                "sales_stage": "none",
                "repair_stage": "none",
                "bot_auto_reply": True,
            }
    directory = list_crm_directory(conn)
    for cust in directory.get("customers", []):
        phone = cust.get("phone") or cust.get("canonical_phone") or ""
        canon = cust.get("canonical_phone") or canonical_whatsapp_phone(phone) or phone
        cid = cust.get("conversation_id") or str(uuid5(NAMESPACE_URL, f"whatsapp:{canon}"))
        existing = sim_customers.get(cid, {})
        sim_customers[cid] = {
            "customer_id": cust.get("id"),
            "phone_number": phone or existing.get("phone_number") or canon,
            "canonical_phone": canon,
            "customer_name": cust.get("customer_name") or existing.get("customer_name") or phone,
            "device_model": cust.get("device_model") or existing.get("device_model") or "Laptop",
            "warranty_expires_at": cust.get("warranty_expires_at") or existing.get("warranty_expires_at"),
            "conversation_id": cid,
            "sales_stage": cust.get("sales_stage", "none"),
            "repair_stage": cust.get("repair_stage", "none"),
            "bot_auto_reply": bool(cust.get("bot_auto_reply", True)),
        }
    return sorted(sim_customers.values(), key=lambda c: (str(c["customer_name"]).lower(), str(c["phone_number"])))
