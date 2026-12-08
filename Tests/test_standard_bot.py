import asyncio

from Backend import standard_bot
from Backend.standard_bot import StandardBot


def test_standard_bot_greeting_and_business_overview():
    bot = StandardBot()

    async def _run():
        events = [e async for e in bot.stream_response("hi")]
        assert any(e.get("type") == "delta" and "Welcome to Expert IT Solution" in e["text"] for e in events)
        assert any(e.get("type") == "buttons" and len(e["buttons"]) == 3 for e in events)

        overview_events = [e async for e in bot.stream_response("what does your business do?")]
        assert any(
            e.get("type") == "delta" and "Refurbished & Business Laptops" in e["text"]
            for e in overview_events
        )

    asyncio.run(_run())
    exported = bot.export_state()
    assert len(exported["messages"]) == 4


def test_standard_bot_live_offers_fetch(monkeypatch):
    monkeypatch.setattr(
        standard_bot,
        "_fetch_live_offers_text",
        lambda: "🎁 *Live Offers at Expert IT Solution:*\n• *Diwali Deal* — 10% off",
    )
    bot = StandardBot()

    async def _run():
        events = [e async for e in bot.stream_response("show me live offers")]
        assert any(e.get("type") == "delta" and "Diwali Deal" in e["text"] for e in events)

    asyncio.run(_run())
