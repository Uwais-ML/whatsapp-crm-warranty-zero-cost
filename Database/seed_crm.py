import json
import os
from datetime import date
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import load_dotenv

from Database.crm_repository import upsert_crm_customer
from Database.crm_stage_utils import add_months, recompute_customer_stages
from Database.DB_initiate import DBInititate


def load_seed_records(seed_path: Path | None = None) -> list[dict[str, Any]]:
    """Load CRM seed records from an external JSON file."""
    target = seed_path or Path(__file__).with_name("seed_crm_customers.json")
    if not target.exists():
        return []
    data = json.loads(target.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


def seed_crm_from_file(
    conn: psycopg2.extensions.connection,
    seed_path: Path | None = None,
) -> int:
    """Idempotently seed CRM customers, invoices, repairs, visits, and referrals."""
    records = load_seed_records(seed_path)
    if not records:
        return 0

    key_to_id: dict[str, int] = {}
    with conn:
        with conn.cursor() as cursor:
            for item in records:
                cid = upsert_crm_customer(
                    cursor,
                    phone=str(item["phone"]),
                    customer_name=str(item["name"]),
                    source=str(item.get("source") or "manual"),
                    visit_at=item.get("last_visited"),
                )
                key_to_id[str(item["key"])] = cid
                _seed_invoices(cursor, cid, item)
                _seed_repairs(cursor, cid, item)
                _seed_visits(cursor, cid, item)

            for item in records:
                ref_key = item.get("referred_by_key")
                cid = key_to_id.get(str(item["key"]))
                ref_id = key_to_id.get(str(ref_key)) if ref_key else None
                if cid and ref_id:
                    cursor.execute(
                        "UPDATE customers SET referred_by_customer_id = %s WHERE id = %s;",
                        (ref_id, cid),
                    )
                    cursor.execute(
                        """
                        INSERT INTO crm_referrals
                            (referrer_customer_id, referred_customer_id, referred_name, referred_phone)
                        SELECT %s, %s, %s, %s
                        WHERE NOT EXISTS (
                            SELECT 1 FROM crm_referrals
                            WHERE referrer_customer_id = %s AND referred_customer_id = %s
                        );
                        """,
                        (ref_id, cid, item["name"], item["phone"], ref_id, cid),
                    )

            for cid in key_to_id.values():
                recompute_customer_stages(cursor, cid)

    return len(key_to_id)


def _seed_invoices(cursor: Any, cid: int, item: dict[str, Any]) -> None:
    for inv in item.get("invoices") or []:
        months = int(inv.get("warranty_months") or 0)
        inv_date = date.fromisoformat(str(inv["invoice_date"]))
        expiry = add_months(inv_date, months) if months > 0 else None
        cursor.execute(
            """
            INSERT INTO crm_invoices (
                customer_id, invoice_number, invoice_date, deal_type,
                item_name, subtotal, gst_amount, total_amount,
                warranty_months, warranty_expires_at, source
            )
            VALUES (%s, %s, %s, 'sale', %s, %s, 0, %s, %s, %s, %s)
            ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO NOTHING;
            """,
            (
                cid, inv["invoice_number"], inv_date, inv["item_name"],
                inv["amount"], inv["amount"], months, expiry, item.get("source") or "vyapar",
            ),
        )


def _seed_repairs(cursor: Any, cid: int, item: dict[str, Any]) -> None:
    for rep in item.get("repairs") or []:
        cursor.execute(
            """
            INSERT INTO crm_repairs (
                customer_id, device_model, issue, status,
                amount, invoice_number, repaired_at, source
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO NOTHING;
            """,
            (
                cid, rep["device_model"], rep["issue"], rep.get("status") or "completed",
                rep["amount"], rep["invoice_number"], rep["repaired_at"], item.get("source") or "manual",
            ),
        )


def _seed_visits(cursor: Any, cid: int, item: dict[str, Any]) -> None:
    for visit in item.get("visits") or []:
        cursor.execute(
            """
            INSERT INTO crm_visits (customer_id, visited_at, purpose, source)
            SELECT %s, %s, %s, %s
            WHERE NOT EXISTS (
                SELECT 1 FROM crm_visits
                WHERE customer_id = %s AND visited_at = %s AND purpose = %s
            );
            """,
            (
                cid, visit["visited_at"], visit["purpose"], item.get("source") or "manual",
                cid, visit["visited_at"], visit["purpose"],
            ),
        )


if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    db_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not db_url:
        raise SystemExit("DATABASE_URL is not configured.")
    DBInititate(db_url).define_schema()
    connection = psycopg2.connect(db_url)
    try:
        count = seed_crm_from_file(connection)
    finally:
        connection.close()
    print(f"Seeded {count} CRM customer(s) from Database/seed_crm_customers.json.")
