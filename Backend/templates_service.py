import json
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
import re
from typing import Any

import psycopg2

from Backend.database import get_db_connection


@lru_cache(maxsize=1)
def get_default_templates() -> dict[str, dict[str, Any]]:
    path = Path(__file__).with_name("default_templates.json")
    return json.loads(path.read_text(encoding="utf-8"))


def ensure_templates_tables(conn: psycopg2.extensions.connection) -> None:
    """Create template and broadcast history tables and seed core templates."""
    defaults = get_default_templates()
    with conn.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS message_templates (
                template_key TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'custom',
                description TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                buttons JSONB NOT NULL DEFAULT '[]'::jsonb,
                placeholders JSONB NOT NULL DEFAULT '[]'::jsonb,
                is_system BOOLEAN NOT NULL DEFAULT FALSE,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS broadcast_logs (
                id SERIAL PRIMARY KEY,
                template_key TEXT,
                template_name TEXT NOT NULL,
                segment TEXT NOT NULL,
                channel TEXT NOT NULL,
                recipient_count INTEGER NOT NULL DEFAULT 0,
                simulator_delivered INTEGER NOT NULL DEFAULT 0,
                whatsapp_sent INTEGER NOT NULL DEFAULT 0,
                whatsapp_failed INTEGER NOT NULL DEFAULT 0,
                results JSONB NOT NULL DEFAULT '[]'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        for tpl in defaults.values():
            cursor.execute(
                """
                INSERT INTO message_templates
                    (template_key, name, category, description, body, buttons, placeholders, is_system)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, TRUE)
                ON CONFLICT (template_key) DO NOTHING;
                """,
                (
                    tpl["template_key"],
                    tpl["name"],
                    tpl["category"],
                    tpl["description"],
                    tpl["body"],
                    json.dumps(tpl["buttons"], ensure_ascii=False),
                    json.dumps(tpl["placeholders"], ensure_ascii=False),
                ),
            )
    conn.commit()


def row_to_template(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "template_key": row[0],
        "name": row[1],
        "category": row[2],
        "description": row[3],
        "body": row[4],
        "buttons": list(row[5]) if isinstance(row[5], list) else [],
        "placeholders": list(row[6]) if isinstance(row[6], list) else [],
        "is_system": bool(row[7]),
        "updated_at": row[8].isoformat() if row[8] else None,
    }


def list_templates(conn: psycopg2.extensions.connection) -> list[dict[str, Any]]:
    """Return all saved templates with the 4 core templates ordered first."""
    ensure_templates_tables(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT template_key, name, category, description, body,
                   buttons, placeholders, is_system, updated_at
            FROM message_templates;
            """
        )
        items = [row_to_template(row) for row in cursor.fetchall()]
    order_map = {k: i for i, k in enumerate(get_default_templates())}
    items.sort(
        key=lambda item: (0, order_map.get(item["template_key"], 99))
        if item["is_system"]
        else (1, item["name"].lower())
    )
    return items


def get_template(
    template_key: str,
    conn: psycopg2.extensions.connection | None = None,
) -> dict[str, Any]:
    """Fetch a template from DB or fall back to built-in defaults if DB is unavailable."""
    defaults = get_default_templates()
    try:
        if conn is not None:
            ensure_templates_tables(conn)
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT template_key, name, category, description, body,
                           buttons, placeholders, is_system, updated_at
                    FROM message_templates
                    WHERE template_key = %s;
                    """,
                    (template_key,),
                )
                row = cursor.fetchone()
            if row:
                return row_to_template(row)
        else:
            conn_iter = get_db_connection()
            db_conn = next(conn_iter)
            try:
                return get_template(template_key, db_conn)
            finally:
                conn_iter.close()
    except Exception:
        if template_key not in defaults:
            raise
    if template_key in defaults:
        tpl = defaults[template_key]
        return {**tpl, "buttons": [dict(b) for b in tpl["buttons"]], "placeholders": list(tpl["placeholders"])}
    raise KeyError(f"Template '{template_key}' not found.")


def format_expiry_display(value: date | str | None) -> str:
    """Format a warranty expiry date into Indian DD/MM/YYYY display format."""
    if value is None:
        return "your expiry date"
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:10], fmt).strftime("%d/%m/%Y")
        except ValueError:
            continue
    return text or "your expiry date"


def render_template_text(body: str, context: dict[str, Any] | None = None) -> str:
    """Safely substitute {placeholder} tokens without failing on unknown braces."""
    values = dict(context or {})
    if "days_remaining" in values and "day_label" not in values:
        try:
            values["day_label"] = "day" if int(values["days_remaining"]) == 1 else "days"
        except (TypeError, ValueError):
            values["day_label"] = "days"
    if "expiry" not in values and "warranty_expires_at" in values:
        values["expiry"] = format_expiry_display(values["warranty_expires_at"])
    elif "expiry" in values:
        values["expiry"] = format_expiry_display(values["expiry"])

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        val = values.get(key)
        return str(val) if val is not None and str(val) != "" else match.group(0)

    return re.sub(r"\{([a-zA-Z0-9_]+)\}", _replace, body)


def render_template(
    template_key: str,
    context: dict[str, Any] | None = None,
    conn: psycopg2.extensions.connection | None = None,
) -> tuple[str, list[dict[str, str]]]:
    """Return rendered (text, buttons) for the given template key."""
    template = get_template(template_key, conn)
    buttons = [
        {"id": str(btn.get("id", "")), "title": str(btn.get("title", ""))}
        for btn in template.get("buttons", [])
        if isinstance(btn, dict) and btn.get("title")
    ]
    return render_template_text(template["body"], context), buttons
