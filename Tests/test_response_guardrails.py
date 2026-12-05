import asyncio
from types import SimpleNamespace

import pytest

from Agent.Agent import Agent


def _completion(content):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=None)
            )
        ]
    )


def test_sync_response_blocks_unrequested_code_for_keyboard_repair_update():
    agent = Agent(api_key="unit-test-key")
    unsafe_answer = 'Here is Python code:\n```python\ndef test_keys():\n    print("ok")\n```'
    agent.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_: _completion(unsafe_answer)
            )
        )
    )

    answer = agent.generate_response(
        "I was testing the keyboard on a laptop we repaired."
    )

    assert "programming code" in answer
    assert "keyboard key" in answer
    assert "def test_keys" not in answer
    assert agent._messages[-1]["content"] == answer


@pytest.mark.parametrize(
    "unsafe_answer",
    [
        "Let me check our stock for that laptop part.",
        "I checked our inventory and the part is available.",
        "That replacement keyboard is in stock.",
    ],
)
def test_sync_response_blocks_claim_to_check_live_stock(unsafe_answer):
    agent = Agent(api_key="unit-test-key")
    agent.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_: _completion(unsafe_answer)
            )
        )
    )

    answer = agent.generate_response("Do you have a replacement keyboard?")

    assert "can't verify live part stock" in answer
    assert unsafe_answer not in answer


def test_streamed_response_is_guarded_before_any_answer_delta_is_sent():
    agent = Agent(api_key="unit-test-key")

    async def stream_response():
        yield SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content='```python\nprint("keyboard test")\n```',
                        tool_calls=None,
                    )
                )
            ]
        )

    async def fake_create(**kwargs):
        assert kwargs["stream"] is True
        return stream_response()

    agent.async_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=fake_create)
        )
    )

    async def collect():
        return [event async for event in agent.stream_response(
            "I was testing the keyboard on a laptop we repaired."
        )]

    events = asyncio.run(collect())
    answer = "".join(
        event["text"] for event in events if event["type"] == "delta"
    )

    assert events
    assert all(event["type"] == "delta" for event in events)
    assert "programming code" in answer
    assert "print(" not in answer
    assert agent._messages[-1]["content"] == answer
