import json
from datetime import date
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from Backend.auth import require_admin
from Backend.crm_sync_hooks import sync_warranty_safe
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Backend.templates_service import render_template
from Backend.warranty_reminders import (
    TwilioConfigurationError,
    TwilioMessageError,
    build_warranty_message,
    send_twilio_whatsapp_message,
)
from Database.warranty_service import (
    ensure_warranty_table,
    get_simulated_date,
    set_simulated_date,
)

router = APIRouter(
    prefix="/admin/warranties",
    dependencies=[Depends(require_admin)],
)
AdminConnection = Annotated[
    psycopg2.extensions.connection, Depends(get_db_connection)
]


class WarrantyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phone_number: str = Field(min_length=5, max_length=40)
    customer_name: str = Field(min_length=1, max_length=120)
    device_model: str = Field(min_length=1, max_length=160)
    warranty_expires_at: date

    @field_validator("phone_number")
    @classmethod
    def normalize_phone(cls, value: str) -> str:
        return normalize_phone_number(value)

    @field_validator("customer_name", "device_model")
    @classmethod
    def trim_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank.")
        return normalized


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
    ensure_warranty_table(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT phone_number, customer_name, device_model, warranty_expires_at,
                   repair_progress_pct, repair_status, last_reminded_milestone
            FROM user_warranties
            WHERE warranty_expires_at IS NOT NULL
            ORDER BY warranty_expires_at, customer_name, phone_number;
            """
        )
        rows = cursor.fetchall()
    return [
        {
            "phone_number": row[0],
            "customer_name": row[1],
            "device_model": row[2],
            "warranty_expires_at": row[3].isoformat(),
            "repair_progress_pct": row[4],
            "repair_status": row[5],
            "last_reminded_milestone": row[6],
        }
        for row in rows
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
def save_warranty(
    request: WarrantyInput,
    conn: AdminConnection,
) -> dict[str, object]:
    ensure_warranty_table(conn)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO user_warranties
                    (phone_number, customer_name, device_model, warranty_expires_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (phone_number) DO UPDATE SET
                    customer_name = EXCLUDED.customer_name,
                    device_model = EXCLUDED.device_model,
                    last_reminded_milestone = CASE
                        WHEN user_warranties.warranty_expires_at
                             IS DISTINCT FROM EXCLUDED.warranty_expires_at
                        THEN NULL
                        ELSE user_warranties.last_reminded_milestone
                    END,
                    warranty_expires_at = EXCLUDED.warranty_expires_at,
                    updated_at = NOW()
                RETURNING phone_number, customer_name, device_model,
                          warranty_expires_at, repair_progress_pct, repair_status,
                          last_reminded_milestone;
                """,
                (
                    request.phone_number,
                    request.customer_name,
                    request.device_model,
                    request.warranty_expires_at,
                ),
            )
            row = cursor.fetchone()
    if row is None:
        raise RuntimeError("The warranty record was not saved.")
    sync_warranty_safe(conn, row[0], row[1], row[2], row[3])
    return {
        "phone_number": row[0],
        "customer_name": row[1],
        "device_model": row[2],
        "warranty_expires_at": row[3].isoformat(),
        "repair_progress_pct": row[4],
        "repair_status": row[5],
        "last_reminded_milestone": row[6],
    }


@router.get("/schedule")
def get_reminder_schedule(conn: AdminConnection) -> dict[str, list[int]]:
    ensure_warranty_table(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT reminder_days FROM warranty_reminder_settings WHERE id = 1;"
        )
        row = cursor.fetchone()
    return {"reminder_days": list(row[0]) if row else [10, 7, 4, 1]}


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


@router.post("/simulate-day")
def simulate_warranty_day(
    request: SimulationInput,
    conn: AdminConnection,
) -> dict[str, object]:
    ensure_warranty_table(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT reminder_days FROM warranty_reminder_settings WHERE id = 1;"
        )
        schedule_row = cursor.fetchone()
        reminder_days = list(schedule_row[0]) if schedule_row else [10, 7, 4, 1]
        cursor.execute(
            """
            SELECT phone_number, customer_name, device_model, warranty_expires_at
            FROM user_warranties
            WHERE warranty_expires_at IS NOT NULL
            ORDER BY warranty_expires_at, customer_name, phone_number;
            """
        )
        warranties = cursor.fetchall()

    events = []
    for phone_number, customer_name, device_model, expires_at in warranties:
        days_remaining = (expires_at - request.simulation_date).days
        if days_remaining != 0 and days_remaining not in reminder_days:
            continue
        expiry_text = expires_at.strftime("%d/%m/%Y")
        template_key = "warranty_expired" if days_remaining == 0 else "warranty_reminder"
        message, buttons = render_template(
            template_key,
            {
                "customer_name": customer_name,
                "device_model": device_model,
                "days_remaining": days_remaining,
                "expiry": expiry_text,
            },
        )
        events.append(
            {
                "phone_number": phone_number,
                "customer_name": customer_name,
                "device_model": device_model,
                "warranty_expires_at": expiry_text,
                "days_remaining": days_remaining,
                "template_key": template_key,
                "message": message,
                "buttons": buttons,
                "delivery_status": "Sandbox preview — not sent",
            }
        )
    return {
        "simulation_date": request.simulation_date.isoformat(),
        "reminder_days": reminder_days,
        "events": events,
    }


@router.post("/test-message")
def send_warranty_test_message(
    request: SendWarrantyTestInput,
    conn: AdminConnection,
) -> dict[str, str]:
    ensure_warranty_table(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT reminder_days FROM warranty_reminder_settings WHERE id = 1;"
        )
        schedule_row = cursor.fetchone()
        reminder_days = list(schedule_row[0]) if schedule_row else [10, 7, 4, 1]
        cursor.execute(
            """
            SELECT phone_number, customer_name, device_model, warranty_expires_at
            FROM user_warranties
            WHERE phone_number = %s AND warranty_expires_at IS NOT NULL;
            """,
            (request.phone_number,),
        )
        warranty = cursor.fetchone()

    if warranty is None:
        raise HTTPException(status_code=404, detail="Warranty record not found.")

    phone_number, customer_name, device_model, expires_at = warranty
    days_remaining = (expires_at - request.simulation_date).days
    if days_remaining != 0 and days_remaining not in reminder_days:
        raise HTTPException(
            status_code=409,
            detail="Choose a simulated date with a due reminder before sending a test.",
        )

    message = build_warranty_message(
        customer_name,
        device_model,
        days_remaining,
        expires_at.strftime("%d/%m/%Y"),
    )
    try:
        message_sid = send_twilio_whatsapp_message(phone_number, message)
    except TwilioConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except TwilioMessageError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    return {
        "status": "accepted",
        "message_sid": message_sid,
        "phone_number": phone_number,
        "simulation_date": request.simulation_date.isoformat(),
    }


@router.get("/simulated-date")
def read_simulated_date(conn: AdminConnection) -> dict[str, str]:
    return {"simulation_date": get_simulated_date(conn).isoformat()}


@router.put("/simulated-date")
def update_simulated_date_and_deliver(
    request: SimulationInput,
    conn: AdminConnection,
) -> dict[str, object]:
    """Persist the system simulated date and deliver due warranty reminders to customer inboxes."""
    set_simulated_date(conn, request.simulation_date)
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT reminder_days FROM warranty_reminder_settings WHERE id = 1;"
        )
        schedule_row = cursor.fetchone()
        reminder_days = list(schedule_row[0]) if schedule_row else [10, 7, 4, 1]
        cursor.execute(
            """
            SELECT phone_number, customer_name, device_model, warranty_expires_at
            FROM user_warranties
            WHERE warranty_expires_at IS NOT NULL
            ORDER BY warranty_expires_at, customer_name, phone_number;
            """
        )
        warranties = cursor.fetchall()

    delivered = 0
    for phone_number, customer_name, device_model, expires_at in warranties:
        days_remaining = (expires_at - request.simulation_date).days
        if days_remaining != 0 and days_remaining not in reminder_days:
            continue
        expiry_text = expires_at.strftime("%d/%m/%Y")
        template_key = "warranty_expired" if days_remaining == 0 else "warranty_reminder"
        message, buttons = render_template(
            template_key,
            {
                "customer_name": customer_name,
                "device_model": device_model,
                "days_remaining": days_remaining,
                "expiry": expiry_text,
            },
            conn=conn,
        )
        conversation_id = str(uuid5(NAMESPACE_URL, f"whatsapp:{phone_number}"))
        sim_tag = f"warranty:{request.simulation_date.isoformat()}:{days_remaining}"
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
                        "role": "assistant",
                        "content": message,
                    }
                    if buttons:
                        msg_entry["buttons"] = buttons
                    messages.append(msg_entry)
                    delivered_tags.add(sim_tag)
                    state["messages"] = messages
                    state["delivered_warranty_tags"] = sorted(delivered_tags)
                    state["customer_profile"] = {
                        "customer_name": customer_name,
                        "phone": phone_number,
                        "device_model": device_model,
                        "warranty_expires_at": expires_at.isoformat(),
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

    return {
        "simulation_date": request.simulation_date.isoformat(),
        "delivered_to_inboxes": delivered,
    }
