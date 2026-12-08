import csv
from datetime import date, datetime, timedelta, timezone
import io
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from Database.crm_repository import upsert_crm_customer
from Database.crm_stage_utils import add_months, detect_warranty_months, recompute_customer_stages


TARGET_IMPORT_FIELDS: list[dict[str, Any]] = [
    {"key": "phone", "label": "Phone Number", "required": True, "aliases": ["phone", "mobile", "number", "phone_number", "mobile_no", "mobile_number", "contact", "contact_no", "whatsapp", "whatsapp_number", "tel"]},
    {"key": "customer_name", "label": "Customer Name", "required": False, "aliases": ["customer_name", "name", "client", "client_name", "full_name", "party_name", "party", "buyer", "customer"]},
    {"key": "expiry_date", "label": "Expiry Date", "required": False, "aliases": ["expiry_date", "expiry", "expires", "expires_at", "valid_till", "valid_until", "end_date", "warranty_expiry", "warranty_expires_at", "due_date", "renewal_date"]},
    {"key": "item_or_device", "label": "Item / Product / Service", "required": False, "aliases": ["item_or_device", "item", "item_name", "device", "device_model", "product", "product_name", "service", "plan", "description"]},
    {"key": "date", "label": "Purchase / Invoice Date", "required": False, "aliases": ["date", "invoice_date", "purchase_date", "bill_date", "created_at", "start_date"]},
    {"key": "invoice_no", "label": "Invoice / Ref No", "required": False, "aliases": ["invoice_no", "invoice_number", "bill_no", "receipt_no", "ref_no", "reference"]},
    {"key": "deal_type", "label": "Deal Type (sale / repair / visit)", "required": False, "aliases": ["deal_type", "type", "category"]},
    {"key": "total_amount", "label": "Total Amount", "required": False, "aliases": ["total_amount", "total", "amount", "price", "value"]},
    {"key": "subtotal", "label": "Subtotal", "required": False, "aliases": ["subtotal", "sub_total"]},
    {"key": "gst_amount", "label": "GST / Tax Amount", "required": False, "aliases": ["gst_amount", "gst", "tax", "tax_amount"]},
    {"key": "warranty_months", "label": "Warranty / Validity (Months)", "required": False, "aliases": ["warranty_months", "months", "duration", "validity_months"]},
    {"key": "notes", "label": "Notes / Remarks", "required": False, "aliases": ["notes", "remarks", "comment", "comments"]},
]

_ALIAS_TO_FIELD: dict[str, str] = {
    alias: field["key"]
    for field in TARGET_IMPORT_FIELDS
    for alias in field["aliases"]
}


def _clean_header(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")


def _norm_header(name: str) -> str:
    cleaned = _clean_header(name)
    return _ALIAS_TO_FIELD.get(cleaned, cleaned)


def _parse_float(val: Any) -> float:
    cleaned = re.sub(r"[^\d.\-]", "", str(val or ""))
    try:
        return round(float(cleaned), 2) if cleaned else 0.0
    except ValueError:
        return 0.0


def _parse_optional_date(val: Any) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{5}(?:\.\d+)?", text):
        return date(1899, 12, 30) + timedelta(days=int(float(text)))
    for fmt in (
        "%Y-%m-%d",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%d/%m/%y",
        "%d-%m-%y",
        "%Y/%m/%d",
        "%d %b %Y",
        "%d %B %Y",
        "%b %d, %Y",
        "%m/%d/%Y",
        "%m-%d-%Y",
    ):
        try:
            return datetime.strptime(text[:24], fmt).date()
        except ValueError:
            continue
    return None


def _parse_date_val(val: Any) -> date:
    return _parse_optional_date(val) or date.today()


def _col_index(ref: str) -> int:
    idx = 0
    for ch in ref:
        if ch.isalpha():
            idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
    return max(0, idx - 1)


def _read_zip_entry(zf: zipfile.ZipFile, name: str, budget: list[int]) -> bytes:
    data = zf.read(name)
    budget[0] += len(data)
    if budget[0] > 20 * 1024 * 1024:
        raise ValueError("Decompressed XML exceeds the 20 MB safety limit.")
    return data


def _extract_xlsx_rows(content: bytes) -> list[list[str]]:
    """Extract raw string rows from the first worksheet of an .xlsx file (5MB/20MB caps)."""
    if len(content) > 5 * 1024 * 1024:
        raise ValueError("Uploaded file exceeds the 5 MB limit.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as error:
        raise ValueError("Invalid .xlsx file.") from error
    with zf:
        if sum(info.file_size for info in zf.infolist()) > 20 * 1024 * 1024:
            raise ValueError("Decompressed workbook exceeds the 20 MB safety limit.")
        budget = [0]
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(_read_zip_entry(zf, "xl/sharedStrings.xml", budget))
            shared = ["".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t") for si in root]
        sheets = sorted(n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not sheets:
            raise ValueError("Workbook contains no worksheets.")
        sheet_root = ET.fromstring(_read_zip_entry(zf, sheets[0], budget))

    raw_rows: list[list[str]] = []
    for row_el in sheet_root.iter():
        if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
            continue
        cells: dict[int, str] = {}
        seq_col = 0
        for cell in row_el:
            if not (cell.tag.endswith("}c") or cell.tag == "c"):
                continue
            ref = cell.attrib.get("r", "")
            col_idx = _col_index(ref) if ref else seq_col
            seq_col = col_idx + 1
            ctype = cell.attrib.get("t", "")
            val_el = next((c for c in cell if c.tag.endswith("}v") or c.tag == "v"), None)
            if ctype == "inlineStr":
                text_val = "".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t")
            elif ctype == "s" and val_el is not None and val_el.text is not None:
                s_idx = int(val_el.text)
                text_val = shared[s_idx] if 0 <= s_idx < len(shared) else ""
            else:
                text_val = val_el.text if val_el is not None and val_el.text is not None else ""
            cells[col_idx] = text_val.strip()
        if cells:
            raw_rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return raw_rows


def _dedupe_headers(raw_headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    headers: list[str] = []
    for idx, h in enumerate(raw_headers):
        base = str(h or "").strip() or f"Column {idx + 1}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        headers.append(base if count == 1 else f"{base} ({count})")
    return headers


def parse_raw_xlsx(content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Parse an .xlsx spreadsheet preserving original column headers."""
    raw_rows = _extract_xlsx_rows(content)
    if not raw_rows:
        return [], []
    headers = _dedupe_headers(raw_rows[0])
    rows = [
        {headers[i]: (row[i] if i < len(row) else "") for i in range(len(headers))}
        for row in raw_rows[1:]
        if any(str(cell or "").strip() for cell in row)
    ]
    return headers, rows


def parse_raw_csv(content: bytes | str) -> tuple[list[str], list[dict[str, str]]]:
    """Parse a .csv file preserving original column headers."""
    text = content.decode("utf-8-sig", errors="replace") if isinstance(content, bytes) else content
    reader = csv.reader(io.StringIO(text))
    all_rows = list(reader)
    if not all_rows:
        return [], []
    headers = _dedupe_headers(all_rows[0])
    rows = [
        {headers[i]: str(row[i] if i < len(row) else "").strip() for i in range(len(headers))}
        for row in all_rows[1:]
        if any(str(cell or "").strip() for cell in row)
    ]
    return headers, rows


def parse_raw_tabular_file(filename: str, content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Parse .xlsx or .csv preserving original headers with a 5 MB upload cap."""
    if not content:
        raise ValueError("Uploaded file is empty.")
    if len(content) > 5 * 1024 * 1024:
        raise ValueError("Uploaded file exceeds the 5 MB limit.")
    return parse_raw_xlsx(content) if str(filename or "").lower().endswith(".xlsx") else parse_raw_csv(content)


def suggest_column_mapping(headers: list[str]) -> dict[str, str]:
    """Auto-suggest {canonical_field: uploaded_header} from arbitrary CSV/Excel headers."""
    mapping: dict[str, str] = {}
    used_headers: set[str] = set()
    norm_pairs = [(h, _clean_header(h)) for h in headers]
    for field in TARGET_IMPORT_FIELDS:
        key = field["key"]
        aliases = field["aliases"]
        matched = next(
            (orig for orig, cleaned in norm_pairs if orig not in used_headers and cleaned in aliases),
            None,
        )
        if not matched:
            matched = next(
                (
                    orig
                    for orig, cleaned in norm_pairs
                    if orig not in used_headers and any(alias in cleaned for alias in aliases if len(alias) >= 4)
                ),
                None,
            )
        if matched:
            mapping[key] = matched
            used_headers.add(matched)
    return mapping


def apply_column_mapping(raw_rows: list[dict[str, str]], column_mapping: dict[str, str]) -> list[dict[str, Any]]:
    """Transform raw rows using user-configured {canonical_field: uploaded_header} mapping."""
    valid_keys = {field["key"] for field in TARGET_IMPORT_FIELDS}
    clean_map = {
        canonical: str(header).strip()
        for canonical, header in (column_mapping or {}).items()
        if canonical in valid_keys and str(header or "").strip()
    }
    mapped_rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        item = {canonical: str(raw.get(header) or "").strip() for canonical, header in clean_map.items()}
        if any(item.values()):
            mapped_rows.append(item)
    return mapped_rows


def parse_vyapar_xlsx(content: bytes) -> list[dict[str, Any]]:
    """Parse a Vyapar .xlsx spreadsheet using normalized CRM import columns."""
    raw_rows = _extract_xlsx_rows(content)
    if len(raw_rows) < 2:
        return []
    headers = [_norm_header(h) for h in raw_rows[0]]
    return [{headers[i]: row[i] if i < len(row) else "" for i in range(len(headers)) if headers[i]} for row in raw_rows[1:] if any(row)]


def parse_vyapar_csv(content: bytes | str) -> list[dict[str, Any]]:
    """Parse a Vyapar .csv export using normalized CRM import columns."""
    text = content.decode("utf-8-sig", errors="replace") if isinstance(content, bytes) else content
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []
    return [
        norm for raw in reader
        if any((norm := {_norm_header(k): str(v or "").strip() for k, v in raw.items() if k is not None}).values())
    ]


def parse_vyapar_file(filename: str, content: bytes) -> list[dict[str, Any]]:
    """Dispatch .xlsx or .csv Vyapar upload parsing with a 5 MB upload cap."""
    if not content:
        raise ValueError("Uploaded file is empty.")
    if len(content) > 5 * 1024 * 1024:
        raise ValueError("Uploaded file exceeds the 5 MB limit.")
    return parse_vyapar_xlsx(content) if str(filename or "").lower().endswith(".xlsx") else parse_vyapar_csv(content)


def generate_sample_csv() -> str:
    """Return a ready-to-import CSV template using the fixed Vyapar columns."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(("date", "invoice_no", "customer_name", "phone", "deal_type", "item_or_device", "subtotal", "gst_amount", "total_amount", "warranty_months", "notes"))
    writer.writerow(["2026-12-01", "VYP-1001", "Rohan Sharma", "+919820123456", "sale", "Lenovo ThinkPad T14", "28000", "5040", "33040", "6", "6 months hardware warranty"])
    writer.writerow(["2026-12-03", "VYP-1002", "Rohan Sharma", "+919820123456", "repair", "Lenovo ThinkPad T14 Keyboard", "2500", "450", "2950", "3", "3 months service warranty"])
    return buf.getvalue()


def import_vyapar_rows(conn: Any, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Upsert customers and write Vyapar rows directly into CRM and warranty tables."""
    processed, skipped, customer_ids = 0, 0, set()
    with conn:
        with conn.cursor() as cursor:
            for row in rows:
                phone = str(row.get("phone") or "").strip()
                if len(re.sub(r"\D", "", phone)) < 5:
                    skipped += 1
                    continue
                deal_raw = str(row.get("deal_type") or "sale").strip().lower()
                deal_type = "repair" if ("repair" in deal_raw or "service" in deal_raw) else ("visit" if "visit" in deal_raw else "sale")
                deal_date = _parse_date_val(row.get("date"))
                visit_ts = datetime.combine(deal_date, datetime.min.time(), tzinfo=timezone.utc)
                cust_name = str(row.get("customer_name") or "").strip() or None
                cid = upsert_crm_customer(cursor, phone, cust_name, source="vyapar", visit_at=visit_ts)
                item = str(row.get("item_or_device") or "").strip() or ("Laptop Repair" if deal_type == "repair" else "Refurbished Laptop")
                inv_no, notes = str(row.get("invoice_no") or "").strip(), str(row.get("notes") or "").strip()
                sub, gst, total = _parse_float(row.get("subtotal")), _parse_float(row.get("gst_amount")), _parse_float(row.get("total_amount"))
                total = round(sub + gst, 2) if (total == 0.0 and (sub or gst)) else total
                sub = round(max(0.0, total - gst), 2) if (sub == 0.0 and total > 0) else sub
                exp_m_raw = str(row.get("warranty_months") or "").strip()
                explicit_m = int(float(exp_m_raw)) if re.fullmatch(r"\d+(?:\.\d+)?", exp_m_raw) else None
                explicit_expiry = _parse_optional_date(row.get("expiry_date"))
                if explicit_expiry is not None:
                    exp_date = explicit_expiry
                    months = explicit_m if explicit_m is not None else max(0, round((exp_date - deal_date).days / 30))
                else:
                    months = detect_warranty_months(f"{item} {notes}", explicit_m, "sale" if deal_type == "sale" else "repair") if deal_type != "visit" else 0
                    exp_date = add_months(deal_date, months) if months > 0 else None

                cursor.execute("INSERT INTO crm_visits (customer_id, visited_at, purpose, source, notes) VALUES (%s, %s, %s, 'vyapar', %s);", (cid, visit_ts, item if deal_type == "visit" else f"Vyapar {deal_type}: {item}", notes))
                if deal_type in ("sale", "repair"):
                    cursor.execute(
                        "INSERT INTO crm_invoices (customer_id, invoice_number, invoice_date, deal_type, item_name, subtotal, gst_amount, total_amount, warranty_months, warranty_expires_at, source, notes) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'vyapar', %s) ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO UPDATE SET "
                        "invoice_date = EXCLUDED.invoice_date, item_name = EXCLUDED.item_name, subtotal = EXCLUDED.subtotal, gst_amount = EXCLUDED.gst_amount, total_amount = EXCLUDED.total_amount, warranty_months = EXCLUDED.warranty_months, warranty_expires_at = EXCLUDED.warranty_expires_at, notes = EXCLUDED.notes;",
                        (cid, inv_no, deal_date, deal_type, item, sub, gst, total, months, exp_date, notes),
                    )
                if deal_type == "repair":
                    cursor.execute(
                        "INSERT INTO crm_repairs (customer_id, device_model, issue, status, amount, invoice_number, repaired_at, warranty_months, warranty_expires_at, source, notes) "
                        "VALUES (%s, %s, %s, 'completed', %s, %s, %s, %s, %s, 'vyapar', %s) ON CONFLICT (customer_id, invoice_number) WHERE invoice_number <> '' DO UPDATE SET "
                        "device_model = EXCLUDED.device_model, amount = EXCLUDED.amount, repaired_at = EXCLUDED.repaired_at, warranty_months = EXCLUDED.warranty_months, warranty_expires_at = EXCLUDED.warranty_expires_at, notes = EXCLUDED.notes;",
                        (cid, item, notes or "Vyapar Repair", total, inv_no, deal_date, months, exp_date, notes),
                    )
                customer_ids.add(cid)
                processed += 1
            for cid in customer_ids:
                recompute_customer_stages(cursor, cid)
    return {"rows_processed": processed, "rows_skipped": skipped, "customers_affected": len(customer_ids)}
