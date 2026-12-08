import argparse
import json
import os
from contextlib import nullcontext
from datetime import date, timedelta
from pathlib import Path
import threading
from typing import Any

import psycopg2
from dotenv import load_dotenv
from psycopg2.extensions import connection as PgConnection

from Backend.templates_service import render_template
from Database.crm_stage_utils import canonical_whatsapp_phone, phone_lookup_variants

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

DEFAULT_WARRANTY_REMINDER_MILESTONES = (10, 7, 4, 1)
_PG_WARRANTY_SCHEMA_LOCK = threading.Lock()
_PG_WARRANTY_SCHEMA_READY = False


def _get_db_url() -> str:
    db_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is not configured.")
    return db_url


def _migrate_legacy_user_warranties(connection: Any) -> None:
    """Migrate any legacy user_warranties rows into CRM customers/invoices and retire the table."""
    if not isinstance(connection, PgConnection):
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.user_warranties');")
        reg = cursor.fetchone()
        if not reg or reg[0] is None:
            return
        cursor.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'user_warranties';
            """
        )
        existing_cols = {row[0] for row in cursor.fetchall()}
        expected_cols = [
            "phone_number",
            "customer_name",
            "device_model",
            "warranty_expires_at",
            "repair_progress_pct",
            "repair_status",
            "pickup_time",
            "last_reminded_milestone",
            "customer_id",
        ]
        select_exprs = ", ".join(
            col if col in existing_cols else f"NULL AS {col}"
            for col in expected_cols
        )
        cursor.execute(f"SELECT {select_exprs} FROM user_warranties;")
        legacy_rows = cursor.fetchall()
        for (
            phone_number,
            customer_name,
            device_model,
            expires_at,
            progress_pct,
            repair_status,
            pickup_time,
            last_milestone,
            customer_id,
        ) in legacy_rows:
            canon = canonical_whatsapp_phone(phone_number) or str(phone_number or "").strip()
            if not canon:
                continue
            cid = customer_id
            if cid is None:
                variants = phone_lookup_variants(phone_number) or [canon]
                cursor.execute(
                    "SELECT id FROM customers WHERE normalized_phone = ANY(%s) ORDER BY id ASC LIMIT 1;",
                    (variants,),
                )
                found = cursor.fetchone()
                if found:
                    cid = int(found[0])
                else:
                    cursor.execute(
                        """
                        INSERT INTO customers (phone, normalized_phone, customer_name, source)
                        VALUES (%s, %s, %s, 'warranty_lab')
                        ON CONFLICT (normalized_phone) DO UPDATE SET
                            customer_name = COALESCE(customers.customer_name, EXCLUDED.customer_name),
                            updated_at = NOW()
                        RETURNING id;
                        """,
                        (canon, canon, customer_name or "Customer"),
                    )
                    cid = int(cursor.fetchone()[0])
            if expires_at is not None:
                cursor.execute(
                    """
                    SELECT id FROM crm_invoices
                    WHERE customer_id = %s AND warranty_expires_at = %s
                    LIMIT 1;
                    """,
                    (cid, expires_at),
                )
                if cursor.fetchone() is None:
                    cursor.execute(
                        """
                        INSERT INTO crm_invoices (
                            customer_id, invoice_number, invoice_date, deal_type,
                            item_name, warranty_months, warranty_expires_at,
                            last_reminded_milestone, source, notes
                        )
                        VALUES (%s, '', CURRENT_DATE, 'sale', %s, 6, %s, %s, 'warranty_lab_migrated', 'Migrated from legacy user_warranties');
                        """,
                        (cid, device_model or "Laptop", expires_at, last_milestone),
                    )
            if int(progress_pct or 0) > 0 or pickup_time:
                cursor.execute(
                    """
                    INSERT INTO crm_repairs (
                        customer_id, device_model, issue, status,
                        repair_progress_pct, pickup_time, repaired_at, source
                    )
                    VALUES (%s, %s, 'Migrated repair', %s, %s, %s, CURRENT_DATE, 'warranty_lab_migrated');
                    """,
                    (
                        cid,
                        device_model or "Laptop",
                        repair_status or "in_progress",
                        int(progress_pct or 0),
                        pickup_time,
                    ),
                )
        cursor.execute("DROP TABLE IF EXISTS user_warranties;")
    connection.commit()


def ensure_warranty_table(connection: Any) -> None:
    """Ensure unified CRM warranty columns, indexes, reminder settings, and logs exist."""
    global _PG_WARRANTY_SCHEMA_READY
    if isinstance(connection, PgConnection):
        if _PG_WARRANTY_SCHEMA_READY:
            return
        with _PG_WARRANTY_SCHEMA_LOCK:
            if _PG_WARRANTY_SCHEMA_READY:
                return
            _ensure_warranty_table_impl(connection)
            _PG_WARRANTY_SCHEMA_READY = True
        return
    _ensure_warranty_table_impl(connection)


def _ensure_warranty_table_impl(connection: Any) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS warranty_reminder_settings (
                id SMALLINT PRIMARY KEY CHECK (id = 1),
                reminder_days INTEGER[] NOT NULL
                    DEFAULT ARRAY[10, 7, 4, 1]::INTEGER[],
                current_simulated_date DATE
            );
            """
        )
        cursor.execute(
            """
            ALTER TABLE warranty_reminder_settings
            ADD COLUMN IF NOT EXISTS current_simulated_date DATE;
            """
        )
        cursor.execute(
            """
            INSERT INTO warranty_reminder_settings (id, reminder_days, current_simulated_date)
            VALUES (1, ARRAY[10, 7, 4, 1]::INTEGER[], CURRENT_DATE)
            ON CONFLICT (id) DO NOTHING;
            """
        )
        if isinstance(connection, PgConnection):
            cursor.execute(
                "ALTER TABLE warranty_reminder_settings ADD COLUMN IF NOT EXISTS occasions JSONB NOT NULL DEFAULT '[]'::jsonb;"
            )
            cursor.execute(
                "ALTER TABLE crm_invoices ADD COLUMN IF NOT EXISTS last_reminded_milestone INTEGER;"
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS crm_invoices_warranty_expires_idx
                ON crm_invoices(warranty_expires_at)
                WHERE warranty_expires_at IS NOT NULL;
                """
            )
            cursor.execute(
                "ALTER TABLE crm_repairs ADD COLUMN IF NOT EXISTS repair_progress_pct INTEGER NOT NULL DEFAULT 0;"
            )
            cursor.execute(
                "ALTER TABLE crm_repairs ADD COLUMN IF NOT EXISTS pickup_time TEXT;"
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS warranty_reminder_logs (
                    id BIGSERIAL PRIMARY KEY,
                    invoice_id BIGINT REFERENCES crm_invoices(id) ON DELETE SET NULL,
                    customer_id BIGINT REFERENCES customers(id) ON DELETE SET NULL,
                    phone_number TEXT NOT NULL,
                    customer_name TEXT NOT NULL DEFAULT 'Customer',
                    device_model TEXT NOT NULL DEFAULT 'Laptop',
                    warranty_expires_at DATE,
                    days_remaining INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    buttons JSONB NOT NULL DEFAULT '[]'::jsonb,
                    delivery_status TEXT NOT NULL DEFAULT 'sent',
                    channel TEXT NOT NULL DEFAULT 'whatsapp',
                    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
    connection.commit()
    _migrate_legacy_user_warranties(connection)


def get_reminder_schedule(connection: Any) -> list[int]:
    """Return configured reminder day milestones sorted descending."""
    ensure_warranty_table(connection)
    with connection.cursor() as cursor:
        cursor.execute("SELECT reminder_days FROM warranty_reminder_settings WHERE id = 1;")
        row = cursor.fetchone()
    days = list(row[0]) if row and row[0] else list(DEFAULT_WARRANTY_REMINDER_MILESTONES)
    return sorted({int(d) for d in days if int(d) >= 1}, reverse=True)


def default_occasions_from_schedule(schedule: list[int]) -> list[dict[str, Any]]:
    """Build default expiry-based occasions from reminder_days plus day-0 expiry."""
    occasions = [
        {
            "id": f"occ_{day}d",
            "name": f"{day} Day{'s' if day != 1 else ''} Before Expiry",
            "days_offset": int(day),
            "message_template": "",
            "enabled": True,
        }
        for day in sorted({int(d) for d in schedule if int(d) >= 1}, reverse=True)
    ]
    occasions.append(
        {
            "id": "occ_0d",
            "name": "On Expiry Day",
            "days_offset": 0,
            "message_template": "",
            "enabled": True,
        }
    )
    return occasions


def _normalize_occasions_list(raw: Any, fallback_schedule: list[int]) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        return default_occasions_from_schedule(fallback_schedule)
    normalized: list[dict[str, Any]] = []
    seen_offsets: set[int] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        try:
            offset = int(item.get("days_offset"))
        except (TypeError, ValueError):
            continue
        if offset < -365 or offset > 365 or offset in seen_offsets:
            continue
        seen_offsets.add(offset)
        name = str(item.get("name") or "").strip() or (
            "On Expiry Day" if offset == 0 else (f"{offset} Days Before Expiry" if offset > 0 else f"{abs(offset)} Days After Expiry")
        )
        msg = str(item.get("message_template") or "").strip()
        normalized.append(
            {
                "id": str(item.get("id") or f"occ_{offset}d_{idx}"),
                "name": name,
                "days_offset": offset,
                "message_template": msg,
                "enabled": bool(item.get("enabled", True)),
            }
        )
    if not normalized:
        return default_occasions_from_schedule(fallback_schedule)
    return sorted(normalized, key=lambda item: item["days_offset"], reverse=True)


def get_reminder_occasions(connection: Any) -> list[dict[str, Any]]:
    """Return configured expiry-based occasions (sorted descending by days_offset)."""
    schedule = get_reminder_schedule(connection)
    if not isinstance(connection, PgConnection):
        return default_occasions_from_schedule(schedule)
    with connection.cursor() as cursor:
        cursor.execute("SELECT occasions FROM warranty_reminder_settings WHERE id = 1;")
        row = cursor.fetchone()
    raw = row[0] if row else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    return _normalize_occasions_list(raw, schedule)


def save_reminder_occasions(connection: Any, occasions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Persist custom expiry-based occasions and sync positive offsets to reminder_days."""
    ensure_warranty_table(connection)
    normalized = _normalize_occasions_list(occasions, list(DEFAULT_WARRANTY_REMINDER_MILESTONES))
    positive_days = sorted({item["days_offset"] for item in normalized if item["enabled"] and item["days_offset"] >= 1}, reverse=True)
    if not positive_days:
        positive_days = list(DEFAULT_WARRANTY_REMINDER_MILESTONES)
    with connection:
        with connection.cursor() as cursor:
            if isinstance(connection, PgConnection):
                cursor.execute(
                    """
                    INSERT INTO warranty_reminder_settings (id, reminder_days, occasions)
                    VALUES (1, %s, %s::jsonb)
                    ON CONFLICT (id)
                    DO UPDATE SET reminder_days = EXCLUDED.reminder_days,
                                  occasions = EXCLUDED.occasions;
                    """,
                    (positive_days, json.dumps(normalized)),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO warranty_reminder_settings (id, reminder_days)
                    VALUES (1, %s)
                    ON CONFLICT (id)
                    DO UPDATE SET reminder_days = EXCLUDED.reminder_days;
                    """,
                    (positive_days,),
                )
    return normalized


def get_simulated_date(connection: Any) -> date:
    """Return the persisted system simulated date, defaulting to today."""
    ensure_warranty_table(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_simulated_date FROM warranty_reminder_settings WHERE id = 1;"
        )
        row = cursor.fetchone()
    return row[0] if row and row[0] is not None else date.today()


def set_simulated_date(connection: Any, sim_date: date) -> None:
    """Persist the system simulated date."""
    ensure_warranty_table(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE warranty_reminder_settings
            SET current_simulated_date = %s
            WHERE id = 1;
            """,
            (sim_date,),
        )
    connection.commit()


def _next_milestone(days_remaining: int, schedule: list[int]) -> int | None:
    if days_remaining == 0:
        return 0
    if days_remaining < 0:
        return None
    candidates = [d for d in schedule if d <= days_remaining]
    return max(candidates) if candidates else None


def fetch_warranty_for_dashboard(
    conn: Any | None = None,
    *,
    target_date: date | None = None,
    reminder_days: list[int] | tuple[int, ...] | None = None,
    db_url: str | None = None,
) -> dict[str, Any]:
    """Fetch all CRM purchase invoices within the active expiry/occasion window."""
    own_conn = conn is None
    cm = psycopg2.connect(db_url or _get_db_url()) if own_conn else nullcontext(conn)
    with cm as connection:
        ensure_warranty_table(connection)
        active_date = target_date or date.today()
        schedule = (
            sorted({int(d) for d in reminder_days if int(d) >= 1}, reverse=True)
            if reminder_days is not None
            else get_reminder_schedule(connection)
        )
        occasions = (
            default_occasions_from_schedule(schedule)
            if reminder_days is not None
            else get_reminder_occasions(connection)
        )
        enabled_occasions = {
            int(occ["days_offset"]): occ
            for occ in occasions
            if occ.get("enabled", True)
        }
        all_offsets = set(schedule) | {0} | set(enabled_occasions.keys())
        min_offset = min(all_offsets, default=0)
        max_offset = max(all_offsets, default=10)
        window_days = max(max_offset, 10 if not schedule else max(schedule))
        window_start = active_date + timedelta(days=min(0, min_offset))
        window_end = active_date + timedelta(days=max(0, max_offset))

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT i.id, i.customer_id, c.phone, c.normalized_phone, c.customer_name,
                       i.invoice_number, i.item_name, i.warranty_expires_at, i.last_reminded_milestone
                FROM crm_invoices AS i
                JOIN customers AS c ON c.id = i.customer_id
                WHERE i.warranty_expires_at IS NOT NULL
                  AND i.warranty_expires_at BETWEEN %s AND %s
                ORDER BY i.warranty_expires_at ASC, c.customer_name ASC, i.id ASC;
                """,
                (window_start, window_end),
            )
            rows = cursor.fetchall()
    if own_conn and hasattr(connection, "close"):
        connection.close()

    milestones = all_offsets
    records: list[dict[str, Any]] = []
    for (
        invoice_id,
        customer_id,
        phone,
        normalized_phone,
        customer_name,
        invoice_number,
        item_name,
        expires_at,
        last_milestone,
    ) in rows:
        days_remaining = (expires_at - active_date).days
        canon_phone = canonical_whatsapp_phone(phone or normalized_phone) or str(normalized_phone or phone or "")
        matched_occasion = enabled_occasions.get(days_remaining)
        is_milestone = days_remaining in milestones
        already_sent = last_milestone == days_remaining
        due_to_send = is_milestone and not already_sent
        status_label = "sent" if already_sent else ("due_today" if is_milestone else "upcoming")
        records.append(
            {
                "invoice_id": int(invoice_id) if invoice_id is not None else None,
                "customer_id": int(customer_id) if customer_id is not None else None,
                "invoice_number": str(invoice_number or ""),
                "phone_number": canon_phone,
                "customer_name": str(customer_name or "Customer"),
                "device_model": str(item_name or "Laptop"),
                "warranty_expires_at": expires_at.isoformat(),
                "warranty_expires_display": expires_at.strftime("%d/%m/%Y"),
                "days_remaining": days_remaining,
                "last_reminded_milestone": last_milestone,
                "next_milestone": _next_milestone(days_remaining, schedule),
                "is_milestone": is_milestone,
                "already_sent": already_sent,
                "due_to_send": due_to_send,
                "status": status_label,
                "occasion_id": matched_occasion.get("id") if matched_occasion else None,
                "occasion_name": matched_occasion.get("name") if matched_occasion else None,
                "occasion_message": matched_occasion.get("message_template") if matched_occasion else None,
            }
        )

    return {
        "target_date": active_date.isoformat(),
        "window_days": window_days,
        "reminder_days": schedule,
        "occasions": occasions,
        "total_near_expiry": len(records),
        "due_count": sum(1 for item in records if item["due_to_send"]),
        "records": records,
    }


def list_all_warranty_invoices(
    conn: Any,
    *,
    active_date: date | None = None,
) -> list[dict[str, Any]]:
    """Return all CRM invoices with a warranty expiry date for the Warranty Lab overview."""
    ensure_warranty_table(conn)
    ref_date = active_date or get_simulated_date(conn)
    schedule = get_reminder_schedule(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT i.id, i.customer_id, c.phone, c.normalized_phone, c.customer_name,
                   i.invoice_number, i.invoice_date, i.item_name, i.warranty_months,
                   i.warranty_expires_at, i.last_reminded_milestone
            FROM crm_invoices AS i
            JOIN customers AS c ON c.id = i.customer_id
            WHERE i.warranty_expires_at IS NOT NULL
            ORDER BY i.warranty_expires_at ASC, c.customer_name ASC, i.id ASC;
            """
        )
        rows = cursor.fetchall()

    items: list[dict[str, Any]] = []
    for (
        invoice_id,
        customer_id,
        phone,
        normalized_phone,
        customer_name,
        invoice_number,
        invoice_date,
        item_name,
        warranty_months,
        expires_at,
        last_milestone,
    ) in rows:
        days_remaining = (expires_at - ref_date).days
        canon_phone = canonical_whatsapp_phone(phone or normalized_phone) or str(normalized_phone or phone or "")
        items.append(
            {
                "invoice_id": int(invoice_id) if invoice_id is not None else None,
                "customer_id": int(customer_id) if customer_id is not None else None,
                "invoice_number": str(invoice_number or ""),
                "invoice_date": invoice_date.isoformat() if invoice_date else None,
                "phone_number": canon_phone,
                "customer_name": str(customer_name or "Customer"),
                "device_model": str(item_name or "Laptop"),
                "warranty_months": int(warranty_months or 0),
                "warranty_expires_at": expires_at.isoformat(),
                "days_remaining": days_remaining,
                "last_reminded_milestone": last_milestone,
                "next_milestone": _next_milestone(days_remaining, schedule),
                "already_sent": last_milestone == days_remaining,
            }
        )
    return items


def log_warranty_reminder_delivery(
    conn: Any,
    *,
    invoice_id: int | None,
    customer_id: int | None,
    phone_number: str,
    customer_name: str,
    device_model: str,
    warranty_expires_at: date | str | None,
    days_remaining: int,
    message: str,
    buttons: list[dict[str, str]] | None,
    delivery_status: str,
    channel: str,
) -> None:
    """Record a delivered (or dry-run/failed) warranty reminder message for the owner log."""
    ensure_warranty_table(conn)
    exp_val = (
        warranty_expires_at
        if isinstance(warranty_expires_at, date)
        else (date.fromisoformat(str(warranty_expires_at)[:10]) if warranty_expires_at else None)
    )
    with conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO warranty_reminder_logs (
                    invoice_id, customer_id, phone_number, customer_name, device_model,
                    warranty_expires_at, days_remaining, message, buttons, delivery_status, channel
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s);
                """,
                (
                    invoice_id,
                    customer_id,
                    phone_number,
                    customer_name,
                    device_model,
                    exp_val,
                    days_remaining,
                    message,
                    json.dumps(list(buttons or []), ensure_ascii=False),
                    delivery_status,
                    channel,
                ),
            )


def list_warranty_reminder_logs(conn: Any, limit: int = 50) -> list[dict[str, Any]]:
    """Return recent warranty reminder messages sent or queued by the system."""
    ensure_warranty_table(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, invoice_id, customer_id, phone_number, customer_name, device_model,
                   warranty_expires_at, days_remaining, message, buttons, delivery_status, channel, sent_at
            FROM warranty_reminder_logs
            ORDER BY sent_at DESC, id DESC
            LIMIT %s;
            """,
            (limit,),
        )
        rows = cursor.fetchall()
    logs: list[dict[str, Any]] = []
    for r in rows:
        btns = r[9]
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except json.JSONDecodeError:
                btns = []
        logs.append(
            {
                "id": r[0],
                "invoice_id": r[1],
                "customer_id": r[2],
                "phone_number": r[3],
                "customer_name": r[4],
                "device_model": r[5],
                "warranty_expires_at": r[6].isoformat() if r[6] else None,
                "days_remaining": r[7],
                "message": r[8],
                "buttons": list(btns) if isinstance(btns, list) else [],
                "delivery_status": r[10],
                "channel": r[11],
                "sent_at": r[12].isoformat() if r[12] else None,
            }
        )
    return logs


def check_user_profile(phone_number: str, db_url: str | None = None) -> dict[str, Any] | None:
    """Check if a customer warranty/repair profile exists in CRM; returns the dict or None."""
    variants = phone_lookup_variants(phone_number)
    if not variants:
        return None
    url = db_url or _get_db_url()
    with psycopg2.connect(url) as conn:
        ensure_warranty_table(conn)
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.id, c.phone, c.normalized_phone, c.customer_name,
                       inv.item_name, inv.warranty_expires_at, inv.last_reminded_milestone,
                       rep.device_model, rep.repair_progress_pct, rep.status, rep.pickup_time
                FROM customers AS c
                LEFT JOIN LATERAL (
                    SELECT item_name, warranty_expires_at, last_reminded_milestone
                    FROM crm_invoices
                    WHERE customer_id = c.id AND warranty_expires_at IS NOT NULL
                    ORDER BY warranty_expires_at DESC, id DESC
                    LIMIT 1
                ) inv ON TRUE
                LEFT JOIN LATERAL (
                    SELECT device_model, repair_progress_pct, status, pickup_time
                    FROM crm_repairs
                    WHERE customer_id = c.id
                    ORDER BY repaired_at DESC, id DESC
                    LIMIT 1
                ) rep ON TRUE
                WHERE c.normalized_phone = ANY(%s) OR c.phone = ANY(%s)
                ORDER BY c.id ASC
                LIMIT 1;
                """,
                (variants, variants),
            )
            row = cursor.fetchone()
    if not row:
        return None
    return {
        "customer_id": int(row[0]),
        "phone_number": canonical_whatsapp_phone(row[1] or row[2]) or row[1],
        "customer_name": row[3] or "Customer",
        "device_model": row[4] or row[7] or "Laptop",
        "warranty_expires_at": row[5].isoformat() if row[5] else None,
        "last_reminded_milestone": row[6],
        "repair_progress_pct": int(row[8] or 0),
        "repair_status": row[9] or "pending",
        "pickup_time": row[10],
    }


def get_due_warranty_reminders(
    milestones: tuple[int, ...] | None = None,
    db_url: str | None = None,
    *,
    target_date: date | None = None,
    conn: Any | None = None,
) -> list[dict[str, Any]]:
    """Return CRM invoices due for a warranty reminder at one of the configured milestones."""
    dashboard = fetch_warranty_for_dashboard(
        conn=conn,
        target_date=target_date,
        reminder_days=list(milestones) if milestones is not None else None,
        db_url=db_url,
    )
    return [item for item in dashboard["records"] if item["due_to_send"]]


def mark_reminder_sent(
    phone_number: str,
    days_remaining: int,
    db_url: str | None = None,
    *,
    invoice_id: int | None = None,
    conn: Any | None = None,
) -> None:
    """Persist last_reminded_milestone on the CRM invoice (or customer's active warranty invoice)."""
    own_conn = conn is None
    cm = psycopg2.connect(db_url or _get_db_url()) if own_conn else nullcontext(conn)
    with cm as connection:
        with connection.cursor() as cursor:
            if invoice_id is not None:
                cursor.execute(
                    """
                    UPDATE crm_invoices
                    SET last_reminded_milestone = %s
                    WHERE id = %s;
                    """,
                    (days_remaining, invoice_id),
                )
            else:
                variants = phone_lookup_variants(phone_number) or [phone_number]
                cursor.execute(
                    """
                    UPDATE crm_invoices AS i
                    SET last_reminded_milestone = %s
                    FROM customers AS c
                    WHERE i.customer_id = c.id
                      AND (c.normalized_phone = ANY(%s) OR c.phone = ANY(%s))
                      AND i.warranty_expires_at IS NOT NULL;
                    """,
                    (days_remaining, variants, variants),
                )
    if own_conn and hasattr(connection, "close"):
        connection.close()


def update_repair_status(
    phone_number: str,
    progress_pct: int,
    pickup_time: str | None = None,
    customer_name: str = "Customer",
    device_model: str = "Laptop",
    db_url: str | None = None,
) -> dict[str, Any]:
    """Upsert CRM customer & repair progress and return the updated record + notification text."""
    url = db_url or _get_db_url()
    status = "completed" if progress_pct >= 100 else "in_progress"
    canon = canonical_whatsapp_phone(phone_number) or str(phone_number).strip()
    variants = phone_lookup_variants(phone_number) or [canon]

    with psycopg2.connect(url) as conn:
        ensure_warranty_table(conn)
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, customer_name FROM customers
                WHERE normalized_phone = ANY(%s) OR phone = ANY(%s)
                ORDER BY id ASC LIMIT 1;
                """,
                (variants, variants),
            )
            cust = cursor.fetchone()
            if cust:
                cid = int(cust[0])
                resolved_name = cust[1] or customer_name
            else:
                cursor.execute(
                    """
                    INSERT INTO customers (phone, normalized_phone, customer_name, source)
                    VALUES (%s, %s, %s, 'repair')
                    ON CONFLICT (normalized_phone) DO UPDATE SET
                        customer_name = COALESCE(customers.customer_name, EXCLUDED.customer_name),
                        updated_at = NOW()
                    RETURNING id, customer_name;
                    """,
                    (canon, canon, customer_name),
                )
                cust_row = cursor.fetchone()
                cid = int(cust_row[0])
                resolved_name = cust_row[1] or customer_name

            cursor.execute(
                """
                SELECT id FROM crm_repairs
                WHERE customer_id = %s
                ORDER BY repaired_at DESC, id DESC
                LIMIT 1;
                """,
                (cid,),
            )
            existing_repair = cursor.fetchone()
            if existing_repair:
                cursor.execute(
                    """
                    UPDATE crm_repairs
                    SET device_model = %s,
                        status = %s,
                        repair_progress_pct = %s,
                        pickup_time = COALESCE(%s, pickup_time),
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING device_model, repair_progress_pct, status, pickup_time;
                    """,
                    (device_model, status, progress_pct, pickup_time, int(existing_repair[0])),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO crm_repairs (
                        customer_id, device_model, issue, status,
                        repair_progress_pct, pickup_time, repaired_at, source
                    )
                    VALUES (%s, %s, 'Repair status update', %s, %s, %s, CURRENT_DATE, 'manual')
                    RETURNING device_model, repair_progress_pct, status, pickup_time;
                    """,
                    (cid, device_model, status, progress_pct, pickup_time),
                )
            row = cursor.fetchone()
        conn.commit()

    device, pct, final_status, pickup = row
    if pct >= 100:
        message, _ = render_template(
            "repair_status_completed",
            {
                "customer_name": resolved_name,
                "device_model": device,
                "pickup_time": pickup or "our regular business hours",
            },
        )
    else:
        message, _ = render_template(
            "repair_status_progress",
            {
                "customer_name": resolved_name,
                "device_model": device,
                "progress_pct": pct,
            },
        )

    return {
        "phone_number": phone_number,
        "customer_name": resolved_name,
        "device_model": device,
        "repair_progress_pct": pct,
        "repair_status": final_status,
        "pickup_time": pickup,
        "notification_message": message,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check a user's CRM warranty/repair profile.")
    parser.add_argument("--phone", required=True, help="Customer phone number")
    args = parser.parse_args()

    profile = check_user_profile(args.phone)
    if profile:
        print("Profile found:", profile)
    else:
        print(f"No profile found for {args.phone}.")
