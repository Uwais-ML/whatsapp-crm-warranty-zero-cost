from datetime import date
from typing import Any

from Database.warranty_service import check_user_profile, fetch_warranty_for_dashboard


def fetch_warranty(
    phone: str | None = None,
    target_date: str | None = None,
) -> dict[str, Any]:
    """Fetch near-expiry warranty invoices for the dashboard or look up a customer's warranty."""
    if phone and phone.strip():
        profile = check_user_profile(phone.strip())
        return profile or {"phone_number": phone.strip(), "found": False}

    parsed_date = date.fromisoformat(target_date[:10]) if target_date else None
    return fetch_warranty_for_dashboard(target_date=parsed_date)
