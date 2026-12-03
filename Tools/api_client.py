import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
import requests


def call_public_api(method: str, path: str, **kwargs: Any) -> Any:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    base_url = os.getenv("PUBLIC_API_URL", "http://localhost:8000")

    response = requests.request(
        method,
        f"{base_url.rstrip('/')}{path}",
        timeout=15,
        **kwargs,
    )
    response.raise_for_status()
    if not response.content:
        return None
    return response.json()
