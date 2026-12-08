import io
import zipfile
from fastapi.testclient import TestClient
import pytest

from Backend import Admin_facing
from Backend.database import get_db_connection
from Backend.vyapar_excel_import import (
    generate_sample_csv,
    import_vyapar_rows,
    parse_vyapar_csv,
    parse_vyapar_xlsx,
)
from Backend.vyapar_pdf_parser import parse_vyapar_gst_text, sample_gst_pdf_payload


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    shared_strings: list[str] = []
    sheet_rows: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            if val not in shared_strings:
                shared_strings.append(val)
            s_idx = shared_strings.index(val)
            col = chr(ord("A") + c_idx)
            cells.append(f'<c r="{col}{r_idx}" t="s"><v>{s_idx}</v></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
        + "</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def _make_import_conn():
    class FakeCursor:
        def __init__(self):
            self.queries = []
            self.row = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, params=None):
            q = " ".join(query.split()).lower()
            self.queries.append((q, params))
            if "select id from customers" in q:
                self.row = None
            elif "insert into customers" in q:
                self.row = (51,)
            elif "insert into crm_invoices" in q and "returning id" in q:
                self.row = (701,)
            elif "select sales_lead_at, repair_lead_at" in q:
                self.row = (None, None)
            elif "from crm_invoices" in q and "count(*)" in q:
                self.row = (1,)
            elif "from crm_repairs" in q and "count(*)" in q:
                self.row = (1, 0)
            elif "from crm_leads" in q and "count(*)" in q:
                self.row = (0, 0)
            elif "select state from agent_conversations" in q:
                self.row = None

        def fetchone(self):
            return self.row

    class FakeConn:
        def __init__(self):
            self.cur = FakeCursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return self.cur

        def commit(self):
            return None

    return FakeConn()


def test_parse_vyapar_csv_and_xlsx_and_caps():
    csv_text = generate_sample_csv()
    csv_rows = parse_vyapar_csv(csv_text)
    assert len(csv_rows) >= 2
    assert {"date", "invoice_no", "customer_name", "phone", "deal_type", "item_or_device"}.issubset(csv_rows[0])

    xlsx_bytes = _build_minimal_xlsx([
        ["date", "invoice_no", "customer_name", "phone", "deal_type", "item_or_device", "subtotal", "gst_amount", "total_amount", "warranty_months", "notes"],
        ["2026-12-01", "INV-1", "Priya", "9820445566", "sale", "Dell Latitude 5420", "28000", "5040", "33040", "6", "6m warranty"],
    ])
    xlsx_rows = parse_vyapar_xlsx(xlsx_bytes)
    assert len(xlsx_rows) == 1
    assert xlsx_rows[0]["customer_name"] == "Priya"
    assert xlsx_rows[0]["invoice_no"] == "INV-1"

    with pytest.raises(ValueError, match="5 MB"):
        parse_vyapar_xlsx(b"x" * (5 * 1024 * 1024 + 1))


def test_import_vyapar_rows_writes_crm_and_warranties():
    conn = _make_import_conn()
    rows = [
        {"date": "2026-12-01", "invoice_no": "V-10", "customer_name": "Priya", "phone": "9820445566", "deal_type": "sale", "item_or_device": "Dell 5420", "total_amount": "33040", "warranty_months": "6", "notes": ""},
        {"date": "2026-12-02", "invoice_no": "V-11", "customer_name": "Aarav", "phone": "9820112233", "deal_type": "repair", "item_or_device": "HP Hinge", "total_amount": "4500", "warranty_months": "3", "notes": "Screen fix"},
        {"date": "2026-12-03", "invoice_no": "", "customer_name": "Bad", "phone": "12", "deal_type": "visit", "item_or_device": "Walk-in"},
    ]
    summary = import_vyapar_rows(conn, rows)
    assert summary == {"rows_processed": 2, "rows_skipped": 1, "customers_affected": 1}
    sqls = [q for q, _ in conn.cur.queries]
    assert any("insert into crm_invoices" in q for q in sqls)
    assert any("insert into crm_repairs" in q for q in sqls)
    assert any("insert into crm_visits" in q for q in sqls)


def test_vyapar_pdf_parser_and_admin_import_endpoints(monkeypatch):
    sale_sample = sample_gst_pdf_payload("sale")
    repair_sample = sample_gst_pdf_payload("repair")
    assert sale_sample["deal_type"] == "sale"
    assert repair_sample["deal_type"] == "repair"

    parsed = parse_vyapar_gst_text(
        "TAX INVOICE\nInvoice No: VYP-900\nDate: 07/12/2026\nBill To: Riya Shah\nPhone: +919820998877\nItem Name: Lenovo ThinkPad T14\nSub Total: 25000\nGST: 4500\nGrand Total: 29500\n1 year warranty"
    )
    assert parsed["invoice_number"] == "VYP-900"
    assert parsed["deal_type"] == "sale"
    assert parsed["warranty_months"] == 12

    conn = _make_import_conn()
    sent = []
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-token")
    monkeypatch.setattr("Backend.admin_crm_import.send_whatsapp_message", lambda phone, msg, **kw: sent.append((phone, msg)) or True)
    monkeypatch.setattr("Backend.admin_crm_import.parse_vyapar_gst_pdf", lambda _b: sale_sample)

    def override_db():
        yield conn

    Admin_facing.app.dependency_overrides[get_db_connection] = override_db
    headers = {"Authorization": "Bearer secret-token"}
    try:
        with TestClient(Admin_facing.app) as client:
            tpl = client.get("/admin/crm/import-template", headers=headers)
            assert tpl.status_code == 200 and "invoice_no" in tpl.text
            bulk = client.post("/admin/crm/import-bulk", headers=headers, files={"file": ("deals.csv", generate_sample_csv().encode("utf-8"), "text/csv")})
            assert bulk.status_code == 200 and bulk.json()["rows_processed"] >= 2
            samp = client.get("/admin/crm/gst-pdf/sample?kind=repair", headers=headers)
            assert samp.status_code == 200 and samp.json()["deal_type"] == "repair"
            pdf_res = client.post("/admin/crm/gst-pdf/parse", headers=headers, files={"file": ("inv.pdf", b"%PDF-1.4 fake", "application/pdf")})
            assert pdf_res.status_code == 200 and pdf_res.json()["invoice_no"] == sale_sample["invoice_no"]
            conf = client.post("/admin/crm/gst-pdf/confirm", headers=headers, json={**repair_sample, "send_whatsapp": True})
            assert conf.status_code == 201 and conf.json()["whatsapp_sent"] is True
            assert len(sent) == 1
    finally:
        Admin_facing.app.dependency_overrides.clear()


def test_custom_column_mapping_preview_and_direct_expiry_import(monkeypatch):
    conn = _make_import_conn()
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-token")

    def override_db():
        yield conn

    Admin_facing.app.dependency_overrides[get_db_connection] = override_db
    headers = {"Authorization": "Bearer secret-token"}
    custom_csv = (
        "Client Name,Mobile No,Product Plan,Valid Till,Fee\n"
        "Aarav Mehta,+919820551122,Annual Care Plan,2027-03-15,4999\n"
    ).encode("utf-8")
    try:
        with TestClient(Admin_facing.app) as client:
            prev = client.post(
                "/admin/crm/import-preview",
                headers=headers,
                files={"file": ("clients.csv", custom_csv, "text/csv")},
            )
            assert prev.status_code == 200
            body = prev.json()
            assert body["headers"] == ["Client Name", "Mobile No", "Product Plan", "Valid Till", "Fee"]
            assert body["total_rows"] == 1
            assert body["suggested_mapping"]["phone"] == "Mobile No"
            assert body["suggested_mapping"]["expiry_date"] == "Valid Till"

            mapping = {
                "customer_name": "Client Name",
                "phone": "Mobile No",
                "item_or_device": "Product Plan",
                "expiry_date": "Valid Till",
                "total_amount": "Fee",
            }
            import json
            res = client.post(
                "/admin/crm/import-bulk",
                headers=headers,
                files={"file": ("clients.csv", custom_csv, "text/csv")},
                data={"mapping": json.dumps(mapping)},
            )
            assert res.status_code == 200
            assert res.json()["rows_processed"] == 1
            inv_insert = [q for q in conn.cur.queries if q[0].startswith("insert into crm_invoices")]
            assert inv_insert, "Expected crm_invoices insert"
            assert str(inv_insert[-1][1][9]) == "2027-03-15"
    finally:
        Admin_facing.app.dependency_overrides.clear()
