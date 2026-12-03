import json
from typing import Any
from uuid import UUID

from Backend.database import get_db_connection


def load_conversation(conversation_id: UUID) -> dict[str, Any] | None:
    connection_iterator = get_db_connection()
    connection = next(connection_iterator)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT state FROM agent_conversations WHERE conversation_id = %s;",
                (str(conversation_id),),
            )
            result = cursor.fetchone()
        return result[0] if result else None
    finally:
        connection_iterator.close()


def save_conversation(conversation_id: UUID, state: dict[str, Any]) -> None:
    connection_iterator = get_db_connection()
    connection = next(connection_iterator)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO agent_conversations (conversation_id, state)
                    VALUES (%s, %s::jsonb)
                    ON CONFLICT (conversation_id)
                    DO UPDATE SET state = EXCLUDED.state, updated_at = now();
                    """,
                    (str(conversation_id), json.dumps(state, ensure_ascii=False)),
                )
    finally:
        connection_iterator.close()
