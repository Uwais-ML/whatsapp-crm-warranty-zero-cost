from datetime import date, datetime, timezone
from email.parser import BytesParser
from email.policy import default as email_policy
import json
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from psycopg2.extensions import connection as PgConnection
from pydantic import BaseModel, ConfigDict, Field

from Backend.auth import require_admin
from Backend.database import get_db_connection
from Backend.templates_service import render_template
from Backend.vyapar_excel_import import (
    TARGET_IMPORT_FIELDS,
    apply_column_mapping,
    generate_sample_csv,
    import_vyapar_rows,
    parse_raw_tabular_file,
    parse_vyapar_file,
    suggest_column_mapping,
)
from Backend.vyapar_pdf_parser import parse_vyapar_gst_pdf, sample_gst_pdf_payload
from Backend.warranty_reminders import send_whatsapp_message
from Database.crm_repository import upsert_crm_customer
from Database.crm_stage_utils import add_months, canonical_whatsapp_phone, detect_warranty_months, recompute_customer_stages


router = APIRouter(prefix="/admin/crm", dependencies=[Depends(require_admin)])


class GstConfirmInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    customer_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=5, max_length=40)
    deal_type: Literal["sale", "repair"] = "sale"
    invoice_number: str = Field(default="", max_length=80)
    invoice_no: str | None = Field(default=None, max_length=80)
    invoice_date: date | str | None = None
    item_or_device: str = Field(min_length=1, max_length=200)
    subtotal: float = Field(default=0.0, ge=0)
    gst_amount: float = Field(default=0.0, ge=0)
    total_amount: float = Field(default=0.0, ge=0)
    warranty_months: int | None = Field(default=None, ge=0, le=60)
    notes: str = Field(default="", max_length=1000)
    send_whatsapp: bool = False


async def _extract_uploaded_file_and_fields(request: Request, default_name: str) -> tuple[str, bytes, dict[str, str]]:
    """Read a multipart or raw uploaded file (bounded to 5 MB) plus text form fields without python-multipart."""
    max_bytes = 5 * 1024 * 1024 + 512 * 1024
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(status_code=413, detail="Uploaded file exceeds the 5 MB limit.")
        chunks.append(chunk)
    body = b"".join(chunks)
    ctype = request.headers.get("content-type", "")
    if "multipart/form-data" in ctype.lower():
        header = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
        msg = BytesParser(policy=email_policy).parsebytes(header + body)
        filename: str | None = None
        file_payload: bytes | None = None
        fields: dict[str, str] = {}
        for part in msg.iter_parts():
            field_name = part.get_param("name", header="content-disposition")
            if not field_name:
                continue
            if field_name in ("file", "upload") and file_payload is None:
                payload = part.get_payload(decode=True) or b""
                if len(payload) > 5 * 1024 * 1024:
                    raise HTTPException(status_code=413, detail="Uploaded file exceeds the 5 MB limit.")
                filename = part.get_filename() or default_name
                file_payload = payload
            else:
                raw_val = part.get_payload(decode=True)
                if isinstance(raw_val, bytes):
                    fields[field_name] = raw_val.decode("utf-8", errors="replace")
                elif isinstance(raw_val, str):
                    fields[field_name] = raw_val
        if file_payload is None:
            raise HTTPException(status_code=422, detail="Missing 'file' field in multipart upload.")
        return filename or default_name, file_payload, fields
    if len(body) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds the 5 MB limit.")
    return default_name, body, {}


async def _extract_uploaded_file(request: Request, default_name: str) -> tuple[str, bytes]:
    """Read a multipart or raw uploaded file (bounded to 5 MB) without python-multipart."""
    filename, payload, _ = await _extract_uploaded_file_and_fields(request, default_name)
    return filename, payload


@router.get("/import-template")
def download_import_template() -> Response:
    """Download a sample Vyapar CSV import template."""
    return Response(
        content=generate_sample_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="vyapar_crm_template.csv"'},
    )


@router.post("/import-preview")
async def preview_bulk_import(request: Request) -> dict[str, object]:
    """Inspect an uploaded .xlsx or .csv file and return its headers, sample rows, and suggested column mapping."""
    filename, raw = await _extract_uploaded_file(request, "import.csv")
    try:
        headers, raw_rows = parse_raw_tabular_file(filename, raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if not headers:
        raise HTTPException(status_code=422, detail="No column headers found in the uploaded file.")
    return {
        "filename": filename,
        "headers": headers,
        "sample_rows": raw_rows[:5],
        "total_rows": len(raw_rows),
        "suggested_mapping": suggest_column_mapping(headers),
        "target_fields": [{"key": f["key"], "label": f["label"], "required": f["required"]} for f in TARGET_IMPORT_FIELDS],
    }


@router.post("/import-bulk")
async def import_bulk_vyapar(
    request: Request,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Import .xlsx or .csv rows (with optional custom column mapping) into CRM and warranty records."""
    filename, raw, fields = await _extract_uploaded_file_and_fields(request, "import.csv")
    mapping_raw = (fields.get("mapping") or "").strip()
    try:
        if mapping_raw:
            try:
                column_mapping = json.loads(mapping_raw)
            except json.JSONDecodeError as error:
                raise HTTPException(status_code=422, detail="Invalid column mapping JSON.") from error
            if not isinstance(column_mapping, dict):
                raise HTTPException(status_code=422, detail="Column mapping must be a JSON object.")
            if not str(column_mapping.get("phone") or "").strip():
                raise HTTPException(status_code=422, detail="Please map a column to Phone Number.")
            _, raw_rows = parse_raw_tabular_file(filename, raw)
            rows = apply_column_mapping(raw_rows, column_mapping)
        else:
            rows = parse_vyapar_file(filename, raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return import_vyapar_rows(conn, rows)


@router.post("/gst-pdf/parse")
async def parse_gst_pdf(request: Request) -> dict[str, object]:
    """Parse a Vyapar GST PDF invoice into editable CRM deal fields."""
    _, raw = await _extract_uploaded_file(request, "invoice.pdf")
    try:
        return parse_vyapar_gst_pdf(raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/gst-pdf/sample")
def get_gst_pdf_sample(kind: Literal["sale", "repair"] = Query(default="sale")) -> dict[str, object]:
    """Return a realistic sample Vyapar GST invoice payload for Sale or Repair demo."""
    return sample_gst_pdf_payload(kind)


@router.post("/gst-pdf/confirm", status_code=status.HTTP_201_CREATED)
def confirm_gst_pdf(
    request: GstConfirmInput,
    conn: Annotated[PgConnection, Depends(get_db_connection)],
) -> dict[str, object]:
    """Save a confirmed GST invoice, update warranty, and optionally notify via WhatsApp."""
    inv_no = (request.invoice_number or request.invoice_no or "").strip()
    inv_date = request.invoice_date if isinstance(request.invoice_date, date) else (
        date.fromisoformat(str(request.invoice_date)[:10]) if str(request.invoice_date or "").strip() else date.today()
    )
    months = detect_warranty_months(f"{request.item_or_device} {request.notes}", request.warranty_months, request.deal_type)
    exp_date = add_months(inv_date, months) if months > 0 else None
    total = round(request.total_amount if request.total_amount > 0 else request.subtotal + request.gst_amount, 2)
    subtotal = round(request.subtotal if request.subtotal > 0 else max(0.0, total - request.gst_amount), 2)
    canon = canonical_whatsapp_phone(request.phone) or request.phone.strip()

    with conn:
        with conn.cursor() as cursor:
            cid = upsert_crm_customer(cursor, request.phone, request.customer_name.strip(), source="vyapar_gst_pdf", visit_at=datetime.combine(inv_date, datetime.min.time(), tzinfo=timezone.utc))
            cursor.execute("INSERT INTO crm_visits (customer_id, visited_at, purpose, source, notes) VALUES (%s, %s, %s, 'vyapar_gst_pdf', %s);", (cid, datetime.combine(inv_date, datetime.min.time(), tzinfo=timezone.utc), f"GST {request.deal_type}: {request.item_or_device.strip()}", request.notes.strip()))
            cursor.execute(
                "INSERT INTO crm_invoices (customer_id, invoice_number, invoice_date, deal_type, item_name, subtotal, gst_amount, total_amount, warranty_months, warranty_expires_at, source, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'vyapar_gst_pdf', %s) ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO UPDATE SET "
                "invoice_date = EXCLUDED.invoice_date, item_name = EXCLUDED.item_name, subtotal = EXCLUDED.subtotal, gst_amount = EXCLUDED.gst_amount, total_amount = EXCLUDED.total_amount, "
                "warranty_months = EXCLUDED.warranty_months, warranty_expires_at = EXCLUDED.warranty_expires_at, notes = EXCLUDED.notes RETURNING id;",
                (cid, inv_no, inv_date, request.deal_type, request.item_or_device.strip(), subtotal, request.gst_amount, total, months, exp_date, request.notes.strip()),
            )
            inv_id = int(cursor.fetchone()[0])
            if request.deal_type == "repair":
                cursor.execute(
                    "INSERT INTO crm_repairs (customer_id, device_model, issue, status, amount, invoice_number, repaired_at, warranty_months, warranty_expires_at, source, notes) "
                    "VALUES (%s, %s, %s, 'completed', %s, %s, %s, %s, %s, 'vyapar_gst_pdf', %s) ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO UPDATE SET "
                    "device_model = EXCLUDED.device_model, amount = EXCLUDED.amount, repaired_at = EXCLUDED.repaired_at, warranty_months = EXCLUDED.warranty_months, warranty_expires_at = EXCLUDED.warranty_expires_at, notes = EXCLUDED.notes;",
                    (cid, request.item_or_device.strip(), request.notes.strip() or "GST Repair", total, inv_no, inv_date, months, exp_date, request.notes.strip()),
                )
            sales_stage, repair_stage = recompute_customer_stages(cursor, cid)

    whatsapp_sent = False
    if request.send_whatsapp:
        exp_txt = f" Warranty valid until {exp_date.strftime('%d/%m/%Y')}." if exp_date else ""
        msg, _ = render_template(
            "gst_invoice_confirmation",
            {
                "customer_name": request.customer_name.strip(),
                "invoice_number": inv_no,
                "item_or_device": request.item_or_device.strip(),
                "total_formatted": f"{total:,.0f}",
                "expiry_sentence": exp_txt,
            },
        )
        msg = " ".join(msg.split())
        conv_id = str(uuid5(NAMESPACE_URL, f"whatsapp:{canon}"))
        entry = {"id": str(uuid4()), "role": "assistant", "content": msg, "sender": "bot", "channel": "whatsapp", "timestamp": datetime.now(timezone.utc).isoformat()}
        with conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT state FROM agent_conversations WHERE conversation_id = %s;", (conv_id,))
                row = cursor.fetchone()
                state = dict(row[0]) if row and isinstance(row[0], dict) else {"messages": [], "pending_appointment": None}
                state["messages"] = [*list(state.get("messages") or []), entry]
                state["customer_profile"] = {**dict(state.get("customer_profile") or {}), "customer_id": cid, "customer_name": request.customer_name.strip(), "phone": canon, "device_model": request.item_or_device.strip(), **({"warranty_expires_at": exp_date.isoformat()} if exp_date else {})}
                cursor.execute("INSERT INTO agent_conversations (conversation_id, state) VALUES (%s, %s::jsonb) ON CONFLICT (conversation_id) DO UPDATE SET state = EXCLUDED.state, updated_at = now();", (conv_id, json.dumps(state, ensure_ascii=False)))
        try:
            whatsapp_sent = bool(send_whatsapp_message(canon, msg, use_content_template=False))
        except Exception:
            whatsapp_sent = False
    return {"invoice_id": inv_id, "customer_id": cid, "warranty_expires_at": exp_date.isoformat() if exp_date else None, "sales_stage": sales_stage, "repair_stage": repair_stage, "whatsapp_sent": whatsapp_sent}
