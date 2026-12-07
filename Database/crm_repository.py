import re
from datetime import date, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from Database.crm_stage_utils import canonical_whatsapp_phone, phone_lookup_variants, recompute_customer_stages
from Database.crm_tags_service import compute_effective_tags, get_crm_settings


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    return val.isoformat() if isinstance(val, (date, datetime)) else str(val)


def upsert_crm_customer(
    cursor: Any,
    phone: str,
    customer_name: str | None,
    source: str,
    visit_at: datetime | None = None,
) -> int:
    """Find or create a customer by phone variants and return customer_id."""
    clean_phone = str(phone or "").strip()
    variants = phone_lookup_variants(clean_phone)
    canon = canonical_whatsapp_phone(clean_phone)
    if not canon:
        raise ValueError("Phone number must contain digits.")
    clean_name = str(customer_name or "").strip() or None
    clean_source = str(source or "manual").strip() or "manual"

    cursor.execute("SELECT id FROM customers WHERE normalized_phone = ANY(%s) ORDER BY id ASC LIMIT 1;", (variants or [canon],))
    existing = cursor.fetchone()
    if existing:
        cid = int(existing[0])
        cursor.execute(
            "UPDATE customers SET customer_name = COALESCE(%s, customer_name), "
            "last_visited_at = COALESCE(GREATEST(last_visited_at, %s), last_visited_at, %s), updated_at = now() WHERE id = %s;",
            (clean_name, visit_at, visit_at, cid),
        )
        return cid

    cursor.execute(
        """
        INSERT INTO customers (phone, normalized_phone, customer_name, source, last_visited_at)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (normalized_phone) DO UPDATE SET
            customer_name = COALESCE(EXCLUDED.customer_name, customers.customer_name),
            last_visited_at = COALESCE(GREATEST(customers.last_visited_at, EXCLUDED.last_visited_at), customers.last_visited_at, EXCLUDED.last_visited_at),
            updated_at = now()
        RETURNING id;
        """,
        (clean_phone or canon, canon, clean_name, clean_source, visit_at),
    )
    return int(cursor.fetchone()[0])


def _fetch_customer_summaries(cursor: Any, settings: dict[str, Any], customer_id: int | None = None) -> list[dict[str, Any]]:
    where_sql = "WHERE c.id = %s" if customer_id is not None else ""
    cursor.execute(
        f"""
        SELECT c.id, c.customer_name, c.phone, c.normalized_phone, c.source,
               c.sales_stage, c.repair_stage, c.bot_auto_reply, c.last_visited_at,
               c.created_at, c.updated_at, ref.id, ref.customer_name, ref.phone,
               COALESCE(inv.purchases_total, 0), COALESCE(inv.closed_sales, 0), inv.last_inv, inv.latest_item, inv.latest_wty,
               COALESCE(rep.repairs_total, 0), COALESCE(rep.repairs_count, 0), COALESCE(rep.completed_repairs, 0),
               COALESCE(rep.in_progress_repairs, 0), rep.last_rep, rep.latest_dev, rep.latest_wty,
               COALESCE(vis.visits_count, 0), vis.last_vis, COALESCE(rf.referrals_count, 0),
               uw.phone_number, uw.device_model, uw.warranty_expires_at
        FROM customers c
        LEFT JOIN customers ref ON ref.id = c.referred_by_customer_id
        LEFT JOIN LATERAL (
            SELECT SUM(total_amount) FILTER (WHERE deal_type = 'sale') AS purchases_total,
                   COUNT(*) FILTER (WHERE deal_type = 'sale') AS closed_sales, MAX(invoice_date) AS last_inv,
                   (ARRAY_AGG(item_name ORDER BY invoice_date DESC, id DESC) FILTER (WHERE deal_type = 'sale'))[1] AS latest_item,
                   (ARRAY_AGG(warranty_expires_at ORDER BY invoice_date DESC, id DESC) FILTER (WHERE warranty_expires_at IS NOT NULL))[1] AS latest_wty
            FROM crm_invoices WHERE customer_id = c.id
        ) inv ON TRUE
        LEFT JOIN LATERAL (
            SELECT SUM(amount) FILTER (WHERE status <> 'cancelled') AS repairs_total, COUNT(*) AS repairs_count,
                   COUNT(*) FILTER (WHERE status = 'completed') AS completed_repairs,
                   COUNT(*) FILTER (WHERE status IN ('pending', 'in_progress')) AS in_progress_repairs,
                   MAX(repaired_at) AS last_rep, (ARRAY_AGG(device_model ORDER BY repaired_at DESC, id DESC))[1] AS latest_dev,
                   (ARRAY_AGG(warranty_expires_at ORDER BY repaired_at DESC, id DESC) FILTER (WHERE warranty_expires_at IS NOT NULL))[1] AS latest_wty
            FROM crm_repairs WHERE customer_id = c.id
        ) rep ON TRUE
        LEFT JOIN LATERAL (SELECT COUNT(*) AS visits_count, MAX(visited_at) AS last_vis FROM crm_visits WHERE customer_id = c.id) vis ON TRUE
        LEFT JOIN LATERAL (SELECT COUNT(*) AS referrals_count FROM crm_referrals WHERE referrer_customer_id = c.id) rf ON TRUE
        LEFT JOIN LATERAL (
            SELECT phone_number, device_model, warranty_expires_at FROM user_warranties
            WHERE customer_id = c.id OR phone_number IN (
                c.normalized_phone, c.phone,
                CASE WHEN length(c.normalized_phone)=10 THEN '91'||c.normalized_phone
                     WHEN length(c.normalized_phone)=12 AND left(c.normalized_phone,2)='91' THEN substring(c.normalized_phone from 3)
                     ELSE c.normalized_phone END
            ) ORDER BY updated_at DESC LIMIT 1
        ) uw ON TRUE
        {where_sql}
        ORDER BY c.updated_at DESC, c.id DESC;
        """,
        (customer_id,) if customer_id is not None else (),
    )
    rows = cursor.fetchall()
    tags_by_cid: dict[int, list[tuple[Any, ...]]] = {}
    if rows:
        cursor.execute(
            "SELECT customer_id, tag_key, label, color, is_suppressed, is_custom FROM crm_tags WHERE customer_id = ANY(%s) ORDER BY created_at ASC, id ASC;",
            ([int(r[0]) for r in rows],),
        )
        for cid, tkey, lbl, clr, sup, cust in cursor.fetchall():
            tags_by_cid.setdefault(int(cid), []).append((tkey, lbl, clr, sup, cust))

    items: list[dict[str, Any]] = []
    for r in rows:
        cid, canon = int(r[0]), canonical_whatsapp_phone(r[2] or r[3])
        chat_phone = canonical_whatsapp_phone(r[29]) or canon
        closed_sales, completed_repairs = int(r[15]), int(r[21])
        purchases_total, repairs_total = float(r[14]), float(r[19])
        last_vis = max((d for d in (r[8], r[27]) if d is not None), default=None) or max((d for d in (r[16], r[23]) if d is not None), default=None)
        items.append({
            "id": cid, "customer_name": r[1], "phone": r[2], "canonical_phone": canon,
            "conversation_id": str(uuid5(NAMESPACE_URL, f"whatsapp:{chat_phone}")) if chat_phone else None,
            "source": r[4], "sales_stage": r[5], "repair_stage": r[6], "bot_auto_reply": bool(r[7]),
            "purchases_total": purchases_total, "repairs_total": repairs_total, "closed_sales": closed_sales,
            "closed_repairs": completed_repairs, "repairs_count": int(r[20]), "completed_repairs": completed_repairs,
            "in_progress_repairs": int(r[22]), "visits_count": int(r[26]), "referrals_count": int(r[28]),
            "referred_by": {"id": int(r[11]), "customer_name": r[12], "phone": r[13]} if r[11] else None,
            "last_visited": _iso(last_vis), "device_model": r[30] or r[17] or r[24],
            "warranty_expires_at": _iso(r[31] or r[18] or r[25]),
            "tags": compute_effective_tags(cursor, cid, closed_sales + completed_repairs, purchases_total, repairs_total, settings, preloaded_rows=tags_by_cid.get(cid, [])),
            "created_at": _iso(r[9]), "updated_at": _iso(r[10]),
        })
    return items


def list_crm_directory(conn: Any) -> dict[str, Any]:
    """Return CRM settings and the full customer directory with metrics, stages, and tags."""
    settings = get_crm_settings(conn)
    with conn.cursor() as cursor:
        customers = _fetch_customer_summaries(cursor, settings)
    return {"settings": settings, "customers": customers}


def get_crm_customer_profile(conn: Any, customer_id: int) -> dict[str, Any] | None:
    """Return a single CRM customer profile including invoices, repairs, visits, referrals, and leads."""
    settings = get_crm_settings(conn)
    with conn.cursor() as cursor:
        matches = _fetch_customer_summaries(cursor, settings, customer_id=customer_id)
        if not matches:
            return None
        profile = matches[0]
        cursor.execute("SELECT id, invoice_number, invoice_date, deal_type, item_name, subtotal, gst_amount, total_amount, warranty_months, warranty_expires_at, source, notes, created_at FROM crm_invoices WHERE customer_id = %s ORDER BY invoice_date DESC, id DESC;", (customer_id,))
        profile["invoices"] = [{"id": r[0], "invoice_number": r[1], "invoice_date": _iso(r[2]), "deal_type": r[3], "item_name": r[4], "subtotal": float(r[5]), "gst_amount": float(r[6]), "total_amount": float(r[7]), "warranty_months": int(r[8]), "warranty_expires_at": _iso(r[9]), "source": r[10], "notes": r[11], "created_at": _iso(r[12])} for r in cursor.fetchall()]
        cursor.execute("SELECT id, device_model, issue, status, amount, invoice_number, repaired_at, warranty_months, warranty_expires_at, source, notes, created_at FROM crm_repairs WHERE customer_id = %s ORDER BY repaired_at DESC, id DESC;", (customer_id,))
        profile["repairs"] = [{"id": r[0], "device_model": r[1], "issue": r[2], "status": r[3], "amount": float(r[4]), "invoice_number": r[5], "repaired_at": _iso(r[6]), "warranty_months": int(r[7]), "warranty_expires_at": _iso(r[8]), "source": r[9], "notes": r[10], "created_at": _iso(r[11])} for r in cursor.fetchall()]
        cursor.execute("SELECT id, visited_at, purpose, source, notes, created_at FROM crm_visits WHERE customer_id = %s ORDER BY visited_at DESC, id DESC;", (customer_id,))
        profile["visits"] = [{"id": r[0], "visited_at": _iso(r[1]), "purpose": r[2], "source": r[3], "notes": r[4], "created_at": _iso(r[5])} for r in cursor.fetchall()]
        cursor.execute("SELECT rf.id, rf.referred_customer_id, COALESCE(c.customer_name, rf.referred_name), COALESCE(c.phone, rf.referred_phone), rf.notes, rf.created_at FROM crm_referrals rf LEFT JOIN customers c ON c.id = rf.referred_customer_id WHERE rf.referrer_customer_id = %s ORDER BY rf.created_at DESC, rf.id DESC;", (customer_id,))
        profile["referrals"] = [{"id": r[0], "referred_customer_id": r[1], "referred_name": r[2], "referred_phone": r[3], "notes": r[4], "created_at": _iso(r[5])} for r in cursor.fetchall()]
        cursor.execute("SELECT id, lead_type, trigger_reason, summary, device_or_item, estimated_budget, status, source, created_at FROM crm_leads WHERE customer_id = %s ORDER BY created_at DESC, id DESC;", (customer_id,))
        profile["leads"] = [{"id": r[0], "lead_type": r[1], "trigger_reason": r[2], "summary": r[3], "device_or_item": r[4], "estimated_budget": float(r[5]) if r[5] is not None else None, "status": r[6], "source": r[7], "created_at": _iso(r[8])} for r in cursor.fetchall()]
    return profile


def record_crm_lead(conn: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Upsert customer, log a CRM lead, stamp lead timestamp, and recompute stages."""
    lead_type = str(payload.get("lead_type") or "").strip().lower()
    if lead_type not in ("sales", "repair", "talk_to_owner"):
        raise ValueError("lead_type must be sales, repair, or talk_to_owner.")
    phone = str(payload.get("phone") or "").strip()
    if not 5 <= len(re.sub(r"\D", "", phone)) <= 40:
        raise ValueError("Phone number must contain between 5 and 40 digits.")
    with conn:
        with conn.cursor() as cursor:
            cid = upsert_crm_customer(cursor, phone, payload.get("customer_name"), str(payload.get("source") or "whatsapp_bot"))
            cursor.execute(
                "INSERT INTO crm_leads (customer_id, lead_type, trigger_reason, summary, device_or_item, estimated_budget, source) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, created_at;",
                (cid, lead_type, str(payload.get("trigger_reason") or ""), str(payload.get("summary") or ""), str(payload.get("device_or_item") or ""), payload.get("estimated_budget"), str(payload.get("source") or "whatsapp_bot")),
            )
            lead_id, created_at = cursor.fetchone()
            if lead_type == "sales":
                cursor.execute("UPDATE customers SET sales_lead_at = COALESCE(sales_lead_at, now()) WHERE id = %s;", (cid,))
            elif lead_type == "repair":
                cursor.execute("UPDATE customers SET repair_lead_at = COALESCE(repair_lead_at, now()) WHERE id = %s;", (cid,))
            sales_stage, repair_stage = recompute_customer_stages(cursor, cid)
    return {"lead_id": int(lead_id), "customer_id": cid, "canonical_phone": canonical_whatsapp_phone(phone), "lead_type": lead_type, "sales_stage": sales_stage, "repair_stage": repair_stage, "created_at": _iso(created_at)}


def sync_warranty_to_crm(conn: Any, phone_number: str, customer_name: str | None, device_model: str | None, warranty_expires_at: date | str | None) -> int:
    """Ensure a Warranty Lab customer exists in CRM and link user_warranties.customer_id."""
    variants = phone_lookup_variants(phone_number)
    with conn:
        with conn.cursor() as cursor:
            cid = upsert_crm_customer(cursor, phone_number, customer_name, source="warranty_lab")
            cursor.execute("UPDATE user_warranties SET customer_id = %s WHERE phone_number = ANY(%s);", (cid, variants or [phone_number]))
    return cid
