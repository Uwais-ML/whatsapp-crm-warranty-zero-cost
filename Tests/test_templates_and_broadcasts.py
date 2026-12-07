from datetime import date
import json
from uuid import NAMESPACE_URL, uuid5

from Backend import admin_broadcasts, warranty_reminders
from Backend.templates_service import (
    get_active_templates_from_file,
    get_default_templates,
    render_template_text,
    row_to_template,
)


def test_template_rendering_and_meta_interactive_buttons(monkeypatch):
    defaults = get_default_templates()
    rendered = render_template_text(
        defaults["warranty_expired"]["body"],
        {
            "customer_name": "Ananya Patel",
            "device_model": "Asus ROG Zephyrus",
            "warranty_expires_at": "2026-12-12",
        },
    )
    assert "Ananya Patel" in rendered
    assert "Asus ROG Zephyrus" in rendered
    assert "12/12/2026" in rendered

    monkeypatch.setenv("WHATSAPP_PROVIDER", "meta")
    monkeypatch.delenv("WHATSAPP_TOKEN", raising=False)
    sent = warranty_reminders.send_whatsapp_message(
        "919833445566",
        rendered,
        buttons=[{"id": "schedule_checkup", "title": "📅 Schedule"}],
    )
    assert sent is False


def test_active_templates_file_includes_all_utility_and_broadcast_templates():
    active = get_active_templates_from_file()
    expected_keys = {
        "warranty_reminder",
        "first_message",
        "warranty_expired",
        "schedule_checkup",
        "returning_greeting",
        "buy_laptop_menu",
        "inquire_menu",
        "appointment_summary",
        "appointment_edit_prompt",
        "appointment_submitted",
        "appointment_canceled",
        "appointment_confirmed",
        "appointment_rejected",
        "gst_invoice_confirmation",
        "repair_status_completed",
        "repair_status_progress",
    }
    assert expected_keys.issubset(active.keys())

    # row_to_template handles JSON-encoded button strings safely
    parsed = row_to_template(
        (
            "warranty_reminder",
            "Warranty Reminder",
            "system",
            "desc",
            "body",
            json.dumps([{"id": "schedule_checkup", "title": "📅 Schedule"}]),
            json.dumps(["customer_name"]),
            True,
            None,
        )
    )
    assert parsed["buttons"] == [{"id": "schedule_checkup", "title": "📅 Schedule"}]


def test_broadcast_send_delivers_buttons_to_canonical_simulator_inbox_and_logs():
    saved_inboxes = []

    class FakeCursor:
        def __init__(self):
            self.row = None
            self.rows = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, params=None):
            q = " ".join(query.split()).lower()
            if q.startswith("create table") or q.startswith("alter table") or q.startswith("insert into warranty_reminder_settings"):
                return
            if q.startswith("select reminder_days"):
                self.row = ([10, 7, 4, 1],)
                return
            if q.startswith("select current_simulated_date"):
                self.row = (date(2026, 12, 8),)
                return
            if q.startswith("select template_key, name"):
                self.rows = [(
                    "warranty_reminder",
                    "Warranty Reminder",
                    "system",
                    "desc",
                    "Hi {customer_name}, check {device_model} before {expiry}",
                    [{"id": "schedule_checkup", "title": "📅 Schedule"}],
                    ["customer_name", "device_model", "expiry"],
                    True,
                    None,
                )]
                return
            if "from customers as c" in q:
                # 10-digit phone in CRM should canonicalize to 919833445566 for simulator inbox
                self.rows = [(1, "9833445566", "9833445566", "Vikram Joshi", "Acer Swift Go", date(2026, 12, 9), None, None)]
                return
            if q.startswith("select state from agent_conversations"):
                self.row = None
                return
            if q.startswith("insert into agent_conversations"):
                saved_inboxes.append((params[0], json.loads(params[1])))
                return
            if q.startswith("insert into broadcast_logs"):
                self.row = (101, None)

        def fetchone(self):
            return self.row

        def fetchall(self):
            return self.rows

    class FakeConn:
        def __init__(self):
            self.cur = FakeCursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return self.cur

        def commit(self):
            return None

    result = admin_broadcasts.send_broadcast(
        admin_broadcasts.BroadcastSendInput(
            template_key="warranty_reminder",
            segment="expiring_soon",
            channel="simulator",
        ),
        FakeConn(),
    )
    assert result["id"] == 101
    assert result["recipient_count"] == 1
    assert result["simulator_delivered"] == 1
    assert result["buttons"] == [{"id": "schedule_checkup", "title": "📅 Schedule"}]
    assert result["results"][0]["simulator_status"] == "delivered"
    assert result["results"][0]["buttons_sent"] == 1

    expected_cid = str(uuid5(NAMESPACE_URL, "whatsapp:919833445566"))
    assert saved_inboxes[0][0] == expected_cid
    assert saved_inboxes[0][1]["messages"][0]["buttons"] == [
        {"id": "schedule_checkup", "title": "📅 Schedule"}
    ]
