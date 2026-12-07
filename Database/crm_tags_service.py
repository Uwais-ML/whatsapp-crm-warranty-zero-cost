import re
from typing import Any


def _slugify_tag_key(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return slug or "tag"


def _row_to_settings(row: tuple[Any, ...] | None) -> dict[str, Any]:
    if not row:
        return {"repeated_min_closed": 2, "high_value_repair_min": 5000.0, "high_value_buy_min": 30000.0}
    return {
        "repeated_min_closed": int(row[0]),
        "high_value_repair_min": float(row[1]),
        "high_value_buy_min": float(row[2]),
    }


def get_crm_settings(conn: Any) -> dict[str, Any]:
    """Return singleton CRM threshold settings, initializing id=1 if missing."""
    with conn.cursor() as cursor:
        cursor.execute("SELECT repeated_min_closed, high_value_repair_min, high_value_buy_min FROM crm_settings WHERE id = 1;")
        row = cursor.fetchone()
    if row is None:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO crm_settings (id, repeated_min_closed, high_value_repair_min, high_value_buy_min) "
                    "VALUES (1, 2, 5000, 30000) ON CONFLICT (id) DO NOTHING;"
                )
                cursor.execute("SELECT repeated_min_closed, high_value_repair_min, high_value_buy_min FROM crm_settings WHERE id = 1;")
                row = cursor.fetchone()
    return _row_to_settings(row)


def update_crm_settings(
    conn: Any,
    repeated_min_closed: int,
    high_value_repair_min: float,
    high_value_buy_min: float,
) -> dict[str, Any]:
    """Persist singleton CRM tag threshold settings."""
    min_closed, repair_min, buy_min = int(repeated_min_closed), float(high_value_repair_min), float(high_value_buy_min)
    if min_closed < 1:
        raise ValueError("repeated_min_closed must be at least 1.")
    if repair_min < 0 or buy_min < 0:
        raise ValueError("High-value thresholds cannot be negative.")

    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO crm_settings (id, repeated_min_closed, high_value_repair_min, high_value_buy_min, updated_at)
                VALUES (1, %s, %s, %s, now())
                ON CONFLICT (id) DO UPDATE SET
                    repeated_min_closed = EXCLUDED.repeated_min_closed,
                    high_value_repair_min = EXCLUDED.high_value_repair_min,
                    high_value_buy_min = EXCLUDED.high_value_buy_min,
                    updated_at = now()
                RETURNING repeated_min_closed, high_value_repair_min, high_value_buy_min;
                """,
                (min_closed, repair_min, buy_min),
            )
            row = cursor.fetchone()
    return _row_to_settings(row)


def compute_effective_tags(
    cursor: Any,
    customer_id: int,
    closed_total: int,
    purchases_total: float,
    repairs_total: float,
    settings: dict[str, Any],
    preloaded_rows: list[tuple[Any, ...]] | None = None,
) -> list[dict[str, Any]]:
    """Compute auto tags (Repeated, High Value) merged with overrides and custom tags."""
    if preloaded_rows is None:
        cursor.execute(
            "SELECT tag_key, label, color, is_suppressed, is_custom FROM crm_tags WHERE customer_id = %s ORDER BY created_at ASC, id ASC;",
            (customer_id,),
        )
        rows = cursor.fetchall()
    else:
        rows = preloaded_rows

    stored = {
        str(k): {"tag_key": str(k), "label": str(lbl), "color": str(clr or "blue"), "is_suppressed": bool(sup), "is_custom": bool(cust)}
        for k, lbl, clr, sup, cust in rows
    }
    auto_specs = (
        ("repeated", "Repeated", "purple", int(closed_total or 0) >= int(settings.get("repeated_min_closed", 2))),
        (
            "high_value",
            "High Value",
            "amber",
            float(repairs_total or 0) > float(settings.get("high_value_repair_min", 5000))
            or float(purchases_total or 0) > float(settings.get("high_value_buy_min", 30000)),
        ),
    )

    tags: list[dict[str, Any]] = []
    handled: set[str] = set()
    for key, default_label, default_color, qualifies in auto_specs:
        handled.add(key)
        override = stored.get(key)
        if override and override["is_suppressed"]:
            continue
        if qualifies or (override and override["is_custom"]):
            tags.append({
                "tag_key": key,
                "label": override["label"] if override else default_label,
                "color": override["color"] if override else default_color,
                "is_auto": qualifies,
                "is_custom": not qualifies,
                "is_overridden": override is not None,
            })

    for tag_key, label, color, is_suppressed, _ in rows:
        key = str(tag_key)
        if key not in handled and not is_suppressed:
            tags.append({"tag_key": key, "label": str(label), "color": str(color or "blue"), "is_auto": False, "is_custom": True, "is_overridden": False})
    return tags


def upsert_customer_tag(
    conn: Any,
    customer_id: int,
    label: str,
    color: str = "blue",
    tag_key: str | None = None,
) -> dict[str, Any]:
    """Create or update a custom tag or an override for an auto-generated tag."""
    clean_label = str(label or "").strip()
    if not clean_label:
        raise ValueError("Tag label cannot be empty.")
    clean_color = str(color or "blue").strip().lower() or "blue"
    clean_key = _slugify_tag_key(tag_key if tag_key else clean_label)
    is_auto_key = clean_key in ("repeated", "high_value")

    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO crm_tags (customer_id, tag_key, label, color, is_suppressed, is_custom, updated_at)
                VALUES (%s, %s, %s, %s, FALSE, %s, now())
                ON CONFLICT (customer_id, tag_key) DO UPDATE SET
                    label = EXCLUDED.label, color = EXCLUDED.color, is_suppressed = FALSE, updated_at = now()
                RETURNING tag_key, label, color, is_custom;
                """,
                (customer_id, clean_key, clean_label, clean_color, not is_auto_key),
            )
            row = cursor.fetchone()
    return {"tag_key": row[0], "label": row[1], "color": row[2], "is_auto": is_auto_key, "is_custom": bool(row[3])}


def delete_or_suppress_tag(conn: Any, customer_id: int, tag_key: str) -> dict[str, Any]:
    """Delete a custom tag or suppress an auto-generated tag for a customer."""
    clean_key = _slugify_tag_key(tag_key)
    auto_defaults = {"repeated": ("Repeated", "purple"), "high_value": ("High Value", "amber")}
    with conn:
        with conn.cursor() as cursor:
            if clean_key in auto_defaults:
                default_label, default_color = auto_defaults[clean_key]
                cursor.execute(
                    """
                    INSERT INTO crm_tags (customer_id, tag_key, label, color, is_suppressed, is_custom, updated_at)
                    VALUES (%s, %s, %s, %s, TRUE, FALSE, now())
                    ON CONFLICT (customer_id, tag_key) DO UPDATE SET is_suppressed = TRUE, updated_at = now();
                    """,
                    (customer_id, clean_key, default_label, default_color),
                )
                return {"tag_key": clean_key, "deleted": True, "suppressed": True}
            cursor.execute("DELETE FROM crm_tags WHERE customer_id = %s AND tag_key = %s RETURNING tag_key;", (customer_id, clean_key))
            deleted = cursor.fetchone() is not None
    return {"tag_key": clean_key, "deleted": deleted, "suppressed": False}
