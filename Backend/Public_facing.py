import asyncio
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

from Agent.Agent import Agent
from Backend.chat_sessions import load_conversation, save_conversation
from Backend.cors import configure_frontend_cors
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Backend.templates_service import render_template
from Backend.whatsapp_webhook import router as whatsapp_webhook_router
from Database.seed_catalog import ensure_default_working_hours, ensure_laptop_catalog
from Database.warranty_service import get_simulated_date

app = FastAPI(title="Expert IT Solution Public API")
configure_frontend_cors(app)
app.include_router(whatsapp_webhook_router)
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
            try:
                def _load_context() -> tuple[dict | None, date]:
                    conn_iter = get_db_connection()
                    conn = next(conn_iter)
                    try:
                        sim_date = get_simulated_date(conn)
                        loaded_state = load_conversation(request.conversation_id)
                        state_dict = (
                            dict(loaded_state)
                            if isinstance(loaded_state, dict)
                            else {"messages": [], "pending_appointment": None}
                        )
                        profile = dict(state_dict.get("customer_profile") or {})
                        if not profile.get("warranty_expires_at"):
                            with conn.cursor() as cursor:
                                cursor.execute(
                                    """
                                    SELECT phone_number, customer_name, device_model, warranty_expires_at
                                    FROM user_warranties;
                                    """
                                )
                                for phone_num, cust_name, dev_model, exp_at in cursor.fetchall():
                                    if uuid5(NAMESPACE_URL, f"whatsapp:{phone_num}") == request.conversation_id or (
                                        profile.get("phone") and profile["phone"] == phone_num
                                    ):
                                        profile["phone"] = phone_num
                                        if cust_name:
                                            profile["customer_name"] = cust_name
                                        if dev_model:
                                            profile["device_model"] = dev_model
                                        if exp_at:
                                            profile["warranty_expires_at"] = exp_at.isoformat()
                                        state_dict["customer_profile"] = profile
                                        break
                        return state_dict, sim_date
                    finally:
                        conn_iter.close()

                state, sim_date = await asyncio.to_thread(_load_context)
                agent = Agent(conversation_state=state, current_date=sim_date)
                async for event in agent.stream_response(request.message):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                yield 'data: {"type":"done"}\n\n'
            except Exception:
                logger.exception("Agent chat request failed.")
                yield 'data: {"type":"error","message":"Please contact Expert IT Solution directly so our team can assist you."}\n\n'
            finally:
                if agent is not None:
                    await asyncio.to_thread(
                        save_conversation,
                        request.conversation_id,
                        agent.export_state(),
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
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT phone_number, customer_name, device_model, warranty_expires_at
            FROM user_warranties
            ORDER BY customer_name ASC, phone_number ASC;
            """
        )
        rows = cursor.fetchall()
    customers = [
        {
            "phone_number": row[0],
            "customer_name": row[1],
            "device_model": row[2],
            "warranty_expires_at": row[3].isoformat() if row[3] else None,
            "conversation_id": str(uuid5(NAMESPACE_URL, f"whatsapp:{row[0]}")),
        }
        for row in rows
    ]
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
            "SELECT state FROM agent_conversations WHERE conversation_id = %s;",
            (str(conversation_id),),
        )
        row = cursor.fetchone()
    raw_messages = (row[0].get("messages") if row and isinstance(row[0], dict) else None) or []
    profile = (row[0].get("customer_profile") if row and isinstance(row[0], dict) else None) or {}
    messages = [
        {
            "role": msg["role"],
            "content": msg["content"],
            "simulated_date": msg.get("simulated_date"),
            "buttons": msg.get("buttons") if isinstance(msg.get("buttons"), list) else [],
        }
        for msg in raw_messages
        if isinstance(msg, dict)
        and msg.get("role") in ("user", "assistant")
        and isinstance(msg.get("content"), str)
        and msg["content"].strip()
    ]
    welcome_text, welcome_buttons = render_template(
        "first_message",
        {"customer_name": profile.get("customer_name") or "there"},
        conn=conn,
    )
    return {
        "conversation_id": str(conversation_id),
        "messages": messages,
        "welcome": {"content": welcome_text, "buttons": welcome_buttons},
    }