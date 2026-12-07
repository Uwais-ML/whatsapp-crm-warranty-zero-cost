from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from psycopg2.extensions import connection as PgConnection
from pydantic import BaseModel, ConfigDict, Field, model_validator

from Backend.auth import require_admin
from Backend.database import get_db_connection
from Backend.owner_chat_service import (
    get_owner_chat_thread,
    list_owner_chat_threads,
    send_owner_message,
    set_thread_auto_reply,
)


router = APIRouter(
    prefix="/admin/owner-chat",
    dependencies=[Depends(require_admin)],
)


class OwnerMessageInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str | None = Field(default=None, max_length=4000)
    message: str | None = Field(default=None, max_length=4000)
    send_whatsapp: bool = True

    @model_validator(mode="after")
    def resolve_content(self) -> "OwnerMessageInput":
        text = (self.content if self.content is not None else self.message or "").strip()
        if not text:
            raise ValueError("Message content cannot be blank.")
        self.content = text
        return self


class AutoReplyToggleInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    bot_auto_reply: bool


@router.get("/threads")
def get_threads(
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """List all owner chat threads."""
    return {"threads": list_owner_chat_threads(conn)}


@router.get("/threads/{conversation_id}")
def get_thread(
    conversation_id: UUID,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Fetch a single owner chat thread with messages and customer context."""
    return get_owner_chat_thread(conn, conversation_id)


@router.post("/threads/{conversation_id}/messages", status_code=status.HTTP_201_CREATED)
def post_thread_message(
    conversation_id: UUID,
    request: OwnerMessageInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Send an owner message in a conversation thread."""
    try:
        return send_owner_message(
            conn,
            conversation_id,
            request.content or "",
            send_whatsapp=request.send_whatsapp,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.put("/threads/{conversation_id}/auto-reply")
def toggle_thread_auto_reply(
    conversation_id: UUID,
    request: AutoReplyToggleInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Toggle automated bot replies for a conversation thread."""
    return set_thread_auto_reply(conn, conversation_id, request.bot_auto_reply)
