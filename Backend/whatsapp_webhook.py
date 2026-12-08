import asyncio
import base64
import hashlib
import hmac
import inspect
import json
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl
from uuid import NAMESPACE_URL, UUID, uuid5
from weakref import WeakValueDictionary
from xml.sax.saxutils import escape

from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Request, status
from starlette.responses import PlainTextResponse

from Backend.standard_bot import StandardBot as Agent
from Backend.chat_sessions import load_conversation, save_conversation
from Backend.crm_sync_hooks import (
    append_paused_user_message,
    load_enriched_state_and_date,
    stamp_exported_messages,
)
from Backend.database import get_db_connection
from Backend.warranty_reminders import send_whatsapp_message
from Database.crm_stage_utils import canonical_whatsapp_phone


load_dotenv(Path(__file__).resolve().parents[1] / ".env")

logger = logging.getLogger(__name__)
router = APIRouter()
_conversation_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()
MAX_WEBHOOK_BODY_BYTES = 1_000_000


@router.get("/webhook", response_class=PlainTextResponse)
def verify_webhook(request: Request) -> PlainTextResponse:
    verify_token = os.getenv("WHATSAPP_VERIFY_TOKEN")
    if not verify_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WHATSAPP_VERIFY_TOKEN is not configured.",
        )

    query = request.query_params
    supplied_token = query.get("hub.verify_token", "")
    if (
        query.get("hub.mode") != "subscribe"
        or not hmac.compare_digest(
            supplied_token.encode("utf-8"), verify_token.encode("utf-8")
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook verification failed.",
        )

    challenge = query.get("hub.challenge")
    if challenge is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="hub.challenge is required.",
        )
    return PlainTextResponse(challenge)


async def _read_bounded_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_WEBHOOK_BODY_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail="Webhook payload is too large.",
                )
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Content-Length must be an integer.",
            ) from error

    body_parts: list[bytes] = []
    body_size = 0
    async for chunk in request.stream():
        body_size += len(chunk)
        if body_size > MAX_WEBHOOK_BODY_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Webhook payload is too large.",
            )
        body_parts.append(chunk)
    return b"".join(body_parts)


def _twilio_request_url(request: Request) -> str:
    """Reconstruct the public URL Twilio signed, accounting for reverse proxies like ngrok."""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    url = f"{proto}://{host}{request.url.path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    return url


def _verify_twilio_signature(
    request_url: str,
    params: list[tuple[str, str]],
    signature: str,
    auth_token: str,
) -> bool:
    payload = request_url + "".join(
        f"{key}{value}" for key, value in sorted(params, key=lambda item: item[0])
    )
    digest = hmac.new(
        auth_token.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(signature, expected)


@router.post("/webhook")
async def receive_webhook(request: Request) -> dict[str, int | str]:
    app_secret = os.getenv("WHATSAPP_APP_SECRET")
    if not app_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WHATSAPP_APP_SECRET is not configured.",
        )

    body = await _read_bounded_body(request)
    signature = request.headers.get("X-Hub-Signature-256", "")
    expected_signature = "sha256=" + hmac.new(
        app_secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature.",
        )

    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook body must be valid JSON.",
        ) from error
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook body must be a JSON object.",
        )
    if payload.get("object") != "whatsapp_business_account":
        return {"status": "ignored", "messages_processed": 0}

    messages = _extract_text_messages(payload)
    status_updates = _count_status_updates(payload)
    if status_updates:
        logger.info("Received %d WhatsApp status update(s).", status_updates)

    if messages and not (
        os.getenv("WHATSAPP_TOKEN") and os.getenv("WHATSAPP_PHONE_NUMBER_ID")
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp sending credentials are not configured.",
        )

    processed = 0
    for message_id, sender, text in messages:
        claimed = await asyncio.to_thread(_claim_message, message_id)
        if not claimed:
            continue
        try:
            await _process_message(sender, text)
            await asyncio.to_thread(_set_message_status, message_id, "processed")
            processed += 1
        except Exception as error:
            await asyncio.to_thread(_set_message_status, message_id, "failed")
            logger.exception("Could not process an incoming WhatsApp message.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="WhatsApp message processing failed.",
            ) from error

    return {
        "status": "accepted",
        "messages_processed": processed,
        "status_updates": status_updates,
    }


@router.post("/twilio/webhook", response_class=PlainTextResponse)
async def receive_twilio_webhook(request: Request) -> PlainTextResponse:
    """Receive incoming WhatsApp messages from Twilio Sandbox and reply via the AI agent."""
    account_sid = os.getenv("TWILIO_ACCOUNT_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    sender_number = os.getenv("TWILIO_WHATSAPP_FROM")
    if not account_sid or not auth_token or not sender_number:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Twilio credentials are not configured.",
        )

    body = await _read_bounded_body(request)
    try:
        decoded_body = body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook body must be UTF-8 form data.",
        ) from error

    params = parse_qsl(decoded_body, keep_blank_values=True)
    signature = request.headers.get("X-Twilio-Signature", "")
    request_url = _twilio_request_url(request)
    if not _verify_twilio_signature(request_url, params, signature, auth_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Twilio webhook signature.",
        )

    form = dict(params)
    message_id = (form.get("MessageSid") or form.get("SmsMessageSid") or "").strip()
    raw_from = (form.get("From") or "").strip()
    text = (form.get("Body") or "").strip()

    if not message_id or not raw_from or not text:
        return PlainTextResponse("<Response></Response>", media_type="application/xml")

    sender = raw_from.split(":", 1)[1].lstrip("+") if ":" in raw_from else raw_from.lstrip("+")
    claimed = await asyncio.to_thread(_claim_message, message_id)
    if not claimed:
        return PlainTextResponse("<Response></Response>", media_type="application/xml")

    try:
        answer = await _process_message(
            sender,
            text,
            send_reply=False,
        )
        await asyncio.to_thread(_set_message_status, message_id, "processed")
    except Exception as error:
        await asyncio.to_thread(_set_message_status, message_id, "failed")
        logger.exception("Could not process an incoming Twilio WhatsApp message.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Twilio WhatsApp message processing failed.",
        ) from error

    if not answer:
        return PlainTextResponse('<?xml version="1.0" encoding="UTF-8"?><Response></Response>', media_type="text/xml")
    twiml = f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{escape(answer)}</Message></Response>'
    return PlainTextResponse(twiml, media_type="text/xml")


def _extract_text_messages(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    messages: list[tuple[str, str, str]] = []
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return messages
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value", {})
            if not isinstance(value, dict):
                continue
            incoming_messages = value.get("messages")
            if not isinstance(incoming_messages, list):
                continue
            for message in incoming_messages:
                if not isinstance(message, dict):
                    continue
                message_id = message.get("id")
                sender = message.get("from")
                msg_type = message.get("type")
                body = None
                if msg_type == "text":
                    text = message.get("text", {})
                    body = text.get("body") if isinstance(text, dict) else None
                elif msg_type == "interactive":
                    interactive = message.get("interactive", {})
                    if isinstance(interactive, dict) and interactive.get("type") == "button_reply":
                        btn_reply = interactive.get("button_reply", {})
                        if isinstance(btn_reply, dict):
                            body = btn_reply.get("id") or btn_reply.get("title")
                if (
                    isinstance(message_id, str)
                    and message_id
                    and isinstance(sender, str)
                    and sender
                    and isinstance(body, str)
                    and body.strip()
                ):
                    messages.append((message_id, sender, body.strip()))
    return messages


def _count_status_updates(payload: dict[str, Any]) -> int:
    count = 0
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return count
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value", {})
            if isinstance(value, dict) and isinstance(value.get("statuses"), list):
                count += len(value["statuses"])
    return count


def _claim_message(message_id: str) -> bool:
    connection_iterator = get_db_connection()
    connection = next(connection_iterator)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO whatsapp_webhook_messages (message_id, status)
                    VALUES (%s, 'processing')
                    ON CONFLICT (message_id)
                    DO UPDATE SET status = 'processing', updated_at = now()
                    WHERE whatsapp_webhook_messages.status = 'failed'
                       OR (
                           whatsapp_webhook_messages.status = 'processing'
                           AND whatsapp_webhook_messages.updated_at
                               < now() - interval '5 minutes'
                       )
                    RETURNING message_id;
                    """,
                    (message_id,),
                )
                return cursor.fetchone() is not None
    finally:
        connection_iterator.close()


def _set_message_status(message_id: str, message_status: str) -> None:
    connection_iterator = get_db_connection()
    connection = next(connection_iterator)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE whatsapp_webhook_messages
                    SET status = %s, updated_at = now()
                    WHERE message_id = %s;
                    """,
                    (message_status, message_id),
                )
    finally:
        connection_iterator.close()


async def _process_message(
    sender: str,
    text: str,
    *,
    send_reply: bool = True,
) -> str:
    canon = canonical_whatsapp_phone(sender) or sender
    conversation_id = uuid5(NAMESPACE_URL, f"whatsapp:{canon}")
    lock = _conversation_locks.get(conversation_id)
    if lock is None:
        lock = asyncio.Lock()
        _conversation_locks[conversation_id] = lock

    async with lock:
        base_state = await asyncio.to_thread(load_conversation, conversation_id)
        accepts_current_date = "current_date" in inspect.signature(Agent.__init__).parameters
        if accepts_current_date:
            state, sim_date, db_ready = await asyncio.to_thread(
                load_enriched_state_and_date, conversation_id, base_state, canon
            )
        else:
            state, sim_date, db_ready = base_state, None, False

        if isinstance(state, dict) and state.get("bot_auto_reply") is False:
            paused_state = append_paused_user_message(
                state, text, channel="whatsapp", sim_date=sim_date
            )
            await asyncio.to_thread(save_conversation, conversation_id, paused_state)
            return ""

        prev_len = len(state.get("messages") or []) if isinstance(state, dict) else 0
        agent = (
            Agent(conversation_state=state, current_date=sim_date)
            if accepts_current_date
            else Agent(conversation_state=state)
        )
        answer_parts: list[str] = []
        reply_buttons: list[dict[str, str]] = []
        async for event in agent.stream_response(text):
            if event.get("type") == "reset":
                answer_parts.clear()
            elif event.get("type") == "delta" and isinstance(event.get("text"), str):
                answer_parts.append(event["text"])
            elif event.get("type") == "buttons" and isinstance(event.get("buttons"), list):
                reply_buttons = event["buttons"]
        answer = "".join(answer_parts).strip()
        if not answer:
            raise RuntimeError("The assistant returned an empty WhatsApp response.")

        if send_reply:
            sent = (
                await asyncio.to_thread(
                    send_whatsapp_message, sender, answer, buttons=reply_buttons
                )
                if reply_buttons
                else await asyncio.to_thread(send_whatsapp_message, sender, answer)
            )
            if not sent:
                raise RuntimeError("Meta did not accept the WhatsApp reply.")
        exported = agent.export_state()
        if db_ready or getattr(agent, "_system_message", None) is not None:
            exported = stamp_exported_messages(
                exported, prev_len, channel="whatsapp", sim_date=sim_date
            )
        await asyncio.to_thread(save_conversation, conversation_id, exported)
        return answer
