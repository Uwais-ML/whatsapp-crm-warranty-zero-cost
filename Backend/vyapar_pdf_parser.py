from datetime import date, datetime
import io
import re
from typing import Any

from pypdf import PdfReader


def _parse_amount(raw: str) -> float:
    cleaned = re.sub(r"[^\d.]", "", raw or "")
    try:
        return round(float(cleaned), 2) if cleaned else 0.0
    except ValueError:
        return 0.0


def _parse_invoice_date(raw: str) -> str:
    text = (raw or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return date.today().isoformat()


def _detect_warranty_months(text: str, deal_type: str) -> int:
    lowered = text.lower()
    if "warranty" in lowered:
        yr_match = re.search(r"(\d{1,2})\s*(?:year|years|yr|yrs)", lowered)
        if yr_match:
            return min(60, max(0, int(yr_match.group(1)) * 12))
        mo_match = re.search(r"(\d{1,2})\s*(?:month|months|mos|mo)", lowered)
        if mo_match:
            return min(60, max(0, int(mo_match.group(1))))
    return 3 if deal_type == "repair" else 6


def _extract_first(patterns: tuple[str, ...], text: str, flags: int = re.IGNORECASE) -> str:
    for pattern in patterns:
        match = re.search(pattern, text, flags)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return ""


def parse_vyapar_gst_text(raw_text: str) -> dict[str, Any]:
    """Extract Vyapar GST invoice fields from extracted PDF text."""
    text = raw_text or ""
    invoice_no = _extract_first(
        (r"Invoice\s*(?:No\.?|Number|#)\s*[:\-]?\s*([A-Za-z0-9\-/]{2,40})", r"Bill\s*(?:No\.?|#)\s*[:\-]?\s*([A-Za-z0-9\-/]{2,40})"),
        text,
    )
    raw_date = _extract_first((r"(?:Invoice\s*)?Date\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})",), text)
    raw_name = _extract_first((r"(?:Bill\s*To|Party\s*Name|Customer\s*Name)\s*[:\-]?\s*([^\n\r]{2,80})",), text)
    customer_name = re.split(r"\s+(?:Phone|Mobile|Ph|Mob|GSTIN|Date)\b", raw_name, maxsplit=1, flags=re.IGNORECASE)[0].strip(" :,-")
    phone = _extract_first(
        (r"(?:Phone|Mobile|Ph|Mob|Contact|WhatsApp)\s*(?:No\.?|Number)?\s*[:\-]?\s*(\+?\d[\d\s\-]{7,18}\d)", r"((?:\+91[\s\-]?)?[6-9]\d{9})"),
        text,
    )
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10:
        phone = f"+91{digits}"
    elif digits:
        phone = f"+{digits}"

    item_or_device = _extract_first(
        (
            r"(?:Item(?:\s*Name)?|Product|Device|Laptop(?:\s*Model)?|Service\s*Description)\s*[:\-]?\s*([^\n\r]{2,140})",
            r"^\s*1\s+([A-Za-z0-9][^\n\r]{3,90}?)\s+\d+\s+[\d,]+",
        ),
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    subtotal = _parse_amount(_extract_first((r"(?:Sub\s*Total|Taxable\s*(?:Value|Amount))\s*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",), text))
    gst_amount = _parse_amount(_extract_first((r"(?:Total\s*)?(?:GST|Tax\s*Amount)\s*(?:\([^)]*\))?\s*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",), text))
    if gst_amount == 0.0:
        cgst = _parse_amount(_extract_first((r"CGST[^:\n]*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",), text))
        sgst = _parse_amount(_extract_first((r"SGST[^:\n]*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",), text))
        igst = _parse_amount(_extract_first((r"IGST[^:\n]*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",), text))
        gst_amount = round(cgst + sgst + igst, 2)
    total_amount = _parse_amount(
        _extract_first(
            (
                r"(?:Grand\s*Total|Net\s*Amount|Invoice\s*Total|Total\s*Amount)\s*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",
                r"(?:^|\n)\s*Total\s*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)",
            ),
            text,
            re.IGNORECASE | re.MULTILINE,
        )
    )
    if total_amount == 0.0 and (subtotal or gst_amount):
        total_amount = round(subtotal + gst_amount, 2)
    if subtotal == 0.0 and total_amount > 0:
        subtotal = round(max(0.0, total_amount - gst_amount), 2)

    combined = f"{item_or_device} {text}".lower()
    is_repair = any(kw in combined for kw in ("repair", "service", "servicing", "screen replacement", "keyboard", "battery", "hinge", "motherboard", "diagnostic"))
    deal_type = "repair" if is_repair else "sale"
    notes = _extract_first((r"(?:Notes|Terms(?:\s*&\s*Conditions)?|Remarks)\s*[:\-]?\s*([^\n\r]{2,200})",), text)
    inv_date = _parse_invoice_date(raw_date)
    return {
        "invoice_no": invoice_no,
        "invoice_number": invoice_no,
        "date": inv_date,
        "invoice_date": inv_date,
        "customer_name": customer_name,
        "phone": phone,
        "deal_type": deal_type,
        "item_or_device": item_or_device or ("Laptop Repair Service" if deal_type == "repair" else "Refurbished Laptop"),
        "subtotal": subtotal,
        "gst_amount": gst_amount,
        "total_amount": total_amount,
        "warranty_months": _detect_warranty_months(text, deal_type),
        "notes": notes or "Parsed from Vyapar GST PDF",
        "raw_text": text[:2000],
        "is_sample": False,
    }


def parse_vyapar_gst_pdf(pdf_bytes: bytes) -> dict[str, Any]:
    """Read a Vyapar GST PDF upload (max 5 MB) via pypdf and extract invoice fields."""
    if not pdf_bytes:
        raise ValueError("Uploaded PDF file is empty.")
    if len(pdf_bytes) > 5 * 1024 * 1024:
        raise ValueError("PDF file exceeds the 5 MB limit.")
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        raw_text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    except Exception as exc:
        raise ValueError("Could not read the uploaded PDF file.") from exc
    if not raw_text:
        raise ValueError("No extractable text found in the uploaded PDF.")
    return parse_vyapar_gst_text(raw_text)


def sample_gst_pdf_payload(kind: str = "sale") -> dict[str, Any]:
    """Return a realistic sample Vyapar GST PDF parsed payload for demo simulation."""
    today_iso = date.today().isoformat()
    if str(kind).strip().lower() == "repair":
        return {
            "invoice_no": "VYP-REP-2026-104",
            "invoice_number": "VYP-REP-2026-104",
            "date": today_iso,
            "invoice_date": today_iso,
            "customer_name": "Aarav Mehta",
            "phone": "+919820112233",
            "deal_type": "repair",
            "item_or_device": "HP Pavilion 15 Screen & Hinge Repair",
            "subtotal": 4500.0,
            "gst_amount": 810.0,
            "total_amount": 5310.0,
            "warranty_months": 3,
            "notes": "3 months service warranty on replaced display assembly",
            "raw_text": f"TAX INVOICE\nInvoice No: VYP-REP-2026-104\nDate: {today_iso}\nBill To: Aarav Mehta\nPhone: +919820112233\nService Description: HP Pavilion 15 Screen & Hinge Repair\nSub Total: 4500.00\nGST (18%): 810.00\nGrand Total: 5310.00",
            "is_sample": True,
        }
    return {
        "invoice_no": "VYP-SAL-2026-418",
        "invoice_number": "VYP-SAL-2026-418",
        "date": today_iso,
        "invoice_date": today_iso,
        "customer_name": "Priya Nair",
        "phone": "+919820445566",
        "deal_type": "sale",
        "item_or_device": "Dell Latitude 5420 (i5 11th Gen / 16GB / 512GB SSD)",
        "subtotal": 28000.0,
        "gst_amount": 5040.0,
        "total_amount": 33040.0,
        "warranty_months": 6,
        "notes": "6 months shop hardware warranty included",
        "raw_text": f"TAX INVOICE\nInvoice No: VYP-SAL-2026-418\nDate: {today_iso}\nBill To: Priya Nair\nPhone: +919820445566\nItem Name: Dell Latitude 5420 (i5 11th Gen / 16GB / 512GB SSD)\nSub Total: 28000.00\nGST (18%): 5040.00\nGrand Total: 33040.00",
        "is_sample": True,
    }
