from datetime import date

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from Backend import admin_warranties
from Backend.admin_warranties import (
    ReminderScheduleInput,
    SendWarrantyTestInput,
    SimulationInput,
    WarrantyInput,
    get_reminder_schedule,
    save_reminder_schedule,
    save_warranty,
    send_warranty_test_message,
    simulate_warranty_day,
)


class FakeWarrantyAdminCursor:
    def __init__(self, warranties, reminder_days):
        self.warranties = warranties
        self.reminder_days = reminder_days
        self.row = None
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        normalized_query = " ".join(query.split()).lower()
        if normalized_query.startswith("create table") or normalized_query.startswith("alter table"):
            return
        if normalized_query.startswith("insert into warranty_reminder_settings"):
            if params:
                self.reminder_days = params[0]
            return
        if normalized_query.startswith("select reminder_days"):
            self.row = (self.reminder_days,)
            return
        if (
            normalized_query.startswith("select phone_number")
            and "where phone_number = %s" in normalized_query
        ):
            phone_number = (params or (None,))[0]
            self.row = next(
                (warranty for warranty in self.warranties if warranty[0] == phone_number),
                None,
            )
            return
        if normalized_query.startswith("select phone_number"):
            self.rows = self.warranties
            return
        if normalized_query.startswith("insert into user_warranties"):
            self.row = (*params, 0, "pending", None)
            return
        raise AssertionError(f"Unexpected warranty admin SQL: {normalized_query}")

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeWarrantyAdminConnection:
    def __init__(self, warranties, reminder_days=(10, 7, 4, 1)):
        self.fake_cursor = FakeWarrantyAdminCursor(warranties, reminder_days)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        return None


def test_warranty_input_normalizes_phone_and_rejects_blank_details():
    warranty = WarrantyInput(
        phone_number="+1 (415) 555-2671",
        customer_name="  Asha  ",
        device_model="  ThinkPad  ",
        warranty_expires_at="2030-01-11",
    )

    assert warranty.phone_number == "14155552671"
    assert warranty.customer_name == "Asha"
    assert warranty.device_model == "ThinkPad"
    with pytest.raises(ValidationError):
        WarrantyInput(
            phone_number="14155552671",
            customer_name=" ",
            device_model="ThinkPad",
            warranty_expires_at="2030-01-11",
        )


def test_reminder_schedule_is_sorted_and_rejects_duplicates():
    assert ReminderScheduleInput(reminder_days=[1, 10, 4]).reminder_days == [10, 4, 1]
    with pytest.raises(ValidationError):
        ReminderScheduleInput(reminder_days=[7, 7, 1])


def test_reminder_schedule_is_saved_for_the_delivery_job():
    connection = FakeWarrantyAdminConnection([])

    saved = save_reminder_schedule(
        ReminderScheduleInput(reminder_days=[1, 5, 3]),
        connection,
    )

    assert saved == {"reminder_days": [5, 3, 1]}
    assert get_reminder_schedule(connection) == saved


def test_warranty_upsert_normalizes_customer_and_resets_milestone_when_expiry_changes():
    connection = FakeWarrantyAdminConnection([])
    warranty = WarrantyInput(
        phone_number="+1 (415) 555-2671",
        customer_name="Asha",
        device_model="ThinkPad",
        warranty_expires_at="2030-01-11",
    )

    result = save_warranty(warranty, connection)

    assert result == {
        "phone_number": "14155552671",
        "customer_name": "Asha",
        "device_model": "ThinkPad",
        "warranty_expires_at": "2030-01-11",
        "repair_progress_pct": 0,
        "repair_status": "pending",
        "last_reminded_milestone": None,
    }


def test_simulation_previews_due_customers_without_sending():
    connection = FakeWarrantyAdminConnection(
        [
            ("14155550101", "Asha", "ThinkPad", date(2030, 1, 11)),
            ("14155550102", "Bo", "MacBook", date(2030, 1, 8)),
            ("14155550103", "Cy", "Laptop", date(2030, 1, 6)),
        ]
    )

    result = simulate_warranty_day(
        SimulationInput(simulation_date=date(2030, 1, 1)),
        connection,
    )

    assert [event["customer_name"] for event in result["events"]] == ["Asha", "Bo"]
    assert [event["days_remaining"] for event in result["events"]] == [10, 7]
    assert result["events"][0]["message"] == (
        "Hi Asha, your warranty for ThinkPad is due in 10 days "
        "(expires 11/01/2030). Tap Schedule below if you'd like to book a checkup!"
    )
    assert all(
        event["delivery_status"] == "Sandbox preview — not sent"
        for event in result["events"]
    )


def test_twilio_test_message_sends_only_a_due_preview(monkeypatch):
    connection = FakeWarrantyAdminConnection(
        [("14155550101", "Asha", "ThinkPad", date(2030, 1, 11))]
    )
    sent = []

    def fake_send(phone_number, message):
        sent.append((phone_number, message))
        return "SM-test-message"

    monkeypatch.setattr(admin_warranties, "send_twilio_whatsapp_message", fake_send)
    result = send_warranty_test_message(
        SendWarrantyTestInput(
            phone_number="+1 (415) 555-0101",
            simulation_date=date(2030, 1, 1),
        ),
        connection,
    )

    assert result == {
        "status": "accepted",
        "message_sid": "SM-test-message",
        "phone_number": "14155550101",
        "simulation_date": "2030-01-01",
    }
    assert sent == [
        (
            "14155550101",
            "Hi Asha, your warranty for ThinkPad is due in 10 days "
            "(expires 11/01/2030). Tap Schedule below if you'd like to book a checkup!",
        )
    ]


def test_twilio_test_message_rejects_non_milestone_dates(monkeypatch):
    connection = FakeWarrantyAdminConnection(
        [("14155550101", "Asha", "ThinkPad", date(2030, 1, 11))]
    )
    sent = []
    monkeypatch.setattr(
        admin_warranties,
        "send_twilio_whatsapp_message",
        lambda phone_number, message: sent.append((phone_number, message)),
    )

    with pytest.raises(HTTPException) as error:
        send_warranty_test_message(
            SendWarrantyTestInput(
                phone_number="14155550101",
                simulation_date=date(2030, 1, 2),
            ),
            connection,
        )

    assert error.value.status_code == 409
    assert sent == []
