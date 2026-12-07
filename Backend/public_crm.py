from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from psycopg2.extensions import connection as PgConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Database.crm_repository import record_crm_lead


router = APIRouter(prefix="/crm")


class CrmLeadInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    customer_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=5, max_length=40)
    lead_type: Literal["sales", "repair", "talk_to_owner"]
    trigger_reason: str = Field(default="talk_to_owner", min_length=1, max_length=120)
    summary: str = Field(default="", max_length=2000)
    device_or_item: str = Field(default="", max_length=200)
    estimated_budget: float | None = Field(default=None, ge=0)
    conversation_id: str | None = Field(default=None, max_length=80)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        normalize_phone_number(value)
        return value.strip()

    @field_validator("customer_name", "trigger_reason", "summary", "device_or_item")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()


@router.post("/leads", status_code=status.HTTP_201_CREATED)
def create_crm_lead(
    request: CrmLeadInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Record a qualified sales, repair, or owner-handoff CRM lead."""
    try:
        return record_crm_lead(conn, request.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
