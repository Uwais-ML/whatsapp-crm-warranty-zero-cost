from datetime import datetime, timezone
import json
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from Backend.warranty_reminders import send_whatsapp_message
from Database.crm_stage_utils import canonical_whatsapp_phone


def _conv_id_for_phone(phone: str) -> str:
    canonical = canonical_whatsapp_phone(phone) or "".join(c for c in phone if c.isdigit())
    return str(uuid5(NAMESPACE_URL, f"whatsapp:{canonical}"))


def _format_messages(raw_messages: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_messages, list):
        return []
    return [
        {
            "id": m.get("id") or "",
            "role": m["role"],
            "content": m["content"],
            "sender": m.get("sender") or ("customer" if m["role"] == "user" else "bot"),
            "channel": m.get("channel") or "whatsapp",
            "timestamp": m.get("timestamp"),
            "simulated_date": m.get("simulated_date"),
            "buttons": m.get("buttons") if isinstance(m.get("buttons"), list) else [],
        }
        for m in raw_messages
        if isinstance(m, dict)
        and m.get("role") in ("user", "assistant")
        and isinstance(m.get("content"), str)
        and m["content"].strip()
    ]


def _load_customer_map(conn: Any) -> dict[str, dict[str, Any]]:
    by_conv: dict[str, dict[str, Any]] = {}
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.id, c.phone, c.normalized_phone, c.customer_name,
                   c.sales_stage, c.repair_stage, c.bot_auto_reply, c.updated_at,
                   inv.item_name, inv.warranty_expires_at,
                   rep.device_model, rep.warranty_expires_at
            FROM customers AS c
            LEFT JOIN LATERAL (
                SELECT item_name, warranty_expires_at
                FROM crm_invoices
                WHERE customer_id = c.id
                ORDER BY warranty_expires_at DESC NULLS LAST, invoice_date DESC, id DESC
                LIMIT 1
            ) inv ON TRUE
            LEFT JOIN LATERAL (
                SELECT device_model, warranty_expires_at
                FROM crm_repairs
                WHERE customer_id = c.id
                ORDER BY repaired_at DESC, id DESC
                LIMIT 1
            ) rep ON TRUE;
            """
        )
        for row in cursor.fetchall():
            cid_row, phone, norm_phone, name, s_stage, r_stage, auto_reply, upd_at = row[:8]
            inv_item = row[8] if len(row) > 8 else None
            inv_exp = row[9] if len(row) > 9 else None
            rep_dev = row[10] if len(row) > 10 else None
            rep_exp = row[11] if len(row) > 11 else None
            conv_id = _conv_id_for_phone(phone or norm_phone or "")
            exp_val = inv_exp or rep_exp
            by_conv[conv_id] = {
                "customer_id": cid_row,
                "phone": phone,
                "canonical_phone": canonical_whatsapp_phone(phone or norm_phone or ""),
                "customer_name": name or phone,
                "sales_stage": s_stage or "none",
                "repair_stage": r_stage or "none",
                "bot_auto_reply": True if auto_reply is None else bool(auto_reply),
                "updated_at": upd_at,
                "device_model": inv_item or rep_dev,
                "warranty_expires_at": exp_val.isoformat() if hasattr(exp_val, "isoformat") else exp_val,
            }
    return by_conv


def _thread_summary(cid: str, meta: dict[str, Any], state: dict[str, Any], updated_at: Any) -> dict[str, Any]:
    msgs = _format_messages(state.get("messages"))
    profile = dict(state.get("customer_profile") or {})
    last_msg = msgs[-1] if msgs else None
    bot_auto = state.get("bot_auto_reply")
    phone = meta.get("phone") or profile.get("phone") or ""
    return {
        "conversation_id": cid, "customer_id": meta.get("customer_id"),
        "customer_name": meta.get("customer_name") or profile.get("customer_name") or phone or "Guest",
        "phone": phone, "canonical_phone": meta.get("canonical_phone") or canonical_whatsapp_phone(phone),
        "device_model": meta.get("device_model") or profile.get("device_model"),
        "sales_stage": meta.get("sales_stage", "none"), "repair_stage": meta.get("repair_stage", "none"),
        "bot_auto_reply": bool(meta.get("bot_auto_reply", True) if bot_auto is None else bot_auto),
        "last_message": last_msg["content"] if last_msg else "",
        "last_sender": last_msg["sender"] if last_msg else None,
        "message_count": len(msgs),
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def list_owner_chat_threads(conn: Any) -> list[dict[str, Any]]:
    """List all customer WhatsApp/simulator threads with auto-reply and last message."""
    by_conv = _load_customer_map(conn)
    threads: dict[str, dict[str, Any]] = {}
    with conn.cursor() as cursor:
        cursor.execute("SELECT conversation_id::text, state, updated_at FROM agent_conversations ORDER BY updated_at DESC;")
        for cid, state, updated_at in cursor.fetchall():
            threads[cid] = _thread_summary(cid, by_conv.get(cid, {}), dict(state) if isinstance(state, dict) else {}, updated_at)
    for cid, meta in by_conv.items():
        threads.setdefault(cid, _thread_summary(cid, meta, {}, meta.get("updated_at")))
    return sorted(
        threads.values(),
        key=lambda item: (1 if item["message_count"] > 0 else 0, item["updated_at"] or "", item["customer_name"].lower()),
        reverse=True,
    )


def get_owner_chat_thread(conn: Any, conversation_id: UUID) -> dict[str, Any]:
    """Return full thread messages, auto-reply status, and customer metadata."""
    cid = str(conversation_id)
    meta = _load_customer_map(conn).get(cid, {})
    with conn.cursor() as cursor:
        cursor.execute("SELECT state, updated_at FROM agent_conversations WHERE conversation_id = %s;", (cid,))
        row = cursor.fetchone()
    state = dict(row[0]) if row and isinstance(row[0], dict) else {}
    updated_at = row[1] if row else meta.get("updated_at")
    messages = _format_messages(state.get("messages"))
    profile = {**dict(state.get("customer_profile") or {})}
    for key in ("customer_id", "customer_name", "phone", "device_model", "warranty_expires_at", "sales_stage", "repair_stage"):
        if meta.get(key) and not profile.get(key):
            profile[key] = meta[key]
    bot_auto = state.get("bot_auto_reply")
    return {
        "conversation_id": cid, "customer_id": meta.get("customer_id"),
        "customer_name": profile.get("customer_name") or meta.get("customer_name") or "Guest",
        "phone": profile.get("phone") or meta.get("phone") or "",
        "bot_auto_reply": bool(meta.get("bot_auto_reply", True) if bot_auto is None else bot_auto),
        "customer_profile": profile, "messages": messages, "message_count": len(messages),
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def _upsert_conv_state(cursor: Any, cid: str, state: dict[str, Any]) -> Any:
    cursor.execute(
        "INSERT INTO agent_conversations (conversation_id, state) VALUES (%s, %s::jsonb) "
        "ON CONFLICT (conversation_id) DO UPDATE SET state = EXCLUDED.state, updated_at = now() RETURNING updated_at;",
        (cid, json.dumps(state, ensure_ascii=False)),
    )
    return cursor.fetchone()[0]


def send_owner_message(conn: Any, conversation_id: UUID, content: str, send_whatsapp: bool = True) -> dict[str, Any]:
    """Save an owner message to the conversation and optionally send via WhatsApp."""
    cid = str(conversation_id)
    meta = _load_customer_map(conn).get(cid, {})
    entry = {
        "id": str(uuid4()), "role": "assistant", "content": content.strip(), "sender": "owner",
        "channel": "whatsapp" if send_whatsapp else "crm", "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    with conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT state FROM agent_conversations WHERE conversation_id = %s;", (cid,))
            row = cursor.fetchone()
            state = dict(row[0]) if row and isinstance(row[0], dict) else {"messages": [], "pending_appointment": None}
            state["messages"] = [*list(state.get("messages") or []), entry]
            profile = dict(state.get("customer_profile") or {})
            phone = profile.get("phone") or meta.get("phone") or ""
            if phone and not profile.get("phone"):
                profile["phone"] = phone
            if meta.get("customer_name") and not profile.get("customer_name"):
                profile["customer_name"] = meta["customer_name"]
            if profile:
                state["customer_profile"] = profile
            updated_at = _upsert_conv_state(cursor, cid, state)
    whatsapp_sent, whatsapp_status = False, "skipped"
    if send_whatsapp and phone:
        try:
            whatsapp_sent = bool(send_whatsapp_message(phone, entry["content"], use_content_template=False))
            whatsapp_status = "sent" if whatsapp_sent else "dry_run"
        except Exception as exc:
            whatsapp_status = f"failed: {exc}"
    return {
        "conversation_id": cid, "message": entry, "whatsapp_sent": whatsapp_sent,
        "whatsapp_status": whatsapp_status, "updated_at": updated_at.isoformat() if updated_at else None,
    }


def set_thread_auto_reply(conn: Any, conversation_id: UUID, bot_auto_reply: bool) -> dict[str, Any]:
    """Toggle bot_auto_reply in both agent_conversations state and matching customer row."""
    cid = str(conversation_id)
    meta = _load_customer_map(conn).get(cid, {})
    enabled = bool(bot_auto_reply)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT state FROM agent_conversations WHERE conversation_id = %s;", (cid,))
            row = cursor.fetchone()
            state = dict(row[0]) if row and isinstance(row[0], dict) else {"messages": [], "pending_appointment": None}
            state["bot_auto_reply"] = enabled
            updated_at = _upsert_conv_state(cursor, cid, state)
            if meta.get("customer_id"):
                cursor.execute("UPDATE customers SET bot_auto_reply = %s, updated_at = now() WHERE id = %s;", (enabled, meta["customer_id"]))
    return {"conversation_id": cid, "bot_auto_reply": enabled, "updated_at": updated_at.isoformat() if updated_at else None}
