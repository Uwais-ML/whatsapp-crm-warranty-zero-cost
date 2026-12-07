from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from psycopg2.extensions import connection as PgConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from Backend.auth import require_admin
from Backend.customer_utils import normalize_phone_number
from Backend.database import get_db_connection
from Database.crm_repository import get_crm_customer_profile, list_crm_directory, upsert_crm_customer
from Database.crm_stage_utils import add_months, canonical_whatsapp_phone, detect_warranty_months, recompute_customer_stages


router = APIRouter(prefix="/admin/crm", dependencies=[Depends(require_admin)])


def _parse_date(raw: date | str | None, default_today: bool = True) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw or "").strip()
    if not text:
        return date.today() if default_today else None
    try:
        return date.fromisoformat(text[:10])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=f"Invalid date '{text}'.") from error


class InvoiceInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    item_or_device: str | None = Field(default=None, max_length=200)
    item_name: str | None = Field(default=None, max_length=200)
    invoice_number: str = Field(default="", max_length=80)
    invoice_date: date | str | None = None
    deal_type: Literal["sale", "repair"] = "sale"
    subtotal: float | None = Field(default=None, ge=0)
    gst_amount: float = Field(default=0.0, ge=0)
    total_amount: float = Field(default=0.0, ge=0)
    warranty_months: int | None = Field(default=None, ge=0, le=60)
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_item(self) -> "InvoiceInput":
        item = (self.item_or_device or self.item_name or "").strip()
        if not item:
            raise ValueError("item_or_device is required.")
        self.item_or_device = item
        return self


class RepairInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    device_model: str = Field(min_length=1, max_length=160)
    issue: str = Field(min_length=1, max_length=500)
    status: Literal["lead", "pending", "in_progress", "completed", "cancelled"] = "pending"
    amount: float = Field(default=0.0, ge=0)
    invoice_number: str = Field(default="", max_length=80)
    repair_date: date | str | None = None
    repaired_at: date | str | None = None
    warranty_months: int | None = Field(default=None, ge=0, le=60)
    notes: str = Field(default="", max_length=1000)


class VisitInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    visit_date: date | str | None = None
    visited_at: date | str | None = None
    purpose: str = Field(default="Shop Visit", min_length=1, max_length=200)
    notes: str = Field(default="", max_length=1000)


class ReferralInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    referred_name: str = Field(min_length=1, max_length=120)
    referred_phone: str = Field(min_length=5, max_length=40)
    notes: str = Field(default="", max_length=500)

    @field_validator("referred_phone")
    @classmethod
    def check_phone(cls, value: str) -> str:
        normalize_phone_number(value)
        return value.strip()


def _require_customer(cursor: object, customer_id: int) -> tuple[str, str | None]:
    cursor.execute("SELECT phone, customer_name FROM customers WHERE id = %s;", (customer_id,))
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    return str(row[0]), row[1]


def _sync_warranty(cursor: object, customer_id: int, phone: str, name: str | None, device: str, exp: date) -> None:
    canon = canonical_whatsapp_phone(phone) or phone
    cursor.execute(
        "INSERT INTO user_warranties (phone_number, customer_name, device_model, warranty_expires_at, customer_id) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (phone_number) DO UPDATE SET customer_name = COALESCE(NULLIF(EXCLUDED.customer_name, ''), user_warranties.customer_name), "
        "device_model = EXCLUDED.device_model, warranty_expires_at = EXCLUDED.warranty_expires_at, customer_id = EXCLUDED.customer_id, updated_at = NOW();",
        (canon, name or "Customer", device, exp, customer_id),
    )


@router.get("/customers")
def get_crm_customers(conn: Annotated[PgConnection, Depends(get_db_connection)]) -> dict[str, object]:
    """List CRM customer directory with stages, totals, and tags."""
    return list_crm_directory(conn)


@router.get("/customers/{customer_id}")
def get_crm_customer(customer_id: int, conn: Annotated[PgConnection, Depends(get_db_connection)]) -> dict[str, object]:
    """Fetch full CRM profile for a single customer."""
    profile = get_crm_customer_profile(conn, customer_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    for inv in profile.get("invoices", []):
        inv.setdefault("item_or_device", inv.get("item_name"))
    for rep in profile.get("repairs", []):
        rep.setdefault("repair_date", rep.get("repaired_at"))
    for vis in profile.get("visits", []):
        vis.setdefault("visit_date", vis.get("visited_at"))
    return profile


@router.post("/customers/{customer_id}/invoices", status_code=status.HTTP_201_CREATED)
def add_crm_invoice(customer_id: int, request: InvoiceInput, conn: Annotated[PgConnection, Depends(get_db_connection)]) -> dict[str, object]:
    """Record a purchase or GST invoice for a customer."""
    inv_date = _parse_date(request.invoice_date) or date.today()
    months = detect_warranty_months(f"{request.item_or_device} {request.notes}", request.warranty_months, request.deal_type)
    exp_date = add_months(inv_date, months) if months > 0 else None
    subtotal = round(request.subtotal if request.subtotal is not None else max(0.0, request.total_amount - request.gst_amount), 2)
    total = round(request.total_amount if request.total_amount > 0 else subtotal + request.gst_amount, 2)
    with conn:
        with conn.cursor() as cursor:
            phone, cust_name = _require_customer(cursor, customer_id)
            cursor.execute(
                "INSERT INTO crm_invoices (customer_id, invoice_number, invoice_date, deal_type, item_name, subtotal, gst_amount, total_amount, warranty_months, warranty_expires_at, source, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'manual', %s) ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO UPDATE SET "
                "invoice_date = EXCLUDED.invoice_date, item_name = EXCLUDED.item_name, subtotal = EXCLUDED.subtotal, gst_amount = EXCLUDED.gst_amount, "
                "total_amount = EXCLUDED.total_amount, warranty_months = EXCLUDED.warranty_months, warranty_expires_at = EXCLUDED.warranty_expires_at, notes = EXCLUDED.notes RETURNING id;",
                (customer_id, request.invoice_number.strip(), inv_date, request.deal_type, request.item_or_device, subtotal, request.gst_amount, total, months, exp_date, request.notes.strip()),
            )
            inv_id = int(cursor.fetchone()[0])
            if exp_date is not None:
                _sync_warranty(cursor, customer_id, phone, cust_name, request.item_or_device or "Laptop", exp_date)
            sales_stage, repair_stage = recompute_customer_stages(cursor, customer_id)
    return {"id": inv_id, "customer_id": customer_id, "warranty_expires_at": exp_date.isoformat() if exp_date else None, "sales_stage": sales_stage, "repair_stage": repair_stage}


@router.post("/customers/{customer_id}/repairs", status_code=status.HTTP_201_CREATED)
def add_crm_repair(customer_id: int, request: RepairInput, conn: Annotated[PgConnection, Depends(get_db_connection)]) -> dict[str, object]:
    """Record a repair job or repair lead for a customer."""
    db_status = "pending" if request.status == "lead" else request.status
    rep_date = _parse_date(request.repair_date or request.repaired_at) or date.today()
    months = detect_warranty_months(f"{request.issue} {request.notes}", request.warranty_months, "repair")
    exp_date = add_months(rep_date, months) if months > 0 else None
    with conn:
        with conn.cursor() as cursor:
            phone, cust_name = _require_customer(cursor, customer_id)
            cursor.execute(
                "INSERT INTO crm_repairs (customer_id, device_model, issue, status, amount, invoice_number, repaired_at, warranty_months, warranty_expires_at, source, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'manual', %s) RETURNING id;",
                (customer_id, request.device_model.strip(), request.issue.strip(), db_status, request.amount, request.invoice_number.strip(), rep_date, months, exp_date, request.notes.strip()),
            )
            rep_id = int(cursor.fetchone()[0])
            if exp_date is not None and db_status == "completed":
                _sync_warranty(cursor, customer_id, phone, cust_name, request.device_model.strip(), exp_date)
            sales_stage, repair_stage = recompute_customer_stages(cursor, customer_id)
    return {"id": rep_id, "customer_id": customer_id, "status": db_status, "sales_stage": sales_stage, "repair_stage": repair_stage}


@router.post("/customers/{customer_id}/visits", status_code=status.HTTP_201_CREATED)
def add_crm_visit(customer_id: int, request: VisitInput, conn: Annotated[PgConnection, Depends(get_db_connection)]) -> dict[str, object]:
    """Log a customer store visit and update last_visited_at."""
    visit_day = _parse_date(request.visit_date or request.visited_at, default_today=False)
    visit_ts = datetime.combine(visit_day, datetime.min.time(), tzinfo=timezone.utc) if visit_day else datetime.now(timezone.utc)
    with conn:
        with conn.cursor() as cursor:
            _require_customer(cursor, customer_id)
            cursor.execute("INSERT INTO crm_visits (customer_id, visited_at, purpose, source, notes) VALUES (%s, %s, %s, 'manual', %s) RETURNING id, visited_at;", (customer_id, visit_ts, request.purpose.strip(), request.notes.strip()))
            vis_id, saved_at = cursor.fetchone()
            cursor.execute("UPDATE customers SET last_visited_at = GREATEST(COALESCE(last_visited_at, %s), %s), updated_at = now() WHERE id = %s;", (saved_at, saved_at, customer_id))
    return {"id": int(vis_id), "customer_id": customer_id, "visited_at": saved_at.isoformat()}


@router.post("/customers/{customer_id}/referrals", status_code=status.HTTP_201_CREATED)
def add_crm_referral(customer_id: int, request: ReferralInput, conn: Annotated[PgConnection, Depends(get_db_connection)]) -> dict[str, object]:
    """Record a referral from this customer and upsert the referred friend."""
    with conn:
        with conn.cursor() as cursor:
            _require_customer(cursor, customer_id)
            referred_id = upsert_crm_customer(cursor, request.referred_phone, request.referred_name.strip(), source="referral")
            if referred_id != customer_id:
                cursor.execute("UPDATE customers SET referred_by_customer_id = COALESCE(referred_by_customer_id, %s), updated_at = now() WHERE id = %s;", (customer_id, referred_id))
            cursor.execute("INSERT INTO crm_referrals (referrer_customer_id, referred_customer_id, referred_name, referred_phone, notes) VALUES (%s, %s, %s, %s, %s) RETURNING id, created_at;", (customer_id, referred_id, request.referred_name.strip(), request.referred_phone, request.notes.strip()))
            ref_id, created_at = cursor.fetchone()
    return {"id": int(ref_id), "referrer_customer_id": customer_id, "referred_customer_id": referred_id, "created_at": created_at.isoformat()}
