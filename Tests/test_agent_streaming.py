import asyncio
from datetime import date
import importlib
import json
import threading
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from Agent.Agent import Agent
from Backend.Public_facing import app
from RAG.Retrival import Retrieval


def _chunk(content=None, tool_calls=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=content, tool_calls=tool_calls)
            )
        ]
    )


def _tool_delta(index, call_id=None, name=None, arguments=None):
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def test_stream_response_collects_tool_call_and_emits_final_answer(monkeypatch):
    agent_module = importlib.import_module("Agent.Agent")
    tool_results = []
    requests = []

    async def fake_check_offers():
        tool_results.append(True)
        return [{"title": "Screen repair offer"}]

    async def first_stream():
        yield _chunk(
            content="Checking offers...",
            tool_calls=[_tool_delta(0, "call-1", "check_offers", "{")],
        )
        yield _chunk(
            tool_calls=[_tool_delta(0, arguments="}")],
        )

    async def final_stream():
        yield _chunk(content="A screen repair offer is available.")

    async def fake_create(**kwargs):
        requests.append(kwargs)
        return first_stream() if len(requests) == 1 else final_stream()

    monkeypatch.setitem(
        agent_module.ASYNC_TOOL_FUNCTIONS, "check_offers", fake_check_offers
    )
    agent = Agent(api_key="unit-test-key")
    agent.async_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=fake_create)
        )
    )

    async def collect():
        return [event async for event in agent.stream_response("Check offers.")]

    events = asyncio.run(collect())

    assert events == [
        {"type": "reset"},
        {"type": "status", "text": "Checking current offers…"},
        {"type": "delta", "text": "A screen repair offer is available."},
    ]
    assert tool_results == [True]
    assert requests[0]["stream"] is True
    assert requests[0]["temperature"] < 0.5
    assert agent._messages[-1] == {
        "role": "assistant",
        "content": "A screen repair offer is available.",
    }


def test_chat_stream_endpoint_loads_and_saves_conversation_state(monkeypatch):
    public_api = importlib.import_module("Backend.Public_facing")
    conversation_id = uuid4()
    initial_state = {"turns": 2}
    loaded_ids = []
    saved = []

    def fake_load(requested_id):
        loaded_ids.append(requested_id)
        return initial_state

    def fake_save(requested_id, state):
        saved.append((requested_id, state))

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _query, _params=None):
            return None

        def fetchall(self):
            return []

    class FakeConn:
        def cursor(self):
            return FakeCursor()

    def fake_get_db():
        yield FakeConn()

    class FakeAgent:
        def __init__(self, conversation_state, current_date=None):
            assert conversation_state == initial_state
            self.current_date = current_date

        async def stream_response(self, prompt):
            assert prompt == "Hello"
            yield {"type": "delta", "text": "Hello from the agent."}

        def export_state(self):
            return {"turns": 3}

    monkeypatch.setattr(public_api, "get_db_connection", fake_get_db)
    monkeypatch.setattr(public_api, "get_simulated_date", lambda _conn: date(2026, 12, 7))
    monkeypatch.setattr(public_api, "load_conversation", fake_load)
    monkeypatch.setattr(public_api, "save_conversation", fake_save)
    monkeypatch.setattr(public_api, "Agent", FakeAgent)

    with TestClient(app) as client:
        response = client.post(
            "/chat/stream",
            json={"conversation_id": str(conversation_id), "message": "Hello"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events == [
        {"type": "delta", "text": "Hello from the agent."},
        {"type": "done"},
    ]
    assert loaded_ids == [conversation_id]
    assert saved == [(conversation_id, {"turns": 3})]


def test_agent_state_round_trip_preserves_pending_appointment():
    appointment = {
        "customer_name": "Test Customer",
        "phone": "+1-202-555-0147",
        "laptop_model": "Test laptop",
        "issue": "Broken screen",
        "preferred_date": "2026-12-03",
        "preferred_time": "10:30",
    }
    original = Agent(api_key="unit-test-key")
    original._messages.append({"role": "user", "content": "Please book a repair."})
    original._pending_appointment = appointment

    restored = Agent(
        api_key="unit-test-key", conversation_state=original.export_state()
    )

    assert restored._pending_appointment == appointment
    assert restored._messages[-1] == {
        "role": "user",
        "content": "Please book a repair.",
    }


def test_async_similarity_search_runs_sync_retrieval_off_loop(monkeypatch):
    retriever = object.__new__(Retrieval)
    thread_ids = []
    expected = [object()]

    def fake_search(query, k):
        thread_ids.append(threading.get_ident())
        assert (query, k) == ("screen repair", 2)
        return expected

    monkeypatch.setattr(retriever, "similarity_search", fake_search)
    caller_thread_id = threading.get_ident()

    async def search():
        return await retriever.asimilarity_search("screen repair", k=2)

    assert asyncio.run(search()) == expected
    assert thread_ids and thread_ids[0] != caller_thread_id
