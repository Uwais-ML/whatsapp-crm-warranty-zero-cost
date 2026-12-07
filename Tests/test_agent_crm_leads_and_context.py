import importlib
import json
from datetime import date
from types import SimpleNamespace

from fastapi.testclient import TestClient

from Agent.Agent import Agent
from Agent.crm_context import (
    build_crm_prompt_context,
    build_personalized_greeting,
    validate_crm_lead_args,
)
from Backend import Public_facing
from Backend.database import get_db_connection
from Tools import create_crm_lead as create_crm_lead_module


def _completion(message):
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_create_crm_lead_tool_and_public_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(
        create_crm_lead_module,
        "call_public_api",
        lambda method, path, json=None: calls.append((method, path, json)) or {"lead_id": 11, "sales_stage": "lead"},
    )
    res = create_crm_lead_module.create_crm_lead(
        customer_name="Rohan",
        phone="9820112233",
        lead_type="sales",
        trigger_reason="finalise_buying",
        summary="Wants Dell 5420",
        device_or_item="Dell 5420",
        estimated_budget=30000,
    )
    assert res["lead_id"] == 11
    assert calls[0][:2] == ("POST", "/crm/leads")

    recorded = []
    monkeypatch.setattr(
        "Backend.public_crm.record_crm_lead",
        lambda _conn, payload: recorded.append(payload) or {"lead_id": 22, "customer_id": 5, "sales_stage": "lead", "repair_stage": "none"},
    )

    def fake_db():
        yield object()

    Public_facing.app.dependency_overrides[get_db_connection] = fake_db
    try:
        with TestClient(Public_facing.app) as client:
            resp = client.post("/crm/leads", json={"customer_name": "Rohan", "phone": "9820112233", "lead_type": "sales", "trigger_reason": "finalise_buying"})
            assert resp.status_code == 201 and resp.json()["lead_id"] == 22
            bad = client.post("/crm/leads", json={"customer_name": "Rohan", "phone": "9820112233", "lead_type": "unknown", "trigger_reason": "talk_to_owner"})
            assert bad.status_code == 422
    finally:
        Public_facing.app.dependency_overrides.clear()


def test_crm_context_and_personalized_greeting():
    active_profile = {
        "customer_name": "Priya Nair",
        "phone": "919820445566",
        "device_model": "Dell Latitude 5420",
        "warranty_expires_at": "2026-12-20",
        "last_purchase": {"item_or_device": "Dell Latitude 5420", "invoice_date": "2026-06-20", "total_amount": 33040},
        "last_repair": {"device_model": "HP Pavilion", "issue": "Hinge fix", "status": "completed"},
    }
    prompt_ctx = build_crm_prompt_context(active_profile, date(2026, 12, 10))
    assert "ACTIVE (10 days remaining)" in prompt_ctx
    assert "20/12/2026" in prompt_ctx
    assert "Dell Latitude 5420" in prompt_ctx
    assert "create_crm_lead" in prompt_ctx

    expired_ctx = build_crm_prompt_context({"warranty_expires_at": "2026-12-05"}, date(2026, 12, 10))
    assert "EXPIRED (5 days ago)" in expired_ctx

    greeting = build_personalized_greeting(active_profile, date(2026, 12, 10))
    assert greeting is not None
    text, buttons = greeting
    assert "Priya Nair" in text and "ACTIVE (10 days remaining)" in text
    assert [b["id"] for b in buttons] == ["buy_laptop", "repair_service", "inquire"]
    assert build_personalized_greeting({"customer_name": "Guest"}, date(2026, 12, 10)) is None


def test_validate_crm_lead_args_autofills_and_guards_guest():
    cleaned, err = validate_crm_lead_args(
        {"lead_type": "repair", "trigger_reason": "finalise_repairing", "summary": "Screen issue"},
        {"customer_name": "Aarav", "phone": "+919820112233"},
    )
    assert err is None and cleaned["customer_name"] == "Aarav" and cleaned["phone"] == "+919820112233"

    missing, err2 = validate_crm_lead_args(
        {"lead_type": "talk_to_owner", "trigger_reason": "talk_to_owner"},
        {"customer_name": "Guest", "phone": "12"},
    )
    assert missing is None and err2["status"] == "missing_information"


def test_agent_returning_greeting_metadata_and_lead_execution(monkeypatch):
    agent_module = importlib.import_module("Agent.Agent")
    saved_leads = []
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "create_crm_lead",
        lambda **kw: saved_leads.append(kw) or {"lead_id": 99, "customer_id": 7, "sales_stage": "lead", "repair_stage": "none"},
    )

    agent = Agent(
        api_key="unit-test-key",
        current_date=date(2026, 12, 10),
        conversation_state={
            "messages": [
                {"id": "m1", "role": "user", "content": "prev", "sender": "customer", "channel": "whatsapp", "timestamp": "2026-12-10T10:00:00Z", "simulated_date": "2026-12-10"}
            ],
            "customer_profile": {
                "customer_name": "Priya Nair",
                "phone": "919820445566",
                "device_model": "Dell Latitude 5420",
                "warranty_expires_at": "2026-12-20",
                "last_purchase": {"item_or_device": "Dell Latitude 5420"},
            },
        },
    )
    assert list(agent._llm_messages()[1].keys()) == ["role", "content"]
    assert agent.export_state()["messages"][0]["sender"] == "customer"

    hi_reply = agent.generate_response("hi")
    assert "Priya Nair" in hi_reply and "ACTIVE (10 days remaining)" in hi_reply

    tool_call = SimpleNamespace(
        id="call-lead-1",
        function=SimpleNamespace(
            name="create_crm_lead",
            arguments=json.dumps({"lead_type": "sales", "trigger_reason": "finalise_buying", "device_or_item": "ThinkPad T14"}),
        ),
    )
    responses = iter([
        _completion(SimpleNamespace(content=None, tool_calls=[tool_call])),
        _completion(SimpleNamespace(content="Our team will call you shortly.", tool_calls=None)),
    ])
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: next(responses))))
    reply = agent.generate_response("I want to finalize buying the ThinkPad T14")
    assert "Our team will call you shortly." in reply
    assert saved_leads[0]["phone"] == "919820445566"
    assert agent.export_state()["customer_profile"]["sales_stage"] == "lead"
