import importlib
import json
from datetime import date, time
from types import SimpleNamespace

from Agent.Agent import Agent
from Agent.appointment_flow import (
    apply_inline_edit,
    is_fake_booking_or_confirmation_claim,
    parse_natural_date,
    parse_natural_time,
    validate_time_and_slot,
)
from Backend.appointment_slots import check_slot_availability


class FakeSlotCursor:
    def __init__(self, today_row=None, weekly_row=None, booked_times=()):
        self.today_row = today_row
        self.weekly_row = weekly_row
        self.booked_times = list(booked_times)
        self.mode = ""

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        q = " ".join(query.split()).lower()
        if "record_type = 'today'" in q:
            self.mode = "today"
        elif "record_type = 'working_hours'" in q:
            self.mode = "weekly"
        elif "from appointments" in q:
            self.mode = "booked"
        else:
            self.mode = "other"

    def fetchone(self):
        if self.mode == "today":
            return self.today_row
        if self.mode == "weekly":
            return self.weekly_row
        return None

    def fetchall(self):
        if self.mode == "booked":
            return [(t,) for t in self.booked_times]
        return []


class FakeSlotConn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


def test_check_slot_availability_blocks_midnight_closed_outside_and_conflicts(monkeypatch):
    import Backend.appointment_slots as slots_mod

    monkeypatch.setattr(slots_mod, "ensure_default_working_hours", lambda _c: None)
    monkeypatch.setattr(slots_mod, "get_simulated_date", lambda _c: date(2026, 12, 7))
    weekly = (
        {
            "schedule": {
                "monday": {"closed": True, "opening_time": None, "closing_time": None},
                "tuesday": {"closed": False, "opening_time": "11:00", "closing_time": "20:00"},
            }
        },
    )
    cursor = FakeSlotCursor(weekly_row=weekly, booked_times=[time(18, 0)])
    conn = FakeSlotConn(cursor)

    past = check_slot_availability(conn, date(2026, 12, 5), time(14, 0))
    assert not past["available"] and past["reason"] == "past_date"

    midnight = check_slot_availability(conn, date(2026, 12, 8), time(0, 0))
    assert not midnight["available"]
    assert midnight["reason"] == "midnight_placeholder"

    closed = check_slot_availability(conn, date(2026, 12, 7), time(12, 0))
    assert not closed["available"]
    assert closed["reason"] == "shop_closed"

    outside = check_slot_availability(conn, date(2026, 12, 8), time(21, 30))
    assert not outside["available"]
    assert outside["reason"] == "outside_hours"

    conflict = check_slot_availability(conn, date(2026, 12, 8), time(18, 15))
    assert not conflict["available"]
    assert conflict["reason"] == "slot_taken"

    open_slot = check_slot_availability(conn, date(2026, 12, 8), time(16, 0))
    assert open_slot["available"]


def test_agent_rejects_midnight_and_supports_yes_edit_cancel(monkeypatch):
    agent_module = importlib.import_module("Agent.Agent")
    booked = []
    monkeypatch.setattr(agent_module, "check_appointment_slot", lambda _d, _t: {"available": True})
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "book_appointment",
        lambda **kw: booked.append(kw) or {"appointment_id": 77, "status": "requested"},
    )

    def _make_call(call_id, pref_time):
        return SimpleNamespace(
            id=call_id,
            function=SimpleNamespace(
                name="book_appointment",
                arguments=json.dumps({
                    "customer_name": "Rohan Verma",
                    "phone": "9900112233",
                    "laptop_model": "HP Spectre x360",
                    "issue": "screen replacement",
                    "preferred_date": "2026-12-08",
                    "preferred_time": pref_time,
                }),
            ),
        )

    midnight_call = _make_call("call-1", "00:00")
    valid_call = _make_call("call-2", "14:00")

    agent = Agent(api_key="unit-test-key", current_date=date(2026, 12, 7))
    monkeypatch.setattr(agent, "_classify_booking_request", lambda _: (True, "valid"))
    responses = [
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[midnight_call]))]),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[valid_call]))]),
    ]
    agent.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: responses.pop(0)))
    )

    midnight_reply = agent.generate_response("Book my HP Spectre for tomorrow")
    assert "shop hours" in midnight_reply.lower()
    assert agent._pending_appointment is None

    summary = agent.generate_response("2 pm tomorrow")
    assert "Preferred time: 2:00 PM" in summary
    assert [b["id"] for b in agent.consume_last_buttons()] == [
        "confirm_appointment",
        "edit_appointment",
        "cancel_appointment",
    ]

    edited = agent.generate_response("6 pm")
    assert "Preferred time: 6:00 PM" in edited
    assert agent._pending_appointment["preferred_time"] == "18:00"
    assert booked == []

    confirmed = agent.generate_response("confirm_appointment")
    assert "#77" in confirmed
    assert booked[0]["preferred_time"] == "18:00"


def test_apply_inline_edit_and_slot_unavailable():
    pending = {
        "customer_name": "Rohan",
        "phone": "9900112233",
        "laptop_model": "HP",
        "issue": "screen",
        "preferred_date": "2026-12-07",
        "preferred_time": "14:00",
    }
    updated, changed = apply_inline_edit(pending, "tomorrow at 6:30 pm", date(2026, 12, 7))
    assert updated["preferred_date"] == "2026-12-08"
    assert updated["preferred_time"] == "18:30"
    assert set(changed) == {"preferred_date", "preferred_time"}

    err = validate_time_and_slot(
        updated,
        lambda _d, _t: {
            "available": False,
            "reason": "slot_taken",
            "message": "Slot taken.",
            "suggested_slots": [{"display_date": "08/12/2026", "display_time": "7:00 PM"}],
        },
    )
    assert err is not None
    assert "Open slots: 08/12/2026 at 7:00 PM" in err[1]
    assert parse_natural_time("7", allow_bare_hour=True) == "19:00"
    assert parse_natural_date("5 december", date(2026, 12, 7)) == "2026-12-05"
    assert is_fake_booking_or_confirmation_claim(
        "✅ Your battery-replacement appointment is now confirmed for 6 PM today."
    )
    guarded = Agent._guard_response(
        "yes", "Sure, I've penciled in a battery-replacement appointment for 6 PM."
    )
    assert "haven't prepared or submitted" in guarded
