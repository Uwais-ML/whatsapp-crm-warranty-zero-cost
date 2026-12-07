from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from psycopg2.extensions import connection as PgConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from Backend.auth import require_admin
from Backend.database import get_db_connection
from Database.crm_tags_service import (
    delete_or_suppress_tag,
    get_crm_settings,
    update_crm_settings,
    upsert_customer_tag,
)


router = APIRouter(prefix="/admin/crm", dependencies=[Depends(require_admin)])


class CrmSettingsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repeated_min_closed: int = Field(ge=1, le=100)
    high_value_repair_min: float = Field(ge=0)
    high_value_buy_min: float = Field(ge=0)


class CustomerTagInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str = Field(min_length=1, max_length=40)
    color: str = Field(default="blue", min_length=1, max_length=24)
    tag_key: str | None = Field(default=None, max_length=64)

    @field_validator("label", "color")
    @classmethod
    def strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned


def _ensure_customer(conn: PgConnection, customer_id: int) -> None:
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1 FROM customers WHERE id = %s;", (customer_id,))
        if cursor.fetchone() is None:
            raise HTTPException(status_code=404, detail="Customer not found.")


@router.get("/settings")
def read_crm_settings(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Return CRM tag threshold settings."""
    return get_crm_settings(conn)


@router.put("/settings")
def save_crm_settings(
    request: CrmSettingsInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Update CRM tag threshold settings."""
    try:
        return update_crm_settings(
            conn,
            request.repeated_min_closed,
            request.high_value_repair_min,
            request.high_value_buy_min,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/customers/{customer_id}/tags", status_code=status.HTTP_201_CREATED)
def add_customer_tag(
    customer_id: int,
    request: CustomerTagInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Create or update a tag for a customer."""
    _ensure_customer(conn, customer_id)
    try:
        return upsert_customer_tag(
            conn,
            customer_id,
            request.label,
            color=request.color,
            tag_key=request.tag_key,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.put("/customers/{customer_id}/tags/{tag_key}")
def update_customer_tag(
    customer_id: int,
    tag_key: str,
    request: CustomerTagInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Update a custom tag or override an auto-tag's label and color."""
    _ensure_customer(conn, customer_id)
    try:
        return upsert_customer_tag(
            conn,
            customer_id,
            request.label,
            color=request.color,
            tag_key=tag_key,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.delete("/customers/{customer_id}/tags/{tag_key}")
def remove_customer_tag(
    customer_id: int,
    tag_key: str,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Delete a custom tag or suppress an auto-generated tag."""
    _ensure_customer(conn, customer_id)
    return delete_or_suppress_tag(conn, customer_id, tag_key)
