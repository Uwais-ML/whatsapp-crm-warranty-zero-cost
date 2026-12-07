from datetime import date, datetime, timezone
from fastapi.testclient import TestClient
import pytest

from Backend import Admin_facing
from Backend.database import get_db_connection
from Database.crm_stage_utils import (
    add_months,
    compute_stages,
    detect_warranty_months,
    phone_lookup_variants,
    recompute_customer_stages,
)
from Database.crm_tags_service import (
    compute_effective_tags,
    delete_or_suppress_tag,
    upsert_customer_tag,
)


def _make_fake_conn(sales=0, repairs=(0, 0), leads=(0, 0), lead_flags=(None, None)):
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
            if "select sales_lead_at, repair_lead_at" in q:
                self.row = lead_flags
            elif "from crm_invoices" in q and "count(*)" in q:
                self.row = (sales,)
            elif "from crm_repairs" in q and "count(*)" in q:
                self.row = repairs
            elif "from crm_leads" in q and "count(*)" in q:
                self.row = leads
            elif "select 1 from customers" in q:
                self.row = (1,)
            elif "select phone, customer_name from customers" in q:
                self.row = ("+919820112233", "Aarav Mehta")
            elif "insert into crm_tags" in q and "returning tag_key" in q:
                self.row = (params[1], params[2], params[3], params[4])
            elif "delete from crm_tags" in q:
                self.row = (params[1],)
            elif "insert into crm_invoices" in q and "returning id" in q:
                self.row = (101,)
            elif "insert into crm_repairs" in q and "returning id" in q:
                self.row = (202,)
            elif "insert into crm_visits" in q and "returning id" in q:
                self.row = (303, datetime(2026, 12, 7, tzinfo=timezone.utc))
            elif "insert into crm_referrals" in q and "returning id" in q:
                self.row = (404, datetime(2026, 12, 7, tzinfo=timezone.utc))
            elif "select id from customers" in q:
                self.row = (88,)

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


def test_phone_variants_dates_and_stage_computation():
    variants = phone_lookup_variants("+91 98201-12233")
    assert "919820112233" in variants
    assert "9820112233" in variants
    assert compute_stages(0, False, 0, False) == ("none", "none")
    assert compute_stages(0, True, 0, False) == ("lead", "none")
    assert compute_stages(1, True, 1, False) == ("closed", "closed")
    assert compute_stages(2, False, 3, False) == ("repeat", "repeat")
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert detect_warranty_months("1 year warranty") == 12
    assert detect_warranty_months("no warranty", deal_type="sale") == 0
    assert detect_warranty_months("ThinkPad T14", deal_type="sale") == 6
    assert detect_warranty_months("hinge fix", deal_type="repair") == 0


def test_recompute_customer_stages_updates_lead_closed_and_repeat():
    conn = _make_fake_conn(sales=2, repairs=(0, 0), leads=(0, 1))
    stages = recompute_customer_stages(conn.cur, 12)
    assert stages == ("repeat", "lead")
    update_q = [q for q in conn.cur.queries if "update customers set sales_stage" in q[0]]
    assert update_q and update_q[-1][1] == ("repeat", "lead", 12)


def test_compute_effective_tags_handles_auto_overrides_suppression_and_custom():
    settings = {"repeated_min_closed": 2, "high_value_repair_min": 5000.0, "high_value_buy_min": 30000.0}
    auto_only = compute_effective_tags(None, 1, 2, 35000.0, 0.0, settings, preloaded_rows=[])
    assert [(t["tag_key"], t["label"], t["color"]) for t in auto_only] == [
        ("repeated", "Repeated", "purple"),
        ("high_value", "High Value", "amber"),
    ]
    rows = [
        ("repeated", "Loyal Buyer", "green", False, False),
        ("high_value", "High Value", "amber", True, False),
        ("vip", "VIP", "blue", False, True),
    ]
    merged = compute_effective_tags(None, 1, 2, 0.0, 6000.0, settings, preloaded_rows=rows)
    assert [(t["tag_key"], t["label"], t["color"]) for t in merged] == [
        ("repeated", "Loyal Buyer", "green"),
        ("vip", "VIP", "blue"),
    ]


def test_upsert_and_delete_or_suppress_tag():
    conn = _make_fake_conn()
    created = upsert_customer_tag(conn, 1, "Corporate Client", color="teal")
    assert created == {"tag_key": "corporate_client", "label": "Corporate Client", "color": "teal", "is_auto": False, "is_custom": True}
    suppressed = delete_or_suppress_tag(conn, 1, "repeated")
    assert suppressed == {"tag_key": "repeated", "deleted": True, "suppressed": True}
    deleted = delete_or_suppress_tag(conn, 1, "corporate_client")
    assert deleted == {"tag_key": "corporate_client", "deleted": True, "suppressed": False}


def test_admin_crm_stage_and_tag_endpoints(monkeypatch):
    conn = _make_fake_conn(sales=1, repairs=(1, 0))
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-token")
    monkeypatch.setattr("Backend.admin_crm.list_crm_directory", lambda _c: {"settings": {"repeated_min_closed": 2}, "customers": [{"id": 1}]})
    monkeypatch.setattr("Backend.admin_crm.get_crm_customer_profile", lambda _c, cid: {"id": cid, "tags": []})
    monkeypatch.setattr("Backend.admin_crm_tags.get_crm_settings", lambda _c: {"repeated_min_closed": 2, "high_value_repair_min": 5000.0, "high_value_buy_min": 30000.0})
    monkeypatch.setattr("Backend.admin_crm_tags.update_crm_settings", lambda _c, r, hr, hb: {"repeated_min_closed": r, "high_value_repair_min": hr, "high_value_buy_min": hb})

    def override_db():
        yield conn

    Admin_facing.app.dependency_overrides[get_db_connection] = override_db
    headers = {"Authorization": "Bearer secret-token"}
    try:
        with TestClient(Admin_facing.app) as client:
            assert client.get("/admin/crm/customers", headers=headers).status_code == 200
            assert client.get("/admin/crm/customers/1", headers=headers).json()["id"] == 1
            inv = client.post("/admin/crm/customers/1/invoices", headers=headers, json={"item_or_device": "ThinkPad X1", "total_amount": 32000, "warranty_months": 6})
            assert inv.status_code == 201 and inv.json()["sales_stage"] == "closed"
            rep = client.post("/admin/crm/customers/1/repairs", headers=headers, json={"device_model": "ThinkPad X1", "issue": "Fan noise", "status": "completed", "amount": 2500})
            assert rep.status_code == 201 and rep.json()["repair_stage"] == "closed"
            vis = client.post("/admin/crm/customers/1/visits", headers=headers, json={"purpose": "Pickup"})
            assert vis.status_code == 201 and vis.json()["id"] == 303
            ref = client.post("/admin/crm/customers/1/referrals", headers=headers, json={"referred_name": "Neha", "referred_phone": "9811122233"})
            assert ref.status_code == 201 and ref.json()["referred_customer_id"] == 88
            cfg = client.put("/admin/crm/settings", headers=headers, json={"repeated_min_closed": 3, "high_value_repair_min": 7000, "high_value_buy_min": 40000})
            assert cfg.status_code == 200 and cfg.json()["repeated_min_closed"] == 3
            tag = client.post("/admin/crm/customers/1/tags", headers=headers, json={"label": "VIP", "color": "gold"})
            assert tag.status_code == 201 and tag.json()["tag_key"] == "vip"
            upd = client.put("/admin/crm/customers/1/tags/repeated", headers=headers, json={"label": "Super", "color": "pink"})
            assert upd.status_code == 200 and upd.json()["tag_key"] == "repeated"
            rem = client.delete("/admin/crm/customers/1/tags/vip", headers=headers)
            assert rem.status_code == 200 and rem.json()["deleted"] is True
    finally:
        Admin_facing.app.dependency_overrides.clear()
