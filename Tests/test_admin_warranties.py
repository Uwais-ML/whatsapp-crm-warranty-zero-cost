from datetime import date

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from Backend import admin_warranties
from Backend.admin_warranties import (
    ReminderScheduleInput,
    SendWarrantyTestInput,
    SimulationInput,
    get_schedule,
    get_warranty_dashboard,
    list_warranties,
    save_reminder_schedule,
    send_warranty_test_message,
    simulate_warranty_day,
)


class FakeWarrantyAdminCursor:
    def __init__(self, invoices, reminder_days=(10, 7, 4, 1), logs=None):
        # invoices: list of (invoice_id, customer_id, phone, norm_phone, name, inv_no, inv_date, item_name, wty_months, exp_date, last_milestone)
        self.invoices = invoices
        self.reminder_days = list(reminder_days)
        self.logs = list(logs or [])
        self.row = None
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        q = " ".join(query.split()).lower()
        if q.startswith("create table") or q.startswith("alter table") or q.startswith("create index"):
            return
        if q.startswith("select to_regclass"):
            self.row = (None,)
            return
        if q.startswith("insert into warranty_reminder_settings"):
            if params:
                self.reminder_days = list(params[0])
            return
        if q.startswith("select reminder_days"):
            self.row = (self.reminder_days,)
            return
        if q.startswith("select current_simulated_date"):
            self.row = (date(2030, 1, 1),)
            return
        if "from crm_invoices as i join customers as c" in q and "between %s and %s" in q:
            start_d, end_d = params
            self.rows = [
                (inv[0], inv[1], inv[2], inv[3], inv[4], inv[5], inv[7], inv[9], inv[10])
                for inv in self.invoices
                if inv[9] is not None and start_d <= inv[9] <= end_d
            ]
            return
        if "from crm_invoices as i join customers as c" in q and "where i.warranty_expires_at is not null" in q:
            self.rows = [
                inv for inv in self.invoices if inv[9] is not None
            ]
            return
        if "from crm_invoices as i join customers as c" in q:
            self.row = (
                (self.invoices[0][2], self.invoices[0][4], self.invoices[0][7], self.invoices[0][9])
                if self.invoices
                else None
            )
            return
        if "from warranty_reminder_logs" in q:
            self.rows = self.logs
            return
        if q.startswith("insert into warranty_reminder_logs"):
            self.logs.append(params)
            return
        raise AssertionError(f"Unexpected warranty admin SQL: {q}")

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeWarrantyAdminConnection:
    def __init__(self, invoices, reminder_days=(10, 7, 4, 1)):
        self.fake_cursor = FakeWarrantyAdminCursor(invoices, reminder_days)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        return None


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
    assert get_schedule(connection) == saved


def test_list_warranties_and_dashboard_read_unified_crm_invoices():
    connection = FakeWarrantyAdminConnection(
        [
            (1, 10, "14155550101", "14155550101", "Asha", "INV-1", date(2029, 7, 11), "ThinkPad", 6, date(2030, 1, 11), None),
            (2, 11, "14155550102", "14155550102", "Bo", "INV-2", date(2029, 7, 8), "MacBook", 6, date(2030, 1, 8), None),
            (3, 12, "14155550103", "14155550103", "Cy", "INV-3", date(2029, 7, 6), "Laptop", 6, date(2030, 1, 6), None),
        ]
    )

    all_records = list_warranties(connection)
    assert len(all_records) == 3
    assert all_records[0]["invoice_number"] == "INV-1"

    dashboard = get_warranty_dashboard(connection, target_date=date(2030, 1, 1))
    assert dashboard["window_days"] == 10
    assert dashboard["total_near_expiry"] == 3
    assert dashboard["due_count"] == 2
    assert [r["customer_name"] for r in dashboard["records"]] == ["Asha", "Bo", "Cy"]


def test_simulation_previews_due_customers_without_sending():
    connection = FakeWarrantyAdminConnection(
        [
            (1, 10, "14155550101", "14155550101", "Asha", "INV-1", date(2029, 7, 11), "ThinkPad", 6, date(2030, 1, 11), None),
            (2, 11, "14155550102", "14155550102", "Bo", "INV-2", date(2029, 7, 8), "MacBook", 6, date(2030, 1, 8), None),
            (3, 12, "14155550103", "14155550103", "Cy", "INV-3", date(2029, 7, 6), "Laptop", 6, date(2030, 1, 6), None),
        ]
    )

    result = simulate_warranty_day(
        SimulationInput(simulation_date=date(2030, 1, 1)),
        connection,
    )

    assert len(result["near_expiry"]) == 3
    assert [event["customer_name"] for event in result["events"]] == ["Asha", "Bo"]
    assert [event["days_remaining"] for event in result["events"]] == [10, 7]
    assert result["events"][0]["buttons"] == [{"id": "schedule_checkup", "title": "📅 Schedule"}]
    assert result["events"][0]["message"] == (
        "Hi Asha, your warranty for ThinkPad is due in 10 days "
        "(expires 11/01/2030). Tap Schedule below if you'd like to book a checkup!"
    )
    assert all(
        event["delivery_status"] == "Sandbox preview — not sent"
        for event in result["events"]
    )


def test_twilio_test_message_sends_only_a_due_preview_with_buttons(monkeypatch):
    connection = FakeWarrantyAdminConnection(
        [(1, 10, "14155550101", "14155550101", "Asha", "INV-1", date(2029, 7, 11), "ThinkPad", 6, date(2030, 1, 11), None)]
    )
    sent = []

    def fake_send(phone_number, message, buttons=None):
        sent.append((phone_number, message, buttons))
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
            [{"id": "schedule_checkup", "title": "📅 Schedule"}],
        )
    ]


def test_twilio_test_message_rejects_non_milestone_dates(monkeypatch):
    connection = FakeWarrantyAdminConnection(
        [(1, 10, "14155550101", "14155550101", "Asha", "INV-1", date(2029, 7, 11), "ThinkPad", 6, date(2030, 1, 11), None)]
    )
    sent = []
    monkeypatch.setattr(
        admin_warranties,
        "send_twilio_whatsapp_message",
        lambda phone_number, message, buttons=None: sent.append((phone_number, message)),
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


def test_expiry_occasions_save_and_custom_message_rendering(monkeypatch):
    from Backend.admin_warranties import ExpiryOccasionInput, ExpiryOccasionsPayload, save_expiry_occasions_endpoint

    connection = FakeWarrantyAdminConnection(
        [
            (1, 10, "14155550101", "14155550101", "Asha", "INV-1", date(2029, 7, 11), "Annual Plan", 6, date(2030, 1, 11), None),
        ]
    )
    saved = save_expiry_occasions_endpoint(
        ExpiryOccasionsPayload(
            occasions=[
                ExpiryOccasionInput(
                    id="occ_vip_10",
                    name="VIP Early Renewal",
                    days_offset=10,
                    message_template="Hey {customer_name}, {occasion_name} for {device_model} on {expiry}!",
                    enabled=True,
                ),
                ExpiryOccasionInput(
                    id="occ_after_7",
                    name="Win-back Follow-up",
                    days_offset=-7,
                    message_template="Hi {customer_name}, your {device_model} expired {days_since_expiry} days ago ({expiry}).",
                    enabled=True,
                ),
            ]
        ),
        connection,
    )
    assert saved["reminder_days"] == [10]

    # Mock get_reminder_occasions so FakeWarrantyAdminConnection returns the custom occasions
    monkeypatch.setattr(
        "Database.warranty_service.get_reminder_occasions",
        lambda _conn: saved["occasions"],
    )
    res_before = simulate_warranty_day(SimulationInput(simulation_date=date(2030, 1, 1)), connection)
    assert len(res_before["events"]) == 1
    assert res_before["events"][0]["occasion_name"] == "VIP Early Renewal"
    assert res_before["events"][0]["message"] == "Hey Asha, VIP Early Renewal for Annual Plan on 11/01/2030!"

    res_after = simulate_warranty_day(SimulationInput(simulation_date=date(2030, 1, 18)), connection)
    assert len(res_after["events"]) == 1
    assert res_after["events"][0]["days_remaining"] == -7
    assert res_after["events"][0]["occasion_name"] == "Win-back Follow-up"
    assert res_after["events"][0]["message"] == "Hi Asha, your Annual Plan expired 7 days ago (11/01/2030)."
