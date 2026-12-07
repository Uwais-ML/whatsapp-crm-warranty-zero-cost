from datetime import date, time
from typing import Annotated

from fastapi import APIRouter, Depends
from psycopg2.extensions import connection as PgConnection

from Backend.appointment_slots import check_slot_availability
from Backend.database import get_db_connection

router = APIRouter(prefix="/appointments")


@router.get("/availability")
def get_appointment_availability(
    preferred_date: date,
    preferred_time: time,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Check whether a requested appointment date/time is open and unbooked."""
    return check_slot_availability(conn, preferred_date, preferred_time)
