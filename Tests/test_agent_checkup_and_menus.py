import importlib
import json
from types import SimpleNamespace

from Agent.Agent import Agent
from Backend.templates_service import get_default_templates


def _completion(message):
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_agent_profile_autofills_laptop_model_and_never_asks_for_it(monkeypatch):
    agent_module = importlib.import_module("Agent.Agent")
    booked = []

    def fake_book(**details):
        booked.append(details)
        return {"appointment_id": 77, "status": "requested"}

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "book_appointment", fake_book)
    agent = Agent(
        api_key="unit-test-key",
        conversation_state={
            "messages": [
                {
                    "role": "assistant",
                    "content": "Hi Vikram Joshi, your warranty for Acer Swift Go is due in 1 day (expires 09/12/2026).",
                    "buttons": [{"id": "schedule_checkup", "title": "📅 Schedule"}],
                }
            ],
            "customer_profile": {
                "customer_name": "Vikram Joshi",
                "phone": "919833445566",
                "device_model": "Acer Swift Go",
                "warranty_expires_at": "2026-12-09",
            },
        },
    )

    reply = agent.generate_response("shedule")
    assert "checkup" in reply.lower()
    assert "09/12/2026" in reply
    assert agent.export_state()["warranty_checkup_active"] is True

    tool_msg_after_expiry = SimpleNamespace(
        id="call-1",
        function=SimpleNamespace(
            name="book_appointment",
            arguments=json.dumps({
                "issue": "battery draining fast",
                "preferred_date": "2026-12-15",
                "preferred_time": "14:30",
            }),
        ),
    )
    agent.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: _completion(SimpleNamespace(content=None, tool_calls=[tool_msg_after_expiry]))))
    )
    warn = agent.generate_response("battery draining fast on 15 Dec at 2:30 PM")
    assert "after your warranty expires on 09/12/2026" in warn
    assert booked == []

    tool_msg_valid = SimpleNamespace(
        id="call-2",
        function=SimpleNamespace(
            name="book_appointment",
            arguments=json.dumps({
                "issue": "battery draining fast",
                "preferred_date": "2026-12-09",
                "preferred_time": "14:30",
            }),
        ),
    )
    monkeypatch.setattr(agent, "_classify_booking_request", lambda _: (True, "valid"))
    agent.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: _completion(SimpleNamespace(content=None, tool_calls=[tool_msg_valid]))))
    )
    summary = agent.generate_response("09 Dec at 2:30 PM")
    assert "Laptop: Acer Swift Go" in summary
    assert "Nothing has been submitted yet" in summary

    confirmed = agent.generate_response("yes")
    assert "Appointment request #77 was submitted" in confirmed
    assert booked == [{
        "customer_name": "Vikram Joshi",
        "phone": "919833445566",
        "laptop_model": "Acer Swift Go",
        "issue": "battery draining fast",
        "preferred_date": "2026-12-09",
        "preferred_time": "14:30",
    }]


def test_agent_greeting_and_inquire_buttons_are_saved_and_stripped_from_llm(monkeypatch):
    defaults = get_default_templates()
    agent = Agent(api_key="unit-test-key")
    monkeypatch.setattr(
        "Agent.Agent.render_template",
        lambda key, ctx: (defaults[key]["body"], list(defaults[key]["buttons"])),
    )

    greeting = agent.generate_response("hi")
    assert "Welcome to Expert IT Solution" in greeting
    assert [btn["id"] for btn in agent.consume_last_buttons()] == ["buy_laptop", "repair_service", "inquire"]

    inquire_reply = agent.generate_response("inquire")
    assert "inquire about" in inquire_reply.lower()
    assert [btn["id"] for btn in agent.consume_last_buttons()] == ["inquire_hours", "inquire_offers", "inquire_status"]

    saved_msgs = agent.export_state()["messages"]
    assert any("buttons" in msg for msg in saved_msgs)
    assert all("buttons" not in msg for msg in agent._llm_messages())
