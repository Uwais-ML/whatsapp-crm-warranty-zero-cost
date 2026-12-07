import re
from decimal import Decimal
from typing import Annotated

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from Backend.auth import require_admin
from Backend.crm_sync_hooks import sync_customer_to_crm_safe
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection


router = APIRouter(
    prefix="/admin/customers",
    dependencies=[Depends(require_admin)],
)
AdminConnection = Annotated[
    psycopg2.extensions.connection, Depends(get_db_connection)
]


class CustomerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phone: str = Field(min_length=5, max_length=40)
    customer_name: str | None = Field(default=None, max_length=120)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        normalize_phone_number(value)
        return value.strip()

    @field_validator("customer_name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


class PaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(min_length=3, max_length=3)
    note: str = Field(default="", max_length=500)
    appointment_id: int | None = Field(default=None, gt=0)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        currency = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("Currency must be a three-letter ISO code.")
        return currency

    @field_validator("note")
    @classmethod
    def trim_note(cls, value: str) -> str:
        return value.strip()


@router.get("")
def list_customers(conn: AdminConnection) -> list[dict[str, object]]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.id, c.phone, c.customer_name,
                   COALESCE(a.case_count, 0), COALESCE(p.payment_count, 0),
                   GREATEST(
                       c.updated_at,
                       COALESCE(a.last_case_at, c.updated_at),
                       COALESCE(p.last_payment_at, c.updated_at)
                   )
            FROM customers AS c
            LEFT JOIN LATERAL (
                SELECT COUNT(*) AS case_count, MAX(created_at) AS last_case_at
                FROM appointments
                WHERE customer_id = c.id
            ) AS a ON TRUE
            LEFT JOIN LATERAL (
                SELECT COUNT(*) AS payment_count, MAX(paid_at) AS last_payment_at
                FROM customer_payments
                WHERE customer_id = c.id
            ) AS p ON TRUE
            ORDER BY c.updated_at DESC, c.id DESC;
            """
        )
        rows = cursor.fetchall()
    return [
        {
            "id": row[0],
            "phone": row[1],
            "customer_name": row[2],
            "case_count": row[3],
            "payment_count": row[4],
            "last_activity_at": row[5].isoformat() if row[5] else None,
        }
        for row in rows
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_or_update_customer(
    request: CustomerInput,
    conn: AdminConnection,
) -> dict[str, object]:
    normalized_phone = normalize_phone_number(request.phone)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO customers (phone, normalized_phone, customer_name)
                VALUES (%s, %s, %s)
                ON CONFLICT (normalized_phone)
                DO UPDATE SET
                    phone = EXCLUDED.phone,
                    customer_name = COALESCE(
                        EXCLUDED.customer_name,
                        customers.customer_name
                    ),
                    updated_at = now()
                RETURNING id, phone, customer_name;
                """,
                (request.phone, normalized_phone, request.customer_name),
            )
            row = cursor.fetchone()
    if row is None:
        raise RuntimeError("The customer record was not saved.")
    sync_customer_to_crm_safe(conn, row[0])
    return {"id": row[0], "phone": row[1], "customer_name": row[2]}


@router.get("/{customer_id}")
def get_customer(
    customer_id: int,
    conn: AdminConnection,
) -> dict[str, object]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, phone, customer_name, created_at, updated_at
            FROM customers
            WHERE id = %s;
            """,
            (customer_id,),
        )
        customer = cursor.fetchone()
        if customer is None:
            raise HTTPException(status_code=404, detail="Customer not found.")

        cursor.execute(
            """
            SELECT id, laptop_model, issue, preferred_date, preferred_time,
                   status, created_at
            FROM appointments
            WHERE customer_id = %s
            ORDER BY created_at DESC, id DESC;
            """,
            (customer_id,),
        )
        cases = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, appointment_id, amount::text, currency, note, paid_at
            FROM customer_payments
            WHERE customer_id = %s
            ORDER BY paid_at DESC, id DESC;
            """,
            (customer_id,),
        )
        payments = cursor.fetchall()

    return {
        "id": customer[0],
        "phone": customer[1],
        "customer_name": customer[2],
        "created_at": customer[3].isoformat() if customer[3] else None,
        "updated_at": customer[4].isoformat() if customer[4] else None,
        "case_count": len(cases),
        "payment_count": len(payments),
        "cases": [
            {
                "id": row[0],
                "laptop_model": row[1],
                "issue": row[2],
                "preferred_date": row[3].isoformat() if row[3] else None,
                "preferred_time": row[4].strftime("%H:%M") if row[4] else None,
                "status": row[5],
                "created_at": row[6].isoformat() if row[6] else None,
            }
            for row in cases
        ],
        "payments": [
            {
                "id": row[0],
                "appointment_id": row[1],
                "amount": row[2],
                "currency": row[3].strip(),
                "note": row[4],
                "paid_at": row[5].isoformat() if row[5] else None,
            }
            for row in payments
        ],
    }


@router.post("/{customer_id}/payments", status_code=status.HTTP_201_CREATED)
def log_customer_payment(
    customer_id: int,
    request: PaymentInput,
    conn: AdminConnection,
) -> dict[str, object]:
    with conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM customers WHERE id = %s;", (customer_id,))
            if cursor.fetchone() is None:
                raise HTTPException(status_code=404, detail="Customer not found.")

            if request.appointment_id is not None:
                cursor.execute(
                    """
                    SELECT id FROM appointments
                    WHERE id = %s AND customer_id = %s;
                    """,
                    (request.appointment_id, customer_id),
                )
                if cursor.fetchone() is None:
                    raise HTTPException(
                        status_code=404,
                        detail="Appointment was not found for this customer.",
                    )

            cursor.execute(
                """
                INSERT INTO customer_payments
                    (customer_id, appointment_id, amount, currency, note)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, amount::text, currency, note, paid_at;
                """,
                (
                    customer_id,
                    request.appointment_id,
                    request.amount,
                    request.currency,
                    request.note,
                ),
            )
            payment = cursor.fetchone()
    if payment is None:
        raise RuntimeError("The customer payment was not saved.")
    return {
        "id": payment[0],
        "amount": payment[1],
        "currency": payment[2].strip(),
        "note": payment[3],
        "paid_at": payment[4].isoformat() if payment[4] else None,
    }
