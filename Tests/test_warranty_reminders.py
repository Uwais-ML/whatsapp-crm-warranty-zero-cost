from datetime import date, timedelta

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
        if normalized_query.startswith("create table"):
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
