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
    def __init__(self, invoices: list[dict[str, object]] | None = None):
        self.invoices = list(invoices or [])
        self.customers: dict[str, dict[str, object]] = {}
        self.repairs: list[dict[str, object]] = []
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
        q = " ".join(query.split()).lower()
        if q.startswith("create table") or q.startswith("alter table") or q.startswith("create index"):
            return
        if q.startswith("insert into warranty_reminder_settings"):
            return
        if q.startswith("select reminder_days"):
            self.row = (self.store.reminder_days,)
            return
        if "from crm_invoices as i join customers as c" in q and "between %s and %s" in q:
            start_d, end_d = params
            self.rows = [
                (
                    inv["invoice_id"],
                    inv.get("customer_id", 1),
                    inv["phone_number"],
                    inv["phone_number"],
                    inv["customer_name"],
                    inv.get("invoice_number", ""),
                    inv["device_model"],
                    inv["warranty_expires_at"],
                    inv.get("last_reminded_milestone"),
                )
                for inv in self.store.invoices
                if inv["warranty_expires_at"] is not None
                and start_d <= inv["warranty_expires_at"] <= end_d
            ]
            return
        if q.startswith("update crm_invoices set last_reminded_milestone"):
            milestone, inv_id = params
            for inv in self.store.invoices:
                if inv["invoice_id"] == inv_id:
                    inv["last_reminded_milestone"] = milestone
            return
        if q.startswith("update crm_invoices as i set last_reminded_milestone"):
            milestone = params[0]
            for inv in self.store.invoices:
                inv["last_reminded_milestone"] = milestone
            return
        if "select id, customer_name from customers" in q:
            self.row = None
            return
        if q.startswith("insert into customers"):
            canon, _, name = params
            self.store.customers[canon] = {"id": 1, "phone": canon, "customer_name": name}
            self.row = (1, name)
            return
        if "select id from crm_repairs" in q:
            self.row = (len(self.store.repairs),) if self.store.repairs else None
            return
        if q.startswith("insert into crm_repairs"):
            _, device, status, pct, pickup = params
            self.store.repairs.append(
                {
                    "device_model": device,
                    "repair_progress_pct": pct,
                    "status": status,
                    "pickup_time": pickup,
                }
            )
            self.row = (device, pct, status, pickup)
            return
        if q.startswith("update crm_repairs"):
            device, status, pct, pickup, _ = params
            prev = self.store.repairs[-1]
            saved_pickup = pickup or prev.get("pickup_time")
            prev.update({"device_model": device, "status": status, "repair_progress_pct": pct, "pickup_time": saved_pickup})
            self.row = (device, pct, status, saved_pickup)
            return
        raise AssertionError(f"Unexpected warranty SQL: {q}")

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
                "invoice_id": 101,
                "customer_id": 1,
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
            expected_count = 1 if days_remaining in (10, 7, 4, 1, 0) else 0
            assert warranty_reminders.run_warranty_reminder_check() == expected_count
            if expected_count:
                assert warranty_reminders.run_warranty_reminder_check() == 0

    assert len(sandbox.messages) == 5
    assert [message["to"] for message in sandbox.messages] == ["12025550147"] * 5
    assert store.invoices[0]["last_reminded_milestone"] == 0


def test_dry_run_does_not_mark_a_warranty_reminder_sent(monkeypatch, capsys):
    due_user = {
        "invoice_id": 101,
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
        lambda phone_number, days, **kw: marked.append((phone_number, days)),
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
        lambda phone_number, text, **kw: sent.append((phone_number, text)) or "SM-test",
    )

    assert warranty_reminders.send_whatsapp_message("14155550101", "Test message")
    assert sent == [("14155550101", "Test message")]


def test_warranty_provider_override_does_not_change_other_message_provider(monkeypatch):
    due_user = {
        "invoice_id": 101,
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
        lambda phone_number, text, **kw: sent.append((phone_number, text)) or "SM-test",
    )
    monkeypatch.setattr(
        warranty_reminders,
        "mark_reminder_sent",
        lambda phone_number, days, **kw: marked.append((phone_number, days)),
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
