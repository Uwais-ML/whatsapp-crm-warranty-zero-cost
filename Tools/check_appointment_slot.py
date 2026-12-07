from typing import Any

from Tools.api_client import call_public_api


def check_appointment_slot(
    preferred_date: str,
    preferred_time: str,
) -> dict[str, Any]:
    """Check public API for shop hours & existing appointment conflicts."""
    return call_public_api(
        "GET",
        "/appointments/availability",
        params={"preferred_date": preferred_date, "preferred_time": preferred_time},
    )
