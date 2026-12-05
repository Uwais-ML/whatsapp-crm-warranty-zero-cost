import logging
import os
import urllib.request
import json

from Database.warranty_service import get_due_warranty_reminders, mark_reminder_sent

logger = logging.getLogger(__name__)


def send_whatsapp_message(phone_number: str, text: str) -> bool:
    """Send a WhatsApp message via Meta Cloud API, or log it in local/dry-run mode."""
    token = os.getenv("WHATSAPP_TOKEN")
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")

    if not token or not phone_id:
        logger.info("[DRY-RUN WhatsApp -> %s]: %s", phone_number, text)
        print(f"[DRY-RUN WhatsApp -> {phone_number}]: {text}")
        return True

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


def run_daily_warranty_check() -> int:
    """Check for warranties due in 10, 5, or 2 days and send reminder messages."""
    due_users = get_due_warranty_reminders(milestones=(10, 5, 2))
    sent_count = 0
    for user in due_users:
        days = user["days_remaining"]
        msg = (
            f"Hi {user['customer_name']}, your warranty for {user['device_model']} "
            f"is due in {days} days (expires {user['warranty_expires_at']}). "
            "Reply here if you'd like to schedule a checkup or extend it!"
        )
        if send_whatsapp_message(user["phone_number"], msg):
            mark_reminder_sent(user["phone_number"], days)
            sent_count += 1
    return sent_count


if __name__ == "__main__":
    count = run_daily_warranty_check()
    print(f"Daily warranty check complete. Reminders sent: {count}")
