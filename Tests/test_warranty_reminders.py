import base64
import io
import os
import urllib.error
import urllib.parse
from datetime import date, timedelta

import pytest

from Backend import warranty_reminders
from Database import warranty_service
from Tests.whatsapp_sandbox import WhatsAppSandbox


class FakeWarrantyStore:
    def __init__(self, warranties: list[dict[str, object]] | None = None):
        self.warranties = {
            warranty["phone_number"]: warranty for warranty in warranties or []
        }
        self.reminder_days = (10, 7, 4, 1)

    def connect(self, _database_url: str):
        return FakeWarrantyConnection(self)


class FakeWarrantyConnection:
    def __init__(self, store: FakeWarrantyStore):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def cursor(self):
        return FakeWarrantyCursor(self.store)

    def commit(self) -> None:
        return None


class FakeWarrantyCursor:
    def __init__(self, store: FakeWarrantyStore):
        self.store = store
        self.rows: list[tuple[object, ...]] = []
        self.row: tuple[object, ...] | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, params: tuple[object, ...] | None = None) -> None:
        normalized_query = " ".join(query.split()).lower()
        if normalized_query.startswith("create table") or normalized_query.startswith("alter table"):
            return
        if normalized_query.startswith("insert into warranty_reminder_settings"):
            return
        if normalized_query.startswith("select reminder_days"):
            self.row = (self.store.reminder_days,)
            return
        if normalized_query.startswith("select phone_number"):
            assert "last_reminded_milestone != %s" in normalized_query
            target_date, milestone = params or (None, None)
            self.rows = [
                (
                    warranty["phone_number"],
                    warranty["customer_name"],
                    warranty["device_model"],
                    warranty["warranty_expires_at"],
                )
                for warranty in self.store.warranties.values()
                if warranty["warranty_expires_at"] == target_date
                and warranty["last_reminded_milestone"] != milestone
            ]
            return
        if normalized_query.startswith("update user_warranties"):
            milestone, phone_number = params or (None, None)
            self.store.warranties[phone_number]["last_reminded_milestone"] = milestone
            return
        if normalized_query.startswith("insert into user_warranties"):
            phone, name, device, progress, repair_status, pickup_time = params or (
                None,
                None,
                None,
                None,
                None,
                None,
            )
            previous = self.store.warranties.get(phone, {})
            saved_pickup = pickup_time or previous.get("pickup_time")
            self.store.warranties[phone] = {
                **previous,
                "phone_number": phone,
                "customer_name": name,
                "device_model": device,
                "repair_progress_pct": progress,
                "repair_status": repair_status,
                "pickup_time": saved_pickup,
            }
            self.row = (name, device, progress, repair_status, saved_pickup)
            return
        raise AssertionError(f"Unexpected warranty SQL: {normalized_query}")

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


def _configure_sandbox(monkeypatch, sandbox: WhatsAppSandbox) -> None:
    monkeypatch.setenv("WHATSAPP_TOKEN", "sandbox-access-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "sandbox-phone-id")
    monkeypatch.setenv("WHATSAPP_GRAPH_API_BASE_URL", sandbox.api_base_url)


def test_warranty_reminders_send_every_three_days_only(monkeypatch):
    expiration = date(2026, 12, 11)
    monkeypatch.setenv("WARRANTY_REMINDER_PROVIDER", "meta")
    monkeypatch.setenv("WHATSAPP_PROVIDER", "meta")
    store = FakeWarrantyStore(
        [
            {
                "phone_number": "12025550147",
                "customer_name": "Asha",
                "device_model": "ThinkPad",
                "warranty_expires_at": expiration,
                "last_reminded_milestone": None,
            }
        ]
    )
    current_day = {"value": expiration - timedelta(days=10)}

    class ControlledDate(date):
        @classmethod
        def today(cls):
            return current_day["value"]

    monkeypatch.setenv("DATABASE_URL", "sandbox-database")
    monkeypatch.setattr(warranty_service.psycopg2, "connect", store.connect)
    monkeypatch.setattr(warranty_service, "date", ControlledDate)

    with WhatsAppSandbox(access_token="sandbox-access-token") as sandbox:
        _configure_sandbox(monkeypatch, sandbox)
        for days_remaining in range(10, -1, -1):
            current_day["value"] = expiration - timedelta(days=days_remaining)
            expected_count = 1 if days_remaining in (10, 7, 4, 1) else 0
            assert warranty_reminders.run_warranty_reminder_check() == expected_count
            if expected_count:
                assert warranty_reminders.run_warranty_reminder_check() == 0

    assert [
        message["text"].split(" due in ", 1)[1].split(" (expires", 1)[0]
        for message in sandbox.messages
    ] == ["10 days", "7 days", "4 days", "1 day"]
    assert [message["to"] for message in sandbox.messages] == ["12025550147"] * 4
    assert store.warranties["12025550147"]["last_reminded_milestone"] == 1


def test_dry_run_does_not_mark_a_warranty_reminder_sent(monkeypatch, capsys):
    due_user = {
        "phone_number": "12025550147",
        "customer_name": "Asha",
        "device_model": "ThinkPad",
        "warranty_expires_at": "2026-12-11",
        "days_remaining": 10,
    }
    marked = []
    monkeypatch.setenv("WARRANTY_REMINDER_PROVIDER", "meta")
    monkeypatch.setenv("WHATSAPP_PROVIDER", "meta")
    monkeypatch.delenv("WHATSAPP_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_PHONE_NUMBER_ID", raising=False)
    monkeypatch.setattr(warranty_reminders, "get_due_warranty_reminders", lambda **_: [due_user])
    monkeypatch.setattr(
        warranty_reminders,
        "mark_reminder_sent",
        lambda phone_number, days: marked.append((phone_number, days)),
    )

    assert warranty_reminders.run_warranty_reminder_check() == 0
    assert marked == []
    assert "[DRY-RUN WhatsApp" in capsys.readouterr().out


def test_repair_completion_sends_pickup_message_through_sandbox(monkeypatch):
    store = FakeWarrantyStore()
    monkeypatch.setenv("DATABASE_URL", "sandbox-database")
    monkeypatch.setattr(warranty_service.psycopg2, "connect", store.connect)

    with WhatsAppSandbox(access_token="sandbox-access-token") as sandbox:
        _configure_sandbox(monkeypatch, sandbox)
        result = warranty_service.update_repair_status(
            phone_number="12025550147",
            progress_pct=100,
            pickup_time="tomorrow at 3 PM",
            customer_name="Asha",
            device_model="ThinkPad",
        )
        sent = warranty_reminders.send_whatsapp_message(
            result["phone_number"], result["notification_message"]
        )

    assert sent is True
    assert result["repair_status"] == "completed"
    assert sandbox.messages[0]["text"] == (
        "Hey Asha, your ThinkPad repair is complete (100%)! "
        "Please come and pick it up at tomorrow at 3 PM."
    )


def test_twilio_sender_posts_whatsapp_message_with_basic_auth(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-auth")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+17375550123")
    monkeypatch.delenv("TWILIO_WHATSAPP_CONTENT_SID", raising=False)
    requests = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"sid":"SM-test-message"}'

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return FakeResponse()

    monkeypatch.setattr(warranty_reminders.urllib.request, "urlopen", fake_urlopen)

    message_sid = warranty_reminders.send_twilio_whatsapp_message(
        "918691899367",
        "Your warranty expires in 10 days.",
    )

    request, timeout = requests[0]
    fields = urllib.parse.parse_qs(request.data.decode("utf-8"))
    assert message_sid == "SM-test-message"
    assert request.full_url == (
        "https://api.twilio.com/2010-04-01/Accounts/AC-test/Messages.json"
    )
    assert request.get_header("Authorization") == "Basic " + base64.b64encode(
        b"AC-test:test-auth"
    ).decode("ascii")
    assert fields == {
        "To": ["whatsapp:+918691899367"],
        "From": ["whatsapp:+17375550123"],
        "Body": ["Your warranty expires in 10 days."],
    }
    assert timeout == 10


def test_twilio_sender_surfaces_provider_error_code(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-auth")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "+17375550123")
    error = urllib.error.HTTPError(
        "https://api.twilio.com/test",
        400,
        "Bad Request",
        {},
        io.BytesIO(b'{"code":63016,"message":"A template is required."}'),
    )

    def fake_urlopen(_request, timeout):
        raise error

    monkeypatch.setattr(warranty_reminders.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(warranty_reminders.TwilioMessageError) as raised:
        warranty_reminders.send_twilio_whatsapp_message(
            "+918691899367",
            "Your warranty expires in 10 days.",
        )

    assert str(raised.value) == "Twilio error 63016: A template is required."


def test_twilio_sender_uses_configured_content_template(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-auth")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "+17375550123")
    monkeypatch.setenv("TWILIO_WHATSAPP_CONTENT_SID", "HX-test")
    requests = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"sid":"SM-test-message"}'

    def fake_urlopen(request, timeout):
        requests.append(request)
        return FakeResponse()

    monkeypatch.setattr(warranty_reminders.urllib.request, "urlopen", fake_urlopen)

    warranty_reminders.send_twilio_whatsapp_message(
        "+918691899367",
        "This body is replaced by the configured template.",
    )

    fields = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
    assert fields == {
        "To": ["whatsapp:+918691899367"],
        "From": ["whatsapp:+17375550123"],
        "ContentSid": ["HX-test"],
    }


def test_whatsapp_provider_routes_scheduled_reminders_to_twilio(monkeypatch):
    sent = []
    monkeypatch.setenv("WHATSAPP_PROVIDER", "twilio")
    monkeypatch.setattr(
        warranty_reminders,
        "send_twilio_whatsapp_message",
        lambda phone_number, text: sent.append((phone_number, text)) or "SM-test",
    )

    assert warranty_reminders.send_whatsapp_message("14155550101", "Test message")
    assert sent == [("14155550101", "Test message")]


def test_warranty_provider_override_does_not_change_other_message_provider(monkeypatch):
    due_user = {
        "phone_number": "14155550101",
        "customer_name": "Asha",
        "device_model": "ThinkPad",
        "warranty_expires_at": "2030-01-11",
        "days_remaining": 10,
    }
    sent = []
    marked = []
    monkeypatch.setenv("WHATSAPP_PROVIDER", "meta")
    monkeypatch.setenv("WARRANTY_REMINDER_PROVIDER", "twilio")
    monkeypatch.setattr(
        warranty_reminders,
        "get_due_warranty_reminders",
        lambda **_: [due_user],
    )
    monkeypatch.setattr(
        warranty_reminders,
        "send_twilio_whatsapp_message",
        lambda phone_number, text: sent.append((phone_number, text)) or "SM-test",
    )
    monkeypatch.setattr(
        warranty_reminders,
        "mark_reminder_sent",
        lambda phone_number, days: marked.append((phone_number, days)),
    )

    assert warranty_reminders.run_warranty_reminder_check() == 1
    assert sent == [
        (
            "14155550101",
            "Hi Asha, your warranty for ThinkPad is due in 10 days "
            "(expires 11/01/2030). Tap Schedule below if you'd like to book a checkup!",
        )
    ]
    assert marked == [("14155550101", 10)]
    assert os.getenv("WHATSAPP_PROVIDER") == "meta"
