import json
from datetime import date, time
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Response, status
from pydantic import BaseModel, Field, model_validator
from psycopg2.extensions import connection as PgConnection

from Backend.admin_appointments import router as appointments_router
from Backend.admin_broadcasts import router as broadcasts_router
from Backend.admin_customers import router as customers_router
from Backend.admin_templates import router as templates_router
from Backend.admin_warranties import router as warranties_router
from Backend.auth import require_admin
from Backend.cors import configure_frontend_cors
from Backend.database import get_db_connection

app = FastAPI(title="Laptop Repair Admin API")
configure_frontend_cors(app)
app.include_router(appointments_router)
app.include_router(broadcasts_router)
app.include_router(customers_router)
app.include_router(templates_router)
app.include_router(warranties_router)
AdminConnection = Annotated[PgConnection, Depends(get_db_connection)]
Weekday = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
]


class OfferInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=2000)


class TodayDataInput(BaseModel):
    business_date: date = Field(default_factory=date.today)
    opening_time: time | None = None
    closing_time: time | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_hours(self) -> "TodayDataInput":
        if (self.opening_time is None) != (self.closing_time is None):
            raise ValueError("Provide both opening_time and closing_time, or neither.")
        if (
            self.opening_time is not None
            and self.closing_time is not None
            and self.closing_time <= self.opening_time
        ):
            raise ValueError("closing_time must be later than opening_time.")
        return self


class DayHours(BaseModel):
    opening_time: time | None = None
    closing_time: time | None = None
    closed: bool = False

    @model_validator(mode="after")
    def validate_hours(self) -> "DayHours":
        if self.closed:
            return self
        if self.opening_time is None or self.closing_time is None:
            raise ValueError("Open days need both opening_time and closing_time.")
        if self.closing_time <= self.opening_time:
            raise ValueError("closing_time must be later than opening_time.")
        return self


class WorkingHoursInput(BaseModel):
    schedule: dict[Weekday, DayHours]


@app.post(
    "/admin/offers",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def add_offer(request: OfferInput, conn: AdminConnection) -> dict[str, object]:
    offer_id = str(uuid4())
    offer = request.model_dump(mode="json")
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO business_data (record_type, record_key, data)
                VALUES ('offer', %s, %s::jsonb);
                """,
                (offer_id, json.dumps(offer)),
            )
    return {"id": offer_id, **offer}


@app.put(
    "/admin/offers/{offer_id}",
    dependencies=[Depends(require_admin)],
)
def update_offer(
    offer_id: str, request: OfferInput, conn: AdminConnection
) -> dict[str, object]:
    offer = request.model_dump(mode="json")
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE business_data
                SET data = %s::jsonb, updated_at = now()
                WHERE record_type = 'offer' AND record_key = %s;
                """,
                (json.dumps(offer), offer_id),
            )
            if cursor.rowcount == 0:
                raise HTTPException(status_code=404, detail="Offer not found.")
    return {"id": offer_id, **offer}


@app.delete(
    "/admin/offers/{offer_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
def delete_offer(offer_id: str, conn: AdminConnection) -> Response:
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM business_data
                WHERE record_type = 'offer' AND record_key = %s;
                """,
                (offer_id,),
            )
            if cursor.rowcount == 0:
                raise HTTPException(status_code=404, detail="Offer not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.put(
    "/admin/today",
    dependencies=[Depends(require_admin)],
)
def update_today(
    request: TodayDataInput, conn: AdminConnection
) -> dict[str, object]:
    data = request.model_dump(mode="json")
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO business_data (record_type, record_key, data)
                VALUES ('today', 'current', %s::jsonb)
                ON CONFLICT (record_type, record_key)
                DO UPDATE SET data = EXCLUDED.data, updated_at = now();
                """,
                (json.dumps(data),),
            )
    return data


class RepairStatusInput(BaseModel):
    phone_number: str
    progress_pct: int = Field(ge=0, le=100)
    pickup_time: str | None = None
    customer_name: str = "Customer"
    device_model: str = "Laptop"


@app.put(
    "/admin/repair-status",
    dependencies=[Depends(require_admin)],
)
def update_customer_repair_status(request: RepairStatusInput) -> dict[str, object]:
    from Backend.warranty_reminders import send_whatsapp_message
    from Database.warranty_service import update_repair_status

    result = update_repair_status(
        phone_number=request.phone_number,
        progress_pct=request.progress_pct,
        pickup_time=request.pickup_time,
        customer_name=request.customer_name,
        device_model=request.device_model,
    )
    send_whatsapp_message(request.phone_number, result["notification_message"])
    return result


@app.put(
    "/admin/working-hours",
    dependencies=[Depends(require_admin)],
)
def update_working_hours(
    request: WorkingHoursInput, conn: AdminConnection
) -> dict[str, object]:
    data = request.model_dump(mode="json")
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO business_data (record_type, record_key, data)
                VALUES ('working_hours', 'weekly', %s::jsonb)
                ON CONFLICT (record_type, record_key)
                DO UPDATE SET data = EXCLUDED.data, updated_at = now();
                """,
                (json.dumps(data),),
            )
    return data


class RepairStatusInput(BaseModel):
    phone_number: str
    progress_pct: int = Field(ge=0, le=100)
    pickup_time: str | None = None
    customer_name: str = "Customer"
    device_model: str = "Laptop"


@app.put(
    "/admin/repair-status",
    dependencies=[Depends(require_admin)],
)
def update_customer_repair_status(request: RepairStatusInput) -> dict[str, object]:
    from Backend.warranty_reminders import send_whatsapp_message
    from Database.warranty_service import update_repair_status

    result = update_repair_status(
        phone_number=request.phone_number,
        progress_pct=request.progress_pct,
        pickup_time=request.pickup_time,
        customer_name=request.customer_name,
        device_model=request.device_model,
    )
    send_whatsapp_message(request.phone_number, result["notification_message"])
    return result