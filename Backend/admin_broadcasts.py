import json
from typing import Annotated, Any, Literal
from uuid import NAMESPACE_URL, uuid5

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from Backend.auth import require_admin
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Backend.templates_service import (
    ensure_templates_tables,
    format_expiry_display,
    list_templates,
    render_template_text,
)
from Backend.warranty_reminders import send_whatsapp_message
from Database.warranty_service import ensure_warranty_table, get_simulated_date

router = APIRouter(
    prefix="/admin/broadcasts",
    dependencies=[Depends(require_admin)],
)
AdminConnection = Annotated[
    psycopg2.extensions.connection, Depends(get_db_connection)
]


class BroadcastSendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_key: str = Field(min_length=1, max_length=64)
    segment: Literal["all", "expiring_soon", "expired", "custom"] = "all"
    channel: Literal["simulator", "whatsapp", "both"] = "simulator"
    phone_numbers: list[str] = Field(default_factory=list)
    custom_body: str | None = Field(default=None, max_length=2000)


def _load_audience_records(conn: psycopg2.extensions.connection) -> list[dict[str, Any]]:
    """Merge CRM customers and Warranty records into one deduplicated audience list."""
    ensure_warranty_table(conn)
    sim_date = get_simulated_date(conn)
    by_phone: dict[str, dict[str, Any]] = {}
    with conn.cursor() as cursor:
        cursor.execute("SELECT phone_number, customer_name, device_model, warranty_expires_at FROM user_warranties;")
        for phone_number, customer_name, device_model, expires_at in cursor.fetchall():
            normalized = normalize_phone_number(phone_number)
            days_remaining = (expires_at - sim_date).days if expires_at else None
            segments = ["warranty"] + (["expired" if days_remaining <= 0 else "expiring_soon" if days_remaining <= 10 else "active"] if days_remaining is not None else [])
            by_phone[normalized] = {
                "phone_number": normalized, "customer_name": customer_name or "Customer",
                "device_model": device_model or "Laptop",
                "warranty_expires_at": expires_at.isoformat() if expires_at else None,
                "expiry_display": format_expiry_display(expires_at) if expires_at else "",
                "days_remaining": days_remaining, "segments": segments,
            }
        cursor.execute("SELECT phone, normalized_phone, customer_name FROM customers;")
        for phone, normalized_phone, customer_name in cursor.fetchall():
            normalized = normalized_phone or normalize_phone_number(phone)
            existing = by_phone.get(normalized)
            if existing:
                if "crm" not in existing["segments"]:
                    existing["segments"].append("crm")
                if customer_name and existing["customer_name"] in ("Customer", "Unnamed customer"):
                    existing["customer_name"] = customer_name
            else:
                by_phone[normalized] = {
                    "phone_number": normalized, "customer_name": customer_name or "Customer",
                    "device_model": "Laptop", "warranty_expires_at": None,
                    "expiry_display": "", "days_remaining": None, "segments": ["crm"],
                }
    return sorted(by_phone.values(), key=lambda item: (item["customer_name"].lower(), item["phone_number"]))


def _deliver_to_simulator_inbox(
    conn: psycopg2.extensions.connection, recipient: dict[str, Any], message: str, buttons: list[dict[str, str]]
) -> None:
    conversation_id = str(uuid5(NAMESPACE_URL, f"whatsapp:{recipient['phone_number']}"))
    with conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT state FROM agent_conversations WHERE conversation_id = %s;", (conversation_id,))
            row = cursor.fetchone()
            state = dict(row[0]) if row and isinstance(row[0], dict) else {"messages": [], "pending_appointment": None}
            messages = list(state.get("messages") or [])
            messages.append({"role": "assistant", "content": message, **({"buttons": buttons} if buttons else {})})
            state["messages"] = messages
            profile = {**dict(state.get("customer_profile") or {}), "customer_name": recipient["customer_name"], "phone": recipient["phone_number"]}
            if recipient.get("device_model"):
                profile["device_model"] = recipient["device_model"]
            if recipient.get("warranty_expires_at"):
                profile["warranty_expires_at"] = recipient["warranty_expires_at"]
            state["customer_profile"] = profile
            cursor.execute(
                "INSERT INTO agent_conversations (conversation_id, state) VALUES (%s, %s::jsonb) ON CONFLICT (conversation_id) DO UPDATE SET state = EXCLUDED.state, updated_at = now();",
                (conversation_id, json.dumps(state, ensure_ascii=False)),
            )


@router.get("/audience")
def get_broadcast_audience(conn: AdminConnection) -> dict[str, object]:
    ensure_templates_tables(conn)
    audience = _load_audience_records(conn)
    return {"simulation_date": get_simulated_date(conn).isoformat(), "total": len(audience), "audience": audience}


@router.get("/history")
def get_broadcast_history(conn: AdminConnection) -> list[dict[str, object]]:
    ensure_templates_tables(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, template_key, template_name, segment, channel, recipient_count,
                   simulator_delivered, whatsapp_sent, whatsapp_failed, results, created_at
            FROM broadcast_logs ORDER BY created_at DESC, id DESC LIMIT 25;
            """
        )
        rows = cursor.fetchall()
    return [
        {
            "id": r[0], "template_key": r[1], "template_name": r[2], "segment": r[3],
            "channel": r[4], "recipient_count": r[5], "simulator_delivered": r[6],
            "whatsapp_sent": r[7], "whatsapp_failed": r[8], "results": r[9],
            "created_at": r[10].isoformat() if r[10] else None,
        }
        for r in rows
    ]


@router.post("/send")
def send_broadcast(request: BroadcastSendInput, conn: AdminConnection) -> dict[str, object]:
    ensure_templates_tables(conn)
    template = {item["template_key"]: item for item in list_templates(conn)}.get(request.template_key)
    if not template:
        raise HTTPException(status_code=404, detail="Selected template was not found.")

    audience = _load_audience_records(conn)
    if request.segment in ("expiring_soon", "expired"):
        recipients = [item for item in audience if request.segment in item["segments"]]
    elif request.segment == "custom":
        selected = {normalize_phone_number(p) for p in request.phone_numbers if p.strip()}
        recipients = [item for item in audience if item["phone_number"] in selected]
    else:
        recipients = audience
    if not recipients:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No recipients matched.")

    body_tpl = (request.custom_body or "").strip() or template["body"]
    buttons = list(template.get("buttons") or [])
    sim_count = wa_sent = wa_failed = 0
    results: list[dict[str, Any]] = []

    for recipient in recipients:
        rendered = render_template_text(body_tpl, {
            "customer_name": recipient["customer_name"],
            "device_model": recipient.get("device_model") or "Laptop",
            "days_remaining": recipient["days_remaining"] if recipient.get("days_remaining") is not None else 0,
            "expiry": recipient.get("expiry_display") or "N/A",
        })
        sim_status = wa_status = "skipped"
        error_detail = None
        if request.channel in ("simulator", "both"):
            _deliver_to_simulator_inbox(conn, recipient, rendered, buttons)
            sim_count += 1
            sim_status = "delivered"
        if request.channel in ("whatsapp", "both"):
            try:
                ok = send_whatsapp_message(recipient["phone_number"], rendered, buttons=buttons, use_content_template=False)
                wa_sent += int(ok)
                wa_status = "sent" if ok else "dry_run"
            except Exception as error:
                wa_failed += 1
                wa_status = "failed"
                error_detail = str(error)
        results.append({"phone_number": recipient["phone_number"], "customer_name": recipient["customer_name"], "simulator_status": sim_status, "whatsapp_status": wa_status, "error": error_detail})

    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO broadcast_logs (template_key, template_name, segment, channel, recipient_count, simulator_delivered, whatsapp_sent, whatsapp_failed, results)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb) RETURNING id, created_at;
                """,
                (template["template_key"], template["name"], request.segment, request.channel, len(recipients), sim_count, wa_sent, wa_failed, json.dumps(results, ensure_ascii=False)),
            )
            log_row = cursor.fetchone()
    return {
        "id": log_row[0], "template_key": template["template_key"], "template_name": template["name"],
        "segment": request.segment, "channel": request.channel, "recipient_count": len(recipients),
        "simulator_delivered": sim_count, "whatsapp_sent": wa_sent, "whatsapp_failed": wa_failed,
        "results": results, "created_at": log_row[1].isoformat() if log_row[1] else None,
    }
