import asyncio
import base64
from datetime import date, datetime, timedelta
import json
import logging
import os
import ssl
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
from uuid import NAMESPACE_URL, uuid4, uuid5

import psycopg2
from psycopg2.extensions import connection as PgConnection

from Backend.templates_service import render_template, render_template_text
from Database.crm_stage_utils import canonical_whatsapp_phone
from Database.warranty_service import (
    DEFAULT_WARRANTY_REMINDER_MILESTONES,
    _get_db_url,
    fetch_warranty_for_dashboard,
    get_due_warranty_reminders,
    log_warranty_reminder_delivery,
    mark_reminder_sent,
)

logger = logging.getLogger(__name__)
WARRANTY_REMINDER_MILESTONES = DEFAULT_WARRANTY_REMINDER_MILESTONES


class TwilioConfigurationError(RuntimeError):
    pass


class TwilioMessageError(RuntimeError):
    pass


def build_warranty_message(
    customer_name: str,
    device_model: str,
    days_remaining: int,
    warranty_expires_at: str,
    *,
    conn: Any | None = None,
) -> str:
    text, _ = build_warranty_message_with_buttons(
        customer_name,
        device_model,
        days_remaining,
        warranty_expires_at,
        conn=conn,
    )
    return text


def build_warranty_message_with_buttons(
    customer_name: str,
    device_model: str,
    days_remaining: int,
    warranty_expires_at: str,
    *,
    conn: Any | None = None,
    occasion_message: str | None = None,
    occasion_name: str | None = None,
) -> tuple[str, list[dict[str, str]]]:
    """Render the live warranty reminder (or custom occasion / day-0 expired) template and its buttons."""
    template_key = "warranty_expired" if days_remaining == 0 else "warranty_reminder"
    context = {
        "customer_name": customer_name,
        "device_model": device_model,
        "days_remaining": days_remaining,
        "days_since_expiry": abs(days_remaining) if days_remaining < 0 else 0,
        "expiry": warranty_expires_at,
        "occasion_name": occasion_name or "",
    }
    default_text, buttons = render_template(template_key, context, conn=conn)
    if occasion_message and occasion_message.strip():
        return render_template_text(occasion_message.strip(), context), buttons
    return default_text, buttons


def _urlopen_with_certifi_fallback(request: urllib.request.Request, timeout: int = 10):
    """Open an HTTPS request, falling back to certifi CA bundle if local SSL certs fail."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.URLError as error:
        if not isinstance(error.reason, ssl.SSLError):
            raise
        try:
            import certifi
        except ImportError:
            raise error
        context = ssl.create_default_context(cafile=certifi.where())
        return urllib.request.urlopen(request, timeout=timeout, context=context)


def _twilio_whatsapp_address(phone_number: str) -> str:
    number = phone_number.strip()
    if number.lower().startswith("whatsapp:"):
        number = number.split(":", 1)[1]
    digits = "".join(character for character in number if character.isdigit())
    if not digits:
        raise ValueError("A valid WhatsApp phone number is required.")
    return f"whatsapp:+{digits}"


def _append_twilio_button_hints(text: str, buttons: list[dict[str, str]] | None) -> str:
    valid = [
        str(btn.get("title") or "").strip()
        for btn in (buttons or [])
        if isinstance(btn, dict) and str(btn.get("title") or "").strip()
    ][:3]
    if not valid:
        return text
    options = " | ".join(valid)
    return f"{text}\n\nQuick options: {options}"


def send_twilio_whatsapp_message(
    phone_number: str,
    text: str,
    *,
    use_content_template: bool = True,
    buttons: list[dict[str, str]] | None = None,
) -> str:
    account_sid = os.getenv("TWILIO_ACCOUNT_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    sender = os.getenv("TWILIO_WHATSAPP_FROM")
    if not account_sid or not auth_token or not sender:
        raise TwilioConfigurationError(
            "Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and "
            "TWILIO_WHATSAPP_FROM in the local environment."
        )

    fields = {
        "To": _twilio_whatsapp_address(phone_number),
        "From": _twilio_whatsapp_address(sender),
    }
    content_sid = os.getenv("TWILIO_WHATSAPP_CONTENT_SID") if use_content_template else None
    if content_sid:
        fields["ContentSid"] = content_sid
    else:
        fields["Body"] = _append_twilio_button_hints(text, buttons)

    credentials = base64.b64encode(
        f"{account_sid}:{auth_token}".encode("utf-8")
    ).decode("ascii")
    request = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json",
        data=urllib.parse.urlencode(fields).encode("utf-8"),
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with _urlopen_with_certifi_fallback(request, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            error_result = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            error_result = None
        if isinstance(error_result, dict):
            error_code = error_result.get("code")
            error_message = error_result.get("message")
            if error_code is not None and isinstance(error_message, str):
                raise TwilioMessageError(
                    f"Twilio error {error_code}: {error_message}"
                ) from error
        raise TwilioMessageError(
            f"Twilio rejected the message (HTTP {error.code})."
        ) from error
    except urllib.error.URLError as error:
        raise TwilioMessageError("Could not connect to the Twilio API.") from error
    except json.JSONDecodeError as error:
        raise TwilioMessageError("Twilio returned an invalid response.") from error

    if not isinstance(result, dict):
        raise TwilioMessageError("Twilio returned an invalid response.")
    message_sid = result.get("sid")
    if not isinstance(message_sid, str) or not message_sid:
        raise TwilioMessageError("Twilio did not return a message ID.")
    return message_sid


def send_whatsapp_message(
    phone_number: str,
    text: str,
    *,
    provider: str | None = None,
    use_content_template: bool = True,
    buttons: list[dict[str, str]] | None = None,
) -> bool:
    """Send WhatsApp through the configured provider, or log in dry-run mode."""
    selected_provider = (
        provider if provider is not None else os.getenv("WHATSAPP_PROVIDER", "meta")
    ).strip().lower()
    if selected_provider == "twilio":
        if buttons:
            send_twilio_whatsapp_message(
                phone_number,
                text,
                use_content_template=use_content_template,
                buttons=buttons,
            )
        elif use_content_template:
            send_twilio_whatsapp_message(phone_number, text)
        else:
            send_twilio_whatsapp_message(
                phone_number,
                text,
                use_content_template=False,
            )
        return True
    if selected_provider != "meta":
        raise ValueError("WhatsApp provider must be either 'meta' or 'twilio'.")

    token = os.getenv("WHATSAPP_TOKEN")
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")

    if not token or not phone_id:
        btn_suffix = (
            f" [Buttons: {', '.join(btn.get('title', '') for btn in buttons)}]"
            if buttons
            else ""
        )
        logger.info("[DRY-RUN WhatsApp -> %s]: %s%s", phone_number, text, btn_suffix)
        print(f"[DRY-RUN WhatsApp -> {phone_number}]: {text}{btn_suffix}")
        return False

    api_base_url = os.getenv(
        "WHATSAPP_GRAPH_API_BASE_URL", "https://graph.facebook.com/v20.0"
    ).rstrip("/")
    url = f"{api_base_url}/{phone_id}/messages"
    valid_buttons = [
        btn for btn in (buttons or []) if isinstance(btn, dict) and btn.get("id") and btn.get("title")
    ][:3]
    if valid_buttons:
        body_dict: dict[str, object] = {
            "messaging_product": "whatsapp",
            "to": phone_number,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": text},
                "action": {
                    "buttons": [
                        {
                            "type": "reply",
                            "reply": {
                                "id": str(btn["id"])[:256],
                                "title": str(btn["title"])[:20],
                            },
                        }
                        for btn in valid_buttons
                    ]
                },
            },
        }
    else:
        body_dict = {
            "messaging_product": "whatsapp",
            "to": phone_number,
            "type": "text",
            "text": {"body": text},
        }
    payload = json.dumps(body_dict).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with _urlopen_with_certifi_fallback(req, timeout=10) as resp:
        return 200 <= resp.status < 300


def _append_warranty_inbox_message(
    conn: PgConnection,
    user: dict[str, object],
    message: str,
    buttons: list[dict[str, str]],
) -> None:
    canon = canonical_whatsapp_phone(str(user["phone_number"])) or str(user["phone_number"])
    conversation_id = str(uuid5(NAMESPACE_URL, f"whatsapp:{canon}"))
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
            messages.append(
                {
                    "id": str(uuid4()),
                    "role": "assistant",
                    "content": message,
                    "sender": "bot",
                    "channel": "whatsapp",
                    "timestamp": datetime.now().isoformat(),
                    **({"buttons": buttons} if buttons else {}),
                }
            )
            state["messages"] = messages
            cursor.execute(
                """
                INSERT INTO agent_conversations (conversation_id, state)
                VALUES (%s, %s::jsonb)
                ON CONFLICT (conversation_id)
                DO UPDATE SET state = EXCLUDED.state, updated_at = now();
                """,
                (conversation_id, json.dumps(state, ensure_ascii=False)),
            )


def run_warranty_reminder_check(target_date: date | None = None) -> int:
    """Fetch near-warranty CRM invoices and send WhatsApp reminders on due milestones."""
    due_users = get_due_warranty_reminders(target_date=target_date)
    sent_count = 0
    warranty_provider = os.getenv("WARRANTY_REMINDER_PROVIDER")
    conn: PgConnection | None = None
    try:
        conn = psycopg2.connect(_get_db_url())
    except Exception:
        conn = None

    try:
        for user in due_users:
            days = int(user["days_remaining"])
            msg, buttons = build_warranty_message_with_buttons(
                str(user["customer_name"]),
                str(user["device_model"]),
                days,
                str(user["warranty_expires_at"]),
                conn=conn if isinstance(conn, PgConnection) else None,
                occasion_message=user.get("occasion_message"),
                occasion_name=user.get("occasion_name"),
            )
            sent = (
                send_whatsapp_message(
                    str(user["phone_number"]),
                    msg,
                    provider=warranty_provider,
                    buttons=buttons,
                )
                if warranty_provider
                else send_whatsapp_message(str(user["phone_number"]), msg, buttons=buttons)
            )
            if sent:
                invoice_id = user.get("invoice_id")
                if invoice_id is not None:
                    mark_reminder_sent(str(user["phone_number"]), days, invoice_id=int(invoice_id))
                else:
                    mark_reminder_sent(str(user["phone_number"]), days)
                if isinstance(conn, PgConnection):
                    try:
                        log_warranty_reminder_delivery(
                            conn,
                            invoice_id=int(invoice_id) if invoice_id is not None else None,
                            customer_id=int(user["customer_id"]) if user.get("customer_id") is not None else None,
                            phone_number=str(user["phone_number"]),
                            customer_name=str(user["customer_name"]),
                            device_model=str(user["device_model"]),
                            warranty_expires_at=str(user.get("warranty_expires_at") or ""),
                            days_remaining=days,
                            message=msg,
                            buttons=buttons,
                            delivery_status="sent",
                            channel=warranty_provider or os.getenv("WHATSAPP_PROVIDER", "meta"),
                        )
                    except Exception:
                        logger.debug("Skipping reminder delivery log write.", exc_info=True)
                    _append_warranty_inbox_message(conn, user, msg, buttons)
                sent_count += 1
    finally:
        if conn is not None and hasattr(conn, "close"):
            conn.close()
    return sent_count


def _seconds_until_next_run(hour: int = 9, minute: int = 0) -> float:
    now = datetime.now()
    next_run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    return max(1.0, (next_run - now).total_seconds())


async def run_daily_warranty_cron_loop(hour: int = 9, minute: int = 0) -> None:
    """Background 9:00 AM daily cron loop that runs fetch_warranty_for_dashboard + sends due reminders."""
    while True:
        wait_seconds = _seconds_until_next_run(hour=hour, minute=minute)
        await asyncio.sleep(wait_seconds)
        try:
            sent = await asyncio.to_thread(run_warranty_reminder_check)
            logger.info("9:00 AM daily warranty cron completed. Reminders sent: %d", sent)
        except Exception:
            logger.exception("Daily warranty reminder cron failed.")


if __name__ == "__main__":
    count = run_warranty_reminder_check()
    print(f"Warranty reminder check complete. Reminders sent: {count}")
