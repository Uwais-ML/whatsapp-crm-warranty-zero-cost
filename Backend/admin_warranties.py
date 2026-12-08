import json
from datetime import date, datetime, timezone
from typing import Annotated
from uuid import NAMESPACE_URL, uuid4, uuid5

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from Backend.auth import require_admin
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Backend.templates_service import render_template
from Backend.warranty_reminders import (
    TwilioConfigurationError,
    TwilioMessageError,
    build_warranty_message_with_buttons,
    run_warranty_reminder_check,
    send_twilio_whatsapp_message,
)
from Database.crm_stage_utils import canonical_whatsapp_phone, phone_lookup_variants
from Database.warranty_service import (
    ensure_warranty_table,
    fetch_warranty_for_dashboard,
    get_reminder_occasions,
    get_reminder_schedule,
    get_simulated_date,
    list_all_warranty_invoices,
    list_warranty_reminder_logs,
    log_warranty_reminder_delivery,
    save_reminder_occasions,
    set_simulated_date,
)

router = APIRouter(
    prefix="/admin/warranties",
    dependencies=[Depends(require_admin)],
)
AdminConnection = Annotated[
    psycopg2.extensions.connection, Depends(get_db_connection)
]


class ReminderScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reminder_days: list[int] = Field(min_length=1, max_length=12)

    @field_validator("reminder_days")
    @classmethod
    def validate_reminder_days(cls, value: list[int]) -> list[int]:
        if any(day < 1 or day > 365 for day in value):
            raise ValueError("Reminder days must be between 1 and 365.")
        if len(set(value)) != len(value):
            raise ValueError("Reminder days must be unique.")
        return sorted(value, reverse=True)


class ExpiryOccasionInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default="", max_length=64)
    name: str = Field(min_length=1, max_length=120)
    days_offset: int = Field(ge=-365, le=365)
    message_template: str = Field(default="", max_length=2000)
    enabled: bool = True


class ExpiryOccasionsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    occasions: list[ExpiryOccasionInput] = Field(min_length=1, max_length=20)

    @field_validator("occasions")
    @classmethod
    def validate_unique_offsets(cls, value: list[ExpiryOccasionInput]) -> list[ExpiryOccasionInput]:
        offsets = [item.days_offset for item in value]
        if len(set(offsets)) != len(offsets):
            raise ValueError("Each occasion must have a unique days offset relative to expiry.")
        return sorted(value, key=lambda item: item.days_offset, reverse=True)


class SimulationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    simulation_date: date


class SendWarrantyTestInput(SimulationInput):
    phone_number: str = Field(min_length=5, max_length=40)

    @field_validator("phone_number")
    @classmethod
    def normalize_phone(cls, value: str) -> str:
        return normalize_phone_number(value)


@router.get("")
def list_warranties(conn: AdminConnection) -> list[dict[str, object]]:
    """Return all CRM purchase invoices with a warranty expiry date."""
    return list_all_warranty_invoices(conn)


@router.get("/dashboard")
def get_warranty_dashboard(
    conn: AdminConnection,
    target_date: date | None = Query(default=None),
) -> dict[str, object]:
    """Fetch near-warranty CRM invoices (0..max(reminder_days)) and recent sent logs."""
    ref_date = target_date or get_simulated_date(conn)
    dashboard = fetch_warranty_for_dashboard(conn=conn, target_date=ref_date)
    logs = list_warranty_reminder_logs(conn, limit=50)
    return {**dashboard, "sent_logs": logs}


@router.get("/logs")
def get_warranty_logs(conn: AdminConnection) -> list[dict[str, object]]:
    """Return recent warranty reminder messages sent by the system."""
    return list_warranty_reminder_logs(conn, limit=50)


@router.get("/schedule")
def get_schedule(conn: AdminConnection) -> dict[str, list[int]]:
    return {"reminder_days": get_reminder_schedule(conn)}


@router.put("/schedule")
def save_reminder_schedule(
    request: ReminderScheduleInput,
    conn: AdminConnection,
) -> dict[str, list[int]]:
    ensure_warranty_table(conn)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO warranty_reminder_settings (id, reminder_days)
                VALUES (1, %s)
                ON CONFLICT (id)
                DO UPDATE SET reminder_days = EXCLUDED.reminder_days;
                """,
                (request.reminder_days,),
            )
    return {"reminder_days": request.reminder_days}


@router.get("/occasions")
def list_expiry_occasions(conn: AdminConnection) -> dict[str, object]:
    """Return configured expiry-based message occasions."""
    return {
        "occasions": get_reminder_occasions(conn),
        "reminder_days": get_reminder_schedule(conn),
    }


@router.put("/occasions")
def save_expiry_occasions_endpoint(
    request: ExpiryOccasionsPayload,
    conn: AdminConnection,
) -> dict[str, object]:
    """Save custom expiry-based occasions (before, on, or after expiry) and sync reminder_days."""
    saved = save_reminder_occasions(conn, [item.model_dump() for item in request.occasions])
    return {
        "occasions": saved,
        "reminder_days": get_reminder_schedule(conn),
    }


@router.post("/simulate-day")
def simulate_warranty_day(
    request: SimulationInput,
    conn: AdminConnection,
) -> dict[str, object]:
    """Call fetch_warranty_for_dashboard for the simulated date and build preview events."""
    dashboard = fetch_warranty_for_dashboard(conn=conn, target_date=request.simulation_date)
    events = []
    for item in dashboard["records"]:
        if not item["is_milestone"]:
            continue
        days_remaining = int(item["days_remaining"])
        expiry_text = str(item["warranty_expires_display"])
        template_key = "warranty_expired" if days_remaining == 0 else "warranty_reminder"
        message, buttons = build_warranty_message_with_buttons(
            str(item["customer_name"]),
            str(item["device_model"]),
            days_remaining,
            expiry_text,
            conn=conn,
            occasion_message=item.get("occasion_message"),
            occasion_name=item.get("occasion_name"),
        )
        events.append(
            {
                "invoice_id": item.get("invoice_id"),
                "customer_id": item.get("customer_id"),
                "invoice_number": item.get("invoice_number", ""),
                "phone_number": item["phone_number"],
                "customer_name": item["customer_name"],
                "device_model": item["device_model"],
                "warranty_expires_at": expiry_text,
                "days_remaining": days_remaining,
                "occasion_name": item.get("occasion_name"),
                "template_key": template_key,
                "message": message,
                "buttons": buttons,
                "already_sent": bool(item.get("already_sent")),
                "delivery_status": "Sandbox preview — not sent",
            }
        )
    return {
        "simulation_date": request.simulation_date.isoformat(),
        "window_days": dashboard["window_days"],
        "reminder_days": dashboard["reminder_days"],
        "near_expiry": dashboard["records"],
        "events": events,
    }


@router.post("/test-message")
def send_warranty_test_message(
    request: SendWarrantyTestInput,
    conn: AdminConnection,
) -> dict[str, str]:
    ensure_warranty_table(conn)
    dashboard = fetch_warranty_for_dashboard(conn=conn, target_date=request.simulation_date)
    variants = set(phone_lookup_variants(request.phone_number))
    variants.add(canonical_whatsapp_phone(request.phone_number))

    match = next(
        (
            item
            for item in dashboard["records"]
            if item["phone_number"] in variants
            or canonical_whatsapp_phone(item["phone_number"]) in variants
        ),
        None,
    )
    if match is None:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.phone, c.customer_name, i.item_name, i.warranty_expires_at
                FROM crm_invoices AS i
                JOIN customers AS c ON c.id = i.customer_id
                WHERE (c.normalized_phone = ANY(%s) OR c.phone = ANY(%s))
                  AND i.warranty_expires_at IS NOT NULL
                ORDER BY i.warranty_expires_at DESC, i.id DESC
                LIMIT 1;
                """,
                (list(variants), list(variants)),
            )
            row = cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Warranty record not found.")
        phone_number, customer_name, device_model, expires_at = (
            canonical_whatsapp_phone(row[0]) or row[0],
            row[1] or "Customer",
            row[2] or "Laptop",
            row[3],
        )
        days_remaining = (expires_at - request.simulation_date).days
        if days_remaining != 0 and days_remaining not in dashboard["reminder_days"]:
            raise HTTPException(
                status_code=409,
                detail="Choose a simulated date with a due reminder before sending a test.",
            )
        expiry_display = expires_at.strftime("%d/%m/%Y")
    else:
        if not match["is_milestone"]:
            raise HTTPException(
                status_code=409,
                detail="Choose a simulated date with a due reminder before sending a test.",
            )
        phone_number = str(match["phone_number"])
        customer_name = str(match["customer_name"])
        device_model = str(match["device_model"])
        days_remaining = int(match["days_remaining"])
        expiry_display = str(match["warranty_expires_display"])

    message, buttons = build_warranty_message_with_buttons(
        customer_name,
        device_model,
        days_remaining,
        expiry_display,
        conn=conn,
        occasion_message=match.get("occasion_message") if match else None,
        occasion_name=match.get("occasion_name") if match else None,
    )
    try:
        message_sid = send_twilio_whatsapp_message(
            phone_number,
            message,
            buttons=buttons,
        )
    except TwilioConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except TwilioMessageError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    log_warranty_reminder_delivery(
        conn,
        invoice_id=int(match["invoice_id"]) if match and match.get("invoice_id") is not None else None,
        customer_id=int(match["customer_id"]) if match and match.get("customer_id") is not None else None,
        phone_number=phone_number,
        customer_name=customer_name,
        device_model=device_model,
        warranty_expires_at=match["warranty_expires_at"] if match else None,
        days_remaining=days_remaining,
        message=message,
        buttons=buttons,
        delivery_status=f"Test sent via Twilio ({message_sid})",
        channel="twilio_test",
    )

    return {
        "status": "accepted",
        "message_sid": message_sid,
        "phone_number": phone_number,
        "simulation_date": request.simulation_date.isoformat(),
    }


@router.post("/run-daily")
def trigger_daily_warranty_check() -> dict[str, int]:
    """Run the live warranty reminder check immediately."""
    return {"sent_count": run_warranty_reminder_check()}


@router.get("/simulated-date")
def read_simulated_date(conn: AdminConnection) -> dict[str, str]:
    return {"simulation_date": get_simulated_date(conn).isoformat()}


@router.put("/simulated-date")
def update_simulated_date_and_deliver(
    request: SimulationInput,
    conn: AdminConnection,
) -> dict[str, object]:
    """Persist the simulated date and deliver due warranty reminders to simulator inboxes."""
    set_simulated_date(conn, request.simulation_date)
    dashboard = fetch_warranty_for_dashboard(conn=conn, target_date=request.simulation_date)

    delivered = 0
    for item in dashboard["records"]:
        if not item["is_milestone"]:
            continue
        days_remaining = int(item["days_remaining"])
        expiry_text = str(item["warranty_expires_display"])
        message, buttons = build_warranty_message_with_buttons(
            str(item["customer_name"]),
            str(item["device_model"]),
            days_remaining,
            expiry_text,
            conn=conn,
            occasion_message=item.get("occasion_message"),
            occasion_name=item.get("occasion_name"),
        )
        canon_phone = canonical_whatsapp_phone(str(item["phone_number"])) or str(item["phone_number"])
        conversation_id = str(uuid5(NAMESPACE_URL, f"whatsapp:{canon_phone}"))
        sim_tag = f"warranty:{request.simulation_date.isoformat()}:{days_remaining}:{item.get('invoice_id') or ''}"
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT state FROM agent_conversations WHERE conversation_id = %s;",
                    (conversation_id,),
                )
                row = cursor.fetchone()
                state = (
                    dict(row[0])
                    if row and isinstance(row[0], dict)
                    else {"messages": [], "pending_appointment": None}
                )
                messages = list(state.get("messages") or [])
                delivered_tags = set(state.get("delivered_warranty_tags") or [])
                if sim_tag not in delivered_tags:
                    msg_entry: dict[str, object] = {
                        "id": str(uuid4()),
                        "role": "assistant",
                        "content": message,
                        "sender": "bot",
                        "channel": "simulator",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "simulated_date": request.simulation_date.isoformat(),
                    }
                    if buttons:
                        msg_entry["buttons"] = buttons
                    messages.append(msg_entry)
                    delivered_tags.add(sim_tag)
                    state["messages"] = messages
                    state["delivered_warranty_tags"] = sorted(delivered_tags)
                    state["customer_profile"] = {
                        **dict(state.get("customer_profile") or {}),
                        "customer_id": item.get("customer_id"),
                        "customer_name": item["customer_name"],
                        "phone": canon_phone,
                        "device_model": item["device_model"],
                        "warranty_expires_at": item["warranty_expires_at"],
                    }
                    cursor.execute(
                        """
                        INSERT INTO agent_conversations (conversation_id, state)
                        VALUES (%s, %s::jsonb)
                        ON CONFLICT (conversation_id)
                        DO UPDATE SET state = EXCLUDED.state, updated_at = now();
                        """,
                        (conversation_id, json.dumps(state, ensure_ascii=False)),
                    )
                    delivered += 1
                    log_warranty_reminder_delivery(
                        conn,
                        invoice_id=int(item["invoice_id"]) if item.get("invoice_id") is not None else None,
                        customer_id=int(item["customer_id"]) if item.get("customer_id") is not None else None,
                        phone_number=canon_phone,
                        customer_name=str(item["customer_name"]),
                        device_model=str(item["device_model"]),
                        warranty_expires_at=str(item["warranty_expires_at"]),
                        days_remaining=days_remaining,
                        message=message,
                        buttons=buttons,
                        delivery_status="Delivered to Bot Simulator inbox",
                        channel="simulator",
                    )

    return {
        "simulation_date": request.simulation_date.isoformat(),
        "delivered_to_inboxes": delivered,
    }
