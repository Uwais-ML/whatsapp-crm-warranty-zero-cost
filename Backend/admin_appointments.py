from typing import Annotated, Literal

import psycopg2
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from Backend.auth import require_admin
from Backend.database import get_db_connection

router = APIRouter(prefix="/admin/appointments", dependencies=[Depends(require_admin)])
AdminConnection = Annotated[psycopg2.extensions.connection, Depends(get_db_connection)]


class AppointmentStatusInput(BaseModel):
    status: Literal["pending", "confirmed", "rejected"]


@router.get("")
def list_appointments(conn: AdminConnection) -> list[dict[str, object]]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, customer_name, phone, laptop_model, issue,
                   preferred_date, preferred_time, status, created_at
            FROM appointments
            ORDER BY created_at DESC;
            """
        )
        rows = cursor.fetchall()
    return [
        {
            "id": row[0],
            "customer_name": row[1],
            "phone_number": row[2],
            "laptop_model": row[3],
            "issue_description": row[4],
            "preferred_date": row[5].isoformat() if row[5] else None,
            "preferred_time": row[6].strftime("%H:%M") if row[6] else None,
            "status": row[7],
            "created_at": row[8].isoformat() if row[8] else None,
        }
        for row in rows
    ]


@router.put("/{appointment_id}")
def update_appointment_status(
    appointment_id: int, request: AppointmentStatusInput, conn: AdminConnection
) -> dict[str, object]:
    from Backend.warranty_reminders import send_whatsapp_message

    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE appointments
                SET status = %s
                WHERE id = %s
                RETURNING id, customer_name, phone, laptop_model, preferred_date, preferred_time, status;
                """,
                (request.status, appointment_id),
            )
            row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Appointment not found.")

    appt_id, name, phone, laptop, pref_date, pref_time, new_status = row
    date_str = pref_date.isoformat() if pref_date else ""
    time_str = pref_time.strftime("%H:%M") if pref_time else ""

    notification_message = None
    if new_status == "confirmed":
        notification_message = (
            f"Hi {name}, your repair appointment #{appt_id} for {laptop} "
            f"on {date_str} at {time_str} is confirmed! See you then."
        )
    elif new_status == "rejected":
        notification_message = (
            f"Hi {name}, unfortunately your repair appointment #{appt_id} for {laptop} "
            f"on {date_str} at {time_str} could not be confirmed. Please reply to pick another time."
        )

    if notification_message and phone:
        send_whatsapp_message(phone, notification_message)

    return {"id": appt_id, "status": new_status, "notification_message": notification_message}
