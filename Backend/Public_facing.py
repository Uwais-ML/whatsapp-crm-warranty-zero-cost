import asyncio
import json
import logging
import time as monotonic_time
from datetime import date, time
from typing import Annotated
from uuid import UUID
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
from Backend.whatsapp_webhook import router as whatsapp_webhook_router

app = FastAPI(title="Laptop Repair Public API")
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
                normalized = request.message.strip().lower()
                if normalized in {"check working hours", "working hours"}:
                    hours = await asyncio.to_thread(read_working_hours)
                    yield f"data: {json.dumps({'type': 'answer', 'content': hours}, ensure_ascii=False)}\n\n"
                    yield 'data: {"type":"done"}\n\n'
                    return
                if normalized in {"check live offers", "check offers", "live offers"}:
                    offers = await asyncio.to_thread(read_live_offers)
                    yield f"data: {json.dumps({'type': 'answer', 'content': offers}, ensure_ascii=False)}\n\n"
                    yield 'data: {"type":"done"}\n\n'
                    return

                state = await asyncio.to_thread(
                    load_conversation, request.conversation_id
                )
                agent = Agent(conversation_state=state)
                async for event in agent.stream_response(request.message):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                yield 'data: {"type":"done"}\n\n'
            except Exception:
                logger.exception("Agent chat request failed.")
                yield 'data: {"type":"error","message":"The assistant could not complete this request."}\n\n'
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