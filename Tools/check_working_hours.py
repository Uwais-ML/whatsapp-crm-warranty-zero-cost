from typing import Any

import requests

from Tools.api_client import call_public_api


def check_working_hours() -> dict[str, Any]:
    """Return today's business data and the weekly working-hours schedule."""
    try:
        weekly_schedule = call_public_api("GET", "/working-hours")
    except requests.HTTPError as error:
        if error.response is None or error.response.status_code != 404:
            raise
        weekly_schedule = {
            "available": False,
            "message": "Weekly working hours have not been configured.",
        }
    try:
        today = call_public_api("GET", "/today")
    except requests.HTTPError as error:
        if error.response is None or error.response.status_code != 404:
            raise
        today = {
            "available": False,
            "message": "Today's business data has not been configured.",
        }

    return {
        "today": today,
        "weekly_schedule": weekly_schedule,
    }