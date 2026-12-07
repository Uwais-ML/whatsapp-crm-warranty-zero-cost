import json
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
import re
from typing import Any

import psycopg2
from psycopg2.extensions import connection as PgConnection

from Backend.database import get_db_connection

DEFAULT_TEMPLATES_PATH = Path(__file__).with_name("default_templates.json")
ACTIVE_TEMPLATES_PATH = Path(__file__).with_name("active_templates.json")
_OPTIONAL_EMPTY_KEYS = frozenset(
    {"expiry_sentence", "invoice_number", "history_lines", "warranty_line"}
)


def _normalize_buttons(raw: Any) -> list[dict[str, str]]:
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = []
    if not isinstance(parsed, list):
        return []
    buttons: list[dict[str, str]] = []
    for btn in parsed:
        if not isinstance(btn, dict):
            continue
        btn_id = str(btn.get("id") or "").strip()
        title = str(btn.get("title") or "").strip()
        if btn_id and title:
            buttons.append({"id": btn_id, "title": title})
    return buttons


def _normalize_placeholders(raw: Any) -> list[str]:
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


@lru_cache(maxsize=1)
def get_default_templates() -> dict[str, dict[str, Any]]:
    return json.loads(DEFAULT_TEMPLATES_PATH.read_text(encoding="utf-8"))


def get_active_templates_from_file() -> dict[str, dict[str, Any]]:
    """Read all active templates from active_templates.json (fallback to default_templates.json)."""
    if ACTIVE_TEMPLATES_PATH.exists():
        try:
            data = json.loads(ACTIVE_TEMPLATES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {k: dict(v) for k, v in get_default_templates().items()}


def save_active_templates_to_file(
    templates: list[dict[str, Any]] | dict[str, dict[str, Any]],
) -> None:
    """Persist the full active templates map (system, utility, and custom broadcasts) to disk."""
    if isinstance(templates, dict):
        items = list(templates.values())
    else:
        items = list(templates)
    payload: dict[str, dict[str, Any]] = {}
    for item in items:
        key = str(item.get("template_key") or "").strip()
        if not key:
            continue
        payload[key] = {
            "template_key": key,
            "name": str(item.get("name") or key),
            "category": str(item.get("category") or "custom"),
            "description": str(item.get("description") or ""),
            "body": str(item.get("body") or ""),
            "buttons": _normalize_buttons(item.get("buttons")),
            "placeholders": _normalize_placeholders(item.get("placeholders")),
            "is_system": bool(item.get("is_system", False)),
        }
    ACTIVE_TEMPLATES_PATH.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def sync_active_templates_file(conn: psycopg2.extensions.connection) -> list[dict[str, Any]]:
    """Load all rows from message_templates and write them to active_templates.json."""
    items = list_templates(conn)
    save_active_templates_to_file(items)
    return items


def ensure_templates_tables(conn: psycopg2.extensions.connection) -> None:
    """Create template and broadcast history tables and seed core & utility templates."""
    seed_source = get_active_templates_from_file()
    defaults = get_default_templates()
    merged_seed = {**defaults, **seed_source}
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
                buttons JSONB NOT NULL DEFAULT '[]'::jsonb,
                results JSONB NOT NULL DEFAULT '[]'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        cursor.execute(
            """
            ALTER TABLE broadcast_logs
            ADD COLUMN IF NOT EXISTS buttons JSONB NOT NULL DEFAULT '[]'::jsonb;
            """
        )
        for tpl in merged_seed.values():
            cursor.execute(
                """
                INSERT INTO message_templates
                    (template_key, name, category, description, body, buttons, placeholders, is_system)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                ON CONFLICT (template_key) DO NOTHING;
                """,
                (
                    tpl["template_key"],
                    tpl["name"],
                    tpl.get("category", "system"),
                    tpl.get("description", ""),
                    tpl["body"],
                    json.dumps(_normalize_buttons(tpl.get("buttons")), ensure_ascii=False),
                    json.dumps(_normalize_placeholders(tpl.get("placeholders")), ensure_ascii=False),
                    bool(tpl.get("is_system", True)),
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
        "buttons": _normalize_buttons(row[5]),
        "placeholders": _normalize_placeholders(row[6]),
        "is_system": bool(row[7]),
        "updated_at": row[8].isoformat() if row[8] else None,
    }


def list_templates(conn: psycopg2.extensions.connection) -> list[dict[str, Any]]:
    """Return all saved templates with core/utility templates ordered first."""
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
    """Fetch a template from DB or fall back to active_templates.json / default_templates.json."""
    active = get_active_templates_from_file()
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
                if isinstance(db_conn, PgConnection):
                    return get_template(template_key, db_conn)
            finally:
                conn_iter.close()
    except Exception:
        if template_key not in active and template_key not in defaults:
            raise
    if template_key in active:
        tpl = active[template_key]
        return {
            **tpl,
            "buttons": _normalize_buttons(tpl.get("buttons")),
            "placeholders": _normalize_placeholders(tpl.get("placeholders")),
        }
    if template_key in defaults:
        tpl = defaults[template_key]
        return {
            **tpl,
            "buttons": _normalize_buttons(tpl.get("buttons")),
            "placeholders": _normalize_placeholders(tpl.get("placeholders")),
        }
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
        if val is None:
            return match.group(0)
        text = str(val)
        if text != "":
            return text
        return "" if key in _OPTIONAL_EMPTY_KEYS else match.group(0)

    return re.sub(r"\{([a-zA-Z0-9_]+)\}", _replace, body)


def render_template(
    template_key: str,
    context: dict[str, Any] | None = None,
    conn: psycopg2.extensions.connection | None = None,
) -> tuple[str, list[dict[str, str]]]:
    """Return rendered (text, buttons) for the given template key."""
    template = get_template(template_key, conn)
    buttons = _normalize_buttons(template.get("buttons"))
    return render_template_text(template["body"], context), buttons
