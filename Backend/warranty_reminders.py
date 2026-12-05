import logging
import os
import urllib.request
import json

from Database.warranty_service import (
    DEFAULT_WARRANTY_REMINDER_MILESTONES,
    get_due_warranty_reminders,
    mark_reminder_sent,
)

logger = logging.getLogger(__name__)
WARRANTY_REMINDER_MILESTONES = DEFAULT_WARRANTY_REMINDER_MILESTONES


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


def send_whatsapp_message(phone_number: str, text: str) -> bool:
    """Send a WhatsApp message via Meta Cloud API, or log it in local/dry-run mode."""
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
    with urllib.request.urlopen(req, timeout=10) as resp:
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
        if send_whatsapp_message(user["phone_number"], msg):
            mark_reminder_sent(user["phone_number"], days)
            sent_count += 1
    return sent_count


if __name__ == "__main__":
    count = run_warranty_reminder_check()
    print(f"Warranty reminder check complete. Reminders sent: {count}")
