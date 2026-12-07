import argparse
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

DEFAULT_WARRANTY_REMINDER_MILESTONES = (10, 7, 4, 1)


def _get_db_url() -> str:
    db_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is not configured.")
    return db_url


def ensure_warranty_table(connection: psycopg2.extensions.connection) -> None:
    """Create the user_warranties table if it does not already exist."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS user_warranties (
                id SERIAL PRIMARY KEY,
                phone_number TEXT UNIQUE NOT NULL,
                customer_name TEXT NOT NULL DEFAULT 'Customer',
                device_model TEXT NOT NULL DEFAULT 'Laptop',
                warranty_expires_at DATE,
                repair_progress_pct INTEGER NOT NULL DEFAULT 0 CHECK (repair_progress_pct BETWEEN 0 AND 100),
                repair_status TEXT NOT NULL DEFAULT 'pending',
                pickup_time TEXT,
                last_reminded_milestone INTEGER,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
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
    connection.commit()


def get_simulated_date(connection: psycopg2.extensions.connection) -> date:
    """Return the persisted system simulated date, defaulting to today."""
    ensure_warranty_table(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_simulated_date FROM warranty_reminder_settings WHERE id = 1;"
        )
        row = cursor.fetchone()
    return row[0] if row and row[0] is not None else date.today()


def set_simulated_date(connection: psycopg2.extensions.connection, sim_date: date) -> None:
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


def check_user_profile(phone_number: str, db_url: str | None = None) -> dict[str, Any] | None:
    """Check if a user profile exists in user_warranties; returns the row dict or None."""
    url = db_url or _get_db_url()
    with psycopg2.connect(url) as conn:
        ensure_warranty_table(conn)
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT phone_number, customer_name, device_model, warranty_expires_at,
                       repair_progress_pct, repair_status, pickup_time, last_reminded_milestone
                FROM user_warranties
                WHERE phone_number = %s;
                """,
                (phone_number,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return {
                "phone_number": row[0],
                "customer_name": row[1],
                "device_model": row[2],
                "warranty_expires_at": row[3].isoformat() if row[3] else None,
                "repair_progress_pct": row[4],
                "repair_status": row[5],
                "pickup_time": row[6],
                "last_reminded_milestone": row[7],
            }


def get_due_warranty_reminders(
    milestones: tuple[int, ...] | None = None, db_url: str | None = None
) -> list[dict[str, Any]]:
    """Return customers due for a reminder at one of the requested milestones."""
    url = db_url or _get_db_url()
    today = date.today()
    due_users: list[dict[str, Any]] = []

    with psycopg2.connect(url) as conn:
        ensure_warranty_table(conn)
        with conn.cursor() as cursor:
            if milestones is None:
                cursor.execute(
                    """
                    SELECT reminder_days
                    FROM warranty_reminder_settings
                    WHERE id = 1;
                    """
                )
                settings = cursor.fetchone()
                milestones = (
                    tuple(settings[0])
                    if settings
                    else DEFAULT_WARRANTY_REMINDER_MILESTONES
                )
            for days in milestones:
                target_date = today + timedelta(days=days)
                cursor.execute(
                    """
                    SELECT phone_number, customer_name, device_model, warranty_expires_at
                    FROM user_warranties
                    WHERE warranty_expires_at = %s
                      AND (last_reminded_milestone IS NULL OR last_reminded_milestone != %s);
                    """,
                    (target_date, days),
                )
                for row in cursor.fetchall():
                    due_users.append(
                        {
                            "phone_number": row[0],
                            "customer_name": row[1],
                            "device_model": row[2],
                            "warranty_expires_at": row[3].isoformat(),
                            "days_remaining": days,
                        }
                    )
    return due_users


def mark_reminder_sent(phone_number: str, days_remaining: int, db_url: str | None = None) -> None:
    url = db_url or _get_db_url()
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE user_warranties
                SET last_reminded_milestone = %s, updated_at = NOW()
                WHERE phone_number = %s;
                """,
                (days_remaining, phone_number),
            )
        conn.commit()


def update_repair_status(
    phone_number: str,
    progress_pct: int,
    pickup_time: str | None = None,
    customer_name: str = "Customer",
    device_model: str = "Laptop",
    db_url: str | None = None,
) -> dict[str, Any]:
    """Upsert repair progress for a phone number and return the updated record + notification text."""
    url = db_url or _get_db_url()
    status = "completed" if progress_pct >= 100 else "in_progress"

    with psycopg2.connect(url) as conn:
        ensure_warranty_table(conn)
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO user_warranties (phone_number, customer_name, device_model, repair_progress_pct, repair_status, pickup_time)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (phone_number) DO UPDATE
                SET repair_progress_pct = EXCLUDED.repair_progress_pct,
                    repair_status = EXCLUDED.repair_status,
                    pickup_time = COALESCE(EXCLUDED.pickup_time, user_warranties.pickup_time),
                    updated_at = NOW()
                RETURNING customer_name, device_model, repair_progress_pct, repair_status, pickup_time;
                """,
                (phone_number, customer_name, device_model, progress_pct, status, pickup_time),
            )
            row = cursor.fetchone()
        conn.commit()

    name, device, pct, final_status, pickup = row
    if pct >= 100:
        when = pickup or "our regular business hours"
        message = (
            f"Hey {name}, your {device} repair is complete (100%)! "
            f"Please come and pick it up at {when}."
        )
    else:
        message = f"Update for {name}: your {device} repair is currently {pct}% complete."

    return {
        "phone_number": phone_number,
        "customer_name": name,
        "device_model": device,
        "repair_progress_pct": pct,
        "repair_status": final_status,
        "pickup_time": pickup,
        "notification_message": message,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check a user's warranty/repair profile.")
    parser.add_argument("--phone", required=True, help="Customer phone number")
    args = parser.parse_args()

    profile = check_user_profile(args.phone)
    if profile:
        print("Profile found:", profile)
    else:
        print(f"No profile found for {args.phone} (user_warranties table verified).")
