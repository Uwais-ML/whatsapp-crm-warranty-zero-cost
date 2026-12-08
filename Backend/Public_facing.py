import asyncio
import inspect
import json
import logging
import time as monotonic_time
from datetime import date, time
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5
from weakref import WeakValueDictionary

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from psycopg2.extensions import connection as PgConnection
from starlette.responses import StreamingResponse

from Backend.standard_bot import StandardBot as Agent
from Backend.appointment_slots import check_slot_availability
from Backend.chat_sessions import load_conversation, save_conversation
from Backend.cors import configure_frontend_cors
from Backend.crm_sync_hooks import (
    append_paused_user_message,
    list_merged_simulator_customers,
    stamp_exported_messages,
    sync_appointment_to_crm_safe,
)
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Backend.public_appointments_check import router as appointments_check_router
from Backend.public_crm import router as public_crm_router
from Backend.templates_service import render_template
from Backend.whatsapp_webhook import router as whatsapp_webhook_router
from Database.crm_context_loader import enrich_conversation_state
from Database.seed_catalog import ensure_default_working_hours, ensure_laptop_catalog
from Database.warranty_service import get_simulated_date

app = FastAPI(title="Expert IT Solution Public API")
configure_frontend_cors(app)
app.include_router(whatsapp_webhook_router)
app.include_router(appointments_check_router)
app.include_router(public_crm_router)
logger = logging.getLogger(__name__)
_conversation_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()


class ChatRequest(BaseModel):
    conversation_id: UUID
    message: str = Field(min_length=1, max_length=4000)


@app.post("/chat/stream")
async def stream_chat(request: ChatRequest) -> StreamingResponse:
    lock = _conversation_locks.get(request.conversation_id)
    if lock is None:
        lock = asyncio.Lock()
        _conversation_locks[request.conversation_id] = lock

    async def stream_events():
        started_at = monotonic_time.perf_counter()
        async with lock:
            agent = None
            state = None
            sim_date = None
            db_ready = False
            prev_len = 0
            try:
                accepts_current_date = "current_date" in inspect.signature(Agent.__init__).parameters

                def _load_context() -> tuple[dict | None, date | None, bool]:
                    loaded_state = load_conversation(request.conversation_id)
                    if not accepts_current_date:
                        return loaded_state, None, False
                    try:
                        conn_iter = get_db_connection()
                        conn = next(conn_iter)
                    except Exception:
                        return loaded_state, date.today(), False
                    try:
                        if not isinstance(conn, PgConnection):
                            return loaded_state, date.today(), False
                        active_sim_date = get_simulated_date(conn)
                        enriched = enrich_conversation_state(
                            conn, request.conversation_id, loaded_state, active_sim_date
                        )
                        return enriched, active_sim_date, True
                    finally:
                        conn_iter.close()

                state, sim_date, db_ready = await asyncio.to_thread(_load_context)
                if isinstance(state, dict) and state.get("bot_auto_reply") is False:
                    paused_state = append_paused_user_message(
                        state, request.message, channel="simulator", sim_date=sim_date
                    )
                    await asyncio.to_thread(save_conversation, request.conversation_id, paused_state)
                    paused_payload = {
                        "type": "paused",
                        "message": "Bot auto-reply is paused — the shop owner will reply directly.",
                    }
                    yield f"data: {json.dumps(paused_payload, ensure_ascii=False)}\n\n"
                    yield 'data: {"type":"done"}\n\n'
                    return

                prev_len = len(state.get("messages") or []) if isinstance(state, dict) else 0
                agent = (
                    Agent(conversation_state=state, current_date=sim_date)
                    if accepts_current_date
                    else Agent(conversation_state=state)
                )
                async for event in agent.stream_response(request.message):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                yield 'data: {"type":"done"}\n\n'
            except Exception:
                logger.exception("Agent chat request failed.")
                yield 'data: {"type":"error","message":"Please contact Expert IT Solution directly so our team can assist you."}\n\n'
            finally:
                if agent is not None:
                    exported = agent.export_state()
                    if db_ready or getattr(agent, "_system_message", None) is not None:
                        exported = stamp_exported_messages(
                            exported, prev_len, channel="simulator", sim_date=sim_date
                        )
                    await asyncio.to_thread(
                        save_conversation,
                        request.conversation_id,
                        exported,
                    )
                logger.info(
                    "Chat request timings total_ms=%.2f",
                    (monotonic_time.perf_counter() - started_at) * 1000,
                )

    return StreamingResponse(
        stream_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class AppointmentRequest(BaseModel):
    customer_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=5, max_length=40)
    laptop_model: str = Field(min_length=1, max_length=160)
    issue: str = Field(min_length=1, max_length=2000)
    preferred_date: date
    preferred_time: time

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        normalize_phone_number(value)
        return value.strip()


@app.post("/appointments", status_code=status.HTTP_201_CREATED)
def book_appointment(
    request: AppointmentRequest,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, int | str]:
    if isinstance(conn, PgConnection):
        slot = check_slot_availability(conn, request.preferred_date, request.preferred_time)
        if not slot.get("available"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(slot.get("message") or "Requested appointment slot is not available."),
            )
    normalized_phone = normalize_phone_number(request.phone)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO customers (phone, normalized_phone, customer_name)
                VALUES (%s, %s, %s)
                ON CONFLICT (normalized_phone)
                DO UPDATE SET
                    phone = EXCLUDED.phone,
                    customer_name = COALESCE(
                        EXCLUDED.customer_name,
                        customers.customer_name
                    ),
                    updated_at = now()
                RETURNING id;
                """,
                (request.phone, normalized_phone, request.customer_name),
            )
            customer = cursor.fetchone()
            if customer is None:
                raise RuntimeError("The customer record was not saved.")

            cursor.execute(
                """
                INSERT INTO appointments
                    (customer_name, phone, laptop_model, issue,
                     preferred_date, preferred_time, customer_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (
                    request.customer_name,
                    request.phone,
                    request.laptop_model,
                    request.issue,
                    request.preferred_date,
                    request.preferred_time,
                    customer[0],
                ),
            )
            result = cursor.fetchone()
            if result is None:
                raise RuntimeError("The appointment request was not saved.")

    sync_appointment_to_crm_safe(
        conn, customer[0], request.laptop_model, request.issue, request.preferred_date
    )
    return {"appointment_id": result[0], "status": "requested"}


@app.get("/offers")
def check_offers(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> list[dict[str, object]]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT record_key, data
            FROM business_data
            WHERE record_type = 'offer'
            ORDER BY updated_at DESC;
            """
        )
        offers = cursor.fetchall()

    return [{"id": offer_id, **offer} for offer_id, offer in offers]


@app.get("/today")
def get_today_data(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT data
            FROM business_data
            WHERE record_type = 'today' AND record_key = 'current';
            """
        )
        result = cursor.fetchone()
    if result is None:
        raise HTTPException(status_code=404, detail="Today's business data is not set.")
    return result[0]


@app.get("/working-hours")
def get_working_hours(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    ensure_default_working_hours(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT data
            FROM business_data
            WHERE record_type = 'working_hours' AND record_key = 'weekly';
            """
        )
        result = cursor.fetchone()
    if result is None:
        raise HTTPException(status_code=404, detail="Working hours are not set.")
    return result[0]


@app.get("/catalog")
def get_laptop_catalog(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> list[dict[str, object]]:
    ensure_laptop_catalog(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, brand, model, processor, ram, ssd, screen,
                   qty, graphics, mrp, rate_6m, rate_18m, rate_36m
            FROM laptop_catalog
            ORDER BY id ASC;
            """
        )
        rows = cursor.fetchall()
    return [
        {
            "id": row[0],
            "brand": row[1],
            "model": row[2],
            "processor": row[3],
            "ram": row[4],
            "ssd": row[5],
            "screen": row[6],
            "qty": row[7],
            "graphics": row[8],
            "mrp": row[9],
            "rate6m": row[10],
            "rate18m": row[11],
            "rate36m": row[12],
        }
        for row in rows
    ]


@app.get("/simulator/customers")
def list_simulator_customers(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    sim_date = get_simulated_date(conn)
    customers = list_merged_simulator_customers(conn)
    return {
        "simulation_date": sim_date.isoformat(),
        "customers": customers,
    }


@app.get("/simulator/welcome")
def get_simulator_welcome(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
    customer_name: str = "there",
) -> dict[str, object]:
    text, buttons = render_template(
        "first_message",
        {"customer_name": customer_name or "there"},
        conn=conn,
    )
    return {"content": text, "buttons": buttons}


@app.get("/simulator/inbox/{conversation_id}")
def get_simulator_inbox(
    conversation_id: UUID,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT state, updated_at FROM agent_conversations WHERE conversation_id = %s;",
            (str(conversation_id),),
        )
        row = cursor.fetchone()
    raw_state = dict(row[0]) if row and isinstance(row[0], dict) else None
    updated_at = row[1] if row and len(row) > 1 else None
    if isinstance(conn, PgConnection):
        sim_date = get_simulated_date(conn)
        state = enrich_conversation_state(conn, conversation_id, raw_state, sim_date)
    else:
        state = raw_state or {}
    raw_messages = state.get("messages") or []
    profile = state.get("customer_profile") or {}
    bot_auto_reply = bool(state.get("bot_auto_reply", True))
    messages = [
        {
            "id": msg.get("id") or "",
            "role": msg["role"],
            "content": msg["content"],
            "sender": msg.get("sender") or ("customer" if msg["role"] == "user" else "bot"),
            "channel": msg.get("channel") or "simulator",
            "timestamp": msg.get("timestamp"),
            "simulated_date": msg.get("simulated_date"),
            "buttons": msg.get("buttons") if isinstance(msg.get("buttons"), list) else [],
        }
        for msg in raw_messages
        if isinstance(msg, dict)
        and msg.get("role") in ("user", "assistant")
        and isinstance(msg.get("content"), str)
        and msg["content"].strip()
    ]
    if isinstance(conn, PgConnection) and profile.get("warranty_expires_at"):
        try:
            exp_date = date.fromisoformat(str(profile["warranty_expires_at"])[:10])
        except ValueError:
            exp_date = None
        if exp_date is not None:
            expiry_text = exp_date.strftime("%d/%m/%Y")
            days_remaining = int(profile.get("days_remaining", (exp_date - sim_date).days))
            has_warranty_msg = any(
                m.get("simulated_date") == sim_date.isoformat()
                and "warranty" in m["content"].lower()
                for m in messages
            )
            if not has_warranty_msg:
                cust_name = str(profile.get("customer_name") or "Customer")
                device_model = str(profile.get("device_model") or "Laptop")
                if days_remaining > 0:
                    w_text, w_buttons = render_template(
                        "warranty_reminder",
                        {
                            "customer_name": cust_name,
                            "device_model": device_model,
                            "days_remaining": days_remaining,
                            "expiry": expiry_text,
                        },
                        conn=conn,
                    )
                elif days_remaining == 0:
                    w_text, w_buttons = render_template(
                        "warranty_expired",
                        {
                            "customer_name": cust_name,
                            "device_model": device_model,
                            "expiry": expiry_text,
                        },
                        conn=conn,
                    )
                else:
                    w_text = (
                        f"Hi {cust_name}, your warranty for {device_model} expired on {expiry_text}. "
                        "Tap Schedule below if you'd like to book a checkup or service!"
                    )
                    w_buttons = [{"id": "schedule_checkup", "title": "📅 Schedule"}]
                messages.append(
                    {
                        "id": f"auto-warranty-{sim_date.isoformat()}",
                        "role": "assistant",
                        "content": w_text,
                        "sender": "bot",
                        "channel": "simulator",
                        "timestamp": None,
                        "simulated_date": sim_date.isoformat(),
                        "buttons": w_buttons,
                    }
                )
    welcome_text, welcome_buttons = render_template(
        "first_message",
        {"customer_name": profile.get("customer_name") or "there"},
        conn=conn,
    )
    return {
        "conversation_id": str(conversation_id),
        "messages": messages,
        "welcome": {"content": welcome_text, "buttons": welcome_buttons},
        "updated_at": updated_at.isoformat() if updated_at else None,
        "bot_auto_reply": bot_auto_reply,
        "customer_profile": profile,
    }