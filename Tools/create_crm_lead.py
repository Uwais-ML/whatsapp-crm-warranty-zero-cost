from typing import Any

from Tools.api_client import call_public_api


def create_crm_lead(
    customer_name: str,
    phone: str,
    lead_type: str,
    trigger_reason: str,
    summary: str = "",
    device_or_item: str = "",
    estimated_budget: int | None = None,
) -> dict[str, Any]:
    """Create a sales, repair, or talk-to-owner CRM lead via the public API."""
    payload: dict[str, Any] = {
        "customer_name": customer_name,
        "phone": phone,
        "lead_type": lead_type,
        "trigger_reason": trigger_reason,
        "summary": summary,
        "device_or_item": device_or_item,
        "estimated_budget": estimated_budget,
    }
    return call_public_api("POST", "/crm/leads", json=payload)
