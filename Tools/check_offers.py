from typing import Any

from Tools.api_client import call_public_api


def check_offers() -> list[dict[str, Any]]:
    """Return offers currently stored by the business."""
    return call_public_api("GET", "/offers")