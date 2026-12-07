import json
import re
from typing import Annotated

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from Backend.auth import require_admin
from Backend.database import get_db_connection
from Backend.templates_service import (
    ensure_templates_tables,
    get_default_templates,
    list_templates,
    row_to_template,
    sync_active_templates_file,
)

router = APIRouter(
    prefix="/admin/templates",
    dependencies=[Depends(require_admin)],
)
AdminConnection = Annotated[
    psycopg2.extensions.connection, Depends(get_db_connection)
]


class TemplateButtonInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=40)

    @field_validator("id", "title")
    @classmethod
    def strip_text(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Button fields cannot be blank.")
        return trimmed


class TemplateUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=400)
    body: str = Field(min_length=1, max_length=2000)
    buttons: list[TemplateButtonInput] = Field(default_factory=list, max_length=3)

    @field_validator("name", "body")
    @classmethod
    def trim_required(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("This field cannot be blank.")
        return trimmed


class TemplateCreateInput(TemplateUpdateInput):
    template_key: str | None = Field(default=None, max_length=64)
    placeholders: list[str] = Field(
        default_factory=lambda: ["customer_name", "device_model", "expiry"]
    )


def _slugify_key(name: str, requested_key: str | None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (requested_key or name).strip().lower()).strip("_")
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Template key must contain letters or numbers.",
        )
    return slug[:64]


@router.get("")
def get_all_templates(conn: AdminConnection) -> list[dict[str, object]]:
    return list_templates(conn)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_template(request: TemplateCreateInput, conn: AdminConnection) -> dict[str, object]:
    ensure_templates_tables(conn)
    template_key = _slugify_key(request.name, request.template_key)
    buttons_data = [btn.model_dump() for btn in request.buttons]
    with conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1 FROM message_templates WHERE template_key = %s;", (template_key,))
            if cursor.fetchone():
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Template '{template_key}' already exists.")
            cursor.execute(
                """
                INSERT INTO message_templates
                    (template_key, name, category, description, body, buttons, placeholders, is_system)
                VALUES (%s, %s, 'custom', %s, %s, %s::jsonb, %s::jsonb, FALSE)
                RETURNING template_key, name, category, description, body,
                          buttons, placeholders, is_system, updated_at;
                """,
                (template_key, request.name, request.description.strip(), request.body, json.dumps(buttons_data, ensure_ascii=False), json.dumps(request.placeholders, ensure_ascii=False)),
            )
            row = cursor.fetchone()
    sync_active_templates_file(conn)
    return row_to_template(row)


@router.put("/{template_key}")
def update_template(template_key: str, request: TemplateUpdateInput, conn: AdminConnection) -> dict[str, object]:
    ensure_templates_tables(conn)
    buttons_data = [btn.model_dump() for btn in request.buttons]
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE message_templates
                SET name = %s, description = %s, body = %s,
                    buttons = %s::jsonb, updated_at = NOW()
                WHERE template_key = %s
                RETURNING template_key, name, category, description, body,
                          buttons, placeholders, is_system, updated_at;
                """,
                (request.name, request.description.strip(), request.body, json.dumps(buttons_data, ensure_ascii=False), template_key),
            )
            row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Template not found.")
    sync_active_templates_file(conn)
    return row_to_template(row)


@router.post("/{template_key}/reset")
def reset_system_template(template_key: str, conn: AdminConnection) -> dict[str, object]:
    ensure_templates_tables(conn)
    default = get_default_templates().get(template_key)
    if not default:
        raise HTTPException(status_code=404, detail="Only built-in templates can be reset.")
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE message_templates
                SET name = %s, description = %s, body = %s,
                    buttons = %s::jsonb, placeholders = %s::jsonb, updated_at = NOW()
                WHERE template_key = %s
                RETURNING template_key, name, category, description, body,
                          buttons, placeholders, is_system, updated_at;
                """,
                (default["name"], default["description"], default["body"], json.dumps(default["buttons"], ensure_ascii=False), json.dumps(default["placeholders"], ensure_ascii=False), template_key),
            )
            row = cursor.fetchone()
    sync_active_templates_file(conn)
    return row_to_template(row)


@router.delete("/{template_key}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(template_key: str, conn: AdminConnection) -> Response:
    ensure_templates_tables(conn)
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT is_system FROM message_templates WHERE template_key = %s;",
                (template_key,),
            )
            row = cursor.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Template not found.")
            if row[0]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Core bot templates cannot be deleted; you can edit or reset them.",
                )
            cursor.execute("DELETE FROM message_templates WHERE template_key = %s;", (template_key,))
    sync_active_templates_file(conn)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
