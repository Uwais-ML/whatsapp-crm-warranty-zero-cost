from typing import Annotated, Literal
import logging

import psycopg2
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from Backend.auth import require_admin
from Backend.database import get_db_connection
from Backend.templates_service import render_template

logger = logging.getLogger(__name__)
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
    date_str = pref_date.strftime("%d/%m/%Y") if pref_date else ""
    time_str = pref_time.strftime("%I:%M %p").lstrip("0") if pref_time else ""

    notification_message = None
    if new_status in ("confirmed", "rejected"):
        tpl_key = "appointment_confirmed" if new_status == "confirmed" else "appointment_rejected"
        notification_message, _ = render_template(
            tpl_key,
            {
                "customer_name": name,
                "appointment_id": appt_id,
                "laptop_model": laptop,
                "date_str": date_str,
                "time_str": time_str,
            },
            conn=conn if isinstance(conn, psycopg2.extensions.connection) else None,
        )

    whatsapp_status = "skipped"
    if notification_message and phone:
        if isinstance(conn, psycopg2.extensions.connection):
            from uuid import NAMESPACE_URL, uuid5
            from Backend.owner_chat_service import send_owner_message
            from Database.crm_stage_utils import canonical_whatsapp_phone

            canon = canonical_whatsapp_phone(phone) or phone
            conv_id = uuid5(NAMESPACE_URL, f"whatsapp:{canon}")
            delivery = send_owner_message(
                conn, conv_id, notification_message, send_whatsapp=True
            )
            whatsapp_status = str(delivery.get("whatsapp_status") or "skipped")
        else:
            try:
                sent = send_whatsapp_message(phone, notification_message)
                whatsapp_status = "sent" if sent else "dry_run"
            except Exception as error:
                logger.warning("WhatsApp delivery failed for appointment #%s: %s", appt_id, error)
                whatsapp_status = "failed"

    return {
        "id": appt_id,
        "status": new_status,
        "notification_message": notification_message,
        "whatsapp_status": whatsapp_status,
    }
