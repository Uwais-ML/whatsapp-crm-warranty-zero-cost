from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from Backend.admin_customers import (
    CustomerInput,
    PaymentInput,
    create_or_update_customer,
    log_customer_payment,
)
from Backend.customer_utils import normalize_phone_number
from Backend.Public_facing import AppointmentRequest, book_appointment


class FakeCursor:
    def __init__(self, one_rows=()):
        self.one_rows = list(one_rows)
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        self.executed.append((query, params))

    def fetchone(self):
        return self.one_rows.pop(0)


class FakeConnection:
    def __init__(self, cursor):
        self.fake_cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor


def test_phone_normalization_matches_common_formatting():
    assert normalize_phone_number("+1 (415) 555-2671") == "14155552671"
    assert normalize_phone_number("1-415-555-2671") == "14155552671"
    with pytest.raises(ValueError):
        normalize_phone_number("----")


def test_crm_customer_name_is_optional_and_payment_currency_is_normalized():
    customer = CustomerInput(phone="+1 (415) 555-2671", customer_name="  ")
    payment = PaymentInput(amount="25.50", currency="inr")

    assert customer.customer_name is None
    assert payment.amount == Decimal("25.50")
    assert payment.currency == "INR"
    with pytest.raises(ValidationError):
        PaymentInput(amount="-1", currency="INR")


def test_appointment_creates_phone_matched_customer_and_links_case():
    cursor = FakeCursor(one_rows=[(12,), (94,)])
    connection = FakeConnection(cursor)
    request = AppointmentRequest(
        customer_name="Repair Customer",
        phone="+1 (415) 555-2671",
        laptop_model="Example Laptop",
        issue="Keyboard repair",
        preferred_date="2026-12-10",
        preferred_time="10:30",
    )

    result = book_appointment(request, connection)

    assert result == {"appointment_id": 94, "status": "requested"}
    assert "INSERT INTO customers" in cursor.executed[0][0]
    assert cursor.executed[0][1] == (
        "+1 (415) 555-2671",
        "14155552671",
        "Repair Customer",
    )
    assert "customer_id" in cursor.executed[1][0]
    assert cursor.executed[1][1][-1] == 12


def test_admin_customer_upsert_uses_normalized_phone():
    cursor = FakeCursor(one_rows=[(12, "+1-415-555-2671", "Repair Customer")])
    connection = FakeConnection(cursor)

    result = create_or_update_customer(
        CustomerInput(phone="+1 (415) 555-2671", customer_name="Repair Customer"),
        connection,
    )

    assert result == {
        "id": 12,
        "phone": "+1-415-555-2671",
        "customer_name": "Repair Customer",
    }
    assert cursor.executed[0][1] == (
        "+1 (415) 555-2671",
        "14155552671",
        "Repair Customer",
    )


def test_payment_must_reference_the_selected_customers_case():
    cursor = FakeCursor(
        one_rows=[
            (12,),
            (94,),
            (7, "25.50", "INR", "Keyboard repair", datetime.now(timezone.utc)),
        ]
    )
    connection = FakeConnection(cursor)

    result = log_customer_payment(
        12,
        PaymentInput(
            amount="25.50",
            currency="INR",
            note="Keyboard repair",
            appointment_id=94,
        ),
        connection,
    )

    assert result["id"] == 7
    assert result["amount"] == "25.50"
    assert result["currency"] == "INR"
    assert cursor.executed[1][1] == (94, 12)
    assert "INSERT INTO customer_payments" in cursor.executed[2][0]
