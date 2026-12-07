import asyncio
import json
from datetime import date, datetime, timezone
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi.testclient import TestClient

from Backend import Admin_facing, Public_facing, whatsapp_webhook
from Backend.database import get_db_connection
from Database.crm_context_loader import enrich_conversation_state


def _make_sync_conn(conv_id: str, bot_auto_reply: bool = True):
    now_dt = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
    state_obj = {
        "messages": [
            {"id": "m1", "role": "user", "content": "Hi", "sender": "customer", "channel": "whatsapp", "timestamp": now_dt.isoformat()},
        ],
        "bot_auto_reply": bot_auto_reply,
        "customer_profile": {"customer_name": "Priya", "phone": "919820445566"},
    }

    class FakeCursor:
        def __init__(self):
            self.row = None
            self.rows = []
            self.queries = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, params=None):
            q = " ".join(query.split()).lower()
            self.queries.append((q, params))
            if "select current_simulated_date" in q:
                self.row = (date(2026, 12, 7),)
            elif "customer_id from user_warranties" in q:
                self.rows = [("919820445566", "Priya", "Dell 5420", date(2026, 12, 20), 1)]
                self.row = ("919820445566", "Priya", "Dell 5420", date(2026, 12, 20), 1)
            elif "from user_warranties" in q:
                self.rows = [("919820445566", "Priya", "Dell 5420", date(2026, 12, 20))]
                self.row = ("919820445566", "Priya", "Dell 5420", date(2026, 12, 20))
            elif "from customers where id" in q:
                self.row = (1, "919820445566", "919820445566", "Priya", "closed", "none", bot_auto_reply)
            elif "from customers" in q:
                self.rows = [(1, "919820445566", "919820445566", "Priya", "closed", "none", bot_auto_reply, now_dt)]
                self.row = (1, "919820445566", "919820445566", "Priya", "closed", "none", bot_auto_reply)
            elif "from crm_invoices" in q:
                self.row = (10, "INV-1", date(2026, 6, 20), "Dell 5420", 33040.0, 6, date(2026, 12, 20))
            elif "from crm_repairs" in q:
                self.row = (20, "Dell 5420", "Keyboard", "completed", 2500.0, date(2026, 10, 1), 3, date(2027, 1, 1))
            elif "select conversation_id::text, state, updated_at from agent_conversations" in q:
                self.rows = [(conv_id, dict(state_obj), now_dt)]
            elif "select state, updated_at from agent_conversations" in q:
                self.row = (dict(state_obj), now_dt)
            elif "select state from agent_conversations" in q:
                self.row = (dict(state_obj),)
            elif "insert into agent_conversations" in q and "returning updated_at" in q:
                state_obj.update(json.loads(params[1]))
                self.row = (now_dt,)

        def fetchone(self):
            return self.row

        def fetchall(self):
            return self.rows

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

    return FakeConn(), state_obj


def test_enrich_conversation_state_loads_purchase_repair_warranty():
    cid = str(uuid5(NAMESPACE_URL, "whatsapp:919820445566"))
    conn, _ = _make_sync_conn(cid, bot_auto_reply=False)
    enriched = enrich_conversation_state(conn, cid, None, date(2026, 12, 10), phone_hint="9820445566")
    prof = enriched["customer_profile"]
    assert enriched["bot_auto_reply"] is False
    assert prof["last_purchase"]["item_name"] == "Dell 5420"
    assert prof["last_repair"]["issue"] == "Keyboard"
    assert prof["warranty_status"] == "active"
    assert prof["days_remaining"] == 10


def test_owner_chat_endpoints_and_auto_reply_toggle(monkeypatch):
    cid = str(uuid5(NAMESPACE_URL, "whatsapp:919820445566"))
    conn, state_obj = _make_sync_conn(cid, bot_auto_reply=True)
    sent = []
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-token")
    monkeypatch.setattr("Backend.owner_chat_service.send_whatsapp_message", lambda phone, txt, **kw: sent.append((phone, txt)) or True)

    def override_db():
        yield conn

    Admin_facing.app.dependency_overrides[get_db_connection] = override_db
    headers = {"Authorization": "Bearer secret-token"}
    try:
        with TestClient(Admin_facing.app) as client:
            threads = client.get("/admin/owner-chat/threads", headers=headers)
            assert threads.status_code == 200 and threads.json()["threads"][0]["conversation_id"] == cid
            detail = client.get(f"/admin/owner-chat/threads/{cid}", headers=headers)
            assert detail.status_code == 200 and detail.json()["customer_name"] == "Priya"
            post_msg = client.post(f"/admin/owner-chat/threads/{cid}/messages", headers=headers, json={"content": "Owner here, laptop is ready!", "send_whatsapp": True})
            assert post_msg.status_code == 201 and post_msg.json()["message"]["sender"] == "owner"
            assert sent == [("919820445566", "Owner here, laptop is ready!")]
            tog = client.put(f"/admin/owner-chat/threads/{cid}/auto-reply", headers=headers, json={"bot_auto_reply": False})
            assert tog.status_code == 200 and tog.json()["bot_auto_reply"] is False
            assert state_obj["bot_auto_reply"] is False
    finally:
        Admin_facing.app.dependency_overrides.clear()


def test_public_simulator_pause_inbox_and_webhook_pause(monkeypatch):
    cid = uuid4()
    saved_states = []
    conn, _ = _make_sync_conn(str(cid), bot_auto_reply=False)
    monkeypatch.setattr(Public_facing, "load_conversation", lambda _cid: {"messages": [], "bot_auto_reply": False})
    monkeypatch.setattr(Public_facing, "save_conversation", lambda _cid, st: saved_states.append(st))
    monkeypatch.setattr(Public_facing, "Agent", lambda **_kw: (_ for _ in ()).throw(AssertionError("Bot should not run when paused")))

    with TestClient(Public_facing.app) as client:
        stream_res = client.post("/chat/stream", json={"conversation_id": str(cid), "message": "Hello owner?"})
        assert stream_res.status_code == 200
        events = [json.loads(line.removeprefix("data: ")) for line in stream_res.text.splitlines() if line.startswith("data: ")]
        assert events[0]["type"] == "paused" and events[-1]["type"] == "done"
        assert saved_states[-1]["messages"][-1]["sender"] == "customer"

    def override_pub_db():
        yield conn

    Public_facing.app.dependency_overrides[get_db_connection] = override_pub_db
    monkeypatch.setattr(Public_facing, "get_simulated_date", lambda _c: date(2026, 12, 7))
    monkeypatch.setattr(Public_facing, "list_merged_simulator_customers", lambda _c: [{"customer_name": "Priya", "bot_auto_reply": False}])
    try:
        with TestClient(Public_facing.app) as client:
            inbox = client.get(f"/simulator/inbox/{cid}")
            assert inbox.status_code == 200 and inbox.json()["bot_auto_reply"] is False and inbox.json()["updated_at"] is not None
            custs = client.get("/simulator/customers")
            assert custs.status_code == 200 and custs.json()["customers"][0]["customer_name"] == "Priya"
    finally:
        Public_facing.app.dependency_overrides.clear()

    wa_saved = []
    wa_sent = []
    monkeypatch.setattr(whatsapp_webhook, "load_conversation", lambda _cid: {"messages": [], "bot_auto_reply": False})
    monkeypatch.setattr(whatsapp_webhook, "load_enriched_state_and_date", lambda _cid, st, _p=None: (st, date(2026, 12, 7), False))
    monkeypatch.setattr(whatsapp_webhook, "save_conversation", lambda _cid, st: wa_saved.append(st))
    monkeypatch.setattr(whatsapp_webhook, "send_whatsapp_message", lambda *a, **kw: wa_sent.append(a) or True)
    reply = asyncio.run(whatsapp_webhook._process_message("919820445566", "Waiting for owner"))
    assert reply == "" and wa_sent == [] and wa_saved[-1]["messages"][-1]["channel"] == "whatsapp"
