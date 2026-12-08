"""Zero-cost deterministic bot replacing LLM/RAG Agent calls.

Provides standardized business information, live offers from PostgreSQL,
working hours, laptop catalog lookup, and CRM-personalized greetings/warranty info.
"""

from __future__ import annotations

from datetime import date
import re
from typing import Any, AsyncIterator

from psycopg2.extensions import connection as PgConnection

from Backend.database import get_db_connection
from Backend.templates_service import render_template
from Database.seed_catalog import ensure_default_working_hours
from Tools.search_laptops import search_laptops

_STANDARD_BUSINESS_OVERVIEW = (
    "Welcome to Expert IT Solution! 💻\n"
    "Here is what we do:\n"
    "• Refurbished & Business Laptops — Dell, Lenovo, HP & MacBooks with 6, 18, or 36-month warranty\n"
    "• Laptop Repair & Chip-Level Service — Screen, keyboard, battery, motherboard & SSD/RAM upgrades\n"
    "• Warranty Care & Checkups — Automatic expiry reminders and priority service\n\n"
    "Tap an option below to view Live Offers, Shop Hours, or Laptop Stock."
)

_STANDARD_MENU_BUTTONS = [
    {"id": "inquire_offers", "title": "🎁 Live Offers"},
    {"id": "inquire_hours", "title": "🕒 Shop Hours"},
    {"id": "buy_laptop", "title": "💻 Buy a Laptop"},
]


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s₹]", " ", str(text or "").lower())).strip()


def _fetch_live_offers_text() -> str:
    conn_iter = get_db_connection()
    conn = next(conn_iter)
    try:
        if not isinstance(conn, PgConnection):
            return "Live offers are currently unavailable. Please contact Expert IT Solution directly."
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT record_key, data
                FROM business_data
                WHERE record_type = 'offer'
                ORDER BY updated_at DESC;
                """
            )
            rows = cursor.fetchall()
    finally:
        conn_iter.close()

    if not rows:
        return "There are no active offers right now, but feel free to ask about our latest laptop deals!"
    lines = ["🎁 *Live Offers at Expert IT Solution:*"]
    for _key, data in rows[:8]:
        if not isinstance(data, dict):
            continue
        title = str(data.get("title") or data.get("name") or "Special Offer").strip()
        desc = str(data.get("description") or data.get("details") or "").strip()
        valid = str(data.get("valid_until") or data.get("expires_at") or "").strip()
        line = f"• *{title}*"
        if desc:
            line += f" — {desc}"
        if valid:
            line += f" (Valid till {valid})"
        lines.append(line)
    return "\n".join(lines)


def _fetch_hours_text() -> str:
    conn_iter = get_db_connection()
    conn = next(conn_iter)
    try:
        if not isinstance(conn, PgConnection):
            return "Shop hours: Mon–Sat 10:00 AM – 8:00 PM."
        ensure_default_working_hours(conn)
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT data FROM business_data WHERE record_type = 'today' AND record_key = 'current';"
            )
            today_row = cursor.fetchone()
            cursor.execute(
                "SELECT data FROM business_data WHERE record_type = 'working_hours' AND record_key = 'weekly';"
            )
            hours_row = cursor.fetchone()
    finally:
        conn_iter.close()

    parts = ["🕒 *Expert IT Solution — Shop Hours*"]
    if today_row and isinstance(today_row[0], dict):
        today = today_row[0]
        status_txt = str(today.get("status") or today.get("message") or "").strip()
        if status_txt:
            parts.append(f"Today: {status_txt}")
    if hours_row and isinstance(hours_row[0], dict):
        weekly = hours_row[0]
        day_lines = []
        for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"):
            info = weekly.get(day)
            if isinstance(info, dict):
                if info.get("closed"):
                    day_lines.append(f"• {day.capitalize()}: Closed")
                elif info.get("open") and info.get("close"):
                    day_lines.append(f"• {day.capitalize()}: {info['open']} – {info['close']}")
        if day_lines:
            parts.extend(day_lines)
    if len(parts) == 1:
        parts.append("Mon–Sat: 10:00 AM – 8:00 PM")
    return "\n".join(parts)


def _format_laptop_stock_text(min_price: int | None = None, max_price: int | None = None, query: str = "") -> str:
    try:
        res = search_laptops(query=query, min_price=min_price, max_price=max_price, limit=5)
        items = res.get("results") or res.get("laptops") or []
    except Exception:
        items = []
    if not items:
        return (
            "We stock refurbished Dell, Lenovo, HP & MacBook laptops starting around ₹13,000 "
            "with 6, 18, and 36-month warranty options. Reply with your preferred brand or budget!"
        )
    lines = ["💻 *Available Laptops in Stock:*"]
    for item in items[:5]:
        brand = item.get("brand", "")
        model = item.get("model", "")
        proc = item.get("processor", "")
        ram = item.get("ram", "")
        ssd = item.get("ssd", "")
        r6 = item.get("rate_6m")
        price_str = f" — from ₹{r6:,} (6M warranty)" if isinstance(r6, (int, float)) else ""
        specs = " / ".join(p for p in (proc, ram, ssd) if p)
        lines.append(f"• *{brand} {model}* ({specs}){price_str}")
    return "\n".join(lines)


class StandardBot:
    """Zero-LLM deterministic responder compatible with Agent's streaming interface."""

    def __init__(
        self,
        conversation_state: dict[str, Any] | None = None,
        current_date: date | None = None,
    ) -> None:
        self.state: dict[str, Any] = dict(conversation_state or {})
        self.messages: list[dict[str, Any]] = list(self.state.get("messages") or [])
        self.current_date = current_date or date.today()

    def _build_reply(self, user_text: str) -> tuple[str, list[dict[str, str]]]:
        norm = _normalize_text(user_text)
        profile = self.state.get("customer_profile") if isinstance(self.state.get("customer_profile"), dict) else {}
        customer_name = str(profile.get("customer_name") or "there").strip() or "there"
        device_model = str(profile.get("device_model") or "your device").strip() or "your device"
        expiry = str(profile.get("warranty_expires_at") or "").strip()

        # 1. Greetings / Welcome
        if norm in {"hi", "hello", "hey", "hii", "hlo", "menu", "start", "good morning", "good evening", "good afternoon"}:
            if profile and (profile.get("history_lines") or profile.get("warranty_line")):
                return render_template(
                    "returning_greeting",
                    {
                        "customer_name": customer_name,
                        "history_lines": str(profile.get("history_lines") or ""),
                        "warranty_line": str(profile.get("warranty_line") or ""),
                    },
                )
            return render_template("first_message", {"customer_name": customer_name})

        # 2. Live Offers
        if any(tok in norm for tok in ("offer", "offers", "discount", "deal", "deals", "promo", "inquire_offers")):
            return _fetch_live_offers_text(), _STANDARD_MENU_BUTTONS

        # 3. Shop Hours / Today
        if any(tok in norm for tok in ("hour", "hours", "timing", "timings", "open", "close", "today", "inquire_hours")):
            return _fetch_hours_text(), _STANDARD_MENU_BUTTONS

        # 4. Inquire Menu
        if norm in {"inquire", "inquiry", "help"}:
            return render_template("inquire_menu", {})

        # 5. Buy a Laptop / Budget Filters
        if norm in {"buy a laptop", "buy_laptop", "buy laptop"}:
            return render_template("buy_laptop_menu", {})
        if "13k" in norm or "20k" in norm and "30k" not in norm or "budget_13_20" in norm:
            return _format_laptop_stock_text(min_price=13000, max_price=20000), _STANDARD_MENU_BUTTONS
        if "30k" in norm and "40k" not in norm or "budget_20_30" in norm:
            return _format_laptop_stock_text(min_price=20000, max_price=30000), _STANDARD_MENU_BUTTONS
        if "40k" in norm or "budget_30_40" in norm:
            return _format_laptop_stock_text(min_price=30000, max_price=45000), _STANDARD_MENU_BUTTONS
        if any(tok in norm for tok in ("laptop", "dell", "lenovo", "hp", "macbook", "thinkpad", "stock", "price")):
            return _format_laptop_stock_text(query=norm), _STANDARD_MENU_BUTTONS

        # 6. Warranty / Repair Status / Schedule Checkup
        if "schedule" in norm:
            return render_template(
                "schedule_checkup",
                {"customer_name": customer_name, "device_model": device_model, "expiry": expiry},
            )
        if any(tok in norm for tok in ("repair", "service", "status", "warranty", "expiry", "checkup")):
            if profile and (profile.get("warranty_line") or profile.get("history_lines")):
                details = "\n".join(p for p in (profile.get("history_lines"), profile.get("warranty_line")) if p)
                return (
                    f"Hi {customer_name}, here are your latest CRM details:\n{details}\n\n"
                    "To book a repair or warranty checkup, reply with your preferred date, time, and issue.",
                    [{"id": "schedule_checkup", "title": "📅 Schedule"}, {"id": "inquire_hours", "title": "🕒 Shop Hours"}],
                )
            return (
                "🛠️ *Laptop Repair & Warranty Service*\n"
                "We handle screen, keyboard, battery, SSD/RAM upgrades, and motherboard repairs, "
                "plus warranty checkups. Share your laptop model and issue, or check our shop hours below.",
                [{"id": "inquire_hours", "title": "🕒 Shop Hours"}, {"id": "inquire_offers", "title": "🎁 Live Offers"}],
            )

        # 7. Standardized Business Overview (zero LLM fallback)
        return _STANDARD_BUSINESS_OVERVIEW, _STANDARD_MENU_BUTTONS

    async def stream_response(self, message: str) -> AsyncIterator[dict[str, Any]]:
        self.messages.append({"role": "user", "content": message})
        reply_text, buttons = self._build_reply(message)
        assistant_entry: dict[str, Any] = {"role": "assistant", "content": reply_text}
        if buttons:
            assistant_entry["buttons"] = buttons
        self.messages.append(assistant_entry)
        yield {"type": "delta", "text": reply_text}
        if buttons:
            yield {"type": "buttons", "buttons": buttons}

    def export_state(self) -> dict[str, Any]:
        return {
            **self.state,
            "messages": self.messages,
        }
