from typing import Any

from Tools.api_client import call_public_api


def book_appointment(
    customer_name: str,
    phone: str,
    laptop_model: str,
    issue: str,
    preferred_date: str,
    preferred_time: str,
) -> dict[str, Any]:
    """Submit an appointment request; the shop confirms the requested slot."""
    return call_public_api(
        "POST",
        "/appointments",
        json={
            "customer_name": customer_name,
            "phone": phone,
            "laptop_model": laptop_model,
            "issue": issue,
            "preferred_date": preferred_date,
            "preferred_time": preferred_time,
        },
    )