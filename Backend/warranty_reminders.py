import base64
import json
import logging
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

from Database.warranty_service import (
    DEFAULT_WARRANTY_REMINDER_MILESTONES,
    get_due_warranty_reminders,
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
) -> str:
    day_label = "day" if days_remaining == 1 else "days"
    return (
        f"Hi {customer_name}, your warranty for {device_model} "
        f"is due in {days_remaining} {day_label} (expires {warranty_expires_at}). "
        "Reply here if you'd like to schedule a checkup or extend it!"
    )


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


def send_twilio_whatsapp_message(
    phone_number: str,
    text: str,
    *,
    use_content_template: bool = True,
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
        fields["Body"] = text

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
) -> bool:
    """Send WhatsApp through the configured provider, or log in dry-run mode."""
    selected_provider = (
        provider if provider is not None else os.getenv("WHATSAPP_PROVIDER", "meta")
    ).strip().lower()
    if selected_provider == "twilio":
        if use_content_template:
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
        logger.info("[DRY-RUN WhatsApp -> %s]: %s", phone_number, text)
        print(f"[DRY-RUN WhatsApp -> {phone_number}]: {text}")
        return False

    api_base_url = os.getenv(
        "WHATSAPP_GRAPH_API_BASE_URL", "https://graph.facebook.com/v20.0"
    ).rstrip("/")
    url = f"{api_base_url}/{phone_id}/messages"
    payload = json.dumps(
        {
            "messaging_product": "whatsapp",
            "to": phone_number,
            "type": "text",
            "text": {"body": text},
        }
    ).encode("utf-8")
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


def run_warranty_reminder_check() -> int:
    """Send reminders on the configured days before warranty expiry."""
    due_users = get_due_warranty_reminders()
    sent_count = 0
    for user in due_users:
        days = user["days_remaining"]
        msg = build_warranty_message(
            user["customer_name"],
            user["device_model"],
            days,
            user["warranty_expires_at"],
        )
        warranty_provider = os.getenv("WARRANTY_REMINDER_PROVIDER")
        sent = (
            send_whatsapp_message(
                user["phone_number"],
                msg,
                provider=warranty_provider,
            )
            if warranty_provider
            else send_whatsapp_message(user["phone_number"], msg)
        )
        if sent:
            mark_reminder_sent(user["phone_number"], days)
            sent_count += 1
    return sent_count


if __name__ == "__main__":
    count = run_warranty_reminder_check()
    print(f"Warranty reminder check complete. Reminders sent: {count}")
